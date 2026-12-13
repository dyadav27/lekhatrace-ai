"""Crash-safety, reconciliation, and resource-bound upload tests."""

from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from PIL import Image
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.exceptions import ValidationError
from app.models.document import Document, DocumentStatus
from app.models.audit import AuditLog
from app.models.upload_operation import UploadOperation, UploadOperationStatus
from app.services.document_reconciliation import reconcile_storage
from app.services.document_storage import LocalDocumentStorage, StagedDocument
from app.services.upload_controls import company_quota_lock, upload_slot
from conftest import make_company, make_user


def _image_bytes(size=(2, 2), color="white") -> bytes:
    buffer = BytesIO()
    Image.new("RGB", size, color=color).save(buffer, format="PNG")
    return buffer.getvalue()


def _operation(db, company_id: str, storage: LocalDocumentStorage, *, status="PUBLISHING", age=timedelta(0)):
    company_dir = storage.root / company_id
    company_dir.mkdir(parents=True, exist_ok=True)
    operation = UploadOperation(
        company_id=company_id, uploaded_by_user_id=None, status=status,
        staging_name=".staging-" + uuid4().hex, storage_key=f"{company_id}/{uuid4().hex}.png",
        sha256_hash="a" * 64, file_size_bytes=64, original_filename="test.png",
        mime_type="image/png", page_count=1,
    )
    db.add(operation); db.flush()
    operation.created_at = datetime.now(timezone.utc) - age
    db.flush()
    return operation, company_dir


def test_promotion_is_idempotent_and_staging_cleanup_failure_keeps_published_file(tmp_path, monkeypatch):
    storage = LocalDocumentStorage(tmp_path)
    company_id = str(uuid4())
    staged_path = tmp_path / company_id / (".staging-" + "a" * 32)
    staged_path.parent.mkdir()
    data = _image_bytes()
    staged_path.write_bytes(data)
    import hashlib
    staged = StagedDocument(staged_path, f"{company_id}/{'b' * 32}.png", hashlib.sha256(data).hexdigest(), len(data), "image/png", "test.png", 1)
    import app.services.document_storage as storage_module
    real_link = storage_module.os.link
    def portable_link(source, destination):
        if Path(destination).exists():
            raise FileExistsError(destination)
        try:
            return real_link(source, destination)
        except PermissionError:
            with Path(destination).open("xb") as target:
                target.write(Path(source).read_bytes())
    monkeypatch.setattr(storage_module.os, "link", portable_link)
    assert storage.promote(staged) == staged.storage_key
    assert staged_path.exists(), "staging must survive publication until DB commit"
    assert storage.promote(staged) == staged.storage_key
    real_unlink = Path.unlink
    def fail_staging_unlink(path, *args, **kwargs):
        if path == staged_path:
            raise PermissionError("simulated Windows unlink failure")
        return real_unlink(path, *args, **kwargs)
    monkeypatch.setattr(Path, "unlink", fail_staging_unlink)
    storage.discard(staged)
    assert storage.resolve_key(staged.storage_key).read_bytes() == data
    assert staged_path.exists()


def test_reconciliation_reports_orphans_pending_missing_and_missing_documents(db, tmp_path):
    storage = LocalDocumentStorage(tmp_path / "uploads")
    user = make_user(db, "lifecycle@example.test")
    company = make_company(db, user, number=41)
    db.commit()
    operation, company_dir = _operation(db, company.id, storage, age=timedelta(hours=3))
    (company_dir / operation.staging_name).write_bytes(b"stage")
    (company_dir / (".staging-" + "f" * 32)).write_bytes(b"orphan stage")
    (company_dir / ("c" * 32 + ".png")).write_bytes(b"orphan")
    missing_op, _ = _operation(db, company.id, storage, status=UploadOperationStatus.PUBLISHING.value)
    missing_doc = Document(
        company_id=company.id, uploaded_by_user_id=user.id, original_filename="missing.png",
        mime_type="image/png", file_size_bytes=12, sha256_hash="d" * 64,
        storage_path=f"{company.id}/{'e' * 32}.png", page_count=1,
        ingestion_status=DocumentStatus.UPLOADED.value,
    )
    db.add(missing_doc); db.commit()
    report = reconcile_storage(db, storage, dry_run=True)
    categories = {item["category"] for item in report["findings"]}
    assert {"STALE_OPERATION", "ORPHAN_PUBLISHED", "MISSING_PUBLISHED_FILE", "ORPHAN_STAGING"} <= categories
    assert operation.status == UploadOperationStatus.PUBLISHING.value
    assert (company_dir / operation.staging_name).exists()
    assert (company_dir / ("c" * 32 + ".png")).exists()


def test_reconciliation_cleanup_is_explicit_audited_and_idempotent(db, tmp_path):
    storage = LocalDocumentStorage(tmp_path / "uploads")
    user = make_user(db, "repair@example.test")
    company = make_company(db, user, number=42)
    db.commit()
    operation, _ = _operation(db, company.id, storage, age=timedelta(hours=3))
    report = reconcile_storage(db, storage, dry_run=True)
    assert report["dry_run"] is True
    with pytest.raises(ValueError):
        reconcile_storage(db, storage, dry_run=False)
    with pytest.raises(ValueError):
        reconcile_storage(db, storage, dry_run=False, approve_repairs=True, cleanup_stale_operations=True)
    reconcile_storage(
        db, storage, dry_run=False, approve_repairs=True,
        approve_destructive_cleanup=True, cleanup_stale_operations=True,
    )
    assert db.get(UploadOperation, operation.id).status == UploadOperationStatus.CLEANED.value
    audit_count = db.query(AuditLog).filter_by(action="UPLOAD_OPERATION_CLEANED").count()
    assert audit_count == 1
    reconcile_storage(
        db, storage, dry_run=False, approve_repairs=True,
        approve_destructive_cleanup=True, cleanup_stale_operations=True,
    )
    assert db.query(AuditLog).filter_by(action="UPLOAD_OPERATION_CLEANED").count() == audit_count


def test_published_operation_recovery_is_audited_and_idempotent(db, tmp_path):
    import hashlib
    storage = LocalDocumentStorage(tmp_path / "uploads")
    user = make_user(db, "resume@example.test")
    company = make_company(db, user, number=43)
    db.commit()
    operation, company_dir = _operation(db, company.id, storage, age=timedelta(hours=3))
    data = _image_bytes()
    published = company_dir / Path(operation.storage_key).name
    published.write_bytes(data)
    operation.sha256_hash = hashlib.sha256(data).hexdigest()
    operation.file_size_bytes = len(data)
    db.commit()
    dry = reconcile_storage(db, storage)
    assert any(item["category"] == "PUBLISHED_PENDING_FINALIZATION" for item in dry["findings"])
    reconcile_storage(db, storage, dry_run=False, approve_repairs=True, resume_published=True)
    assert db.get(UploadOperation, operation.id).status == UploadOperationStatus.UPLOADED.value
    rows = db.execute(select(Document).where(Document.upload_operation_id == operation.id)).scalars().all()
    assert len(rows) == 1
    reconcile_storage(db, storage, dry_run=False, approve_repairs=True, resume_published=True)
    assert db.execute(select(Document).where(Document.upload_operation_id == operation.id)).scalars().all() == rows


def test_stale_staging_operation_resumes_only_after_hash_and_size_verification(db, tmp_path):
    import hashlib
    storage = LocalDocumentStorage(tmp_path / "uploads")
    user = make_user(db, "staging-recovery@example.test")
    company = make_company(db, user, number=53)
    db.commit()
    operation, company_dir = _operation(
        db, company.id, storage, status=UploadOperationStatus.STAGING.value,
        age=timedelta(hours=3),
    )
    content = _image_bytes()
    operation.sha256_hash = hashlib.sha256(content).hexdigest()
    operation.file_size_bytes = len(content)
    (company_dir / operation.staging_name).write_bytes(content)
    db.commit()
    dry = reconcile_storage(db, storage, resume_staging=True, approve_repairs=True)
    assert any(item["category"] == "STAGING_PENDING_PUBLICATION" for item in dry["findings"])
    assert (company_dir / operation.staging_name).exists()
    reconcile_storage(db, storage, dry_run=False, approve_repairs=True, resume_staging=True)
    assert db.get(UploadOperation, operation.id).status == UploadOperationStatus.UPLOADED.value
    assert db.execute(select(Document).where(Document.upload_operation_id == operation.id)).scalar_one_or_none() is not None
    assert storage.resolve_key(operation.storage_key, company_id=company.id).is_file()


def test_document_cannot_reference_another_company_upload_operation(db, tmp_path):
    storage = LocalDocumentStorage(tmp_path / "uploads")
    owner_a = make_user(db, "tenant-a@example.test")
    company_a = make_company(db, owner_a, number=45)
    owner_b = make_user(db, "tenant-b@example.test")
    company_b = make_company(db, owner_b, number=46)
    db.commit()
    operation, _ = _operation(db, company_a.id, storage)
    db.commit()
    document = Document(
        company_id=company_b.id, uploaded_by_user_id=owner_b.id,
        upload_operation_id=operation.id, original_filename="wrong-tenant.png",
        mime_type="image/png", file_size_bytes=10, sha256_hash="f" * 64,
        storage_path=f"{company_b.id}/{'9' * 32}.png", page_count=1,
        ingestion_status=DocumentStatus.UPLOADED.value,
    )
    db.add(document)
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()


def test_reconciliation_rejects_symlink_and_root_traversal(db, tmp_path):
    storage = LocalDocumentStorage(tmp_path / "uploads")
    storage.root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    company_id = str(uuid4())
    link = storage.root / company_id
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Symlink creation is unavailable on this host")
    with pytest.raises(ValidationError):
        storage.resolve_key(f"{company_id}/{'a' * 32}.png", company_id=company_id, must_exist=False)
    report = reconcile_storage(db, storage)
    assert any(item["category"] == "UNEXPECTED_STORAGE_ENTRY" for item in report["findings"])


def test_parser_enforces_pdf_page_budget_and_timeout(tmp_path, monkeypatch):
    import pymupdf
    from app.core.config import settings
    storage = LocalDocumentStorage(tmp_path)
    pdf = pymupdf.open(); pdf.new_page(); pdf.new_page()
    path = tmp_path / "many.pdf"; path.write_bytes(pdf.tobytes()); pdf.close()
    monkeypatch.setattr(settings, "max_pdf_pages", 1)
    with pytest.raises(ValidationError, match="page limit"):
        storage._validate_readable_content(path, "application/pdf")
    monkeypatch.setattr(settings, "pdf_parse_timeout_seconds", 0.001)
    import multiprocessing
    import app.services.document_storage as storage_module
    real_context = multiprocessing.get_context("spawn")
    children = []
    class ContextProxy:
        def __init__(self): self.Pipe = real_context.Pipe
        def Process(self, **kwargs):
            child = real_context.Process(**kwargs)
            children.append(child)
            return child
    monkeypatch.setattr(storage_module.multiprocessing, "get_context", lambda _method: ContextProxy())
    with pytest.raises(ValidationError, match="time limit"):
        storage._validate_readable_content(path, "application/pdf")
    assert children and all(not child.is_alive() for child in children)


def test_parser_rejects_malformed_encrypted_pdf_and_oversized_image(tmp_path):
    import pymupdf
    storage = LocalDocumentStorage(tmp_path)
    malformed = tmp_path / "bad.pdf"; malformed.write_bytes(b"%PDF-1.7\n%%EOF")
    with pytest.raises(ValidationError):
        storage._validate_readable_content(malformed, "application/pdf")
    pdf = pymupdf.open(); pdf.new_page()
    encrypted = tmp_path / "encrypted.pdf"
    encrypted.write_bytes(pdf.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="user")); pdf.close()
    with pytest.raises(ValidationError):
        storage._validate_readable_content(encrypted, "application/pdf")
    large = tmp_path / "large.png"; large.write_bytes(_image_bytes((6000, 5000)))
    with pytest.raises(ValidationError, match="dimensions"):
        storage._validate_readable_content(large, "image/png")


def test_upload_admission_and_configuration_endpoint(client):
    from app.core.config import settings
    response = client.get("/api/v1/documents/config")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["max_file_size_bytes"] == settings.max_upload_file_size_bytes
    assert ".pdf" in response.json()["supported_formats"]
    with upload_slot():
        assert True
    with company_quota_lock("company-one"):
        assert True


def test_upload_concurrency_rejects_excess_capacity(monkeypatch):
    from threading import BoundedSemaphore
    from app.core.exceptions import UploadCapacityError
    import app.services.upload_controls as controls
    monkeypatch.setattr(controls, "_semaphore", BoundedSemaphore(1))
    with upload_slot():
        with pytest.raises(UploadCapacityError):
            with upload_slot():
                pass


def test_parser_concurrency_rejects_excess_capacity(monkeypatch):
    from threading import BoundedSemaphore
    from app.core.exceptions import UploadCapacityError
    import app.services.upload_controls as controls
    from app.services.upload_controls import parser_slot
    monkeypatch.setattr(controls, "_parser_semaphore", BoundedSemaphore(1))
    with parser_slot():
        with pytest.raises(UploadCapacityError):
            with parser_slot():
                pass


def test_parser_resource_limit_failure_returns_sanitized_error(monkeypatch, tmp_path):
    import app.services.document_storage as storage_module
    class Connection:
        result = None
        def send(self, value): self.result = value
        def close(self): pass
    monkeypatch.setattr(storage_module, "_apply_parser_resource_limits", lambda *_: (_ for _ in ()).throw(OSError("secret path")))
    connection = Connection()
    storage_module._validate_content_worker(
        str(tmp_path / "missing.pdf"), "application/pdf", 10, 100, 100, 10000,
        1024 * 1024, 1, connection,
    )
    assert connection.result == (False, "The file is not a readable document.")


def test_company_quota_rejects_upload_and_removes_staging(client, db, monkeypatch):
    from app.core.config import settings
    from conftest import login_headers, make_company, make_user
    user = make_user(db, "quota@example.test")
    company = make_company(db, user, number=44)
    db.commit()
    auth = login_headers(client, user.email)
    monkeypatch.setattr(settings, "company_storage_quota_bytes", 10)
    response = client.post(
        "/api/v1/documents", headers={**auth, "X-Company-ID": company.id},
        files={"file": ("invoice.png", _image_bytes(), "image/png")},
    )
    assert response.status_code == 413
    upload_root = Path(settings.upload_dir) / company.id
    assert not list(upload_root.glob(".staging-*"))
    assert db.execute(select(UploadOperation).where(UploadOperation.company_id == company.id)).scalars().all() == []


def test_failed_operations_remain_in_quota_reservations(client, db, monkeypatch):
    from app.core.config import settings
    from conftest import login_headers, make_company, make_user
    user = make_user(db, "failed-quota@example.test")
    company = make_company(db, user, number=48)
    operation, _ = _operation(db, company.id, LocalDocumentStorage(Path(settings.upload_dir)), status=UploadOperationStatus.FAILED.value)
    operation.file_size_bytes = 64
    db.commit()
    auth = login_headers(client, user.email)
    monkeypatch.setattr(settings, "company_storage_quota_bytes", 100)
    response = client.post(
        "/api/v1/documents", headers={**auth, "X-Company-ID": company.id},
        files={"file": ("invoice.png", _image_bytes(), "image/png")},
    )
    assert response.status_code == 413
    assert db.get(UploadOperation, operation.id).status == UploadOperationStatus.FAILED.value


def test_failed_operation_retry_waits_for_verified_cleanup(client, db):
    import hashlib
    from conftest import login_headers, make_company, make_user
    from app.core.config import settings
    user = make_user(db, "failed-retry@example.test")
    company = make_company(db, user, number=49)
    storage = LocalDocumentStorage(settings.upload_dir)
    operation, company_dir = _operation(db, company.id, storage, status=UploadOperationStatus.FAILED.value)
    content = _image_bytes()
    operation.sha256_hash = hashlib.sha256(content).hexdigest()
    operation.file_size_bytes = len(content)
    (company_dir / operation.staging_name).write_bytes(content)
    (company_dir / Path(operation.storage_key).name).write_bytes(content)
    db.commit()
    auth = login_headers(client, user.email)
    payload = {"file": ("retry.png", content, "image/png")}
    retry = client.post("/api/v1/documents", headers={**auth, "X-Company-ID": company.id}, files=payload)
    assert retry.status_code == 409
    reconcile_storage(
        db, storage, dry_run=False, approve_repairs=True,
        approve_destructive_cleanup=True, cleanup_stale_operations=True,
        now=datetime.now(timezone.utc) + timedelta(hours=2),
    )
    assert db.get(UploadOperation, operation.id).status == UploadOperationStatus.CLEANED.value
    retry = client.post("/api/v1/documents", headers={**auth, "X-Company-ID": company.id}, files=payload)
    assert retry.status_code == 201, retry.text


def test_retry_while_identical_operation_is_pending_creates_no_second_reservation(client, db):
    import hashlib
    from conftest import login_headers, make_company, make_user
    from app.core.config import settings
    user = make_user(db, "pending-retry@example.test")
    company = make_company(db, user, number=51)
    storage = LocalDocumentStorage(settings.upload_dir)
    operation, _ = _operation(db, company.id, storage, status=UploadOperationStatus.STAGING.value)
    content = _image_bytes()
    operation.sha256_hash = hashlib.sha256(content).hexdigest()
    operation.file_size_bytes = len(content)
    db.commit()
    auth = login_headers(client, user.email)
    response = client.post(
        "/api/v1/documents", headers={**auth, "X-Company-ID": company.id},
        files={"file": ("retry.png", content, "image/png")},
    )
    assert response.status_code == 409
    assert response.json()["details"]["upload_operation_id"] == operation.id
    assert db.execute(select(UploadOperation).where(UploadOperation.company_id == company.id)).scalars().all() == [operation]
    assert db.execute(select(Document).where(Document.company_id == company.id)).scalars().all() == []


def test_concurrent_identical_uploads_create_one_document_and_operation(client, db):
    from concurrent.futures import ThreadPoolExecutor
    from conftest import login_headers, make_company, make_user
    user = make_user(db, "identical-race@example.test")
    company = make_company(db, user, number=52)
    db.commit()
    auth = login_headers(client, user.email)
    content = _image_bytes()
    def upload():
        return client.post(
            "/api/v1/documents", headers={**auth, "X-Company-ID": company.id},
            files={"file": ("same.png", content, "image/png")},
        )
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: upload(), range(2)))
    assert sorted(response.status_code for response in responses) == [201, 409]
    assert len(db.execute(select(Document).where(Document.company_id == company.id)).scalars().all()) == 1
    operations = db.execute(select(UploadOperation).where(UploadOperation.company_id == company.id)).scalars().all()
    assert len(operations) == 1


def test_cleanup_failure_keeps_reservation_and_retry_is_idempotent(db, tmp_path, monkeypatch):
    storage = LocalDocumentStorage(tmp_path / "uploads")
    user = make_user(db, "cleanup-failure@example.test")
    company = make_company(db, user, number=50)
    db.commit()
    operation, company_dir = _operation(db, company.id, storage, status=UploadOperationStatus.FAILED.value)
    content = _image_bytes()
    import hashlib
    operation.sha256_hash = hashlib.sha256(content).hexdigest()
    operation.file_size_bytes = len(content)
    published = company_dir / Path(operation.storage_key).name
    published.write_bytes(content)
    db.commit()
    original = storage.remove_verified_object
    calls = {"count": 0}
    def fail_once(*args, **kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            raise PermissionError("simulated delete denial")
        return original(*args, **kwargs)
    monkeypatch.setattr(storage, "remove_verified_object", fail_once)
    first = reconcile_storage(
        db, storage, dry_run=False, approve_repairs=True,
        approve_destructive_cleanup=True, cleanup_stale_operations=True,
        now=datetime.now(timezone.utc) + timedelta(hours=2),
    )
    assert published.exists()
    assert db.get(UploadOperation, operation.id).status == UploadOperationStatus.FAILED.value
    monkeypatch.setattr(storage, "remove_verified_object", original)
    second = reconcile_storage(
        db, storage, dry_run=False, approve_repairs=True,
        approve_destructive_cleanup=True, cleanup_stale_operations=True,
        now=datetime.now(timezone.utc) + timedelta(hours=2),
    )
    assert not published.exists()
    assert db.get(UploadOperation, operation.id).status == UploadOperationStatus.CLEANED.value
    assert any(item["action"] == "published_delete_failed" for item in first["findings"])
    assert any(item["action"] == "cleaned" for item in second["findings"])


def test_concurrent_company_quota_reservations_do_not_exceed_limit(client, db, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from app.core.config import settings
    from conftest import login_headers, make_company, make_user
    user = make_user(db, "quota-race@example.test")
    company = make_company(db, user, number=47)
    db.commit()
    auth = login_headers(client, user.email)
    first, second = _image_bytes(color="white"), _image_bytes(color="black")
    assert first != second
    monkeypatch.setattr(settings, "company_storage_quota_bytes", len(first))
    def upload(payload):
        return client.post(
            "/api/v1/documents", headers={**auth, "X-Company-ID": company.id},
            files={"file": ("invoice.png", payload, "image/png")},
        ).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(upload, (first, second)))
    assert sorted(results) == [201, 413]
