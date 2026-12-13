"""ASGI-level tests using disposable SQLite and a fully mocked Gemini boundary."""
from __future__ import annotations

import asyncio
import io
from pathlib import Path

import fitz
import httpx
import pytest
from sqlalchemy import func, select

from app.core.config import settings
from app.core.database import get_db
from app.main import app
from app.models.document import Document
from app.models.invoice import Invoice, InvoiceExtraction
from app.models.invoice_evidence import InvoiceFieldEvidence
from app.models.invoice_processing import InvoiceProcessingJob, InvoiceReviewHistory
from app.models.journal import JournalEntry
from app.models.voucher import Voucher
from app.services import invoice_job_service, invoice_processing
from conftest import TEST_PASSWORD, make_company, make_user


def _pdf_bytes() -> bytes:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((55, 55), "Tax Invoice")
    page.insert_text((55, 85), "Invoice No: INV-M81-001")
    page.insert_text((55, 110), "Invoice date: 14/12/2026")
    page.insert_text((55, 135), "Supplier: Synthetic Vendor Ltd")
    page.insert_text((55, 160), "Buyer: Synthetic Buyer Ltd")
    page.insert_text((55, 185), "Taxable Value 1000.00")
    page.insert_text((55, 210), "CGST 90.00")
    page.insert_text((55, 235), "SGST 90.00")
    page.insert_text((55, 260), "Grand Total 1180.00")
    output = io.BytesIO()
    doc.save(output)
    doc.close()
    return output.getvalue()


@pytest.fixture
def disposable_workflow(db_session_factory, tmp_path, monkeypatch):
    previous_overrides = dict(app.dependency_overrides)
    upload_dir = tmp_path / "synthetic-uploads"
    monkeypatch.setattr(settings, "upload_dir", str(upload_dir))
    monkeypatch.setattr(settings, "enable_demo_seed", False)
    monkeypatch.setattr(settings, "max_upload_file_size_bytes", 2 * 1024 * 1024)
    monkeypatch.setattr(invoice_job_service, "SessionLocal", db_session_factory)

    def override_get_db():
        session = db_session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        yield db_session_factory, upload_dir
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)


def _seed_companies(factory):
    with factory() as db:
        owner = make_user(db, "ai-owner@example.test")
        company = make_company(db, owner, number=701)
        other_user = make_user(db, "ai-other@example.test")
        other_company = make_company(db, other_user, number=702)
        db.commit()
        return owner.email, company.id, other_user.email, other_company.id


def test_mocked_ai_upload_review_correction_evidence_and_tenant_isolation(disposable_workflow, monkeypatch, caplog):
    factory, _upload_dir = disposable_workflow
    owner_email, company_id, other_email, other_company_id = _seed_companies(factory)
    monkeypatch.setattr(settings, "ai_mode", "gemini")
    monkeypatch.setattr(settings, "gemini_api_key", "mock-only-not-a-real-secret")
    monkeypatch.setattr(settings, "gemini_input_mode", "text")
    provider_calls = []
    valid_response = {
        "invoice_number": "INV-M81-001", "invoice_date": "14/12/2026",
        "supplier_name": "Synthetic Vendor Ltd", "buyer_name": "Synthetic Buyer Ltd",
        "taxable_value": "1000.00", "cgst": "90.00", "sgst": "90.00",
        "grand_total": "1180.00",
        "field_evidence": {
            "invoice_number": {"page_number": 1, "quote": "Invoice No: INV-M81-001"},
            "invoice_date": {"page_number": 1, "quote": "Invoice date: 14/12/2026"},
            "supplier_name": {"page_number": 1, "quote": "Supplier: Synthetic Vendor Ltd"},
            "buyer_name": {"page_number": 1, "quote": "Buyer: Synthetic Buyer Ltd"},
            "taxable_value": {"page_number": 1, "quote": "Taxable Value 1000.00"},
            "cgst": {"page_number": 1, "quote": "CGST 90.00"},
            "sgst": {"page_number": 1, "quote": "SGST 90.00"},
            "grand_total": {"page_number": 1, "quote": "Grand Total 1180.00"},
        }, "line_items": [],
    }
    responses = [valid_response]

    def mocked_provider(text, page_images=None):
        provider_calls.append((text, page_images))
        response = responses[0]
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(invoice_processing, "_gemini_proposals", mocked_provider)

    async def exercise():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            login = await client.post("/api/v1/auth/login", json={"email": owner_email, "password": TEST_PASSWORD})
            assert login.status_code == 200, login.text
            owner_headers = {"Authorization": f"Bearer {login.json()['access_token']}", "X-Company-ID": company_id}
            upload = await client.post("/api/v1/documents", headers=owner_headers,
                                       files={"file": ("synthetic.pdf", _pdf_bytes(), "application/pdf")})
            assert upload.status_code == 201, upload.text
            document_id = upload.json()["id"]
            started = await client.post(f"/api/v1/documents/{document_id}/process", headers=owner_headers)
            assert started.status_code == 202, started.text
            processing = await client.get(f"/api/v1/documents/{document_id}/processing", headers=owner_headers)
            assert processing.status_code == 200, processing.text
            body = processing.json()
            assert body["status"] == "NEEDS_REVIEW"
            assert body["extraction"]["extraction_method"] == "gemini-text-assisted"
            assert body["extraction"]["supplier_name"]["value"] == "Synthetic Vendor Ltd"
            assert body["extraction"]["supplier_name"]["human_verification_required"] is True
            assert body["extraction"]["supplier_name"]["evidence"][0]["source_text"] == "Supplier: Synthetic Vendor Ltd"
            assert body["extraction"]["supplier_name"]["evidence"][0]["page_number"] == 1
            assert provider_calls and provider_calls[0][1] is None

            evidence = await client.get(f"/api/v1/documents/{document_id}/evidence", headers=owner_headers)
            assert evidence.status_code == 200
            assert evidence.json()["fields"]["supplier_name"][0]["source_text"] == "Supplier: Synthetic Vendor Ltd"

            with factory() as db:
                extraction = db.execute(select(InvoiceExtraction).where(InvoiceExtraction.document_id == document_id)).scalar_one()
                job = db.execute(select(InvoiceProcessingJob).where(InvoiceProcessingJob.document_id == document_id)).scalar_one()
                assert extraction.provider_name == "gemini-text-assisted"
                assert extraction.model_name == settings.gemini_model
                assert extraction.prompt_version == "invoice-fields-v2"
                assert job.status == "NEEDS_REVIEW"
                assert db.execute(select(func.count()).select_from(Invoice)).scalar_one() == 0
                assert db.execute(select(func.count()).select_from(Voucher)).scalar_one() == 0
                assert db.execute(select(func.count()).select_from(JournalEntry)).scalar_one() == 0

            corrected = await client.put(f"/api/v1/documents/{document_id}/extraction/review", headers=owner_headers,
                                         json={"fields": {"supplier_name": "Synthetic Vendor Corrected Ltd"}, "mark_reviewed": False})
            assert corrected.status_code == 200, corrected.text
            assert corrected.json()["status"] == "NEEDS_REVIEW"
            assert corrected.json()["extraction"]["supplier_name"]["value"] == "Synthetic Vendor Corrected Ltd"
            assert corrected.json()["extraction"]["supplier_name"]["manually_corrected"] is True
            assert corrected.json()["extraction"]["supplier_name"]["human_verification_required"] is False
            history = await client.get(f"/api/v1/documents/{document_id}/review-history", headers=owner_headers)
            assert history.status_code == 200 and len(history.json()["items"]) == 1
            assert "supplier_name" in history.json()["items"][0]["changes"]
            with factory() as db:
                assert db.execute(select(func.count()).select_from(Invoice)).scalar_one() == 0
                assert db.execute(select(func.count()).select_from(Voucher)).scalar_one() == 0
                assert db.execute(select(func.count()).select_from(JournalEntry)).scalar_one() == 0

            # Only the explicit human review request creates an invoice.
            reviewed = await client.put(f"/api/v1/documents/{document_id}/extraction/review", headers=owner_headers,
                                        json={"fields": {}, "mark_reviewed": True})
            assert reviewed.status_code == 200, reviewed.text
            assert reviewed.json()["status"] == "REVIEWED"
            with factory() as db:
                assert db.execute(select(func.count()).select_from(Invoice)).scalar_one() == 1
                persisted = db.execute(select(InvoiceFieldEvidence).where(
                    InvoiceFieldEvidence.company_id == company_id,
                    InvoiceFieldEvidence.invoice_id.is_not(None),
                    InvoiceFieldEvidence.field_name == "invoice_number",
                )).scalar_one_or_none()
                assert persisted is not None and persisted.source_text == "Invoice No: INV-M81-001"
                assert db.execute(select(func.count()).select_from(Voucher)).scalar_one() == 0
                assert db.execute(select(func.count()).select_from(JournalEntry)).scalar_one() == 0

            other_login = await client.post("/api/v1/auth/login", json={"email": other_email, "password": TEST_PASSWORD})
            assert other_login.status_code == 200
            other_headers = {"Authorization": f"Bearer {other_login.json()['access_token']}", "X-Company-ID": other_company_id}
            for path in (f"/api/v1/documents/{document_id}", f"/api/v1/documents/{document_id}/processing",
                         f"/api/v1/documents/{document_id}/evidence"):
                response = await client.get(path, headers=other_headers)
                assert response.status_code in (403, 404), (path, response.status_code)

    asyncio.run(exercise())
    assert len(provider_calls) == 1
    assert "mock-only-not-a-real-secret" not in caplog.text


def test_invalid_ai_response_falls_back_inside_authenticated_processing(disposable_workflow, monkeypatch):
    factory, _upload_dir = disposable_workflow
    owner_email, company_id, _other_email, _other_company_id = _seed_companies(factory)
    monkeypatch.setattr(settings, "ai_mode", "gemini")
    monkeypatch.setattr(settings, "gemini_api_key", "mock-only-not-a-real-secret")
    monkeypatch.setattr(settings, "gemini_input_mode", "text")

    def invalid_provider(*_args, **_kwargs):
        return invoice_processing.GeminiInvoiceProposal.model_validate({"invoice_number": 123})

    monkeypatch.setattr(invoice_processing, "_gemini_proposals", invalid_provider)

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            login = await client.post("/api/v1/auth/login", json={"email": owner_email, "password": TEST_PASSWORD})
            headers = {"Authorization": f"Bearer {login.json()['access_token']}", "X-Company-ID": company_id}
            upload = await client.post("/api/v1/documents", headers=headers,
                                       files={"file": ("synthetic-invalid.pdf", _pdf_bytes(), "application/pdf")})
            assert upload.status_code == 201, upload.text
            document_id = upload.json()["id"]
            started = await client.post(f"/api/v1/documents/{document_id}/process", headers=headers)
            assert started.status_code == 202
            result = await client.get(f"/api/v1/documents/{document_id}/processing", headers=headers)
            assert result.status_code == 200
            assert result.json()["status"] == "NEEDS_REVIEW"
            assert result.json()["extraction"]["extraction_method"] == "deterministic-fallback"
            assert any(item["code"] == "AI_PROVIDER_FALLBACK" for item in result.json()["validation"])

    asyncio.run(exercise())


def test_provider_configuration_modes_do_not_expose_secrets(disposable_workflow, monkeypatch):
    async def read_config():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/api/v1/documents/config")
            assert response.status_code == 200
            return response.json()

    cases = [
        ("demo", "", "text", "deterministic_demo", False, "disabled"),
        ("gemini", "mock-key", "text", "gemini", True, "text"),
        ("gemini", "mock-key", "vision", "gemini", True, "vision"),
        ("auto", "mock-key", "text", "gemini", True, "text"),
        ("auto", "", "vision", "deterministic_demo", False, "disabled"),
    ]
    for mode, key, input_mode, expected_mode, external, reported_input in cases:
        monkeypatch.setattr(settings, "ai_mode", mode)
        monkeypatch.setattr(settings, "gemini_api_key", key)
        monkeypatch.setattr(settings, "gemini_input_mode", input_mode)
        result = asyncio.run(read_config())
        assert result["ai_mode"] == expected_mode
        assert result["external_ai_processing"] is external
        assert result["ai_input_mode"] == reported_input
        assert "gemini_api_key" not in result
        assert not key or key not in str(result)
