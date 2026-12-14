"""Tenant-scoped bank account, statement import, and reconciliation endpoints."""

from datetime import date

from fastapi import APIRouter, Depends, File, Query, UploadFile, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import TenantContext, get_tenant_context, require_roles
from app.core.exceptions import ValidationError
from app.models.membership import UserRole
from app.schemas.banking import BankAccountUpsert, BankReconciliationDecision, ColumnMappingUpdate
from app.services import banking

router = APIRouter()
_MANAGE = (UserRole.OWNER, UserRole.ACCOUNTANT)
_IMPORT = (UserRole.OWNER, UserRole.ACCOUNTANT, UserRole.CA_REVIEWER)


@router.get("/accounts")
def list_bank_accounts(ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    return {"items": banking.list_bank_accounts(db, ctx.company_id),
            "ledger_accounts": banking.list_bank_ledger_accounts(db, ctx.company_id)}


@router.post("/accounts", status_code=status.HTTP_201_CREATED)
def create_bank_account(payload: BankAccountUpsert, ctx: TenantContext = Depends(require_roles(*_MANAGE)),
                        db: Session = Depends(get_db)):
    return banking.save_bank_account(db, company_id=ctx.company_id, user_id=ctx.user.id, payload=payload)


@router.put("/accounts/{account_id}")
def update_bank_account(account_id: str, payload: BankAccountUpsert,
                        ctx: TenantContext = Depends(require_roles(*_MANAGE)), db: Session = Depends(get_db)):
    return banking.save_bank_account(db, company_id=ctx.company_id, user_id=ctx.user.id,
                                     account_id=account_id, payload=payload)


@router.post("/accounts/{account_id}/statement-previews", status_code=status.HTTP_201_CREATED)
async def preview_statement(account_id: str, file: UploadFile = File(...),
                            ctx: TenantContext = Depends(require_roles(*_IMPORT)), db: Session = Depends(get_db)):
    if file.content_type not in {"text/csv", "application/csv", "application/vnd.ms-excel", "application/octet-stream"}:
        raise ValidationError("Upload a CSV file with a supported CSV content type.")
    content = await file.read()
    await file.close()
    return banking.preview_statement(db, company_id=ctx.company_id, user_id=ctx.user.id,
                                     bank_account_id=account_id, filename=file.filename or "statement.csv", content=content)


@router.get("/imports")
def list_imports(bank_account_id: str | None = None, ctx: TenantContext = Depends(get_tenant_context),
                 db: Session = Depends(get_db)):
    return {"items": banking.list_batches(db, ctx.company_id, bank_account_id)}


@router.get("/imports/{batch_id}")
def get_import(batch_id: str, ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    return banking.get_batch(db, ctx.company_id, batch_id)


@router.put("/imports/{batch_id}/mapping")
def update_import_mapping(batch_id: str, payload: ColumnMappingUpdate,
                          ctx: TenantContext = Depends(require_roles(*_IMPORT)), db: Session = Depends(get_db)):
    return banking.update_mapping(db, company_id=ctx.company_id, user_id=ctx.user.id,
                                  batch_id=batch_id, mapping=payload.mapping)


@router.post("/imports/{batch_id}/confirm")
def confirm_import(batch_id: str, ctx: TenantContext = Depends(require_roles(*_IMPORT)),
                   db: Session = Depends(get_db)):
    return banking.confirm_import(db, company_id=ctx.company_id, user_id=ctx.user.id, batch_id=batch_id)


@router.get("/intelligence/summary")
def intelligence_summary(bank_account_id: str | None = None, batch_id: str | None = None,
                         transaction_status: str | None = Query(default=None, alias="status",
                           pattern="^(UNMATCHED|RECONCILED|IGNORED|NEEDS_INVESTIGATION|DUPLICATE_CANDIDATE)$"),
                         direction: str | None = Query(default=None, pattern="^(DEBIT|CREDIT)$"),
                         start_date: date | None = None, end_date: date | None = None,
                         ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    if start_date and end_date and end_date < start_date:
        raise ValidationError("End date must be on or after start date.")
    return banking.bank_intelligence_summary(db, ctx.company_id, bank_account_id=bank_account_id,
        batch_id=batch_id, start_date=start_date, end_date=end_date, direction=direction,
        transaction_status=transaction_status)


@router.get("/transactions")
def list_transactions(
    bank_account_id: str | None = None, batch_id: str | None = None,
    transaction_status: str | None = Query(default=None, alias="status",
        pattern="^(UNMATCHED|RECONCILED|IGNORED|NEEDS_INVESTIGATION|DUPLICATE_CANDIDATE)$"),
    direction: str | None = Query(default=None, pattern="^(DEBIT|CREDIT)$"),
    start_date: date | None = None, end_date: date | None = None,
    offset: int = Query(default=0, ge=0), limit: int = Query(default=100, ge=1, le=200),
    ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db),
):
    if start_date and end_date and end_date < start_date:
        raise ValidationError("End date must be on or after start date.")
    return banking.list_transactions(db, ctx.company_id, bank_account_id=bank_account_id, batch_id=batch_id,
                                     transaction_status=transaction_status, direction=direction, start_date=start_date,
                                     end_date=end_date, offset=offset, limit=limit)


@router.get("/transactions/{transaction_id}")
def get_transaction(transaction_id: str, ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    return banking.transaction_detail(db, ctx.company_id, transaction_id)


@router.get("/transactions/{transaction_id}/candidates")
def get_transaction_candidates(transaction_id: str, ctx: TenantContext = Depends(get_tenant_context),
                               db: Session = Depends(get_db)):
    detail = banking.transaction_detail(db, ctx.company_id, transaction_id)
    return {"transaction_id": detail["id"], "matching_outcome": detail["matching_outcome"],
            "candidates": detail["candidates"]}


@router.get("/transactions/{transaction_id}/explanation")
def explain_transaction_match(transaction_id: str, ctx: TenantContext = Depends(get_tenant_context),
                              db: Session = Depends(get_db)):
    detail = banking.transaction_detail(db, ctx.company_id, transaction_id)
    return {"transaction_id": detail["id"], "status": detail["status"],
            "matching_outcome": detail["matching_outcome"],
            "explanation": detail["reconciliation"]["explanation"] if detail["reconciliation"] else None,
            "candidate_explanations": [{"candidate_id": row["id"], "score": row["score"],
                "score_breakdown": row["score_breakdown"], "match_signals": row["match_signals"],
                "explanation": row["explanation"]} for row in detail["candidates"]]}


@router.post("/transactions/{transaction_id}/reconcile")
def run_reconciliation(transaction_id: str, ctx: TenantContext = Depends(require_roles(*_IMPORT)),
                       db: Session = Depends(get_db)):
    return banking.reconcile_transaction(db, company_id=ctx.company_id, transaction_id=transaction_id, user_id=ctx.user.id)


@router.post("/transactions/{transaction_id}/decision")
def decide_reconciliation(transaction_id: str, payload: BankReconciliationDecision,
                          ctx: TenantContext = Depends(require_roles(*_IMPORT)), db: Session = Depends(get_db)):
    return banking.decide_reconciliation(db, company_id=ctx.company_id, transaction_id=transaction_id,
                                         user_id=ctx.user.id, action=payload.action,
                                         candidate_id=payload.candidate_id, explanation=payload.explanation)


@router.get("/transactions/{transaction_id}/history")
def get_reconciliation_history(transaction_id: str, ctx: TenantContext = Depends(get_tenant_context),
                               db: Session = Depends(get_db)):
    return {"items": banking.reconciliation_history(db, ctx.company_id, transaction_id)}
