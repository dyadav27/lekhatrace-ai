"""Authenticated, tenant-scoped read-only financial reporting endpoints."""

from datetime import date

from fastapi import APIRouter, Depends, Query
from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.config import settings
from app.core.dependencies import TenantContext, get_tenant_context, require_roles
from app.core.exceptions import NotFoundError
from app.models.account import Account
from app.models.invoice import Invoice
from app.models.journal import JournalEntry, JournalLine, JournalStatus
from app.models.membership import UserRole
from app.models.voucher import Voucher, VoucherStatus
from app.schemas.financial_reporting import AssistantQuestion
from app.services import financial_reporting as reports

router = APIRouter()
_REPORT_ROLES = (UserRole.OWNER, UserRole.ACCOUNTANT, UserRole.CA_REVIEWER)


@router.get("/metadata")
def metadata(ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    result = reports.reporting_metadata(db, ctx.company_id)
    result["accounts"] = [{"id": a.id, "code": a.code, "name": a.name, "account_type": a.account_type,
                           "sub_type": a.sub_type, "normal_balance": a.normal_balance}
        for a in db.execute(select(Account).where(Account.company_id == ctx.company_id,
            Account.is_active.is_(True)).order_by(Account.code)).scalars()]
    result["ai_mode"] = settings.effective_ai_mode
    result["ai_interpretation_available"] = result["ai_mode"] == "gemini" and bool(settings.gemini_api_key.strip())
    return result


@router.get("/trial-balance")
def trial_balance(start_date: date, end_date: date, ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    return reports.trial_balance(db, ctx.company_id, start_date=start_date, end_date=end_date)


@router.get("/profit-and-loss")
def profit_and_loss(start_date: date, end_date: date, account_id: str | None = None,
                    compare_previous: bool = False, ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    return reports.profit_and_loss(db, ctx.company_id, start_date=start_date, end_date=end_date,
        account_id=account_id, compare_previous=compare_previous)


@router.get("/balance-sheet")
def balance_sheet(as_of_date: date, ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    return reports.balance_sheet(db, ctx.company_id, as_of_date=as_of_date)


@router.get("/general-ledger")
def general_ledger(account_id: str, start_date: date, end_date: date,
                   offset: int = Query(default=0, ge=0), limit: int = Query(default=100, ge=1, le=500),
                   ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    return reports.general_ledger(db, ctx.company_id, account_id=account_id,
        start_date=start_date, end_date=end_date, offset=offset, limit=limit)


@router.get("/cash-bank-summary")
def cash_bank_summary(start_date: date, end_date: date,
                      ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    return reports.cash_bank_summary(db, ctx.company_id, start_date=start_date, end_date=end_date)


@router.post("/assistant")
def assistant(payload: AssistantQuestion, ctx: TenantContext = Depends(require_roles(*_REPORT_ROLES)),
              db: Session = Depends(get_db)):
    return reports.accounting_assistant(db, ctx.company_id, question=payload.question,
        explain_with_ai=payload.explain_with_ai)


@router.get("/journal-entries/{entry_id}")
def journal_entry_detail(entry_id: str, ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    entry = db.execute(select(JournalEntry).where(JournalEntry.company_id == ctx.company_id,
        JournalEntry.id == entry_id, JournalEntry.status == JournalStatus.POSTED.value)).scalar_one_or_none()
    if entry is None:
        raise NotFoundError("Posted journal entry not found.")
    voucher = db.execute(select(Voucher).where(Voucher.company_id == ctx.company_id,
        Voucher.id == entry.voucher_id)).scalar_one_or_none() if entry.voucher_id else None
    if voucher and voucher.status in {VoucherStatus.PROPOSED.value, VoucherStatus.REJECTED.value}:
        raise NotFoundError("Posted journal entry not found.")
    invoice_id = entry.invoice_id or (voucher.invoice_id if voucher else None)
    invoice = db.execute(select(Invoice).where(Invoice.company_id == ctx.company_id,
        Invoice.id == invoice_id)).scalar_one_or_none() if invoice_id else None
    lines = db.execute(select(JournalLine, Account).join(Account,
        and_(Account.company_id == JournalLine.company_id, Account.id == JournalLine.account_id)).where(
            JournalLine.company_id == ctx.company_id, JournalLine.journal_entry_id == entry.id).order_by(JournalLine.id)).all()
    return {"id": entry.id, "entry_number": entry.entry_number, "posting_date": entry.posting_date,
        "narration": entry.narration, "status": entry.status, "is_reversal": entry.is_reversal,
        "reverses_entry_id": entry.reverses_entry_id, "reversal_reason": entry.reversal_reason,
        "invoice_id": invoice.id if invoice else None, "document_id": invoice.document_id if invoice else None,
        "voucher_id": voucher.id if voucher else None, "voucher_number": voucher.voucher_number if voucher else None,
        "lines": [{"id": line.id, "account_id": account.id, "account_code": account.code,
            "account_name": account.name, "description": line.description,
            "debit": str(line.debit_amount), "credit": str(line.credit_amount)} for line, account in lines]}
