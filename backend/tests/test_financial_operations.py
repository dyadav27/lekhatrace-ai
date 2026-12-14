"""Synthetic service tests for operational events, work items, and recovery boundaries."""
from datetime import timedelta
from sqlalchemy import func, select

from app.models.document import Document
from app.models.invoice_processing import InvoiceProcessingJob
from app.models.operations import OperationalEvent, OperationalNotification, OperationalWorkItem
from app.models.upload_operation import UploadOperation
from app.models.base import utcnow
from app.services.financial_operations import (enqueue_event, investigate, monitor_company,
                                                process_pending_events, run_company_cycle)
from conftest import make_company, make_user


def _source(db, suffix, number):
    user = make_user(db, f"{suffix}@example.test")
    company = make_company(db, user, number=number)
    upload = UploadOperation(company_id=company.id, uploaded_by_user_id=user.id, status="UPLOADED",
        staging_name=f".staging-{suffix}", storage_key=f"{company.id}/ops.pdf",
        sha256_hash=(suffix.encode().hex()+"0"*64)[:64], file_size_bytes=40,
        original_filename="ops.pdf", mime_type="application/pdf", page_count=1)
    db.add(upload); db.flush()
    document = Document(company_id=company.id, upload_operation_id=upload.id, uploaded_by_user_id=user.id,
        original_filename="ops.pdf", mime_type="application/pdf", file_size_bytes=40,
        sha256_hash=upload.sha256_hash, storage_path=upload.storage_key, page_count=1,
        ingestion_status="UPLOADED")
    db.add(document); db.flush()
    job = InvoiceProcessingJob(company_id=company.id, document_id=document.id, status="NEEDS_REVIEW",
        extraction_json={}, validation_json=[])
    db.add(job); db.commit()
    return user, company, document, job


def test_monitoring_events_and_work_items_are_idempotent_and_priority_explained(db):
    user, company, document, job = _source(db, "ops-idempotency", 81)
    old = utcnow() - timedelta(days=16)
    job.created_at = old; job.updated_at = old; db.commit()
    assert monitor_company(db, company_id=company.id, batch_size=20) == 1
    assert monitor_company(db, company_id=company.id, batch_size=20) == 1
    events = db.execute(select(OperationalEvent).where(OperationalEvent.company_id == company.id)).scalars().all()
    assert len(events) == 1
    assert process_pending_events(db, company_id=company.id, worker_id="test-worker", batch_size=20) == 1
    assert process_pending_events(db, company_id=company.id, worker_id="test-worker", batch_size=20) == 0
    items = db.execute(select(OperationalWorkItem).where(OperationalWorkItem.company_id == company.id)).scalars().all()
    assert len(items) == 1
    item = items[0]
    assert item.work_type == "INVOICE_REVIEW" and item.priority == "HIGH"
    assert "fourteen days" in item.priority_reason
    result = investigate(db, company_id=company.id, work_item_id=item.id)
    assert {ref["source_id"] for ref in result["relationships"]} >= {job.id, document.id}
    assert db.execute(select(func.count()).select_from(OperationalNotification).where(
        OperationalNotification.company_id == company.id)).scalar_one() >= 1


def test_event_enqueue_rejects_unsupported_and_is_idempotent(db):
    _, company, document, _ = _source(db, "ops-event", 82)
    first = enqueue_event(db, company_id=company.id, event_type="INVOICE_UPLOADED",
        source_module="Document", source_record_id=document.id,
        idempotency_key=f"upload:{document.id}")
    second = enqueue_event(db, company_id=company.id, event_type="INVOICE_UPLOADED",
        source_module="Document", source_record_id=document.id,
        idempotency_key=f"upload:{document.id}")
    assert first.id == second.id
    try:
        enqueue_event(db, company_id=company.id, event_type="ARBITRARY_ACTION",
            source_module="Document", source_record_id=document.id)
        assert False, "unsupported event must be rejected"
    except ValueError:
        pass


def test_events_and_investigation_are_company_scoped(db):
    _, company, _, _ = _source(db, "ops-tenant-a", 83)
    _, other_company, _, _ = _source(db, "ops-tenant-b", 84)
    monitor_company(db, company_id=company.id)
    process_pending_events(db, company_id=company.id, worker_id="tenant-a")
    item = db.execute(select(OperationalWorkItem).where(OperationalWorkItem.company_id == company.id)).scalar_one()
    try:
        investigate(db, company_id=other_company.id, work_item_id=item.id)
        assert False, "cross-company investigation must fail"
    except Exception as exc:
        assert exc.__class__.__name__ == "NotFoundError"
    assert db.execute(select(OperationalEvent).where(OperationalEvent.company_id == other_company.id)).scalars().all() == []


def test_company_cycle_records_worker_execution(db):
    _, company, _, _ = _source(db, "ops-worker", 85)
    run = run_company_cycle(db, company_id=company.id, worker_id="synthetic-worker", batch_size=10)
    assert run.status == "COMPLETED"
    assert run.events_claimed >= 1


def test_expired_event_lease_is_recovered_after_worker_restart(db):
    _, company, document, _ = _source(db, "ops-lease", 86)
    event = enqueue_event(db, company_id=company.id, event_type="INVOICE_UPLOADED",
        source_module="Document", source_record_id=document.id)
    event.status = "PROCESSING"; event.attempt_count = 1
    event.lease_owner = "dead-worker"; event.lease_expires_at = utcnow() - timedelta(minutes=2)
    db.commit()
    assert process_pending_events(db, company_id=company.id, worker_id="restarted-worker") == 1
    db.refresh(event)
    assert event.status == "COMPLETED" and event.attempt_count == 2


def test_event_failure_retries_with_backoff_then_dead_letters(db):
    _, company, _, _ = _source(db, "ops-dead-letter", 87)
    event = enqueue_event(db, company_id=company.id, event_type="BANK_RECONCILIATION_REQUIRED",
        source_module="BankTransaction", source_record_id="missing-transaction")
    for _ in range(event.max_attempts):
        event.available_at = utcnow() - timedelta(seconds=1); db.commit()
        assert process_pending_events(db, company_id=company.id, worker_id="failure-test") == 1
        db.refresh(event)
    assert event.status == "DEAD"
    assert event.attempt_count == event.max_attempts
    assert event.last_error_category == "NotFoundError"
    assert event.lease_owner is None and event.lease_expires_at is None
    dead_item = db.execute(select(OperationalWorkItem).where(OperationalWorkItem.company_id == company.id,
        OperationalWorkItem.idempotency_key == f"DEAD_EVENT:{event.id}")).scalar_one()
    assert dead_item.priority == "HIGH" and dead_item.status == "OPEN"
