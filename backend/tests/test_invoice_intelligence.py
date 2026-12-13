"""Synthetic document processing and end-to-end invoice review tests."""

from datetime import date
from io import BytesIO
from pathlib import Path
import shutil

import pymupdf
import pytest
from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import select

from app.core.decimal_utils import compute_gstin_check_digit
from app.models.audit import AuditLog
from app.models.document import Document
from app.models.invoice import Invoice, InvoiceExtraction, InvoiceLineItem
from app.models.invoice_evidence import InvoiceFieldEvidence
from app.models.invoice_processing import InvoiceProcessingJob, InvoiceReviewHistory, ProcessingStatus
from app.services.invoice_processing import deterministic_extract, extract_pages
from conftest import login_headers, make_company, make_user


def _invoice_text(gstin: str) -> str:
    return "\n".join([
        "TAX INVOICE",
        "Supplier: Northwind Office Supplies",
        f"GSTIN: {gstin}",
        "Invoice No: INV-2026-104",
        "Invoice Date: 12/12/2026",
        "Consulting services 1 1000.00 1000.00",
        "Taxable Value 1000.00",
        "CGST 90.00",
        "SGST 90.00",
        "Grand Total 1180.00",
    ])


def _pdf(text: str, pages: int = 1) -> bytes:
    document = pymupdf.open()
    for _ in range(pages):
        page = document.new_page(width=595, height=842)
        page.insert_text((45, 55), text, fontsize=12)
    output = document.tobytes()
    document.close()
    return output


def _invoice_gstin() -> str:
    prefix = "27AABCS1234F1Z"
    return prefix + compute_gstin_check_digit(prefix)


def _image_invoice(text: str) -> bytes:
    image = Image.new("RGB", (1600, 1200), "white")
    draw = ImageDraw.Draw(image)
    try:
        font = ImageFont.truetype("arial.ttf", 34)
    except OSError:
        font = ImageFont.load_default(size=34)
    y = 45
    for line in text.splitlines():
        draw.text((50, y), line, fill="black", font=font)
        y += 74
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def test_digital_pdf_extraction_preserves_pages_and_normalized_word_locations(tmp_path):
    prefix = "27AABCS1234F1Z"
    gstin = prefix + compute_gstin_check_digit(prefix)
    path = tmp_path / "digital.pdf"
    path.write_bytes(_pdf(_invoice_text(gstin), pages=2))
    pages, engine = extract_pages(path, "application/pdf", 10)
    assert engine == "pymupdf-text"
    assert [page["page_number"] for page in pages] == [1, 2]
    assert "INV-2026-104" in pages[0]["text"]
    word = next(word for word in pages[0]["words"] if word["text"] == "INV-2026-104")
    assert len(word["bbox"]) == 4
    assert all(0 <= coordinate <= 1 for coordinate in word["bbox"])


def test_deterministic_extraction_maps_fields_amounts_and_line_item_evidence():
    gstin = _invoice_gstin()
    page = {"page_number": 1, "text": _invoice_text(gstin), "engine": "pymupdf-text", "words": []}
    fields, validation = deterministic_extract([page])
    assert fields["invoice_number"]["value"] == "INV-2026-104"
    assert fields["invoice_date"]["value"] == date(2026, 12, 12).isoformat()
    assert fields["supplier_gstin"]["value"] == gstin
    assert fields["supplier_gstin"]["validation_status"] == "VALID"
    assert fields["taxable_value"]["value"] == "1000.00"
    assert fields["grand_total"]["value"] == "1180.00"
    assert fields["line_items"]
    assert fields["invoice_number"]["evidence"][0]["source_text"] == "Invoice No: INV-2026-104"
    assert not validation


def test_missing_fields_remain_null_without_fabrication():
    fields, validation = deterministic_extract([{"page_number": 1, "text": "A short unrelated receipt", "engine": "pymupdf-text", "words": []}])
    assert fields["invoice_number"]["value"] is None
    assert fields["supplier_gstin"]["value"] is None
    assert fields["grand_total"]["value"] is None
    assert fields["line_items"] == []
    assert all(field["evidence"][0]["status"] == "NOT_FOUND" for name, field in fields.items() if name not in {"line_items", "overall_confidence", "extraction_method"})
    assert any(item["code"] == "INVOICE_NUMBER_MISSING" for item in validation)


def test_mark_reviewed_requires_invoice_date_without_creating_invoice(client, db):
    user = make_user(db, "missing-date-review@example.test")
    company = make_company(db, user, number=103)
    document = Document(
        company_id=company.id, uploaded_by_user_id=user.id, original_filename="missing-date.pdf",
        mime_type="application/pdf", file_size_bytes=120, sha256_hash="missing-date".ljust(64, "0"),
        storage_path=f"{company.id}/missing-date.pdf", page_count=1, ingestion_status="EXTRACTED",
    )
    db.add(document)
    db.flush()
    extraction_fields = {
        "invoice_number": {"value": "INV-MISSING-DATE", "confidence": "1", "evidence": []},
        "supplier_name": {"value": "Synthetic Supplier", "confidence": "1", "evidence": []},
        "grand_total": {"value": "100.00", "confidence": "1", "evidence": []},
    }
    db.add(InvoiceExtraction(
        company_id=company.id, document_id=document.id, provider_name="synthetic-test",
        raw_structured_json=extraction_fields, confidence_score=1, validation_passed=False,
        validation_errors=[{"code": "INVOICE_DATE_MISSING", "field": "invoice_date"}],
    ))
    job = InvoiceProcessingJob(
        company_id=company.id, document_id=document.id, status=ProcessingStatus.NEEDS_REVIEW.value,
        engine_name="synthetic-test", pages_json=[], extraction_json=extraction_fields,
        validation_json=[{"code": "INVOICE_DATE_MISSING", "field": "invoice_date"}],
        requested_by_user_id=user.id,
    )
    db.add(job)
    db.commit()
    auth = login_headers(client, user.email)

    response = client.put(
        f"/api/v1/documents/{document.id}/extraction/review",
        headers={**auth, "X-Company-ID": company.id}, json={"mark_reviewed": True},
    )

    assert response.status_code == 422
    assert response.json()["details"]["missing_fields"] == ["invoice_date"]
    assert db.execute(select(Invoice).where(Invoice.company_id == company.id)).scalars().all() == []
    assert db.get(InvoiceProcessingJob, job.id).status == ProcessingStatus.NEEDS_REVIEW.value


def test_financial_mismatch_and_invalid_gstin_are_reported_without_mutating_values():
    valid = _invoice_gstin()
    invalid = valid[:-1] + ("0" if valid[-1] != "0" else "1")
    text = _invoice_text(invalid).replace("Grand Total 1180.00", "Grand Total 1200.00")
    fields, validations = deterministic_extract([{"page_number": 1, "text": text, "engine": "pymupdf-text", "words": []}])
    assert fields["grand_total"]["value"] == "1200.00"
    codes = {item["code"] for item in validations}
    assert "INVALID_GSTIN" in codes
    assert "TOTAL_MISMATCH" in codes


def test_scanned_pdf_uses_tesseract_ocr_when_available(tmp_path, monkeypatch):
    from app.core.config import settings

    if not shutil.which(settings.tesseract_cmd):
        pytest.skip("Tesseract executable is unavailable")
    image_bytes = _image_invoice("Invoice No: OCR-2026-1\nGrand Total 250.00")
    image = Image.open(BytesIO(image_bytes))
    pdf = pymupdf.open()
    page = pdf.new_page(width=image.width, height=image.height)
    page.insert_image(page.rect, stream=image_bytes)
    data = pdf.tobytes()
    pdf.close()
    path = tmp_path / "scan.pdf"
    path.write_bytes(data)
    pages, engine = extract_pages(path, "application/pdf", 5)
    assert "tesseract-ocr" in engine
    assert "OCR-2026-1" in pages[0]["text"]
    assert pages[0]["words"]
    assert all(len(word["bbox"]) == 4 for word in pages[0]["words"])


def test_image_ocr_and_explicit_unavailable_error(tmp_path, monkeypatch):
    from app.core.config import settings

    if not shutil.which(settings.tesseract_cmd):
        pytest.skip("Tesseract executable is unavailable")
    path = tmp_path / "scan.png"
    path.write_bytes(_image_invoice("Invoice No: IMG-2026-7\nGrand Total 450.00"))
    pages, engine = extract_pages(path, "image/png", 5)
    assert engine == "tesseract-ocr"
    assert "IMG-2026-7" in pages[0]["text"]
    monkeypatch.setattr(settings, "ocr_engine", "disabled")
    with pytest.raises(Exception, match="OCR is disabled"):
        extract_pages(path, "image/png", 5)


def test_authenticated_processing_review_persistence_and_tenant_isolation(client, db, tmp_path, monkeypatch):
    import app.services.invoice_job_service as job_service
    monkeypatch.setattr(job_service, "SessionLocal", lambda: db.__class__(bind=db.get_bind(), expire_on_commit=False))

    user = make_user(db, "invoice-review@example.test")
    company = make_company(db, user, number=101)
    other_user = make_user(db, "other-review@example.test")
    other_company = make_company(db, other_user, number=102)
    db.commit()
    auth = login_headers(client, user.email)
    source_text = _invoice_text(_invoice_gstin())
    source_text = source_text.replace(
        "Consulting services 1 1000.00 1000.00",
        "Consulting services 1 1000.00 1000.00\nOffice supplies 2 100.00 200.00",
    ).replace("Taxable Value 1000.00", "Taxable Value 1200.00")
    source_text = source_text.replace("CGST 90.00", "CGST 108.00").replace("SGST 90.00", "SGST 108.00")
    source_text = source_text.replace("Grand Total 1180.00", "Grand Total 1416.00")
    content = _pdf(source_text)
    upload = client.post("/api/v1/documents", headers={**auth, "X-Company-ID": company.id}, files={"file": ("invoice.pdf", content, "application/pdf")})
    assert upload.status_code == 201, upload.text
    document_id = upload.json()["id"]
    start = client.post(f"/api/v1/documents/{document_id}/process", headers={**auth, "X-Company-ID": company.id})
    assert start.status_code == 202, start.text
    response = client.get(f"/api/v1/documents/{document_id}/processing", headers={**auth, "X-Company-ID": company.id})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "NEEDS_REVIEW"
    assert body["extraction"]["invoice_number"]["value"] == "INV-2026-104"
    assert body["extraction"]["due_date"]["value"] is None
    assert body["extraction"]["due_date"]["evidence"][0]["status"] == "NOT_FOUND"
    assert [line["description"]["value"] for line in body["extraction"]["line_items"]] == ["Consulting services", "Office supplies"]
    assert body["pages"][0]["words"]
    evidence_response = client.get(f"/api/v1/documents/{document_id}/evidence", headers={**auth, "X-Company-ID": company.id})
    assert evidence_response.status_code == 200, evidence_response.text
    invoice_number_evidence = evidence_response.json()["fields"]["invoice_number"][0]
    assert invoice_number_evidence["page_number"] == 1
    assert invoice_number_evidence["source_text"]
    assert invoice_number_evidence["bounding_box"]
    assert all(0 <= coordinate <= 1 for coordinate in invoice_number_evidence["bounding_box"])

    other_auth = login_headers(client, other_user.email)
    forbidden = client.get(f"/api/v1/documents/{document_id}/processing", headers={**other_auth, "X-Company-ID": other_company.id})
    assert forbidden.status_code in (403, 404)
    forbidden_evidence = client.get(f"/api/v1/documents/{document_id}/evidence", headers={**other_auth, "X-Company-ID": other_company.id})
    assert forbidden_evidence.status_code in (403, 404)
    preview = client.get(f"/api/v1/documents/{document_id}/pages/1/preview", headers={**auth, "X-Company-ID": company.id})
    assert preview.status_code == 200 and preview.headers["content-type"].startswith("image/png")

    saved = client.put(
        f"/api/v1/documents/{document_id}/extraction/review", headers={**auth, "X-Company-ID": company.id},
        json={"fields": {"supplier_name": "Northwind Office Supplies Pvt Ltd", "invoice_number": "INV-2026-104", "invoice_date": "2026-12-12", "grand_total": "1416.00"}},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["status"] == "NEEDS_REVIEW"
    assert saved.json()["extraction"]["supplier_name"]["manually_corrected"] is True

    reviewed = client.put(
        f"/api/v1/documents/{document_id}/extraction/review", headers={**auth, "X-Company-ID": company.id},
        json={"mark_reviewed": True},
    )
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["status"] == "REVIEWED"
    reviewed_invoice = db.execute(select(Invoice).where(
        Invoice.company_id == company.id, Invoice.document_id == document_id,
    )).scalar_one()
    reviewed_line_ids = [line.id for line in reviewed_invoice.line_items]
    evidence_count = db.execute(select(InvoiceFieldEvidence.id).where(
        InvoiceFieldEvidence.company_id == company.id,
        InvoiceFieldEvidence.invoice_id == reviewed_invoice.id,
    )).scalars().all()
    history_count = db.execute(select(InvoiceReviewHistory.id).where(
        InvoiceReviewHistory.company_id == company.id,
        InvoiceReviewHistory.processing_job_id == body["id"],
    )).scalars().all()
    completion_count = db.execute(select(AuditLog.id).where(
        AuditLog.company_id == company.id, AuditLog.action == "INVOICE_REVIEW_COMPLETED",
    )).scalars().all()
    repeated = client.put(
        f"/api/v1/documents/{document_id}/extraction/review", headers={**auth, "X-Company-ID": company.id},
        json={"mark_reviewed": True},
    )
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()["status"] == "REVIEWED"
    assert db.execute(select(Invoice).where(
        Invoice.company_id == company.id, Invoice.document_id == document_id,
    )).scalars().all() == [reviewed_invoice]
    assert [line.id for line in reviewed_invoice.line_items] == reviewed_line_ids
    assert db.execute(select(InvoiceFieldEvidence.id).where(
        InvoiceFieldEvidence.company_id == company.id,
        InvoiceFieldEvidence.invoice_id == reviewed_invoice.id,
    )).scalars().all() == evidence_count
    assert db.execute(select(InvoiceReviewHistory.id).where(
        InvoiceReviewHistory.company_id == company.id,
        InvoiceReviewHistory.processing_job_id == body["id"],
    )).scalars().all() == history_count
    assert db.execute(select(AuditLog.id).where(
        AuditLog.company_id == company.id, AuditLog.action == "INVOICE_REVIEW_COMPLETED",
    )).scalars().all() == completion_count
    review_history = client.get(f"/api/v1/documents/{document_id}/review-history", headers={**auth, "X-Company-ID": company.id})
    assert review_history.status_code == 200
    assert any("supplier_name" in item["changes"] for item in review_history.json()["items"])
    assert client.get(f"/api/v1/invoices", headers={**auth, "X-Company-ID": company.id}).json()["metrics"]["REVIEWED"] == 1

    invoice = db.execute(select(Invoice).where(Invoice.company_id == company.id, Invoice.document_id == document_id)).scalar_one()
    assert invoice.invoice_number == "INV-2026-104"
    assert invoice.vendor_name_extracted == "Northwind Office Supplies Pvt Ltd"
    assert invoice.total_amount == 1416
    lines = db.execute(select(InvoiceLineItem).where(InvoiceLineItem.invoice_id == invoice.id)).scalars().all()
    assert len(lines) == 2
    assert [line.description for line in lines] == ["Consulting services", "Office supplies"]
    assert [line.line_total for line in lines] == [1000, 200]
    assert db.execute(select(InvoiceReviewHistory).where(InvoiceReviewHistory.processing_job_id == body["id"])).scalars().all()
    assert db.execute(select(InvoiceFieldEvidence).where(InvoiceFieldEvidence.invoice_id == invoice.id)).scalars().all()
    actions = db.execute(select(AuditLog.action).where(AuditLog.company_id == company.id, AuditLog.entity_type == "InvoiceProcessingJob")).scalars().all()
    assert "INVOICE_EXTRACTION_CORRECTED" in actions


def test_processing_retry_only_after_failure_and_prevents_duplicates(client, db, monkeypatch):
    import app.services.invoice_job_service as job_service
    monkeypatch.setattr(job_service, "SessionLocal", lambda: db.__class__(bind=db.get_bind(), expire_on_commit=False))
    user = make_user(db, "processing-retry@example.test")
    company = make_company(db, user, number=103)
    db.commit()
    auth = login_headers(client, user.email)
    upload = client.post("/api/v1/documents", headers={**auth, "X-Company-ID": company.id}, files={"file": ("invoice.pdf", _pdf("Invoice No: RETRY-1"), "application/pdf")})
    document_id = upload.json()["id"]
    first = client.post(f"/api/v1/documents/{document_id}/process", headers={**auth, "X-Company-ID": company.id})
    assert first.status_code == 202
    current = client.get(f"/api/v1/documents/{document_id}/processing", headers={**auth, "X-Company-ID": company.id}).json()
    if current["status"] != "FAILED":
        response = client.post(f"/api/v1/documents/{document_id}/process", headers={**auth, "X-Company-ID": company.id})
        assert response.status_code == 409


def test_scanned_invoice_ocr_through_authenticated_api(client, db, monkeypatch):
    from app.core.config import settings
    import app.services.invoice_job_service as job_service

    if not shutil.which(settings.tesseract_cmd):
        pytest.skip("Tesseract executable is unavailable")
    monkeypatch.setattr(job_service, "SessionLocal", lambda: db.__class__(bind=db.get_bind(), expire_on_commit=False))
    user = make_user(db, "scanned-api@example.test")
    company = make_company(db, user, number=108)
    db.commit()
    auth = login_headers(client, user.email)
    invoice_text = "\n".join([
        "TAX INVOICE", "Invoice No: OCR-2026-88", "Invoice Date: 13/12/2026",
        "Supplier: Northwind Office Supplies", f"GSTIN: {_invoice_gstin()}",
        "Taxable Value: 1000.00", "CGST: 90.00", "SGST: 90.00", "Grand Total: 1180.00",
    ])
    upload = client.post(
        "/api/v1/documents", headers={**auth, "X-Company-ID": company.id},
        files={"file": ("synthetic-scan.png", _image_invoice(invoice_text), "image/png")},
    )
    assert upload.status_code == 201, upload.text
    document_id = upload.json()["id"]
    started = client.post(f"/api/v1/documents/{document_id}/process", headers={**auth, "X-Company-ID": company.id})
    assert started.status_code == 202, started.text
    response = client.get(f"/api/v1/documents/{document_id}/processing", headers={**auth, "X-Company-ID": company.id})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "NEEDS_REVIEW"
    assert body["engine_name"].startswith("tesseract-ocr")
    assert "OCR-2026-88" in body["pages"][0]["text"]
    assert body["extraction"]["invoice_number"]["value"] == "OCR-2026-88"
    evidence = body["extraction"]["invoice_number"]["evidence"][0]
    assert evidence["page_number"] == 1
    assert evidence["bounding_box"]
    assert all(0 <= coordinate <= 1 for coordinate in evidence["bounding_box"])
    assert body["extraction"]["due_date"]["value"] is None


def test_scanned_document_failure_is_visible_and_retry_can_succeed(client, db, monkeypatch):
    from app.core.config import settings
    import app.services.invoice_job_service as job_service
    monkeypatch.setattr(job_service, "SessionLocal", lambda: db.__class__(bind=db.get_bind(), expire_on_commit=False))
    user = make_user(db, "ocr-retry@example.test")
    company = make_company(db, user, number=104)
    db.commit()
    auth = login_headers(client, user.email)
    image_content = _image_invoice(f"Invoice No: SCAN-1\nGSTIN: {_invoice_gstin()}\nInvoice Date: 12/12/2026\nSupplier: Northwind Supplies\nTaxable Value 100.00\nGrand Total 100.00")
    upload = client.post("/api/v1/documents", headers={**auth, "X-Company-ID": company.id}, files={"file": ("scan.png", image_content, "image/png")})
    assert upload.status_code == 201, upload.text
    document_id = upload.json()["id"]
    monkeypatch.setattr(settings, "ocr_engine", "disabled")
    first = client.post(f"/api/v1/documents/{document_id}/process", headers={**auth, "X-Company-ID": company.id})
    assert first.status_code == 202
    failed = client.get(f"/api/v1/documents/{document_id}/processing", headers={**auth, "X-Company-ID": company.id}).json()
    assert failed["status"] == "FAILED"
    assert "OCR is disabled" in failed["error_message"]
    monkeypatch.setattr(settings, "ocr_engine", "tesseract")
    retried = client.post(f"/api/v1/documents/{document_id}/retry", headers={**auth, "X-Company-ID": company.id})
    assert retried.status_code == 202
    completed = client.get(f"/api/v1/documents/{document_id}/processing", headers={**auth, "X-Company-ID": company.id}).json()
    assert completed["status"] == "NEEDS_REVIEW"
    assert completed["extraction"]["invoice_number"]["value"] == "SCAN-1"
    assert db.execute(select(InvoiceProcessingJob).where(InvoiceProcessingJob.document_id == document_id)).scalars().all()[0].status == "FAILED"


def test_interrupted_job_startup_recovery_marks_failed_for_retry(db):
    from app.models.invoice_processing import InvoiceProcessingJob
    from app.services.invoice_job_service import recover_interrupted_jobs

    user = make_user(db, "interrupted-job@example.test")
    company = make_company(db, user, number=105)
    db.commit()
    from app.models.document import Document
    document = Document(
        company_id=company.id, uploaded_by_user_id=user.id, original_filename="interrupted.pdf",
        mime_type="application/pdf", file_size_bytes=64, sha256_hash="c" * 64,
        storage_path=f"{company.id}/{'d' * 32}.pdf", page_count=1, ingestion_status="UPLOADED",
    )
    db.add(document)
    db.flush()
    job = InvoiceProcessingJob(company_id=company.id, document_id=document.id, status="PROCESSING", requested_by_user_id=user.id)
    db.add(job)
    db.commit()
    assert recover_interrupted_jobs(db) == 1
    assert db.get(InvoiceProcessingJob, job.id).status == "FAILED"
    assert db.get(InvoiceProcessingJob, job.id).error_code == "PROCESSING_INTERRUPTED"
    assert db.get(Document, document.id).ingestion_status == "FAILED"
    assert db.execute(select(AuditLog.action).where(AuditLog.entity_id == job.id)).scalar_one() == "INVOICE_PROCESSING_INTERRUPTED"


def test_gemini_invalid_json_and_missing_key_fail_safely(monkeypatch):
    import sys
    import types
    from app.core.config import settings
    from app.core.exceptions import ValidationError
    from app.services.invoice_processing import _gemini_proposals, extract_invoice_fields

    monkeypatch.setattr(settings, "ai_mode", "gemini")
    monkeypatch.setattr(settings, "gemini_api_key", "")
    with pytest.raises(ValidationError, match="not configured"):
        _gemini_proposals("synthetic invoice contents")

    monkeypatch.setattr(settings, "gemini_api_key", "test-only-key")
    class FakeModels:
        def generate_content(self, **_kwargs):
            return types.SimpleNamespace(text="not-json")
    class FakeClient:
        def __init__(self, **_kwargs): self.models = FakeModels()
    fake_genai = types.ModuleType("google.genai")
    fake_genai.Client = FakeClient
    fake_types = types.SimpleNamespace(HttpOptions=lambda **_kwargs: object(), GenerateContentConfig=lambda **_kwargs: object())
    fake_genai.types = fake_types
    monkeypatch.setitem(sys.modules, "google.genai", fake_genai)
    monkeypatch.setitem(sys.modules, "google", types.SimpleNamespace(genai=fake_genai))
    with pytest.raises(ValidationError, match="temporarily unavailable"):
        _gemini_proposals("synthetic invoice contents")


def test_demo_mode_does_not_call_ai_provider(monkeypatch):
    from app.core.config import settings
    import app.services.invoice_processing as processor
    monkeypatch.setattr(settings, "ai_mode", "demo")
    monkeypatch.setattr(processor, "_gemini_proposals", lambda _text: (_ for _ in ()).throw(AssertionError("provider should not run")))
    fields, _, mode = processor.extract_invoice_fields([{"page_number": 1, "text": "No invoice fields here", "engine": "pymupdf-text", "words": []}])
    assert mode == "deterministic-rules"
    assert fields["invoice_number"]["value"] is None
