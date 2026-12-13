"""Disposable failure-state and reconciliation safety verification."""

from datetime import datetime, timedelta, timezone
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4
import hashlib

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.audit import AuditLog
from app.models.document import Document, DocumentStatus
from app.models.upload_operation import UploadOperation, UploadOperationStatus
from app.services.document_reconciliation import reconcile_storage
from app.services.document_storage import LocalDocumentStorage
from conftest import make_company, make_user
from test_storage_lifecycle import _image_bytes


def _make_operation(db, company_id, storage, *, status, age=timedelta(hours=3)):
    company_dir = storage.root / company_id
    company_dir.mkdir(parents=True, exist_ok=True)
    operation = UploadOperation(
        company_id=company_id,
        uploaded_by_user_id=None,
        status=status,
        staging_name=f".staging-{uuid4().hex}",
        storage_key=f"{company_id}/{uuid4().hex}.png",
        sha256_hash="a" * 64,
        file_size_bytes=100,
        original_filename="synthetic.png",
        mime_type="image/png",
        page_count=1,
    )
    db.add(operation)
    db.flush()
    operation.created_at = datetime.now(timezone.utc) - age
    return operation, company_dir


def _document(operation):
    return Document(
        company_id=operation.company_id,
        uploaded_by_user_id=None,
        upload_operation_id=operation.id,
        original_filename=operation.original_filename,
        mime_type=operation.mime_type,
        file_size_bytes=operation.file_size_bytes,
        sha256_hash=operation.sha256_hash,
        storage_path=operation.storage_key,
        page_count=operation.page_count,
        ingestion_status=DocumentStatus.UPLOADED.value,
    )


@pytest.mark.parametrize(
    ("crash_point", "state", "stage_exists", "published_exists", "document_exists", "audit_exists"),
    [
        ("operation_record_creation", "STAGING", True, False, False, False),
        ("staging_file_creation", "STAGING", True, False, False, False),
        ("publishing_transition", "PUBLISHING", True, False, False, False),
        ("published_object_creation", "PUBLISHING", True, True, False, False),
        ("document_insertion", "PUBLISHING", False, True, True, False),
        ("audit_event_creation", "PUBLISHING", False, True, True, True),
        ("operation_completion", "UPLOADED", True, True, True, True),
        ("staging_cleanup", "UPLOADED", False, True, True, True),
    ],
)
def test_durable_crash_state_matrix_is_recoverable_and_idempotent(
    db, tmp_path, crash_point, state, stage_exists, published_exists, document_exists, audit_exists
):
    """Represent durable filesystem/DB snapshots at every named crash boundary."""
    import hashlib

    storage = LocalDocumentStorage(tmp_path / crash_point)
    user = make_user(db, f"{crash_point}@example.test")
    company = make_company(db, user, number=70 + [
        "operation_record_creation", "staging_file_creation", "publishing_transition",
        "published_object_creation", "document_insertion", "audit_event_creation",
        "operation_completion", "staging_cleanup",
    ].index(crash_point))
    db.commit()
    operation, company_dir = _make_operation(db, company.id, storage, status=state)
    content = _image_bytes()
    operation.sha256_hash = hashlib.sha256(content).hexdigest()
    operation.file_size_bytes = len(content)
    stage = company_dir / operation.staging_name
    published = company_dir / Path(operation.storage_key).name
    if stage_exists:
        stage.write_bytes(content)
    if published_exists:
        published.write_bytes(content)
    if document_exists:
        db.add(_document(operation))
    if audit_exists:
        db.add(AuditLog(
            company_id=company.id,
            actor_user_id=None,
            actor_type="SYSTEM",
            action="DOCUMENT_UPLOADED",
            entity_type="Document",
            entity_id=operation.id,
            summary="Synthetic crash-matrix audit event.",
            details_json={"upload_operation_id": operation.id},
        ))
    db.commit()

    before_state = operation.status
    before_doc_count = db.execute(select(Document).where(Document.upload_operation_id == operation.id)).scalars().all()
    before_audit_count = db.execute(select(AuditLog).where(AuditLog.entity_id == operation.id)).scalars().all()
    dry = reconcile_storage(db, storage)
    assert dry["dry_run"] is True
    assert db.get(UploadOperation, operation.id).status == before_state
    assert stage.exists() is stage_exists
    assert published.exists() is published_exists
    assert db.execute(select(Document).where(Document.upload_operation_id == operation.id)).scalars().all() == before_doc_count
    assert db.execute(select(AuditLog).where(AuditLog.entity_id == operation.id)).scalars().all() == before_audit_count

    if state in {"STAGING", "PUBLISHING"}:
        reconcile_storage(
            db, storage, dry_run=False, approve_repairs=True,
            resume_staging=True, resume_published=True,
        )
        assert db.get(UploadOperation, operation.id).status == UploadOperationStatus.UPLOADED.value
        assert len(db.execute(select(Document).where(Document.upload_operation_id == operation.id)).scalars().all()) == 1
        assert published.read_bytes() == content
        assert not stage.exists()
        # Recovery can be repeated without replacing the object or duplicating rows.
        reconcile_storage(
            db, storage, dry_run=False, approve_repairs=True,
            approve_destructive_cleanup=True, cleanup_stale_operations=True,
            resume_staging=True, resume_published=True,
        )
        assert published.read_bytes() == content
        assert len(db.execute(select(Document).where(Document.upload_operation_id == operation.id)).scalars().all()) == 1
    else:
        reconcile_storage(
            db, storage, dry_run=False, approve_repairs=True,
            approve_destructive_cleanup=True, cleanup_stale_operations=True,
        )
        assert db.get(UploadOperation, operation.id).status == UploadOperationStatus.UPLOADED.value
        assert len(db.execute(select(Document).where(Document.upload_operation_id == operation.id)).scalars().all()) == 1
        assert published.read_bytes() == content
        assert not stage.exists()


def test_malformed_operation_is_reported_without_touching_valid_unrelated_object(db, tmp_path):
    storage = LocalDocumentStorage(tmp_path / "uploads")
    user = make_user(db, "malformed-operation@example.test")
    company = make_company(db, user, number=80)
    db.commit()
    operation, company_dir = _make_operation(db, company.id, storage, status="FAILED")
    valid_key = f"{company.id}/{uuid4().hex}.png"
    valid_file = storage.resolve_key(valid_key, company_id=company.id, must_exist=False)
    valid_file.write_bytes(_image_bytes())
    operation.storage_key = f"{company.id}/../outside.png"
    db.commit()
    status_before = operation.status

    report = reconcile_storage(
        db, storage, dry_run=False, approve_repairs=True,
        approve_destructive_cleanup=True, cleanup_stale_operations=True,
        cleanup_orphans=True,
    )
    assert any(item["category"] == "INVALID_OPERATION_PATH" for item in report["findings"])
    assert db.get(UploadOperation, operation.id).status == status_before
    assert valid_file.exists()


def test_staging_and_published_references_are_protected_and_missing_paths_are_reported(db, tmp_path):
    import hashlib

    storage = LocalDocumentStorage(tmp_path / "uploads")
    user = make_user(db, "referenced-storage@example.test")
    company = make_company(db, user, number=81)
    db.commit()
    operation, company_dir = _make_operation(db, company.id, storage, status="FAILED")
    content = _image_bytes()
    operation.sha256_hash = hashlib.sha256(content).hexdigest()
    operation.file_size_bytes = len(content)
    staging = company_dir / operation.staging_name
    published = company_dir / Path(operation.storage_key).name
    staging.write_bytes(content)
    published.write_bytes(content)
    db.add(_document(operation))
    db.commit()

    report = reconcile_storage(
        db, storage, dry_run=False, approve_repairs=True,
        approve_destructive_cleanup=True, cleanup_stale_operations=True,
        cleanup_orphans=True,
    )
    assert staging.exists()
    assert published.exists()
    assert db.get(UploadOperation, operation.id).status == UploadOperationStatus.FAILED.value
    assert any(item["category"] == "STALE_OPERATION_CLEANUP_SKIPPED" for item in report["findings"])

    staging.unlink()
    published.unlink()
    missing_report = reconcile_storage(db, storage)
    categories = {item["category"] for item in missing_report["findings"]}
    assert "STALE_OPERATION" in categories
    assert "MISSING_PUBLISHED_FILE" in categories
    assert db.execute(select(Document).where(Document.upload_operation_id == operation.id)).scalar_one_or_none() is not None


def test_cross_company_document_reference_prevents_orphan_deletion(db, tmp_path):
    storage = LocalDocumentStorage(tmp_path / "uploads")
    owner_a = make_user(db, "cross-reference-a@example.test")
    company_a = make_company(db, owner_a, number=82)
    owner_b = make_user(db, "cross-reference-b@example.test")
    company_b = make_company(db, owner_b, number=83)
    db.commit()
    storage_key = f"{company_a.id}/{uuid4().hex}.png"
    object_path = storage.resolve_key(storage_key, company_id=company_a.id, must_exist=False)
    object_path.parent.mkdir(parents=True, exist_ok=True)
    object_path.write_bytes(_image_bytes())
    # A corrupt cross-tenant reference must still protect the physical object.
    db.add(Document(
        company_id=company_b.id,
        uploaded_by_user_id=owner_b.id,
        original_filename="synthetic.png",
        mime_type="image/png",
        file_size_bytes=object_path.stat().st_size,
        sha256_hash="b" * 64,
        storage_path=storage_key,
        page_count=1,
        ingestion_status=DocumentStatus.UPLOADED.value,
    ))
    db.commit()
    report = reconcile_storage(
        db, storage, dry_run=False, approve_repairs=True,
        approve_destructive_cleanup=True, cleanup_orphans=True,
        now=datetime.now(timezone.utc) + timedelta(hours=2),
    )
    assert object_path.exists()
    assert not any(item["action"] == "deleted" for item in report["findings"])


def test_recovery_never_overwrites_an_existing_published_object(db, tmp_path):
    import hashlib

    storage = LocalDocumentStorage(tmp_path / "uploads")
    user = make_user(db, "no-overwrite@example.test")
    company = make_company(db, user, number=85)
    db.commit()
    operation, company_dir = _make_operation(db, company.id, storage, status="PUBLISHING")
    intended = _image_bytes(color="white")
    occupied = _image_bytes(color="black")
    operation.sha256_hash = hashlib.sha256(intended).hexdigest()
    operation.file_size_bytes = len(intended)
    staging = company_dir / operation.staging_name
    published = company_dir / Path(operation.storage_key).name
    staging.write_bytes(intended)
    published.write_bytes(occupied)
    db.commit()

    report = reconcile_storage(
        db, storage, dry_run=False, approve_repairs=True,
        resume_staging=True, resume_published=True,
    )
    assert any(item["category"] == "PUBLISHED_HASH_MISMATCH" for item in report["findings"])
    assert operation.status == UploadOperationStatus.PUBLISHING.value
    assert published.read_bytes() == occupied
    assert staging.read_bytes() == intended
    assert db.execute(select(Document).where(Document.upload_operation_id == operation.id)).scalar_one_or_none() is None


def test_cleanup_without_each_explicit_approval_is_rejected(db, tmp_path):
    storage = LocalDocumentStorage(tmp_path / "uploads")
    user = make_user(db, "approval-gate@example.test")
    company = make_company(db, user, number=84)
    db.commit()
    operation, _ = _make_operation(db, company.id, storage, status="FAILED")
    with pytest.raises(ValueError, match="Separate explicit destructive-cleanup approval"):
        reconcile_storage(
            db, storage, cleanup_stale_operations=True,
            approve_repairs=True, approve_destructive_cleanup=False,
        )
    with pytest.raises(ValueError, match="Explicit repair approval"):
        reconcile_storage(
            db, storage, dry_run=False, cleanup_stale_operations=True,
            approve_repairs=False, approve_destructive_cleanup=True,
        )
    assert db.get(UploadOperation, operation.id).status == UploadOperationStatus.FAILED.value


@pytest.mark.parametrize(
    "failure_point",
    [
        "staging_file_creation",
        "operation_record_creation",
        "publishing_transition",
        "published_object_creation",
        "document_insertion",
        "audit_event_creation",
        "operation_completion",
        "staging_cleanup",
    ],
)
def test_upload_request_failure_injection_recovers_each_durable_transition(
    client, db, tmp_path, monkeypatch, failure_point
):
    """Raise at the selected boundary, as if the request worker had stopped."""
    from app.core.config import settings
    from conftest import login_headers
    import app.api.v1.documents as documents_api
    import app.services.document_storage as storage_module

    user = make_user(db, f"injected-{failure_point}@example.test")
    company = make_company(db, user, number=90 + [
        "staging_file_creation", "operation_record_creation", "publishing_transition",
        "published_object_creation", "document_insertion", "audit_event_creation",
        "operation_completion", "staging_cleanup",
    ].index(failure_point))
    db.commit()
    auth = login_headers(client, user.email)
    storage = LocalDocumentStorage(settings.upload_dir)
    content = _image_bytes()
    expected_hash = hashlib.sha256(content).hexdigest()
    fired = {"value": False}

    def fail_once():
        if not fired["value"]:
            fired["value"] = True
            raise RuntimeError(f"simulated worker stop at {failure_point}")

    if failure_point == "staging_file_creation":
        @contextmanager
        def fail_before_reservation(_company_id):
            fail_once()
            yield
        monkeypatch.setattr(documents_api, "company_quota_lock", fail_before_reservation)
        monkeypatch.setattr(LocalDocumentStorage, "discard", lambda *_args, **_kwargs: fail_once())
    elif failure_point in {"operation_record_creation", "publishing_transition", "operation_completion"}:
        original_commit = Session.commit
        target_status = {
            "operation_record_creation": UploadOperationStatus.STAGING.value,
            "publishing_transition": UploadOperationStatus.PUBLISHING.value,
            "operation_completion": UploadOperationStatus.UPLOADED.value,
        }[failure_point]

        def fail_after_commit(session):
            result = original_commit(session)
            if not fired["value"] and any(
                isinstance(value, UploadOperation) and value.status == target_status
                for value in session.identity_map.values()
            ):
                fail_once()
            return result

        monkeypatch.setattr(Session, "commit", fail_after_commit)
    elif failure_point == "published_object_creation":
        original_promote = LocalDocumentStorage.promote

        def promote_then_fail(storage_instance, staged):
            result = original_promote(storage_instance, staged)
            fail_once()
            return result

        monkeypatch.setattr(LocalDocumentStorage, "promote", promote_then_fail)
    elif failure_point == "document_insertion":
        original_flush = Session.flush

        def flush_then_fail(session, objects=None):
            has_document = any(isinstance(value, Document) for value in session.new)
            result = original_flush(session, objects)
            if has_document:
                fail_once()
            return result

        monkeypatch.setattr(Session, "flush", flush_then_fail)
    elif failure_point == "audit_event_creation":
        original_audit = documents_api.record_audit_event

        def audit_then_fail(*args, **kwargs):
            original_audit(*args, **kwargs)
            fail_once()

        monkeypatch.setattr(documents_api, "record_audit_event", audit_then_fail)
    elif failure_point == "staging_cleanup":
        monkeypatch.setattr(LocalDocumentStorage, "discard", lambda *_args, **_kwargs: fail_once())

    with pytest.raises(RuntimeError, match="simulated worker stop"):
        client.post(
            "/api/v1/documents",
            headers={**auth, "X-Company-ID": company.id},
            files={"file": ("injected.png", content, "image/png")},
        )

    db.expire_all()
    operations = db.execute(select(UploadOperation).where(UploadOperation.company_id == company.id)).scalars().all()
    stored_bytes = db.execute(select(Document.file_size_bytes).where(Document.company_id == company.id)).scalars().all()
    reserved_bytes = sum(
        operation.file_size_bytes for operation in operations
        if operation.status in {
            UploadOperationStatus.STAGING.value,
            UploadOperationStatus.PUBLISHING.value,
            UploadOperationStatus.FAILED.value,
        }
    )
    assert sum(stored_bytes) + reserved_bytes == (len(content) if operations else 0)
    recovery_now = datetime.now(timezone.utc) + timedelta(hours=2)
    if not operations:
        company_dir = storage.root / company.id
        staged_files = list(company_dir.glob(".staging-*"))
        assert len(staged_files) == 1
        dry = reconcile_storage(db, storage)
        assert any(item["category"] == "ORPHAN_STAGING" for item in dry["findings"])
        assert staged_files[0].exists()
        reconcile_storage(
            db, storage, dry_run=False, approve_repairs=True,
            approve_destructive_cleanup=True, cleanup_orphans=True, now=recovery_now,
        )
        assert not staged_files[0].exists()
        assert not db.execute(select(Document).where(Document.company_id == company.id)).scalars().all()
        return

    assert len(operations) == 1
    operation = operations[0]
    assert operation.sha256_hash == expected_hash
    dry = reconcile_storage(db, storage)
    assert dry["dry_run"] is True
    assert db.get(UploadOperation, operation.id).status == operation.status

    reconcile_storage(
        db, storage, dry_run=False, approve_repairs=True,
        approve_destructive_cleanup=True,
        resume_staging=True, resume_published=True,
        cleanup_stale_operations=True, now=recovery_now,
    )
    db.expire_all()
    recovered = db.get(UploadOperation, operation.id)
    documents = db.execute(select(Document).where(Document.upload_operation_id == operation.id)).scalars().all()
    assert recovered.status == UploadOperationStatus.UPLOADED.value
    assert len(documents) == 1
    assert sum(doc.file_size_bytes for doc in documents) + sum(
        op.file_size_bytes for op in db.execute(select(UploadOperation).where(
            UploadOperation.company_id == company.id,
            UploadOperation.status.in_([
                UploadOperationStatus.STAGING.value,
                UploadOperationStatus.PUBLISHING.value,
                UploadOperationStatus.FAILED.value,
            ]),
        )).scalars().all()
    ) == len(content)
    published = storage.resolve_key(operation.storage_key, company_id=company.id)
    assert published.read_bytes() == content
    assert not (storage.root / company.id / operation.staging_name).exists()

    # A second reconciliation must remain safe and create no duplicate document.
    reconcile_storage(
        db, storage, dry_run=False, approve_repairs=True,
        approve_destructive_cleanup=True,
        resume_staging=True, resume_published=True,
        cleanup_stale_operations=True, now=recovery_now,
    )
    assert len(db.execute(select(Document).where(Document.upload_operation_id == operation.id)).scalars().all()) == 1
    assert published.read_bytes() == content


def test_simultaneous_reconciliation_attempts_delete_orphan_only_once(db_session_factory, tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    storage = LocalDocumentStorage(tmp_path / "uploads")
    setup = db_session_factory()
    user = make_user(setup, "parallel-reconcile@example.test")
    company = make_company(setup, user, number=99)
    setup.commit()
    storage_key = f"{company.id}/{uuid4().hex}.png"
    object_path = storage.resolve_key(storage_key, company_id=company.id, must_exist=False)
    object_path.parent.mkdir(parents=True, exist_ok=True)
    object_path.write_bytes(_image_bytes())

    def run_reconciliation():
        session = db_session_factory()
        try:
            return reconcile_storage(
                session, storage, dry_run=False,
                approve_repairs=True, approve_destructive_cleanup=True,
                cleanup_orphans=True,
                now=datetime.now(timezone.utc) + timedelta(hours=2),
            )
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=2) as executor:
        reports = list(executor.map(lambda _index: run_reconciliation(), range(2)))

    assert not object_path.exists()
    audit_rows = setup.execute(select(AuditLog).where(
        AuditLog.company_id == company.id,
        AuditLog.action == "ORPHAN_DELETE_FINISHED",
    )).scalars().all()
    assert len(audit_rows) == 1
    assert audit_rows[0].details_json["outcome"] == "success"
    assert all(report["dry_run"] is False for report in reports)
    setup.close()
