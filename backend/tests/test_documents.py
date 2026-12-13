"""Isolated end-to-end API tests for company-scoped invoice documents."""

from io import BytesIO
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.v1 import documents as document_api
from app.core.config import settings
from app.models.audit import AuditLog
from app.models.document import Document, DocumentStatus
from app.services.document_storage import LocalDocumentStorage
from conftest import TEST_PASSWORD, login_headers, make_company, make_user

def _synthetic_pdf(page_count: int = 1) -> bytes:
    import pymupdf

    pdf = pymupdf.open()
    for _ in range(page_count):
        pdf.new_page()
    try:
        return pdf.tobytes()
    finally:
        pdf.close()


def _synthetic_image(image_format: str) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (2, 2), color="white").save(buffer, format=image_format)
    return buffer.getvalue()


PDF = _synthetic_pdf()
PNG = _synthetic_image("PNG")
JPEG = _synthetic_image("JPEG")


def _workspace(db: Session, client: TestClient, suffix: str = "one"):
    user = make_user(db, f"document-{suffix}@example.test")
    company = make_company(db, user, number=20 if suffix == "one" else 22)
    db.commit()
    return company, login_headers(client, user.email)


def _headers(auth: dict[str, str], company_id: str) -> dict[str, str]:
    return {**auth, "X-Company-ID": company_id}


@pytest.mark.parametrize(
    ("filename", "mime_type", "content"),
    [
        ("invoice.pdf", "application/pdf", PDF),
        ("invoice.png", "image/png", PNG),
        ("invoice.jpeg", "image/jpeg", JPEG),
    ],
)
def test_valid_documents_upload_and_are_stored_with_company_and_uploader(
    client, db, filename, mime_type, content
):
    company, auth = _workspace(db, client, filename.split(".")[0])
    response = client.post(
        "/api/v1/documents",
        headers=_headers(auth, company.id),
        files={"file": (filename, content, mime_type)},
    )
    assert response.status_code == 201, response.text
    result = response.json()
    row = db.get(Document, result["id"])
    assert row is not None
    assert row.company_id == company.id
    assert row.uploaded_by_user_id is not None
    assert row.file_size_bytes == len(content)
    assert row.sha256_hash == sha256(content).hexdigest()
    assert row.ingestion_status == DocumentStatus.UPLOADED.value
    assert row.page_count == 1
    assert row.storage_path.startswith(f"{company.id}/")
    assert "storage_path" not in result
    assert (LocalDocumentStorage().root / row.storage_path).read_bytes() == content
    audit = db.execute(
        select(AuditLog).where(AuditLog.action == "DOCUMENT_UPLOADED", AuditLog.entity_id == row.id)
    ).scalar_one()
    assert audit.company_id == company.id
    assert audit.actor_user_id == row.uploaded_by_user_id


@pytest.mark.parametrize("filename", ["invoice.txt", "invoice.exe"])
def test_unsupported_extensions_are_rejected(client, db, filename):
    company, auth = _workspace(db, client)
    response = client.post(
        "/api/v1/documents", headers=_headers(auth, company.id),
        files={"file": (filename, PDF, "application/pdf")},
    )
    assert response.status_code == 422
    assert "PDF, PNG, or JPEG" in response.json()["message"]


def test_mime_and_content_mismatches_and_empty_files_are_rejected(client, db):
    company, auth = _workspace(db, client)
    headers = _headers(auth, company.id)
    mismatch = client.post(
        "/api/v1/documents", headers=headers,
        files={"file": ("invoice.pdf", PNG, "application/pdf")},
    )
    empty = client.post(
        "/api/v1/documents", headers=headers,
        files={"file": ("empty.pdf", b"", "application/pdf")},
    )
    assert mismatch.status_code == 422
    assert empty.status_code == 422
    assert db.query(Document).count() == 0


def test_matching_pdf_signature_and_mime_still_requires_a_readable_pdf(client, db):
    company, auth = _workspace(db, client)
    response = client.post(
        "/api/v1/documents", headers=_headers(auth, company.id),
        files={"file": ("not-a-real-pdf.pdf", b"%PDF-1.4\nnot a PDF\n%%EOF", "application/pdf")},
    )
    assert response.status_code == 422
    assert "readable document" in response.json()["message"]
    assert db.query(Document).count() == 0


def test_oversized_upload_is_rejected_without_a_partial_storage_object(client, db, tmp_path):
    company, auth = _workspace(db, client)
    previous_limit = settings.max_upload_file_size_bytes
    settings.max_upload_file_size_bytes = 40
    try:
        content = PDF + (b"x" * (300 * 1024))
        response = client.post(
            "/api/v1/documents", headers={**_headers(auth, company.id), "Origin": "http://localhost:5173"},
            files={"file": ("large.pdf", content, "application/pdf")},
        )
        assert response.status_code == 413
        assert response.headers["access-control-allow-origin"] == "http://localhost:5173"
        company_folder = tmp_path / "uploads" / company.id
        assert not list(company_folder.glob("*"))
        assert not list(company_folder.glob(".staging-*"))
    finally:
        settings.max_upload_file_size_bytes = previous_limit


def test_exact_duplicate_is_rejected_and_audited_but_other_tenant_is_independent(client, db):
    first_company, first_auth = _workspace(db, client, "one")
    second_company, second_auth = _workspace(db, client, "two")
    content = PDF
    first = client.post(
        "/api/v1/documents", headers=_headers(first_auth, first_company.id),
        files={"file": ("original.pdf", content, "application/pdf")},
    )
    duplicate = client.post(
        "/api/v1/documents", headers=_headers(first_auth, first_company.id),
        files={"file": ("copy.pdf", content, "application/pdf")},
    )
    other_tenant = client.post(
        "/api/v1/documents", headers=_headers(second_auth, second_company.id),
        files={"file": ("same-bytes.pdf", content, "application/pdf")},
    )
    assert first.status_code == 201
    assert duplicate.status_code == 409
    assert duplicate.json()["details"]["existing_document_id"] == first.json()["id"]
    assert other_tenant.status_code == 201
    assert db.execute(select(AuditLog).where(AuditLog.action == "DOCUMENT_DUPLICATE_REJECTED")).scalars().one().company_id == first_company.id


def test_company_scoped_listing_details_and_download_audit(client, db):
    company, auth = _workspace(db, client, "one")
    other_company, other_auth = _workspace(db, client, "two")
    uploaded = client.post(
        "/api/v1/documents", headers=_headers(auth, company.id),
        files={"file": ("statement.pdf", PDF, "application/pdf")},
    )
    document_id = uploaded.json()["id"]
    listed = client.get("/api/v1/documents", headers=_headers(auth, company.id))
    detail = client.get(f"/api/v1/documents/{document_id}", headers=_headers(auth, company.id))
    cross_company_detail = client.get(
        f"/api/v1/documents/{document_id}", headers=_headers(other_auth, other_company.id)
    )
    cross_company_download = client.get(
        f"/api/v1/documents/{document_id}/download", headers=_headers(other_auth, other_company.id)
    )
    download = client.get(
        f"/api/v1/documents/{document_id}/download", headers=_headers(auth, company.id)
    )
    assert listed.status_code == 200 and listed.json()["total"] == 1
    assert [item["id"] for item in listed.json()["items"]] == [document_id]
    assert detail.status_code == 200
    assert cross_company_detail.status_code == 404
    assert cross_company_download.status_code == 404
    assert download.status_code == 200
    assert download.content == PDF
    assert download.headers["content-type"].startswith("application/pdf")
    assert download.headers["content-disposition"].startswith("attachment;")
    assert download.headers["x-content-type-options"] == "nosniff"
    assert db.execute(select(AuditLog).where(AuditLog.action == "DOCUMENT_ACCESSED")).scalars().one().company_id == company.id


def test_unauthorized_and_non_member_requests_are_rejected(client, db):
    company, auth = _workspace(db, client)
    unauthorized = client.get("/api/v1/documents")
    outsider = make_user(db, "document-outsider@example.test")
    db.commit()
    outsider_auth = login_headers(client, outsider.email)
    forbidden = client.get("/api/v1/documents", headers=_headers(outsider_auth, company.id))
    assert unauthorized.status_code == 401
    assert forbidden.status_code == 403


def test_processing_status_cannot_be_claimed_before_a_processing_workflow_exists(client, db):
    company, auth = _workspace(db, client)
    response = client.post(
        "/api/v1/documents", headers=_headers(auth, company.id),
        files={"file": ("unprocessed.pdf", PDF, "application/pdf")},
    )
    assert response.status_code == 201
    document = db.get(Document, response.json()["id"])
    assert document.ingestion_status == DocumentStatus.UPLOADED.value
    with pytest.raises(IntegrityError):
        db.execute(
            update(Document).where(Document.id == document.id).values(ingestion_status="PROCESSING")
        )
        db.commit()
    db.rollback()
    assert db.get(Document, document.id).ingestion_status == DocumentStatus.UPLOADED.value


def test_path_traversal_storage_key_is_rejected(client, db):
    company, auth = _workspace(db, client)
    row = Document(
        company_id=company.id,
        original_filename="bad.pdf", mime_type="application/pdf", file_size_bytes=1,
        sha256_hash=sha256(b"path-test").hexdigest(), storage_path=f"{company.id}/../../secret.pdf",
        ingestion_status=DocumentStatus.UPLOADED.value,
    )
    db.add(row); db.commit()
    response = client.get(f"/api/v1/documents/{row.id}/download", headers=_headers(auth, company.id))
    assert response.status_code == 422


def test_storage_failure_keeps_published_file_tracked_for_reconciliation(client, db, monkeypatch):
    company, auth = _workspace(db, client)

    def fail_audit(*_args, **_kwargs):
        raise RuntimeError("synthetic audit persistence failure")

    monkeypatch.setattr(document_api, "record_audit_event", fail_audit)
    with pytest.raises(RuntimeError, match="synthetic audit persistence failure"):
        client.post(
            "/api/v1/documents", headers=_headers(auth, company.id),
            files={"file": ("rollback.pdf", PDF, "application/pdf")},
        )
    assert db.query(Document).filter_by(company_id=company.id).count() == 0
    operations = db.query(document_api.UploadOperation).filter_by(company_id=company.id).all()
    assert len(operations) == 1
    assert operations[0].status == document_api.UploadOperationStatus.PUBLISHING.value
    assert LocalDocumentStorage().resolve_key(operations[0].storage_key, company_id=company.id).is_file()


def test_database_unique_constraint_protects_concurrent_duplicate_race(db_session_factory, client, db):
    company, _auth = _workspace(db, client)
    content_hash = sha256(b"same-hash").hexdigest()

    def insert_document(index: int) -> bool:
        session = db_session_factory()
        try:
            session.add(Document(
                company_id=company.id,
                original_filename=f"race-{index}.pdf", mime_type="application/pdf", file_size_bytes=1,
                sha256_hash=content_hash, storage_path=f"{company.id}/race-{index}.pdf",
                ingestion_status=DocumentStatus.UPLOADED.value,
            ))
            session.commit()
            return True
        except IntegrityError:
            session.rollback()
            return False
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(insert_document, (1, 2)))
    assert sorted(outcomes) == [False, True]
    assert db.query(Document).filter_by(company_id=company.id, sha256_hash=content_hash).count() == 1
