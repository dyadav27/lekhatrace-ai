"""Company-scoped accounting proposal, draft voucher, and approval endpoints."""

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import TenantContext, get_tenant_context, require_roles
from app.core.exceptions import NotFoundError
from app.models.membership import UserRole
from app.models.invoice import Invoice
from app.models.voucher import Voucher
from app.schemas.accounting import DraftVoucherCreate, InvoiceLineClassificationDecision, VoucherDecisionRequest
from app.services.accounting_classification import classify_invoice_lines, decide_classification
from app.services.accounting_intelligence import (
    create_draft_voucher, decide_voucher, get_accounting_proposal, voucher_out,
)

router = APIRouter()
_DRAFT_ROLES = (UserRole.OWNER, UserRole.ACCOUNTANT, UserRole.CA_REVIEWER)
_APPROVAL_ROLES = (UserRole.OWNER, UserRole.CA_REVIEWER)


@router.get("/documents/{document_id}/proposal")
def document_accounting_proposal(
    document_id: str,
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    invoice = db.execute(select(Invoice).where(
        Invoice.company_id == ctx.company_id, Invoice.document_id == document_id,
    )).scalar_one_or_none()
    if invoice is None:
        raise NotFoundError("Reviewed invoice not found.")
    return get_accounting_proposal(db, ctx.company_id, invoice.id)


@router.get("/invoices/{invoice_id}/proposal")
def invoice_accounting_proposal(
    invoice_id: str,
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    """Return deterministic vendor, account, and GST suggestions for a reviewed invoice."""
    return get_accounting_proposal(db, ctx.company_id, invoice_id)


@router.post("/invoices/{invoice_id}/classifications/recommend")
def recommend_invoice_line_accounts(
    invoice_id: str,
    ctx: TenantContext = Depends(require_roles(*_DRAFT_ROLES)),
    db: Session = Depends(get_db),
):
    """Generate evidence-checked proposals for reviewed invoice lines; no accounting approval occurs."""
    return {"items": classify_invoice_lines(db, company_id=ctx.company_id, invoice_id=invoice_id)}


@router.post("/invoices/{invoice_id}/lines/{line_id}/classification-decision")
def decide_invoice_line_classification(
    invoice_id: str,
    line_id: str,
    payload: InvoiceLineClassificationDecision,
    ctx: TenantContext = Depends(require_roles(*_DRAFT_ROLES)),
    db: Session = Depends(get_db),
):
    """Persist an auditable human decision on one tenant-owned invoice line."""
    result = decide_classification(db, company_id=ctx.company_id, invoice_id=invoice_id, line_id=line_id,
                                   user_id=ctx.user.id, decision=payload.decision, account_id=payload.account_id)
    from app.services.accounting_workflows import record_human_action
    record_human_action(db, company_id=ctx.company_id, invoice_id=invoice_id, actor_id=ctx.user.id, action="CLASSIFICATION_DECISION")
    return result


@router.post("/invoices/{invoice_id}/draft", status_code=status.HTTP_201_CREATED)
def generate_draft_voucher(
    invoice_id: str,
    payload: DraftVoucherCreate,
    ctx: TenantContext = Depends(require_roles(*_DRAFT_ROLES)),
    db: Session = Depends(get_db),
):
    """Generate one balanced purchase voucher draft. This endpoint never posts to the ledger."""
    voucher = create_draft_voucher(
        db, company_id=ctx.company_id, invoice_id=invoice_id, user_id=ctx.user.id,
        vendor_id=payload.vendor_id, account_mappings=payload.account_mappings,
        gst_treatment=payload.gst_treatment,
    )
    from app.services.accounting_workflows import advance_workflow
    from app.models.accounting_workflow import AccountingWorkflow
    workflow = db.execute(select(AccountingWorkflow).where(AccountingWorkflow.company_id == ctx.company_id,
                                                             AccountingWorkflow.invoice_id == invoice_id)).scalar_one_or_none()
    if workflow is not None:
        advance_workflow(db, company_id=ctx.company_id, workflow_id=workflow.id, actor_id=ctx.user.id)
    return voucher_out(db, voucher)


@router.get("/vouchers")
def list_vouchers(
    voucher_status: str | None = Query(default=None, alias="status", pattern="^(PROPOSED|APPROVED|REJECTED|POSTED|REVERSED)$"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    query = select(Voucher).where(Voucher.company_id == ctx.company_id)
    if voucher_status:
        query = query.where(Voucher.status == voucher_status)
    rows = db.execute(query.order_by(Voucher.created_at.desc(), Voucher.id).limit(limit).offset(offset)).scalars().all()
    return {"items": [voucher_out(db, row) for row in rows], "limit": limit, "offset": offset}


@router.get("/vouchers/{voucher_id}")
def get_voucher(
    voucher_id: str,
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
):
    voucher = db.execute(select(Voucher).where(
        Voucher.id == voucher_id, Voucher.company_id == ctx.company_id,
    )).scalar_one_or_none()
    if voucher is None:
        raise NotFoundError("Voucher not found.")
    return voucher_out(db, voucher)


@router.post("/vouchers/{voucher_id}/decision")
def decide_draft_voucher(
    voucher_id: str,
    payload: VoucherDecisionRequest,
    ctx: TenantContext = Depends(require_roles(*_APPROVAL_ROLES)),
    db: Session = Depends(get_db),
):
    voucher = decide_voucher(
        db, company_id=ctx.company_id, voucher_id=voucher_id,
        user_id=ctx.user.id, decision=payload.decision, comments=payload.comments,
    )
    if voucher.invoice_id:
        from app.services.accounting_workflows import record_human_action
        record_human_action(db, company_id=ctx.company_id, invoice_id=voucher.invoice_id,
                            actor_id=ctx.user.id, action=f"VOUCHER_{payload.decision.upper()}")
    return voucher_out(db, voucher)
