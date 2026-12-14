"""Authenticated company-scoped GSTR-2B import, matching, and ITC review routes."""

from fastapi import APIRouter, Depends, File, Query, UploadFile, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import TenantContext, get_tenant_context, require_roles
from app.core.exceptions import ValidationError
from app.models.membership import UserRole
from app.schemas.gst_reconciliation import GstMatchDecision, ItcDecision
from app.services import gst_reconciliation as gst

router = APIRouter()
_REVIEW = (UserRole.OWNER, UserRole.ACCOUNTANT, UserRole.CA_REVIEWER)


@router.post("/imports/preview", status_code=status.HTTP_201_CREATED)
async def preview_import(return_period: str = Query(pattern=r"^20\d{4}$"),
                         file: UploadFile = File(...),
                         ctx: TenantContext = Depends(require_roles(*_REVIEW)),
                         db: Session = Depends(get_db)):
    content = await file.read(gst.MAX_IMPORT_BYTES + 1)
    await file.close()
    if len(content) > gst.MAX_IMPORT_BYTES:
        raise ValidationError("Import file exceeds the 10 MiB size limit.")
    return gst.preview_import(db, company_id=ctx.company_id, user_id=ctx.user.id,
        filename=file.filename or "gstr2b.csv", return_period=return_period, content=content)


@router.get("/imports")
def list_imports(offset: int = Query(default=0, ge=0), limit: int = Query(default=50, ge=1, le=100),
                 ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    return gst.list_imports(db, ctx.company_id, offset=offset, limit=limit)


@router.get("/imports/{batch_id}")
def get_import(batch_id: str, ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    batch = gst.get_import(db, ctx.company_id, batch_id)
    return gst.import_out(batch)


@router.post("/imports/{batch_id}/confirm")
def confirm_import(batch_id: str, ctx: TenantContext = Depends(require_roles(*_REVIEW)),
                   db: Session = Depends(get_db)):
    return gst.confirm_import(db, company_id=ctx.company_id, user_id=ctx.user.id, batch_id=batch_id)


@router.get("/records")
def records(return_period: str = Query(pattern=r"^20\d{4}$"), offset: int = Query(default=0, ge=0),
            limit: int = Query(default=100, ge=1, le=500), ctx: TenantContext = Depends(get_tenant_context),
            db: Session = Depends(get_db)):
    return gst.list_records(db, ctx.company_id, return_period, offset=offset, limit=limit)


@router.get("/book-invoices")
def book_invoices(return_period: str = Query(pattern=r"^20\d{4}$"),
                  ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    return gst.book_invoices(db, ctx.company_id, return_period)


@router.post("/reconcile")
def run_reconciliation(return_period: str = Query(pattern=r"^20\d{4}$"),
                       ctx: TenantContext = Depends(require_roles(*_REVIEW)), db: Session = Depends(get_db)):
    return gst.run_reconciliation(db, company_id=ctx.company_id, user_id=ctx.user.id, return_period=return_period)


@router.get("/reconciliations")
def reconciliation_summary(return_period: str = Query(pattern=r"^20\d{4}$"),
                           status_filter: str | None = Query(default=None, alias="status",
                             pattern="^(MATCHED|MATCHED_WITH_TOLERANCE|VALUE_MISMATCH|TAX_MISMATCH|INVOICE_DETAILS_MISMATCH|MISSING_IN_GSTR2B|MISSING_IN_BOOKS|POSSIBLE_DUPLICATE|AMBIGUOUS_MATCH|NEEDS_REVIEW)$"),
                           offset: int = Query(default=0, ge=0), limit: int = Query(default=100, ge=1, le=500),
                           ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    return gst.reconciliation_summary(db, ctx.company_id, return_period,
        status=status_filter, offset=offset, limit=limit)


@router.get("/reconciliations/{reconciliation_id}")
def reconciliation_detail(reconciliation_id: str, ctx: TenantContext = Depends(get_tenant_context),
                          db: Session = Depends(get_db)):
    return gst.get_reconciliation(db, ctx.company_id, reconciliation_id)


@router.post("/reconciliations/{reconciliation_id}/match-decision")
def match_decision(reconciliation_id: str, payload: GstMatchDecision,
                   ctx: TenantContext = Depends(require_roles(*_REVIEW)), db: Session = Depends(get_db)):
    result = gst.decide_match(db, company_id=ctx.company_id, user_id=ctx.user.id,
        reconciliation_id=reconciliation_id, action=payload.action, invoice_id=payload.invoice_id, reason=payload.reason)
    if payload.invoice_id:
        from app.services.accounting_workflows import record_human_action
        record_human_action(db, company_id=ctx.company_id, invoice_id=payload.invoice_id, actor_id=ctx.user.id, action="GST_MATCH_DECISION")
    return result


@router.post("/reconciliations/{reconciliation_id}/itc-decision")
def itc_decision(reconciliation_id: str, payload: ItcDecision,
                 ctx: TenantContext = Depends(require_roles(*_REVIEW)), db: Session = Depends(get_db)):
    result = gst.decide_itc(db, company_id=ctx.company_id, user_id=ctx.user.id,
        reconciliation_id=reconciliation_id, eligibility=payload.eligibility,
        eligible_amount=payload.eligible_amount, reason=payload.reason)
    from app.models.gst_reconciliation import GstReconciliation
    reconciliation = db.execute(select(GstReconciliation).where(GstReconciliation.company_id == ctx.company_id,
                                                                  GstReconciliation.id == reconciliation_id)).scalar_one_or_none()
    if reconciliation and reconciliation.invoice_id:
        from app.services.accounting_workflows import record_human_action
        record_human_action(db, company_id=ctx.company_id, invoice_id=reconciliation.invoice_id,
                            actor_id=ctx.user.id, action="GST_ITC_DECISION")
    return result


@router.get("/reconciliations/{reconciliation_id}/history")
def reconciliation_history(reconciliation_id: str, ctx: TenantContext = Depends(get_tenant_context),
                           db: Session = Depends(get_db)):
    return {"items": gst.history(db, ctx.company_id, reconciliation_id)}


@router.get("/itc-summary")
def itc_summary(return_period: str = Query(pattern=r"^20\d{4}$"),
                ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    return gst.itc_summary(db, ctx.company_id, return_period)
