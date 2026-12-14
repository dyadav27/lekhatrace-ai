from datetime import date
from decimal import Decimal

from app.models.account import Account
from app.models.journal import JournalEntry, JournalLine, JournalStatus
from app.services import financial_reporting as reporting
from conftest import make_company, make_user


def _posted(db, company, debit, credit, *, entry_date=date(2026, 5, 10), number="RPT-1"):
    entry = JournalEntry(company_id=company.id, entry_number=number, posting_date=entry_date,
        narration="Synthetic report fixture", total_debit=Decimal("125.50"), total_credit=Decimal("125.50"),
        status=JournalStatus.DRAFT.value)
    db.add(entry); db.flush()
    db.add_all([JournalLine(company_id=company.id, journal_entry_id=entry.id, account_id=debit.id,
        debit_amount=Decimal("125.50"), credit_amount=Decimal("0.00")),
        JournalLine(company_id=company.id, journal_entry_id=entry.id, account_id=credit.id,
        debit_amount=Decimal("0.00"), credit_amount=Decimal("125.50"))])
    db.flush(); entry.status = JournalStatus.POSTED.value; db.flush()
    return entry


def test_trial_balance_and_pnl_use_posted_decimal_movements(db):
    company = make_company(db, make_user(db, "reports@example.test"))
    cash = db.query(Account).filter_by(company_id=company.id, code="1100").one()
    expense = db.query(Account).filter_by(company_id=company.id, account_type="EXPENSE").first()
    income = Account(company_id=company.id, code="INC-RPT", name="Synthetic income", account_type="INCOME",
        sub_type="OPERATING_INCOME", normal_balance="CREDIT", is_active=True)
    db.add(income); db.flush()
    _posted(db, company, expense, cash, number="RPT-EXP")
    _posted(db, company, cash, income, entry_date=date(2026, 5, 11), number="RPT-INC")
    trial = reporting.trial_balance(db, company.id, start_date=date(2026, 5, 1), end_date=date(2026, 5, 31))
    assert trial["balanced"] is True
    assert trial["totals"]["period_debit"] == "251.00"
    pnl = reporting.profit_and_loss(db, company.id, start_date=date(2026, 5, 1), end_date=date(2026, 5, 31))
    assert pnl["revenue"] == "125.50"
    assert pnl["expenses"] == "125.50"


def test_company_scope_and_ledger_pagination(db):
    user = make_user(db, "ledger@example.test")
    company_a = make_company(db, user, number=4)
    company_b = make_company(db, make_user(db, "ledger-b@example.test"), number=5)
    account = db.query(Account).filter_by(company_id=company_a.id, account_type="EXPENSE").first()
    other = db.query(Account).filter_by(company_id=company_b.id, account_type="ASSET").first()
    _posted(db, company_a, account, db.query(Account).filter_by(company_id=company_a.id, code="1100").one(), number="RPT-A")
    result = reporting.general_ledger(db, company_a.id, account_id=account.id,
        start_date=date(2026, 5, 1), end_date=date(2026, 5, 31), limit=1)
    assert result["total"] == 1 and len(result["rows"]) == 1
    try:
        reporting.general_ledger(db, company_a.id, account_id=other.id,
            start_date=date(2026, 5, 1), end_date=date(2026, 5, 31))
        assert False, "cross-company account should be rejected"
    except Exception as exc:
        assert getattr(exc, "status_code", None) == 404


def test_invalid_assistant_intent_returns_clarification_without_financial_query(db, monkeypatch):
    company = make_company(db, make_user(db, "assistant@example.test"))
    from app.schemas.financial_reporting import InterpretedReportRequest
    monkeypatch.setattr(reporting, "_interpret_question", lambda *_: InterpretedReportRequest(
        supported=True, report_type="PROFIT_AND_LOSS", start_date=date(2026, 5, 10), end_date=date(2026, 5, 1)))
    result = reporting.accounting_assistant(db, company.id, question="expenses last period")
    assert result["status"] == "UNSUPPORTED"
    assert "end date" in result["clarification"].lower()


def test_mocked_ai_can_only_interpret_and_numeric_commentary_falls_back(db, monkeypatch):
    from app.core.config import settings
    company = make_company(db, make_user(db, "ai-reports@example.test"))
    monkeypatch.setattr(settings, "ai_mode", "gemini")
    monkeypatch.setattr(settings, "gemini_api_key", "test-only-placeholder")
    requests = iter([
        {"supported": True, "report_type": "TRIAL_BALANCE", "start_date": "2026-05-01",
         "end_date": "2026-05-31", "grouping": "ACCOUNT"},
        {"explanation": "This report includes 999 rupees."},
    ])
    monkeypatch.setattr(reporting, "_gemini_generate_structured", lambda *_args: next(requests))
    result = reporting.accounting_assistant(db, company.id, question="trial balance for May", explain_with_ai=True)
    assert result["status"] == "COMPLETED"
    assert result["explanation_source"] == "DETERMINISTIC_FALLBACK"
    assert "999" not in result["explanation"]

