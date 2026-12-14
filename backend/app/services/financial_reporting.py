"""Read-only financial statements computed from authoritative posted journal lines."""

from calendar import monthrange
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import logging
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.decimal_utils import money_str
from app.core.exceptions import NotFoundError, ValidationError
from app.models.account import Account
from app.models.banking import BankAccount, BankReconciliation, BankStatementImportBatch, BankTransaction
from app.models.company import Company
from app.models.invoice import Invoice
from app.models.journal import JournalEntry, JournalLine, JournalStatus
from app.models.voucher import Voucher, VoucherStatus
from app.schemas.financial_reporting import InterpretedReportRequest
from app.services.invoice_processing import _gemini_generate_structured

logger = logging.getLogger(__name__)
ZERO = Decimal("0.00")
_ELIGIBLE_LINKED_VOUCHER_STATUSES = (VoucherStatus.APPROVED.value, VoucherStatus.POSTED.value, VoucherStatus.REVERSED.value)


def _money(value: Decimal) -> str:
    return money_str(value)


def _period(start_date: date, end_date: date) -> None:
    if end_date < start_date:
        raise ValidationError("End date must be on or after start date.")


def _company(db: Session, company_id: str) -> Company:
    company = db.execute(select(Company).where(Company.id == company_id, Company.is_active.is_(True))).scalar_one_or_none()
    if company is None:
        raise NotFoundError("Company not found.")
    return company


def _period_date(company: Company) -> int:
    month = company.fiscal_year_start
    if not 1 <= month <= 12:
        raise ValidationError("Company fiscal-year start month is invalid; reporting period cannot be inferred.")
    return month


def _fiscal_year(start_month: int, as_of: date) -> tuple[date, date]:
    year = as_of.year if as_of.month >= start_month else as_of.year - 1
    start = date(year, start_month, 1)
    end_year = year + 1 if start_month != 1 else year
    end_month = start_month - 1 if start_month != 1 else 12
    return start, date(end_year, end_month, monthrange(end_year, end_month)[1])


def reporting_metadata(db: Session, company_id: str, *, today: date | None = None) -> dict[str, Any]:
    company = _company(db, company_id)
    today = today or date.today()
    fy_start_month = _period_date(company)
    fy_start, fy_end = _fiscal_year(fy_start_month, today)
    fiscal_offset = (today.month - fy_start_month) % 12
    quarter_start_month = ((fy_start_month - 1 + (fiscal_offset // 3) * 3) % 12) + 1
    q_year = today.year if quarter_start_month <= today.month else today.year - 1
    q_start = date(q_year, quarter_start_month, 1)
    q_end_month_index = quarter_start_month - 1 + 2
    q_end_year = q_year + q_end_month_index // 12
    q_end_month = q_end_month_index % 12 + 1
    q_end = date(q_end_year, q_end_month, monthrange(q_end_year, q_end_month)[1])
    month_start = date(today.year, today.month, 1)
    return {"company": {"id": company.id, "name": company.name, "fiscal_year_start_month": fy_start_month},
            "today": today.isoformat(), "periods": {
                "current_month": {"start_date": month_start.isoformat(), "end_date": today.isoformat()},
                "current_fiscal_quarter": {"start_date": q_start.isoformat(), "end_date": min(q_end, today).isoformat()},
                "current_fiscal_year": {"start_date": fy_start.isoformat(), "end_date": min(fy_end, today).isoformat()}},
            "foundations": {"opening_balance_model": False, "retained_earnings_close": False,
                "contra_account_flag": False, "income_expense_categories": "Account type, normal balance, and configured sub_type"},
            "warnings": ["No separate opening-balance model exists. Opening figures are derived only from posted journal history.",
                         "No retained-earnings closing workflow exists. Balance Sheet reports posted equity accounts and does not automatically carry profit or loss into equity.",
                         "COGS and contra-account categories are not modeled as dedicated flags; no account is classified by name."]}


def _posted_lines(db: Session, company_id: str, *, start_date: date | None = None,
                  end_date: date | None = None, account_id: str | None = None):
    query = (select(JournalEntry, JournalLine, Account, Voucher)
        .join(JournalLine, and_(JournalLine.company_id == JournalEntry.company_id,
                               JournalLine.journal_entry_id == JournalEntry.id))
        .join(Account, and_(Account.company_id == JournalLine.company_id,
                            Account.id == JournalLine.account_id))
        .outerjoin(Voucher, and_(Voucher.company_id == JournalEntry.company_id,
                                 Voucher.id == JournalEntry.voucher_id))
        .where(JournalEntry.company_id == company_id,
               JournalEntry.status == JournalStatus.POSTED.value,
               or_(JournalEntry.voucher_id.is_(None), Voucher.status.in_(_ELIGIBLE_LINKED_VOUCHER_STATUSES))))
    if start_date is not None:
        query = query.where(JournalEntry.posting_date >= start_date)
    if end_date is not None:
        query = query.where(JournalEntry.posting_date <= end_date)
    if account_id is not None:
        query = query.where(Account.id == account_id)
    return db.execute(query.order_by(JournalEntry.posting_date, JournalEntry.entry_number,
        JournalEntry.id, JournalLine.id)).all()


def _ineligible_posted_vouchers(db: Session, company_id: str) -> int:
    return len(db.execute(select(JournalEntry.id).join(Voucher,
        and_(Voucher.company_id == JournalEntry.company_id, Voucher.id == JournalEntry.voucher_id)).where(
            JournalEntry.company_id == company_id, JournalEntry.status == JournalStatus.POSTED.value,
            Voucher.status.in_([VoucherStatus.PROPOSED.value, VoucherStatus.REJECTED.value]))).all())


def _account_map(db: Session, company_id: str) -> dict[str, Account]:
    return {account.id: account for account in db.execute(select(Account).where(
        Account.company_id == company_id).order_by(Account.code)).scalars().all()}


def _signed_period(lines: list[tuple[JournalEntry, JournalLine, Account, Voucher | None]], *,
                   start_date: date | None = None, end_date: date | None = None) -> dict[str, dict[str, Decimal]]:
    totals: dict[str, dict[str, Decimal]] = {}
    for entry, line, account, _voucher in lines:
        if start_date is not None and entry.posting_date < start_date:
            continue
        if end_date is not None and entry.posting_date > end_date:
            continue
        item = totals.setdefault(account.id, {"debit": ZERO, "credit": ZERO})
        item["debit"] += Decimal(line.debit_amount or ZERO)
        item["credit"] += Decimal(line.credit_amount or ZERO)
    return totals


def _normal_balance(account: Account, debit: Decimal, credit: Decimal) -> Decimal:
    return debit - credit if account.normal_balance == "DEBIT" else credit - debit


def _account_row(account: Account, debit: Decimal, credit: Decimal) -> dict[str, Any]:
    signed = debit - credit
    return {"account_id": account.id, "account_code": account.code, "account_name": account.name,
        "account_type": account.account_type, "sub_type": account.sub_type,
        "normal_balance": account.normal_balance, "is_active": account.is_active,
        "debit_balance": _money(max(signed, ZERO)), "credit_balance": _money(max(-signed, ZERO)),
        "normal_balance_amount": _money(_normal_balance(account, debit, credit))}


def trial_balance(db: Session, company_id: str, *, start_date: date, end_date: date) -> dict[str, Any]:
    _period(start_date, end_date)
    _company(db, company_id)
    rows = _posted_lines(db, company_id, end_date=end_date)
    accounts = _account_map(db, company_id)
    opening = _signed_period(rows, end_date=start_date - timedelta(days=1))
    movement = _signed_period(rows, start_date=start_date, end_date=end_date)
    relevant_ids = set(opening) | set(movement)
    output = []
    opening_debits = opening_credits = period_debits = period_credits = closing_debits = closing_credits = ZERO
    for account_id in sorted(relevant_ids, key=lambda key: accounts[key].code):
        account = accounts[account_id]
        opened = opening.get(account_id, {"debit": ZERO, "credit": ZERO})
        moved = movement.get(account_id, {"debit": ZERO, "credit": ZERO})
        opening_signed = opened["debit"] - opened["credit"]
        closing_signed = opening_signed + moved["debit"] - moved["credit"]
        row = {"account_id": account.id, "account_code": account.code, "account_name": account.name,
            "account_type": account.account_type, "sub_type": account.sub_type,
            "normal_balance": account.normal_balance, "is_active": account.is_active,
            "opening_debit": _money(max(opening_signed, ZERO)), "opening_credit": _money(max(-opening_signed, ZERO)),
            "period_debit": _money(moved["debit"]), "period_credit": _money(moved["credit"]),
            "closing_debit": _money(max(closing_signed, ZERO)), "closing_credit": _money(max(-closing_signed, ZERO)),
            "general_ledger_url": f"/reports/general-ledger?account_id={account.id}&start_date={start_date.isoformat()}&end_date={end_date.isoformat()}"}
        output.append(row)
        opening_debits += max(opening_signed, ZERO); opening_credits += max(-opening_signed, ZERO)
        period_debits += moved["debit"]; period_credits += moved["credit"]
        closing_debits += max(closing_signed, ZERO); closing_credits += max(-closing_signed, ZERO)
    warnings = ["Opening balances are derived from all earlier posted journal history; no separate opening-balance snapshot exists."]
    if _ineligible_posted_vouchers(db, company_id):
        warnings.append("Some posted journal entries link to proposed or rejected vouchers and were excluded.")
    difference = period_debits - period_credits
    if difference != ZERO:
        warnings.append("Posted period journal movements do not balance; inspect journal source records.")
    return {"report_type": "TRIAL_BALANCE", "company_id": company_id,
        "period": {"start_date": start_date.isoformat(), "end_date": end_date.isoformat()},
        "generated_at": datetime.now(timezone.utc), "rows": output,
        "totals": {"opening_debit": _money(opening_debits), "opening_credit": _money(opening_credits),
            "period_debit": _money(period_debits), "period_credit": _money(period_credits),
            "closing_debit": _money(closing_debits), "closing_credit": _money(closing_credits),
            "difference": _money(difference)}, "balanced": difference == ZERO,
        "warnings": warnings, "source_record_count": len(rows)}


def _pnl_period(db: Session, company_id: str, start_date: date, end_date: date,
                account_id: str | None = None) -> dict[str, Any]:
    lines = _posted_lines(db, company_id, start_date=start_date, end_date=end_date, account_id=account_id)
    totals = _signed_period(lines, start_date=start_date, end_date=end_date)
    accounts = _account_map(db, company_id)
    categories = {"revenue": ZERO, "other_income": ZERO, "direct_expenses": ZERO,
                  "operating_expenses": ZERO, "other_expenses": ZERO, "unclassified_income": ZERO,
                  "unclassified_expenses": ZERO}
    rows = []
    warnings: list[str] = []
    for account_id in sorted(totals, key=lambda key: accounts[key].code):
        account = accounts[account_id]
        movement = totals[account_id]
        normal_amount = _normal_balance(account, movement["debit"], movement["credit"])
        category = (account.sub_type or "").strip().upper()
        if account.account_type == "INCOME":
            amount = normal_amount if account.normal_balance == "CREDIT" else -normal_amount
            category_key = "revenue" if category == "OPERATING_INCOME" else "other_income" if category == "OTHER_INCOME" else "unclassified_income"
            if category_key == "unclassified_income":
                warnings.append(f"Income account {account.code} has no recognized reporting sub_type; it is shown as unclassified income.")
        elif account.account_type == "EXPENSE":
            amount = normal_amount if account.normal_balance == "DEBIT" else -normal_amount
            category_key = {"DIRECT_EXPENSE": "direct_expenses", "OPERATING_EXPENSE": "operating_expenses",
                            "OTHER_EXPENSE": "other_expenses"}.get(category, "unclassified_expenses")
            if category_key == "unclassified_expenses":
                warnings.append(f"Expense account {account.code} has no recognized reporting sub_type; it is shown as unclassified expense.")
        else:
            continue
        categories[category_key] += amount
        rows.append({"account_id": account.id, "account_code": account.code, "account_name": account.name,
            "account_type": account.account_type, "sub_type": account.sub_type,
            "period_debit": _money(movement["debit"]), "period_credit": _money(movement["credit"]),
            "amount": _money(amount), "general_ledger_url": f"/reports/general-ledger?account_id={account.id}&start_date={start_date.isoformat()}&end_date={end_date.isoformat()}"})
    income = categories["revenue"] + categories["other_income"] + categories["unclassified_income"]
    expenses = sum((categories[key] for key in ("direct_expenses", "operating_expenses", "other_expenses", "unclassified_expenses")), ZERO)
    return {"categories": categories, "rows": rows, "income": income, "expenses": expenses,
            "net_profit_or_loss": income - expenses, "warnings": sorted(set(warnings)),
            "source_record_count": len(lines)}


def profit_and_loss(db: Session, company_id: str, *, start_date: date, end_date: date,
                    account_id: str | None = None, compare_previous: bool = False) -> dict[str, Any]:
    _period(start_date, end_date)
    _company(db, company_id)
    account = None
    if account_id:
        account = db.execute(select(Account).where(Account.company_id == company_id, Account.id == account_id)).scalar_one_or_none()
        if account is None:
            raise NotFoundError("Ledger account not found.")
        if account.account_type not in {"INCOME", "EXPENSE"}:
            raise ValidationError("Profit and Loss account filter must be an income or expense account.")
    current = _pnl_period(db, company_id, start_date, end_date, account_id)
    previous = None
    previous_period = None
    if compare_previous:
        days = (end_date - start_date).days + 1
        previous_end = start_date - timedelta(days=1)
        previous_start = previous_end - timedelta(days=days - 1)
        prior = _pnl_period(db, company_id, previous_start, previous_end, account_id)
        previous_period = {"start_date": previous_start.isoformat(), "end_date": previous_end.isoformat()}
        prior_has_data = bool(prior["rows"])
        previous = {"revenue": _money(prior["income"]), "expenses": _money(prior["expenses"]),
                    "net_profit_or_loss": _money(prior["net_profit_or_loss"]),
                    "rows": prior["rows"], "warnings": prior["warnings"]} if prior_has_data else None
    if _ineligible_posted_vouchers(db, company_id):
        current["warnings"].append("Some posted journal entries linked to proposed or rejected vouchers were excluded.")
    return {"report_type": "PROFIT_AND_LOSS", "company_id": company_id,
        "period": {"start_date": start_date.isoformat(), "end_date": end_date.isoformat()},
        "generated_at": datetime.now(timezone.utc), "revenue": _money(current["income"]),
        "direct_expenses": _money(current["categories"]["direct_expenses"]),
        "operating_expenses": _money(current["categories"]["operating_expenses"]),
        "other_expenses": _money(current["categories"]["other_expenses"] + current["categories"]["unclassified_expenses"]),
        "other_income": _money(current["categories"]["other_income"] + current["categories"]["unclassified_income"]),
        "expenses": _money(current["expenses"]), "net_profit_or_loss": _money(current["net_profit_or_loss"]),
        "rows": current["rows"], "comparison": previous,
        "comparison_period": previous_period, "warnings": sorted(set(current["warnings"])),
        "source_record_count": current["source_record_count"]}


def balance_sheet(db: Session, company_id: str, *, as_of_date: date) -> dict[str, Any]:
    _company(db, company_id)
    rows = _posted_lines(db, company_id, end_date=as_of_date)
    totals = _signed_period(rows, end_date=as_of_date)
    accounts = _account_map(db, company_id)
    groups: dict[str, list[dict[str, Any]]] = {"assets": [], "liabilities": [], "equity": []}
    sums = {"assets": ZERO, "liabilities": ZERO, "equity": ZERO}
    warnings = ["Balances are cumulative only across posted journal history. No separate opening-balance snapshot exists.",
                "Current and accumulated profit or loss is not automatically closed to retained earnings; no retained-earnings close workflow exists."]
    for account_id in sorted(totals, key=lambda key: accounts[key].code):
        account = accounts[account_id]
        if account.account_type not in {"ASSET", "LIABILITY", "EQUITY"}:
            continue
        movement = totals[account_id]
        debit_net = movement["debit"] - movement["credit"]
        # Asset balances are debit-positive. Liability/equity balances are credit-positive;
        # this makes a debit-normal contra account reduce the parent category naturally.
        category = "assets" if account.account_type == "ASSET" else "liabilities" if account.account_type == "LIABILITY" else "equity"
        amount = debit_net if category == "assets" else -debit_net
        sums[category] += amount
        groups[category].append({"account_id": account.id, "account_code": account.code,
            "account_name": account.name, "account_type": account.account_type,
            "sub_type": account.sub_type, "normal_balance": account.normal_balance,
            "amount": _money(amount), "general_ledger_url": f"/reports/general-ledger?account_id={account.id}&end_date={as_of_date.isoformat()}"})
    difference = sums["assets"] - sums["liabilities"] - sums["equity"]
    if difference != ZERO:
        warnings.append("Assets do not equal recorded liabilities plus recorded equity. No balancing adjustment was added.")
    if _ineligible_posted_vouchers(db, company_id):
        warnings.append("Some posted journal entries linked to proposed or rejected vouchers were excluded.")
    return {"report_type": "BALANCE_SHEET", "company_id": company_id,
        "as_of_date": as_of_date.isoformat(), "generated_at": datetime.now(timezone.utc),
        **groups, "totals": {"assets": _money(sums["assets"]), "liabilities": _money(sums["liabilities"]),
            "equity": _money(sums["equity"]), "difference": _money(difference)},
        "balanced": difference == ZERO, "warnings": warnings, "source_record_count": len(rows)}


def general_ledger(db: Session, company_id: str, *, account_id: str, start_date: date,
                   end_date: date, offset: int = 0, limit: int = 100) -> dict[str, Any]:
    _period(start_date, end_date)
    _company(db, company_id)
    if offset < 0 or limit < 1 or limit > 500:
        raise ValidationError("General Ledger pagination is outside supported limits.")
    account = db.execute(select(Account).where(Account.company_id == company_id,
        Account.id == account_id)).scalar_one_or_none()
    if account is None:
        raise NotFoundError("Ledger account not found.")
    previous = _posted_lines(db, company_id, end_date=start_date - timedelta(days=1), account_id=account_id)
    opening = sum((Decimal(line.debit_amount or ZERO) - Decimal(line.credit_amount or ZERO)
                   for _entry, line, _account, _voucher in previous), ZERO)
    opening_normal = opening if account.normal_balance == "DEBIT" else -opening
    period_rows = _posted_lines(db, company_id, start_date=start_date, end_date=end_date, account_id=account_id)
    total = len(period_rows)
    page_end = min(total, offset + limit)
    running = opening
    page = []
    for idx, (entry, line, _account, voucher) in enumerate(period_rows):
        debit, credit = Decimal(line.debit_amount or ZERO), Decimal(line.credit_amount or ZERO)
        running += debit - credit
        if not offset <= idx < page_end:
            continue
        invoice_id = entry.invoice_id or (voucher.invoice_id if voucher else None)
        invoice = db.execute(select(Invoice).where(Invoice.company_id == company_id,
            Invoice.id == invoice_id)).scalar_one_or_none() if invoice_id else None
        page.append({"journal_line_id": line.id, "journal_entry_id": entry.id,
            "transaction_date": entry.posting_date.isoformat(), "journal_reference": entry.entry_number,
            "description": line.description or entry.narration,
            "debit": _money(debit), "credit": _money(credit),
            "running_balance": _money(running if account.normal_balance == "DEBIT" else -running),
            "normal_balance": account.normal_balance,
            "voucher_id": voucher.id if voucher else None,
            "voucher_number": voucher.voucher_number if voucher else None,
            "invoice_id": invoice.id if invoice else None,
            "invoice_number": invoice.invoice_number if invoice else None,
            "document_id": invoice.document_id if invoice else None,
            "is_reversal": entry.is_reversal, "reverses_entry_id": entry.reverses_entry_id,
            "reversal_reason": entry.reversal_reason,
            "journal_url": f"/api/v1/reports/journal-entries/{entry.id}"})
    period_net = sum((Decimal(line.debit_amount or ZERO) - Decimal(line.credit_amount or ZERO)
                      for _entry, line, _account, _voucher in period_rows), ZERO)
    full_closing_signed = opening + period_net
    full_closing = full_closing_signed if account.normal_balance == "DEBIT" else -full_closing_signed
    return {"report_type": "GENERAL_LEDGER", "company_id": company_id,
        "account": {"account_id": account.id, "code": account.code, "name": account.name,
                    "account_type": account.account_type, "sub_type": account.sub_type,
                    "normal_balance": account.normal_balance},
        "period": {"start_date": start_date.isoformat(), "end_date": end_date.isoformat()},
        "generated_at": datetime.now(timezone.utc), "opening_balance": _money(opening_normal),
        "rows": page, "total": total, "offset": offset, "limit": limit,
        "closing_balance_on_page": _money(page[-1]["running_balance"] if page else opening_normal),
        "full_period_closing_balance": _money(full_closing),
        "warnings": ["Running balances include only posted journal lines; no separate opening-balance snapshot exists."]}


def cash_bank_summary(db: Session, company_id: str, *, start_date: date, end_date: date) -> dict[str, Any]:
    _period(start_date, end_date)
    _company(db, company_id)
    bank_accounts = db.execute(select(BankAccount, Account).join(Account,
        and_(Account.company_id == BankAccount.company_id, Account.id == BankAccount.ledger_account_id))
        .where(BankAccount.company_id == company_id, BankAccount.is_active.is_(True))).all()
    accounts = _account_map(db, company_id)
    output = []
    warnings = ["Book balances are derived from posted journal entries. Imported statement balances are never treated as bank available balances."]
    for bank, account in bank_accounts:
        lines = _posted_lines(db, company_id, end_date=end_date, account_id=account.id)
        opening_values = _signed_period(lines, end_date=start_date - timedelta(days=1)).get(account.id, {"debit": ZERO, "credit": ZERO})
        movement = _signed_period(lines, start_date=start_date, end_date=end_date).get(account.id, {"debit": ZERO, "credit": ZERO})
        opening_book = opening_values["debit"] - opening_values["credit"]
        closing_book = opening_book + movement["debit"] - movement["credit"]
        latest_posted = max((entry.posting_date for entry, _line, _account, _voucher in lines), default=None)
        txn_rows = db.execute(select(BankTransaction, BankStatementImportBatch).join(
            BankStatementImportBatch, and_(BankStatementImportBatch.company_id == BankTransaction.company_id,
                BankStatementImportBatch.id == BankTransaction.batch_id)).where(
                BankTransaction.company_id == company_id, BankTransaction.bank_account_id == bank.id,
                BankStatementImportBatch.status == "IMPORTED", BankTransaction.transaction_date <= end_date)
            .order_by(BankTransaction.transaction_date.desc(), BankTransaction.source_row_number.desc())).all()
        last_statement = next(((txn, batch) for txn, batch in txn_rows if txn.running_balance_paise is not None), None)
        pending = [txn for txn, _batch in txn_rows if start_date <= txn.transaction_date <= end_date and txn.status in {"UNMATCHED", "NEEDS_INVESTIGATION", "DUPLICATE_CANDIDATE"}]
        latest_reconciliation = db.execute(select(BankReconciliation.status).join(
            BankTransaction, and_(BankTransaction.company_id == BankReconciliation.company_id,
                BankTransaction.id == BankReconciliation.transaction_id)).where(
                BankReconciliation.company_id == company_id, BankTransaction.bank_account_id == bank.id,
                BankTransaction.transaction_date <= end_date)
            .order_by(BankReconciliation.updated_at.desc()).limit(1)).scalar_one_or_none()
        output.append({"bank_account_id": bank.id, "bank_account_name": bank.display_name,
            "ledger_account_id": account.id, "ledger_account_code": account.code,
            "ledger_account_name": account.name, "period": {"start_date": start_date.isoformat(), "end_date": end_date.isoformat()},
            "opening_book_balance": _money(opening_book), "receipts": _money(movement["debit"]),
            "payments": _money(movement["credit"]), "closing_book_balance": _money(closing_book),
            "latest_posted_transaction_date": latest_posted.isoformat() if latest_posted else None,
            "unreconciled_transaction_count": len(pending),
            "unreconciled_signed_amount": _money(sum((Decimal(txn.signed_amount_paise) / Decimal(100) for txn in pending), ZERO)),
            "latest_reconciliation_status": latest_reconciliation,
            "imported_statement_running_balance": (_money(Decimal(last_statement[0].running_balance_paise) / Decimal(100)) if last_statement else None),
            "imported_statement_balance_source": ({"bank_transaction_id": last_statement[0].id,
                "date": last_statement[0].transaction_date.isoformat(), "batch_id": last_statement[1].id} if last_statement else None),
            "statement_balance_label": "Last running balance reported in an imported statement; not a bank available balance." if last_statement else None,
            "general_ledger_url": f"/reports/general-ledger?account_id={account.id}&start_date={start_date.isoformat()}&end_date={end_date.isoformat()}"})
    if not bank_accounts:
        warnings.append("No active bank account is linked to a chart-of-accounts ledger. Cash balances cannot be inferred from account names.")
    if not any(a.sub_type and a.sub_type.strip().upper() == "CASH" for a in accounts.values()):
        warnings.append("The chart has no dedicated CASH subtype. Only explicitly linked bank ledgers are summarized.")
    return {"report_type": "CASH_BANK_SUMMARY", "company_id": company_id,
        "period": {"start_date": start_date.isoformat(), "end_date": end_date.isoformat()},
        "generated_at": datetime.now(timezone.utc), "items": output, "warnings": warnings}


def resolve_report_request(db: Session, company_id: str, request: InterpretedReportRequest) -> tuple[dict[str, Any] | None, str | None]:
    """Validate a structured intent and execute it only through deterministic reports."""
    if not request.supported or request.report_type is None:
        return None, request.clarification or "I could not map that question to a supported financial report. Please specify a report and period."
    today = date.today()
    as_of = request.as_of_date
    start_date, end_date = request.start_date, request.end_date
    if request.report_type == "BALANCE_SHEET":
        if request.account_filter:
            return None, "Account filters are not supported for a Balance Sheet request."
        if as_of is None:
            return None, request.clarification or "Please provide the Balance Sheet reporting date."
        return balance_sheet(db, company_id, as_of_date=as_of), None
    if request.report_type == "TRIAL_BALANCE" and as_of is not None and start_date is None and end_date is None:
        company = _company(db, company_id)
        start_date, _fyend = _fiscal_year(_period_date(company), as_of)
        end_date = as_of
    if request.report_type in {"PROFIT_AND_LOSS", "TRIAL_BALANCE", "GENERAL_LEDGER", "CASH_BANK_SUMMARY"}:
        if start_date is None or end_date is None:
            return None, request.clarification or "Please give both a start date and an end date for this report."
        try:
            _period(start_date, end_date)
        except ValidationError:
            return None, "The report end date must be on or after its start date."
    if request.report_type not in {"PROFIT_AND_LOSS", "GENERAL_LEDGER"} and request.account_filter:
        return None, "Account filters are supported only for Profit and Loss or General Ledger reports."
    account_id = None
    if request.account_filter:
        account = db.execute(select(Account).where(Account.company_id == company_id,
            or_(Account.id == request.account_filter, Account.code == request.account_filter))).scalars().all()
        if len(account) != 1:
            return None, "That account is unavailable in the selected company. Choose a company ledger account."
        account_id = account[0].id
    if request.report_type == "PROFIT_AND_LOSS":
        return profit_and_loss(db, company_id, start_date=start_date, end_date=end_date,
            account_id=account_id, compare_previous=request.comparison_period is not None), None
    if request.report_type == "TRIAL_BALANCE":
        return trial_balance(db, company_id, start_date=start_date, end_date=end_date), None
    if request.report_type == "CASH_BANK_SUMMARY":
        return cash_bank_summary(db, company_id, start_date=start_date, end_date=end_date), None
    if request.report_type == "GENERAL_LEDGER":
        if account_id is None:
            return None, "Please specify one ledger account for a General Ledger report."
        return general_ledger(db, company_id, account_id=account_id, start_date=start_date,
            end_date=end_date, limit=100), None
    return None, "This report request is not supported."


def _interpret_question(question: str, fiscal_year_start_month: int) -> InterpretedReportRequest:
    if settings.effective_ai_mode != "gemini" or not settings.gemini_api_key.strip():
        raise RuntimeError("AI_INTERPRETATION_UNAVAILABLE")
    prompt = ("Interpret one natural-language accounting report request. Output JSON exactly matching the schema. "
        "Do not calculate financial amounts or request SQL. Use only these report_type values: TRIAL_BALANCE, "
        "PROFIT_AND_LOSS, BALANCE_SHEET, GENERAL_LEDGER, CASH_BANK_SUMMARY. Never return company ids. "
        "Do not invent dates: if the question does not identify an adequate period/date, set supported=false and "
        "ask one short clarification. For General Ledger require one account code or account id as account_filter. "
        "Only set comparison_period=PREVIOUS_EQUIVALENT when comparison was asked for. grouping may be ACCOUNT or CATEGORY. "
        f"The company fiscal year starts in month {fiscal_year_start_month}. Today's date is {date.today().isoformat()}. "
        "Question: " + question)
    raw = _gemini_generate_structured(prompt, InterpretedReportRequest.model_json_schema())
    return InterpretedReportRequest.model_validate(raw)


def _ai_explanation(report: dict[str, Any]) -> str:
    # Send only summary figures and short warnings, not ledger line-level records.
    summary = {key: value for key, value in report.items() if key not in {"rows", "items", "generated_at"}}
    summary["sample_account_rows"] = report.get("rows", report.get("items", []))[:8]
    prompt = ("Explain this deterministically calculated accounting report to a business owner in concise plain language. "
        "All financial figures in the provided result are authoritative. Do not calculate or introduce any new amount, "
        "balance, period, tax/ITC conclusion, cash availability claim, or balancing adjustment. State existing warnings. "
        "Distinguish bank book balances from statement-reported balances. Return JSON with a single field explanation, "
        "a string of at most 1200 characters. Result: " + str(summary))
    from pydantic import BaseModel, ConfigDict, Field

    class Explanation(BaseModel):
        model_config = ConfigDict(extra="forbid")
        explanation: str = Field(min_length=1, max_length=1200)

    explanation = Explanation.model_validate(
        _gemini_generate_structured(prompt, Explanation.model_json_schema())
    ).explanation
    # Commentary is deliberately kept non-numeric; authoritative values stay in the
    # deterministic report payload so a provider cannot introduce a new figure.
    if any(character.isdigit() for character in explanation):
        raise ValueError("AI commentary included a figure outside the report payload")
    return explanation


def accounting_assistant(db: Session, company_id: str, *, question: str, explain_with_ai: bool = False) -> dict[str, Any]:
    company = _company(db, company_id)
    mode = "GEMINI_INTERPRETATION_PLUS_DETERMINISTIC_CALCULATION"
    try:
        request = _interpret_question(question, _period_date(company))
        request_data = request.model_dump(mode="json")
        report, clarification = resolve_report_request(db, company_id, request)
        if report is None:
            return {"status": "UNSUPPORTED", "mode": "GEMINI_INTERPRETATION", "interpreted_request": request_data,
                    "clarification": clarification, "warnings": [], "report": None, "explanation": None}
        explanation = None
        explanation_source = "DETERMINISTIC"
        if explain_with_ai:
            try:
                explanation = _ai_explanation(report)
                explanation_source = "GEMINI_EXPLANATION_OF_DETERMINISTIC_RESULTS"
            except Exception as exc:
                logger.warning("Gemini report explanation failed (%s)", type(exc).__name__)
                explanation = _deterministic_explanation(report)
                explanation_source = "DETERMINISTIC_FALLBACK"
        else:
            explanation = _deterministic_explanation(report)
        return {"status": "COMPLETED", "mode": mode, "interpreted_request": request_data,
                "report": report, "explanation": explanation, "explanation_source": explanation_source,
                "warnings": report.get("warnings", [])}
    except RuntimeError as exc:
        if str(exc) != "AI_INTERPRETATION_UNAVAILABLE":
            logger.warning("Gemini report request failed (%s)", type(exc).__name__)
        return {"status": "AI_UNAVAILABLE", "mode": "DETERMINISTIC_REPORTS_ONLY",
            "interpreted_request": None, "report": None, "explanation": None,
            "clarification": "Natural-language interpretation is unavailable. Select a report and period in Financial Reports.",
            "warnings": []}
    except Exception as exc:
        logger.warning("Gemini report interpretation failed (%s)", type(exc).__name__)
        return {"status": "AI_UNAVAILABLE", "mode": "DETERMINISTIC_REPORTS_ONLY",
            "interpreted_request": None, "report": None, "explanation": None,
            "clarification": "The question could not be interpreted. Use the deterministic report pages or try a more specific question.",
            "warnings": []}


def _deterministic_explanation(report: dict[str, Any]) -> str:
    if report["report_type"] == "PROFIT_AND_LOSS":
        verb = "net profit" if Decimal(report["net_profit_or_loss"]) >= ZERO else "net loss"
        return f"The report shows {verb} for the selected period based on posted income and expense journal lines. Review the account breakdown and warnings for classification limitations."
    if report["report_type"] == "BALANCE_SHEET":
        return "The Balance Sheet reflects posted asset, liability, and equity accounts through the selected date. Any difference and retained-earnings limitation are shown explicitly; no adjustment was inserted."
    if report["report_type"] == "TRIAL_BALANCE":
        return "The Trial Balance separates earlier posted balances from movements in the selected period. Review the difference and opening-balance warning before relying on completeness."
    if report["report_type"] == "CASH_BANK_SUMMARY":
        return "This summary shows book balances from posted journals and unreconciled imported transactions. A book balance is not a bank available balance."
    return "The General Ledger lists posted journal lines and running balances for the selected company account."
