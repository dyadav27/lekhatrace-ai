from datetime import date
from decimal import Decimal

import pytest

from app.models.account import Account
from app.models.banking import BankAccount, BankStatementImportBatch, BankTransaction
from app.models.journal import JournalEntry, JournalLine
from app.schemas.copilot import CopilotIntent
from app.services import accounting_copilot, banking, financial_intelligence
from conftest import make_company, make_user


def _bank_records(db, *, signed_amount=-10_000, reference="UTR-ABC-001", balance=90_000):
    user = make_user(db, "bank-intelligence@example.test")
    company = make_company(db, user, number=96)
    ledger = db.query(Account).filter(Account.company_id == company.id, Account.code == "1100").one()
    bank_account = BankAccount(company_id=company.id, display_name="Operating", bank_name="Synthetic Bank",
        account_identifier_masked="•••• 1234", currency="INR", is_active=True,
        ledger_account_id=ledger.id, created_by_user_id=user.id)
    db.add(bank_account); db.flush()
    batch = BankStatementImportBatch(company_id=company.id, bank_account_id=bank_account.id,
        created_by_user_id=user.id, original_filename="synthetic.csv", source_sha256="a" * 64,
        source_storage_key="test/synthetic.csv", status="IMPORTED", row_count=1, valid_row_count=1,
        invalid_row_count=0, debit_total_paise=max(-signed_amount, 0), credit_total_paise=max(signed_amount, 0))
    db.add(batch); db.flush()
    txn = BankTransaction(company_id=company.id, bank_account_id=bank_account.id, batch_id=batch.id,
        transaction_date=date(2026, 12, 14), value_date=date(2026, 12, 15), description="NEFT Northwind supplier",
        reference_number=reference, debit_paise=max(-signed_amount, 0), credit_paise=max(signed_amount, 0),
        signed_amount_paise=signed_amount, running_balance_paise=balance, source_row_number=2,
        source_data_json={"Narration": "NEFT Northwind supplier", "UTR": reference}, status="UNMATCHED")
    db.add(txn); db.flush()
    return user, company, ledger, bank_account, batch, txn


def _posted_entry(db, company, user, ledger, *, bank_debit=False, reference="UTR-ABC-001", amount=Decimal("100")):
    offset = db.query(Account).filter(Account.company_id == company.id, Account.code == "5300").one()
    entry = JournalEntry(company_id=company.id, entry_number=reference, posting_date=date(2026, 12, 15),
        narration="NEFT Northwind supplier", total_debit=amount, total_credit=amount,
        status="DRAFT", posted_by_user_id=user.id)
    db.add(entry); db.flush()
    bank_line = JournalLine(company_id=company.id, journal_entry_id=entry.id, account_id=ledger.id,
        debit_amount=amount if bank_debit else Decimal("0"), credit_amount=Decimal("0") if bank_debit else amount)
    offset_line = JournalLine(company_id=company.id, journal_entry_id=entry.id, account_id=offset.id,
        debit_amount=Decimal("0") if bank_debit else amount, credit_amount=amount if bank_debit else Decimal("0"))
    db.add_all([bank_line, offset_line]); db.flush(); entry.status = "POSTED"; db.flush()
    return entry


def test_matching_scores_are_explainable_and_reject_direction_conflicts(db):
    user, company, ledger, _, _, txn = _bank_records(db)
    compatible = _posted_entry(db, company, user, ledger)
    candidates = banking._build_candidates(db, company.id, txn)
    assert len(candidates) == 1
    assert candidates[0]["candidate_record_id"] == compatible.id
    assert candidates[0]["score"] == 100
    assert candidates[0]["score_breakdown"]["amount"] == 40
    assert candidates[0]["score_breakdown"]["reference"] == 30

    incompatible = _posted_entry(db, company, user, ledger, bank_debit=True, reference="UTR-OTHER-002")
    # Exact matching amount and a matching reference cannot make the opposite direction eligible.
    txn.reference_number = incompatible.entry_number
    assert incompatible.id not in {row["candidate_record_id"] for row in banking._build_candidates(db, company.id, txn)}


def test_summary_separates_imported_activity_from_statement_and_book_balances(db):
    _, company, _, bank_account, _, txn = _bank_records(db)
    summary = banking.bank_intelligence_summary(db, company.id, bank_account_id=bank_account.id)
    assert summary["total_imported_transactions"] == 1
    assert summary["unmatched_debits"] == 1
    assert summary["unmatched_debit_paise"] == 10_000
    comparison = summary["balance_comparisons"][0]
    assert comparison["statement_closing_balance_paise"] == txn.running_balance_paise
    assert comparison["book_balance_paise"] == 0
    assert comparison["difference_paise"] == txn.running_balance_paise
    assert "not auto-corrected" in comparison["note"]


def test_running_balance_rule_creates_evidence_without_mutating_transactions(db):
    _, company, _, bank_account, batch, first = _bank_records(db, balance=90_000)
    second = BankTransaction(company_id=company.id, bank_account_id=bank_account.id, batch_id=batch.id,
        transaction_date=date(2026, 12, 15), description="Card settlement", debit_paise=0,
        credit_paise=5_000, signed_amount_paise=5_000, running_balance_paise=100_500,
        source_row_number=3, source_data_json={"Balance": "1005.00"}, status="UNMATCHED")
    db.add(second); db.flush()
    findings, inspected = financial_intelligence._run_running_balance_movement(db, company.id)
    assert inspected == 2 and len(findings) == 1
    assert findings[0]["rule_id"] == "bank.running_balance_movement"
    assert any(evidence["source_id"] == second.id for evidence in findings[0]["evidence"])
    assert first.running_balance_paise == 90_000
    assert second.status == "UNMATCHED"


@pytest.mark.parametrize(("message", "expected"), [
    ("Show unmatched bank debits", CopilotIntent.LIST_UNMATCHED_BANK_TRANSACTIONS),
    ("Find possible duplicate bank transactions", CopilotIntent.LIST_BANK_DUPLICATE_FINDINGS),
    ("Summarize bank reconciliation this month", CopilotIntent.GET_BANK_RECONCILIATION_SUMMARY),
    ("Show transactions with multiple matching candidates", CopilotIntent.LIST_BANK_RECONCILIATION_CANDIDATES),
])
def test_copilot_bank_questions_use_read_only_registered_intents(message, expected):
    intent = accounting_copilot._deterministic_intent(message, 4)
    assert intent.intent == expected


def test_copilot_reconciliation_confirmation_routes_without_executing(db):
    user, company, _, _, _, txn = _bank_records(db)
    conversation = accounting_copilot.create_conversation(db, company_id=company.id, user_id=user.id, title="Bank review")
    response = accounting_copilot.submit_message(db, company_id=company.id, user_id=user.id,
        conversation_id=conversation["id"], content="Confirm bank match for this transaction", client_message_id="confirm-bank-key-01")
    assert response["tool_execution"]["execution_status"] == "UNSUPPORTED"
    assert "cannot perform" in response["assistant_message"]["content"]
    assert response["assistant_message"]["metadata"]["sources"][0]["route"] == "/app/banking"
    assert txn.status == "UNMATCHED"
