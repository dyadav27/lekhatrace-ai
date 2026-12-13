"""Tenant-scoped financial finding scans and human investigations."""

from datetime import date

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.core.database import get_db
from app.core.dependencies import TenantContext, get_tenant_context, require_roles
from app.core.exceptions import ValidationError
from app.models.financial_intelligence import ExceptionFinding, FinancialIntelligenceScan
from app.models.membership import CompanyMembership, UserRole
from app.schemas.financial_intelligence import FindingAction
from app.services import financial_intelligence as intelligence

router = APIRouter()
_REVIEW_ROLES = (UserRole.OWNER, UserRole.ACCOUNTANT, UserRole.CA_REVIEWER)
_AI_ROLES = (UserRole.OWNER, UserRole.CA_REVIEWER)


@router.get("/members")
def list_members(ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    rows = db.execute(select(CompanyMembership).options(joinedload(CompanyMembership.user)).where(
        CompanyMembership.company_id == ctx.company_id).order_by(CompanyMembership.created_at)).scalars().all()
    return {"items": [{"user_id": row.user_id, "full_name": row.user.full_name, "email": row.user.email,
                       "role": row.role} for row in rows if row.user.is_active]}


@router.post("/scans", status_code=status.HTTP_201_CREATED)
def start_scan(ctx: TenantContext = Depends(require_roles(*_REVIEW_ROLES)), db: Session = Depends(get_db)):
    return intelligence.run_scan(db, company_id=ctx.company_id, user_id=ctx.user.id)


@router.get("/scans")
def scan_history(offset: int = Query(default=0, ge=0), limit: int = Query(default=50, ge=1, le=100),
                 ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    rows = db.execute(select(FinancialIntelligenceScan).where(
        FinancialIntelligenceScan.company_id == ctx.company_id
    ).order_by(FinancialIntelligenceScan.started_at.desc()).offset(offset).limit(limit)).scalars().all()
    return {"items": [intelligence.scan_out(row) for row in rows]}


@router.get("/scans/{scan_id}")
def get_scan(scan_id: str, ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    return intelligence.get_scan(db, ctx.company_id, scan_id)


@router.get("/findings")
def list_findings(status_filter: str | None = Query(default=None, alias="status", pattern="^(OPEN|INVESTIGATING|RESOLVED|DISMISSED)$"),
                  severity: str | None = Query(default=None, pattern="^(INFORMATIONAL|LOW|MEDIUM|HIGH|CRITICAL)$"),
                  exception_type: str | None = None, start_date: date | None = None, end_date: date | None = None,
                  account_id: str | None = None,
                  offset: int = Query(default=0, ge=0), limit: int = Query(default=100, ge=1, le=200),
                  ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    if start_date and end_date and end_date < start_date:
        raise ValidationError("End date must be on or before the end date.")
    return intelligence.list_findings(db, ctx.company_id, status=status_filter, severity=severity,
        exception_type=exception_type, start_date=start_date, end_date=end_date, account_id=account_id,
        limit=limit, offset=offset)


@router.get("/findings/{finding_id}")
def get_finding(finding_id: str, ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    return intelligence.get_finding(db, ctx.company_id, finding_id)


@router.post("/findings/{finding_id}/explanation")
def explain_finding(finding_id: str, ctx: TenantContext = Depends(require_roles(*_AI_ROLES)), db: Session = Depends(get_db)):
    """Explicitly request an AI explanation of an existing deterministic finding."""
    return intelligence.explain_finding(db, company_id=ctx.company_id, finding_id=finding_id,
        user_id=ctx.user.id)


@router.post("/findings/{finding_id}/actions")
def finding_action(finding_id: str, payload: FindingAction,
                   ctx: TenantContext = Depends(require_roles(*_REVIEW_ROLES)), db: Session = Depends(get_db)):
    return intelligence.investigate(db, company_id=ctx.company_id, user_id=ctx.user.id,
        finding_id=finding_id, action=payload.action, explanation=payload.explanation,
        assigned_user_id=payload.assigned_user_id)


@router.get("/findings/{finding_id}/history")
def finding_history(finding_id: str, ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    return {"items": intelligence.get_finding(db, ctx.company_id, finding_id)["history"]}
