"""Focused service-level tests for durable tenant-scoped workflow checkpoints."""

import pytest
from sqlalchemy import select

from app.core.exceptions import ConflictError, NotFoundError
from app.models.accounting_workflow import AccountingWorkflow, AccountingWorkflowStep
from app.models.document import Document
from app.models.invoice_processing import InvoiceProcessingJob, ProcessingStatus
from app.models.upload_operation import UploadOperation
from app.services.accounting_workflows import _set_state, advance_workflow, create_for_document, get_workflow, workflow_out
from conftest import make_company, make_user


def _document(db, suffix="workflow", company_number=41):
    user = make_user(db, f"{suffix}@example.test")
    company = make_company(db, user, number=company_number)
    operation = UploadOperation(company_id=company.id, uploaded_by_user_id=user.id, status="UPLOADED",
        staging_name=f".staging-{suffix}", storage_key=f"{company.id}/synthetic.pdf", sha256_hash=(suffix.encode().hex() + "0" * 64)[:64],
        file_size_bytes=100, original_filename="synthetic.pdf", mime_type="application/pdf", page_count=1)
    db.add(operation); db.flush()
    document = Document(company_id=company.id, upload_operation_id=operation.id, uploaded_by_user_id=user.id,
        original_filename="synthetic.pdf", mime_type="application/pdf", file_size_bytes=100,
        sha256_hash=operation.sha256_hash, storage_path=operation.storage_key, page_count=1, ingestion_status="UPLOADED")
    db.add(document); db.commit()
    return user, company, document


def test_workflow_creation_is_idempotent_and_tenant_scoped(db):
    user, company, document = _document(db)
    first = create_for_document(db, company_id=company.id, document_id=document.id, user_id=user.id)
    db.commit()
    second = create_for_document(db, company_id=company.id, document_id=document.id, user_id=user.id)
    assert first.id == second.id
    assert first.status == "QUEUED"
    assert len(first.steps) == 1 and first.steps[0].step_key == "DOCUMENT_READINESS"

    other_user, other_company, _ = _document(db, "workflow-other", 42)
    with pytest.raises(NotFoundError):
        get_workflow(db, other_company.id, first.id)


def test_workflow_pauses_for_human_extraction_review_and_resume_is_idempotent(db):
    user, company, document = _document(db, "workflow-review", 43)
    workflow = create_for_document(db, company_id=company.id, document_id=document.id, user_id=user.id)
    db.add(InvoiceProcessingJob(company_id=company.id, document_id=document.id,
        status=ProcessingStatus.NEEDS_REVIEW.value, extraction_json={}, validation_json=[]))
    db.commit()
    first = advance_workflow(db, company_id=company.id, workflow_id=workflow.id, actor_id=user.id)
    assert first.status == "NEEDS_REVIEW"
    assert first.current_step == "EXTRACTION_REVIEW"
    extraction_steps = [step for step in first.steps if step.step_key == "EXTRACTION_REVIEW"]
    assert len(extraction_steps) == 1 and extraction_steps[0].requires_human is True
    second = advance_workflow(db, company_id=company.id, workflow_id=workflow.id, actor_id=user.id)
    extraction_steps = [step for step in second.steps if step.step_key == "EXTRACTION_REVIEW"]
    assert second.status == "NEEDS_REVIEW"
    assert len(extraction_steps) == 1
    assert "human must verify" in extraction_steps[0].explanation.lower()
    assert workflow_out(second)["steps"]
    from app.models.voucher import Voucher
    assert db.execute(select(Voucher).where(Voucher.company_id == company.id)).scalars().all() == []


def test_invalid_workflow_transition_is_rejected(db):
    user, company, document = _document(db, "workflow-transition", 45)
    workflow = create_for_document(db, company_id=company.id, document_id=document.id, user_id=user.id)
    db.commit()
    with pytest.raises(ConflictError):
        _set_state(db, workflow, "COMPLETED", "OUTCOME", actor_id=user.id)
    db.rollback()
    assert workflow.status == "QUEUED"


def test_workflow_failure_does_not_mark_completed_or_erase_history(db):
    user, company, document = _document(db, "workflow-failed", 44)
    workflow = create_for_document(db, company_id=company.id, document_id=document.id, user_id=user.id)
    db.add(InvoiceProcessingJob(company_id=company.id, document_id=document.id,
        status=ProcessingStatus.FAILED.value, error_code="SYNTHETIC_FAILURE", extraction_json={}, validation_json=[]))
    db.commit()
    result = advance_workflow(db, company_id=company.id, workflow_id=workflow.id, actor_id=user.id)
    assert result.status == "FAILED"
    assert result.error_category == "SYNTHETIC_FAILURE"
    assert result.completed_at is None
    assert any(step.step_key == "DOCUMENT_READINESS" for step in result.steps)
