"""Tenant-scoped API for bounded accounting-agent workflow proposals."""
from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import TenantContext, get_tenant_context, require_roles
from app.core.exceptions import ConflictError, NotFoundError
from app.models.agent_orchestration import AgentTask, AgentTaskAttempt
from app.models.membership import UserRole
from app.services.agent_orchestration import execute_plan, list_tasks, task_artifacts
from app.services.audit_service import record_audit_event

router = APIRouter()
_MUTATE = (UserRole.OWNER, UserRole.ACCOUNTANT, UserRole.CA_REVIEWER)


def _task(row):
    return {"id": row.id, "workflow_id": row.workflow_id, "task_key": row.task_key,
        "task_type": row.task_type, "agent_name": row.agent_name, "agent_version": row.agent_version,
        "status": row.status, "dependencies": row.dependencies_json, "provider": row.provider_name,
        "model": row.model_name, "retry_count": row.retry_count, "max_retries": row.max_retries,
        "error_category": row.error_category, "safe_error_message": row.safe_error_message,
        "created_at": row.created_at, "started_at": row.started_at, "completed_at": row.completed_at}


@router.post("/workflows/{workflow_id}/agents/start")
def start_agents(workflow_id: str, ctx: TenantContext = Depends(require_roles(*_MUTATE)), db: Session = Depends(get_db)):
    tasks = execute_plan(db, company_id=ctx.company_id, workflow_id=workflow_id, actor_id=ctx.user.id)
    record_audit_event(db, company_id=ctx.company_id, actor_user_id=ctx.user.id, actor_type="USER",
        action="ACCOUNTING_AGENT_PLAN_EXECUTED", entity_type="AccountingWorkflow", entity_id=workflow_id,
        summary="Executed the bounded accounting-agent plan.",
        details_json={"task_count": len(tasks), "agents": [task.agent_name for task in tasks]})
    db.commit()
    return {"workflow_id": workflow_id, "items": [_task(row) for row in tasks]}


@router.get("/workflows/{workflow_id}/agents")
def get_agent_tasks(workflow_id: str, ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    rows = list_tasks(db, ctx.company_id, workflow_id)
    return {"items": [_task(row) for row in rows], "total": len(rows)}


@router.get("/agents/review-requests")
def review_requests(limit: int = 50, offset: int = 0, ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    limit, offset = max(1, min(limit, 200)), max(0, offset)
    query = select(AgentTask).where(AgentTask.company_id == ctx.company_id,
        AgentTask.status == "REVIEW_REQUIRED")
    total = db.execute(select(func.count()).select_from(query.subquery())).scalar_one()
    rows = db.execute(query.order_by(AgentTask.updated_at.desc()).limit(limit).offset(offset)).scalars().all()
    return {"items": [_task(row) for row in rows], "total": total, "limit": limit, "offset": offset}


@router.get("/agents/evaluation/summary")
def evaluation_summary(ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    rows = db.execute(select(AgentTask.status, func.count()).where(
        AgentTask.company_id == ctx.company_id).group_by(AgentTask.status)).all()
    counts = {status: count for status, count in rows}
    attempts = db.execute(select(func.count()).select_from(AgentTaskAttempt).where(
        AgentTaskAttempt.company_id == ctx.company_id)).scalar_one()
    return {"scope": "company_persisted_tasks", "task_count": sum(counts.values()),
        "attempt_count": attempts, "by_status": counts,
        "accuracy_metrics": None,
        "accuracy_metrics_note": "Accuracy, evidence coverage, override rate, and production latency require a labelled evaluation set or production telemetry."}


@router.get("/agents/tasks/{task_id}/attempts")
def get_attempts(task_id: str, ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    task = db.execute(select(AgentTask).where(AgentTask.company_id == ctx.company_id,
        AgentTask.id == task_id)).scalar_one_or_none()
    if task is None:
        raise NotFoundError("Agent task not found.")
    rows = db.execute(select(AgentTaskAttempt).where(AgentTaskAttempt.company_id == ctx.company_id,
        AgentTaskAttempt.task_id == task_id).order_by(AgentTaskAttempt.attempt_number)).scalars().all()
    return {"items": [{"attempt_number": row.attempt_number, "agent_name": row.agent_name,
        "agent_version": row.agent_version, "status": row.status, "provider": row.provider_name,
        "model": row.model_name, "artifact_id": row.artifact_id, "error_category": row.error_category,
        "safe_error_message": row.safe_error_message, "duration_ms": row.duration_ms,
        "started_at": row.started_at, "completed_at": row.completed_at} for row in rows]}


@router.get("/agents/tasks/{task_id}/artifacts")
def get_artifacts(task_id: str, ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    rows = task_artifacts(db, ctx.company_id, task_id)
    return {"items": [{"id": row.id, "workflow_id": row.workflow_id, "task_id": row.task_id,
        "artifact_type": row.artifact_type, "source_agent": row.source_agent, "agent_version": row.agent_version,
        "provider": row.provider_name, "model": row.model_name,
        "payload": row.payload_json, "source_references": row.source_references_json,
        "evidence_references": row.evidence_references_json, "confidence_dimensions": row.confidence_dimensions_json,
        "validation_status": row.validation_status, "human_review_status": row.human_review_status,
        "created_at": row.created_at} for row in rows]}


@router.post("/agents/tasks/{task_id}/retry")
def retry_task(task_id: str, ctx: TenantContext = Depends(require_roles(*_MUTATE)), db: Session = Depends(get_db)):
    task = db.execute(select(AgentTask).where(AgentTask.company_id == ctx.company_id,
        AgentTask.id == task_id).with_for_update()).scalar_one_or_none()
    if task is None:
        raise NotFoundError("Agent task not found.")
    if task.status not in {"FAILED", "RETRY_PENDING"} or task.retry_count > task.max_retries:
        raise ConflictError("Only an eligible failed agent task can be retried.")
    workflow_id = task.workflow_id
    # The plan is deterministic and idempotent; completed artifacts and human decisions are preserved.
    return start_agents(workflow_id, ctx, db)


@router.post("/agents/tasks/{task_id}/cancel")
def cancel_task(task_id: str, ctx: TenantContext = Depends(require_roles(UserRole.OWNER, UserRole.CA_REVIEWER)), db: Session = Depends(get_db)):
    task = db.execute(select(AgentTask).where(AgentTask.company_id == ctx.company_id,
        AgentTask.id == task_id).with_for_update()).scalar_one_or_none()
    if task is None:
        raise NotFoundError("Agent task not found.")
    if task.status not in {"PENDING", "RETRY_PENDING", "BLOCKED"}:
        raise ConflictError("Only a not-yet-running agent task can be cancelled.")
    task.status = "CANCELLED"
    record_audit_event(db, company_id=ctx.company_id, actor_user_id=ctx.user.id, actor_type="USER",
        action="ACCOUNTING_AGENT_TASK_CANCELLED", entity_type="AgentTask", entity_id=task.id,
        summary="Cancelled a pending accounting-agent task.", details_json={"workflow_id": task.workflow_id})
    db.commit()
    return _task(task)
