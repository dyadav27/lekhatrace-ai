"""Company-scoped GST return preparation; does not file returns externally."""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import TenantContext, get_tenant_context, require_roles
from app.models.membership import UserRole
from app.schemas.gst_returns import (GstRegistrationCreate, GstReturnIssueResolutionRequest,
    GstReturnPrepareRequest, GstReturnTransitionRequest)
from app.services import gst_return_preparation as service

router = APIRouter()
_REVIEW = (UserRole.OWNER, UserRole.ACCOUNTANT, UserRole.CA_REVIEWER)


@router.get("/registrations")
def registrations(ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    return {"items": service.list_registrations(db, ctx.company_id)}


@router.post("/registrations")
def create_registration(payload: GstRegistrationCreate,
        ctx: TenantContext = Depends(require_roles(*_REVIEW)), db: Session = Depends(get_db)):
    row = service.ensure_registration(db, ctx.company_id, user_id=ctx.user.id,
        gstin=payload.gstin, state_code=payload.state_code, display_name=payload.display_name)
    return {"id": row.id, "gstin": row.gstin, "state_code": row.state_code,
            "display_name": row.display_name, "is_active": row.is_active}


@router.get("/preparations")
def preparations(registration_id: str | None = None, tax_period: str | None = None,
        offset: int = Query(default=0, ge=0), limit: int = Query(default=50, ge=1, le=100),
        ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    return service.list_preparations(db, ctx.company_id, registration_id=registration_id,
        tax_period=tax_period, offset=offset, limit=limit)


@router.post("/preparations")
def prepare(payload: GstReturnPrepareRequest,
        ctx: TenantContext = Depends(require_roles(*_REVIEW)), db: Session = Depends(get_db)):
    return service.prepare(db, company_id=ctx.company_id, user_id=ctx.user.id,
        registration_id=payload.registration_id, tax_period=payload.tax_period,
        return_type=payload.return_type, controlled_revision=payload.controlled_revision)


@router.get("/preparations/{preparation_id}")
def detail(preparation_id: str, ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    return service.detail(db, ctx.company_id, preparation_id)


@router.get("/preparations/{preparation_id}/history")
def history(preparation_id: str, ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    return {"items": service.history(db, ctx.company_id, preparation_id)}


@router.post("/preparations/{preparation_id}/transition")
def transition(preparation_id: str, payload: GstReturnTransitionRequest,
        ctx: TenantContext = Depends(require_roles(*_REVIEW)), db: Session = Depends(get_db)):
    return service.transition(db, company_id=ctx.company_id, user_id=ctx.user.id,
        role=ctx.role, preparation_id=preparation_id,
        action=payload.action, comments=payload.comments)


@router.post("/preparations/{preparation_id}/issues/acknowledge")
def acknowledge_issue(preparation_id: str, payload: GstReturnIssueResolutionRequest,
        ctx: TenantContext = Depends(require_roles(*_REVIEW)), db: Session = Depends(get_db)):
    return service.resolve_issue(db, company_id=ctx.company_id, user_id=ctx.user.id,
        role=ctx.role, preparation_id=preparation_id, issue_index=payload.issue_index,
        comments=payload.comments)
