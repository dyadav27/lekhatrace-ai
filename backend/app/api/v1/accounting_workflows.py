"""Authenticated company-scoped workflow orchestration endpoints."""

from fastapi import APIRouter, BackgroundTasks, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import TenantContext, get_tenant_context, require_roles
from app.core.exceptions import ConflictError
from app.models.accounting_workflow import AccountingWorkflow
from app.models.invoice_processing import InvoiceProcessingJob, ProcessingStatus
from app.models.membership import UserRole
from app.services.accounting_workflows import advance_workflow, get_workflow, workflow_out
from app.services.audit_service import record_audit_event

router = APIRouter()
_MUTATE = (UserRole.OWNER, UserRole.ACCOUNTANT, UserRole.CA_REVIEWER)


@router.post("/documents/{document_id}/start", status_code=202)
def start_workflow(document_id: str, ctx: TenantContext = Depends(require_roles(*_MUTATE)), db: Session = Depends(get_db)):
    from app.services.accounting_workflows import create_for_document
    row = create_for_document(db, company_id=ctx.company_id, document_id=document_id, user_id=ctx.user.id)
    db.commit()
    return workflow_out(get_workflow(db, ctx.company_id, row.id), db)


@router.get("")
def list_workflows(status: str | None = Query(default=None), limit: int = Query(default=50, ge=1, le=200),
                   offset: int = Query(default=0, ge=0), ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    query = select(AccountingWorkflow).where(AccountingWorkflow.company_id == ctx.company_id)
    if status:
        if status not in {"QUEUED", "PROCESSING", "NEEDS_REVIEW", "READY_FOR_VOUCHER", "VOUCHER_DRAFTED", "APPROVED", "COMPLETED", "FAILED", "CANCELLED"}:
            from app.core.exceptions import ValidationError
            raise ValidationError("Unsupported workflow status filter.")
        query = query.where(AccountingWorkflow.status == status)
    total = db.execute(select(func.count()).select_from(query.subquery())).scalar_one()
    rows = db.execute(query.order_by(AccountingWorkflow.updated_at.desc()).limit(limit).offset(offset)).scalars().all()
    return {"items": [workflow_out(get_workflow(db, ctx.company_id, row.id), db) for row in rows], "total": total, "limit": limit, "offset": offset}


@router.get("/summary")
def workflow_summary(ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    rows = db.execute(select(AccountingWorkflow.status, func.count()).where(
        AccountingWorkflow.company_id == ctx.company_id).group_by(AccountingWorkflow.status)).all()
    counts = {status: count for status, count in rows}
    return {"total": sum(counts.values()), "active": sum(counts.get(key, 0) for key in ("QUEUED", "PROCESSING", "NEEDS_REVIEW", "READY_FOR_VOUCHER", "VOUCHER_DRAFTED", "APPROVED")),
            "awaiting_review": counts.get("NEEDS_REVIEW", 0), "ready_for_voucher": counts.get("READY_FOR_VOUCHER", 0),
            "completed": counts.get("COMPLETED", 0), "failed": counts.get("FAILED", 0), "by_status": counts}


@router.get("/{workflow_id}")
def workflow_detail(workflow_id: str, ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    return workflow_out(get_workflow(db, ctx.company_id, workflow_id), db)


@router.get("/{workflow_id}/review-requirements")
def review_requirements(workflow_id: str, ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    row = get_workflow(db, ctx.company_id, workflow_id)
    latest_by_step = {}
    for step in row.steps:
        if step.step_key not in latest_by_step or step.attempt_number > latest_by_step[step.step_key].attempt_number:
            latest_by_step[step.step_key] = step
    return {"workflow_id": row.id, "status": row.status,
            "requirements": [{"step": step.step_key, "label": step.step_name, "reason": step.explanation}
                             for step in latest_by_step.values() if step.requires_human and step.status == "NEEDS_REVIEW"]}


@router.post("/{workflow_id}/resume")
def resume_workflow(workflow_id: str, ctx: TenantContext = Depends(require_roles(*_MUTATE)), db: Session = Depends(get_db)):
    row = get_workflow(db, ctx.company_id, workflow_id)
    if row.status in {"COMPLETED", "CANCELLED"}:
        raise ConflictError("A completed or cancelled workflow cannot be resumed.")
    record_audit_event(db, company_id=ctx.company_id, actor_user_id=ctx.user.id, actor_type="USER",
        action="ACCOUNTING_WORKFLOW_RESUME_REQUESTED", entity_type="AccountingWorkflow", entity_id=row.id,
        invoice_id=row.invoice_id, summary="Requested safe workflow resumption.")
    db.commit()
    return workflow_out(advance_workflow(db, company_id=ctx.company_id, workflow_id=workflow_id, actor_id=ctx.user.id), db)


@router.post("/{workflow_id}/retry")
def retry_workflow(workflow_id: str, background_tasks: BackgroundTasks,
                   ctx: TenantContext = Depends(require_roles(*_MUTATE)), db: Session = Depends(get_db)):
    row = get_workflow(db, ctx.company_id, workflow_id)
    if row.status != "FAILED":
        raise ConflictError("Only a failed workflow can be retried. Retry failed invoice extraction through its existing retry action first.")
    record_audit_event(db, company_id=ctx.company_id, actor_user_id=ctx.user.id, actor_type="USER",
        action="ACCOUNTING_WORKFLOW_RETRY_REQUESTED", entity_type="AccountingWorkflow", entity_id=row.id,
        invoice_id=row.invoice_id, summary="Requested a safe workflow retry.")
    db.commit()
    job = db.execute(select(InvoiceProcessingJob).where(
        InvoiceProcessingJob.company_id == ctx.company_id, InvoiceProcessingJob.document_id == row.document_id,
    ).order_by(InvoiceProcessingJob.created_at.desc()).limit(1)).scalar_one_or_none()
    if job is not None and job.status == ProcessingStatus.FAILED.value:
        from app.api.v1.invoice_intelligence import retry_document
        retry_document(row.document_id, background_tasks, ctx, db)
        return workflow_out(get_workflow(db, ctx.company_id, workflow_id), db)
    row.status = "FAILED"
    db.commit()
    return workflow_out(advance_workflow(db, company_id=ctx.company_id, workflow_id=workflow_id, actor_id=ctx.user.id), db)


@router.post("/{workflow_id}/cancel")
def cancel_workflow(workflow_id: str, ctx: TenantContext = Depends(require_roles(UserRole.OWNER, UserRole.CA_REVIEWER)), db: Session = Depends(get_db)):
    row = get_workflow(db, ctx.company_id, workflow_id, lock=True)
    if row.status in {"COMPLETED", "CANCELLED", "APPROVED"}:
        raise ConflictError("This workflow cannot be cancelled in its current state.")
    from app.services.accounting_workflows import _set_state
    _set_state(db, row, "CANCELLED", "CANCELLED", actor_id=ctx.user.id,
               message="Workflow cancelled by an authorized reviewer.")
    from app.models.base import utcnow
    row.completed_at = utcnow()
    record_audit_event(db, company_id=ctx.company_id, actor_user_id=ctx.user.id, actor_type="USER",
        action="ACCOUNTING_WORKFLOW_CANCELLED", entity_type="AccountingWorkflow", entity_id=row.id,
        invoice_id=row.invoice_id, summary="Cancelled an accounting workflow; linked accounting records were preserved.")
    db.commit()
    return workflow_out(get_workflow(db, ctx.company_id, row.id), db)
