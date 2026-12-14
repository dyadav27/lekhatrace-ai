"""Company-scoped operations queue and in-app notifications."""
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, Query
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import TenantContext, get_tenant_context, require_roles
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.models.membership import CompanyMembership, UserRole
from app.models.operations import (OperationalEvent, OperationalNotification, OperationalWorkerRun,
                                   OperationalWorkItem, OperationalWorkItemHistory)
from app.models.user import User
from app.schemas.financial_operations import WorkItemUpdate
from app.services.audit_service import record_audit_event
from app.services.financial_operations import _notify, investigate

router = APIRouter()
_MUTATE = (UserRole.OWNER, UserRole.ACCOUNTANT, UserRole.CA_REVIEWER)


def _out(row):
    return {"id": row.id, "work_type": row.work_type, "title": row.title,
        "explanation": row.explanation, "source_references": row.source_references_json,
        "workflow_id": row.workflow_id, "priority": row.priority, "priority_reason": row.priority_reason,
        "status": row.status, "assigned_user_id": row.assigned_user_id,
        "created_at": row.created_at, "updated_at": row.updated_at,
        "due_at": row.due_at, "resolution_details": row.resolution_details}


@router.get("/overview")
def overview(ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    rows = db.execute(select(OperationalWorkItem.status, OperationalWorkItem.priority, func.count())
        .where(OperationalWorkItem.company_id == ctx.company_id)
        .group_by(OperationalWorkItem.status, OperationalWorkItem.priority)).all()
    open_status = {"OPEN", "IN_PROGRESS", "WAITING_FOR_REVIEW", "BLOCKED"}
    counts = {"open": 0, "critical": 0, "high": 0, "by_status": {}, "by_type": {}}
    for status, priority, count in rows:
        counts["by_status"][status] = counts["by_status"].get(status, 0) + count
        if status in open_status:
            counts["open"] += count
            if priority in {"CRITICAL", "HIGH"}:
                counts[priority.lower()] += count
    counts["unread_notifications"] = db.execute(select(func.count()).select_from(OperationalNotification).where(
        OperationalNotification.company_id == ctx.company_id, OperationalNotification.user_id == ctx.user.id,
        OperationalNotification.read_at.is_(None))).scalar_one()
    counts["can_manage"] = ctx.role in {UserRole.OWNER.value, UserRole.ACCOUNTANT.value, UserRole.CA_REVIEWER.value}
    return counts


@router.get("/assignees")
def list_assignees(ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    rows = db.execute(select(CompanyMembership, User).join(User, User.id == CompanyMembership.user_id)
        .where(CompanyMembership.company_id == ctx.company_id,
            CompanyMembership.role.in_(["OWNER", "ACCOUNTANT", "CA_REVIEWER"]), User.is_active.is_(True))
        .order_by(User.full_name, User.id).limit(100)).all()
    return {"items": [{"id": membership.user_id, "name": user.full_name, "role": membership.role}
        for membership, user in rows]}


@router.get("/work-items")
def list_work_items(status: str | None = None, priority: str | None = None,
                    limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0),
                    ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    query = select(OperationalWorkItem).where(OperationalWorkItem.company_id == ctx.company_id)
    if status:
        if status not in {"OPEN", "IN_PROGRESS", "WAITING_FOR_REVIEW", "BLOCKED", "RESOLVED", "DISMISSED"}:
            raise ValidationError("Unsupported work-item status filter.")
        query = query.where(OperationalWorkItem.status == status)
    if priority:
        if priority not in {"CRITICAL", "HIGH", "MEDIUM", "LOW"}:
            raise ValidationError("Unsupported priority filter.")
        query = query.where(OperationalWorkItem.priority == priority)
    total = db.execute(select(func.count()).select_from(query.subquery())).scalar_one()
    priority_order = case((OperationalWorkItem.priority == "CRITICAL", 0),
        (OperationalWorkItem.priority == "HIGH", 1),
        (OperationalWorkItem.priority == "MEDIUM", 2), else_=3)
    rows = db.execute(query.order_by(priority_order, OperationalWorkItem.updated_at.asc())
        .limit(limit).offset(offset)).scalars().all()
    return {"items": [_out(row) for row in rows], "total": total, "limit": limit, "offset": offset}


@router.get("/work-items/{work_item_id}")
def work_item_detail(work_item_id: str, ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    row = db.execute(select(OperationalWorkItem).where(OperationalWorkItem.company_id == ctx.company_id,
        OperationalWorkItem.id == work_item_id)).scalar_one_or_none()
    if row is None:
        raise NotFoundError("Operational work item not found.")
    history = db.execute(select(OperationalWorkItemHistory).where(
        OperationalWorkItemHistory.company_id == ctx.company_id,
        OperationalWorkItemHistory.work_item_id == row.id).order_by(OperationalWorkItemHistory.created_at.desc()).limit(100)).scalars().all()
    return {**_out(row), "investigation": investigate(db, company_id=ctx.company_id, work_item_id=row.id),
        "history": [{"action": h.action, "details": h.details_json, "actor_user_id": h.actor_user_id,
                     "created_at": h.created_at} for h in history]}


@router.patch("/work-items/{work_item_id}")
def update_work_item(work_item_id: str, payload: WorkItemUpdate,
                     ctx: TenantContext = Depends(require_roles(*_MUTATE)), db: Session = Depends(get_db)):
    changes = payload.model_dump(exclude_unset=True)
    if not changes:
        raise ValidationError("At least one work-item change is required.")
    row = db.execute(select(OperationalWorkItem).where(OperationalWorkItem.company_id == ctx.company_id,
        OperationalWorkItem.id == work_item_id).with_for_update()).scalar_one_or_none()
    if row is None:
        raise NotFoundError("Operational work item not found.")
    old_status = row.status
    if any(changes.get(key) is None for key in ("status", "priority") if key in changes):
        raise ValidationError("Status and priority cannot be null.")
    if row.status in {"RESOLVED", "DISMISSED"} and any(key in changes for key in ("status", "priority", "assigned_user_id")):
        raise ConflictError("Resolved or dismissed work items retain their history and cannot be reassigned or reprioritized.")
    if "assigned_user_id" in changes and changes["assigned_user_id"]:
        member = db.execute(select(CompanyMembership.id).where(CompanyMembership.company_id == ctx.company_id,
            CompanyMembership.user_id == changes["assigned_user_id"])).scalar_one_or_none()
        if member is None:
            raise ValidationError("Assignee must be a member of this company.")
    if "status" in changes:
        allowed = {"OPEN": {"IN_PROGRESS", "WAITING_FOR_REVIEW", "BLOCKED", "RESOLVED", "DISMISSED"},
            "IN_PROGRESS": {"OPEN", "WAITING_FOR_REVIEW", "BLOCKED", "RESOLVED", "DISMISSED"},
            "WAITING_FOR_REVIEW": {"OPEN", "IN_PROGRESS", "BLOCKED", "RESOLVED", "DISMISSED"},
            "BLOCKED": {"OPEN", "IN_PROGRESS", "WAITING_FOR_REVIEW", "RESOLVED", "DISMISSED"},
            "RESOLVED": set(), "DISMISSED": set()}
        if changes["status"] != row.status and changes["status"] not in allowed[row.status]:
            raise ConflictError("Resolved or dismissed work is immutable; source changes create a new history generation.")
    if "priority" in changes:
        row.priority = changes.pop("priority")
        row.priority_is_manual = True
        row.priority_reason = "Priority manually adjusted by an authorized company reviewer."
    note = changes.pop("note", None)
    resolution = changes.pop("resolution_details", None)
    for key, value in changes.items():
        setattr(row, key, value)
    if resolution is not None:
        row.resolution_details = resolution
    if row.status in {"RESOLVED", "DISMISSED"} and resolution is None:
        row.resolution_details = "Closed by an authorized company reviewer."
    row.updated_at = datetime.now(timezone.utc)
    action = "NOTE_ADDED" if note else ("STATUS_CHANGED" if row.status != old_status else "ITEM_UPDATED")
    details = {"status": row.status, "priority": row.priority, "assigned_user_id": row.assigned_user_id}
    if note:
        details["note"] = note
    if row.resolution_details:
        details["resolution_details"] = row.resolution_details
    db.add(OperationalWorkItemHistory(company_id=ctx.company_id, work_item_id=row.id,
        actor_user_id=ctx.user.id, action=action, details_json=details))
    _notify(db, row)
    record_audit_event(db, company_id=ctx.company_id, actor_user_id=ctx.user.id, actor_type="USER",
        action=f"OPERATIONAL_WORK_ITEM_{action}", entity_type="OperationalWorkItem", entity_id=row.id,
        summary="Updated operational work-item status, assignment, priority, or notes.",
        details_json={k: v for k, v in details.items() if k != "note"})
    db.commit(); db.refresh(row)
    return _out(row)


@router.get("/events")
def event_status(limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0),
                 ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    query = select(OperationalEvent).where(OperationalEvent.company_id == ctx.company_id)
    total = db.execute(select(func.count()).select_from(query.subquery())).scalar_one()
    rows = db.execute(query.order_by(OperationalEvent.created_at.desc()).limit(limit).offset(offset)).scalars().all()
    return {"items": [{"id": r.id, "event_type": r.event_type, "source_module": r.source_module,
        "source_record_id": r.source_record_id, "status": r.status, "attempt_count": r.attempt_count,
        "error_category": r.last_error_category, "created_at": r.created_at,
        "completed_at": r.completed_at} for r in rows], "total": total, "limit": limit, "offset": offset}


@router.get("/worker/health")
def worker_health(ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    latest = db.execute(select(OperationalWorkerRun).where(OperationalWorkerRun.company_id == ctx.company_id)
        .order_by(OperationalWorkerRun.started_at.desc()).limit(1)).scalar_one_or_none()
    pending = db.execute(select(func.count()).select_from(OperationalEvent).where(
        OperationalEvent.company_id == ctx.company_id, OperationalEvent.status.in_(["PENDING", "RETRY_PENDING", "PROCESSING"]))).scalar_one()
    return {"worker_seen": latest is not None, "latest_run": None if latest is None else {
        "worker_id": latest.worker_id, "status": latest.status, "started_at": latest.started_at,
        "completed_at": latest.completed_at, "safe_error": latest.safe_error}, "pending_events": pending}


@router.get("/worker/history")
def worker_history(limit: int = Query(default=30, ge=1, le=100), ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    rows = db.execute(select(OperationalWorkerRun).where(OperationalWorkerRun.company_id == ctx.company_id)
        .order_by(OperationalWorkerRun.started_at.desc()).limit(limit)).scalars().all()
    return {"items": [{"id": r.id, "worker_id": r.worker_id, "status": r.status,
        "events_claimed": r.events_claimed, "work_items_refreshed": r.work_items_refreshed,
        "safe_error": r.safe_error, "started_at": r.started_at, "completed_at": r.completed_at} for r in rows]}


@router.get("/notifications")
def notifications(unread_only: bool = False, limit: int = Query(default=50, ge=1, le=200),
                  ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    query = select(OperationalNotification).where(OperationalNotification.company_id == ctx.company_id,
        OperationalNotification.user_id == ctx.user.id)
    if unread_only:
        query = query.where(OperationalNotification.read_at.is_(None))
    rows = db.execute(query.order_by(OperationalNotification.created_at.desc()).limit(limit)).scalars().all()
    return {"items": [{"id": r.id, "notification_type": r.notification_type, "title": r.title,
        "work_item_id": r.work_item_id, "navigation_path": r.navigation_path,
        "created_at": r.created_at, "read_at": r.read_at} for r in rows]}


@router.post("/notifications/{notification_id}/read")
def mark_notification_read(notification_id: str, ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    row = db.execute(select(OperationalNotification).where(OperationalNotification.company_id == ctx.company_id,
        OperationalNotification.user_id == ctx.user.id, OperationalNotification.id == notification_id)
        .with_for_update()).scalar_one_or_none()
    if row is None:
        raise NotFoundError("Operational notification not found.")
    row.read_at = row.read_at or datetime.now(timezone.utc)
    db.commit()
    return {"id": row.id, "read_at": row.read_at}
