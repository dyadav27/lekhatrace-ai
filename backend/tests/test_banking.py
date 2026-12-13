"""CSV normalization, import idempotency, tenant isolation and deterministic reconciliation tests."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.models.account import Account
from app.models.banking import BankAccount, BankTransaction
from app.models.journal import JournalEntry, JournalLine
from app.models.voucher import Voucher
from app.models.invoice import Invoice
from app.services.bank_statement_csv import CSVStatementError, parse_statement_csv
from conftest import login_headers, make_company, make_user


def test_csv_utf8_bom_headers_signed_amount_manual_mapping_and_formula_safety():
    # Quoted statement values preserve commas as CSV field data.
    data = ("\ufeffPosting Date,Particulars,UTR,Amount,Dr Cr,Balance\n"
            '15/12/2026,"=HYPERLINK(https://example.invalid)",UTR123456,"1,000.50 DR",DR,"20,000.00"\n').encode()
    parsed = parse_statement_csv(data)
    row = parsed["rows"][0]
    assert parsed["mapping"]["transaction_date"] == "Posting Date"
    assert row["valid"] and row["transaction_date"] == "2026-12-15"
    assert row["signed_amount_paise"] == -100_050
    assert row["debit_paise"] == 100_050 and row["credit_paise"] == 0
    assert row["running_balance_paise"] == 2_000_000
    assert row["description"].startswith("'")

    manual = parse_statement_csv(b"A,B,C\n2026-12-01,Invoice receipt,250.25\n", mapping={
        "transaction_date": "A", "description": "B", "amount": "C",
    })
    assert manual["rows"][0]["signed_amount_paise"] == 25_025


@pytest.mark.parametrize("line, expected", [
    (b"2026-01-01,Payment,0.001\n", "precision"),
    (b"2026-01-01,Payment,NaN\n", "finite"),
    (b"not-a-date,Payment,1.00\n", "date"),
])
def test_csv_invalid_amount_precision_and_dates_are_reported(line, expected):
    parsed = parse_statement_csv(b"Date,Description,Amount\n" + line)
    assert parsed["invalid_row_count"] == 1
    assert expected in parsed["rows"][0]["errors"][0]


def test_csv_debit_credit_conflict_malformed_empty_limits_and_duplicates():
    conflict = parse_statement_csv(b"Date,Debit,Credit\n2026-01-01,10,2\n")
    assert "both be non-zero" in conflict["rows"][0]["errors"][0]
    dup = parse_statement_csv(b"Date,Description,Amount\n2026-01-01,Same,10\n2026-01-01,Same,10\n")
    assert dup["valid_row_count"] == 2
    assert any("transaction retained" in note for note in dup["rows"][1]["warnings"])
    with pytest.raises(CSVStatementError, match="empty"):
        parse_statement_csv(b"")
    with pytest.raises(CSVStatementError, match="malformed"):
        parse_statement_csv(b"Date,Description,Amount\n2026-01-01,\"broken,10\n")
    with pytest.raises(CSVStatementError, match="row limit"):
        parse_statement_csv(b"Date,Description,Amount\n2026-01-01,A,1\n2026-01-02,B,2\n", max_rows=1)
    with pytest.raises(CSVStatementError, match="Map a transaction date"):
        parse_statement_csv(b"foo,bar\na,b\n")


def _create_bank_account(client, db, owner, company, ledger_account):
    db.commit()
    auth = login_headers(client, owner.email)
    response = client.post("/api/v1/banking/accounts", headers=auth, json={
        "display_name": "Operating account", "bank_name": "Synthetic Bank",
        "account_identifier": "123456789012", "ifsc": "ABCD0123456", "currency": "INR",
        "is_active": True, "ledger_account_id": ledger_account.id,
    })
    assert response.status_code == 201, response.text
    bank = response.json()
    assert bank["account_identifier"] == "•••• 9012"
    assert "123456789012" not in response.text
    stored = db.execute(select(BankAccount).where(BankAccount.id == bank["id"])).scalar_one()
    assert stored.account_identifier_masked == "•••• 9012"
    return auth, bank


def test_statement_upload_preview_import_idempotency_and_no_accounting_side_effects(client, db):
    owner = make_user(db, "bank-import@example.test")
    company = make_company(db, owner, number=81)
    ledger = db.execute(select(Account).where(Account.company_id == company.id, Account.code == "1100")).scalar_one()
    auth, account = _create_bank_account(client, db, owner, company, ledger)
    csv_bytes = (b"Date,Narration,UTR,Debit,Credit,Balance\n"
                 b"15/12/2026,NEFT supplier,UTR100001,100.00,,900.00\n"
                 b"2026-12-16,Customer receipt,, ,200.00,1100.00\n"
                 b"not-a-date,Bad row,,5.00,,1095.00\n")
    preview = client.post(f"/api/v1/banking/accounts/{account['id']}/statement-previews", headers=auth,
                          files={"file": ("statement.csv", csv_bytes, "text/csv")})
    assert preview.status_code == 201, preview.text
    batch = preview.json()
    assert batch["valid_row_count"] == 2 and batch["invalid_row_count"] == 1
    assert batch["debit_total"] == "100.00" and batch["credit_total"] == "200.00"
    repeated_preview = client.post(f"/api/v1/banking/accounts/{account['id']}/statement-previews", headers=auth,
                                  files={"file": ("statement.csv", csv_bytes, "text/csv")})
    assert repeated_preview.status_code == 201 and repeated_preview.json()["id"] == batch["id"]
    assert db.execute(select(func.count()).select_from(BankTransaction)).scalar_one() == 0
    imported = client.post(f"/api/v1/banking/imports/{batch['id']}/confirm", headers=auth)
    assert imported.status_code == 200, imported.text
    result = imported.json()["import_result"]
    assert result["accepted_rows"] == 2 and result["invalid_rows"] == 1 and result["known_duplicate_rows_skipped"] == 0
    assert imported.json()["status"] == "IMPORTED"
    assert db.execute(select(func.count()).select_from(BankTransaction)).scalar_one() == 2
    retry = client.post(f"/api/v1/banking/imports/{batch['id']}/confirm", headers=auth)
    assert retry.status_code == 200 and retry.json()["import_result"] == result
    transactions = client.get("/api/v1/banking/transactions", headers=auth).json()["items"]
    assert {row["signed_amount"] for row in transactions} == {"-100.00", "200.00"}
    overlap = (b"Date,Narration,UTR,Debit,Credit\n"
               b"15/12/2026,NEFT supplier,UTR100001,100.00,\n"
               b"2026-12-16,Customer receipt,, ,200.00\n")
    overlap_preview = client.post(f"/api/v1/banking/accounts/{account['id']}/statement-previews", headers=auth,
                                  files={"file": ("overlap.csv", overlap, "text/csv")}).json()
    assert any("imported earlier" in warning for row in overlap_preview["rows"] for warning in row["warnings"])
    assert any("retained and marked" in warning for row in overlap_preview["rows"] for warning in row["warnings"])
    overlap_import = client.post(f"/api/v1/banking/imports/{overlap_preview['id']}/confirm", headers=auth).json()
    assert overlap_import["import_result"]["accepted_rows"] == 1
    assert overlap_import["import_result"]["known_duplicate_rows_skipped"] == 1
    bank_transactions = client.get("/api/v1/banking/transactions", headers=auth).json()["items"]
    assert len(bank_transactions) == 3
    duplicate_candidate = next(row for row in bank_transactions if row["status"] == "DUPLICATE_CANDIDATE")
    missing_explanation = client.post(f"/api/v1/banking/transactions/{duplicate_candidate['id']}/decision",
                                      headers=auth, json={"action": "IGNORE"})
    assert missing_explanation.status_code == 422
    ignored = client.post(f"/api/v1/banking/transactions/{duplicate_candidate['id']}/decision", headers=auth,
                          json={"action": "IGNORE", "explanation": "Synthetic duplicate reviewed."})
    assert ignored.status_code == 200 and ignored.json()["status"] == "IGNORED"
    investigated = next(row for row in bank_transactions if row["status"] == "UNMATCHED")
    investigation = client.post(f"/api/v1/banking/transactions/{investigated['id']}/decision", headers=auth,
                                json={"action": "INVESTIGATE", "explanation": "Synthetic review needed."})
    assert investigation.status_code == 200 and investigation.json()["status"] == "NEEDS_INVESTIGATION"
    assert db.execute(select(func.count()).select_from(Voucher)).scalar_one() == 0
    assert db.execute(select(func.count()).select_from(Invoice)).scalar_one() == 0
    assert db.execute(select(func.count()).select_from(JournalEntry)).scalar_one() == 0


def test_posted_journal_matching_human_confirmation_reopen_and_one_to_one_safeguard(client, db):
    owner = make_user(db, "bank-match@example.test")
    company = make_company(db, owner, number=82)
    bank_ledger = db.execute(select(Account).where(Account.company_id == company.id, Account.code == "1100")).scalar_one()
    expense = db.execute(select(Account).where(Account.company_id == company.id, Account.code == "5300")).scalar_one()
    auth, bank_account = _create_bank_account(client, db, owner, company, bank_ledger)
    entry = JournalEntry(company_id=company.id, entry_number="UTR-BANK-123456", posting_date=date(2026, 12, 15),
                         narration="Transfer to synthetic supplier", total_debit=Decimal("100"), total_credit=Decimal("100"),
                         status="DRAFT", posted_by_user_id=owner.id)
    db.add(entry); db.flush()
    db.add_all([
        JournalLine(company_id=company.id, journal_entry_id=entry.id, account_id=expense.id,
                    debit_amount=Decimal("100"), credit_amount=Decimal("0")),
        JournalLine(company_id=company.id, journal_entry_id=entry.id, account_id=bank_ledger.id,
                    debit_amount=Decimal("0"), credit_amount=Decimal("100")),
    ])
    db.flush(); entry.status = "POSTED"; db.commit()
    statement = b"Date,Narration,UTR,Debit,Credit\n2026-12-15,NEFT synthetic supplier,UTR-BANK-123456,100.00,\n"
    batch = client.post(f"/api/v1/banking/accounts/{bank_account['id']}/statement-previews", headers=auth,
                        files={"file": ("paid.csv", statement, "text/csv")}).json()
    client.post(f"/api/v1/banking/imports/{batch['id']}/confirm", headers=auth)
    transaction = client.get("/api/v1/banking/transactions", headers=auth).json()["items"][0]
    assert transaction["signed_amount"] == "-100.00" and not transaction["candidates"]
    matched = client.post(f"/api/v1/banking/transactions/{transaction['id']}/reconcile", headers=auth)
    assert matched.status_code == 200, matched.text
    candidate = matched.json()["candidates"][0]
    assert candidate["category"] == "STRONG" and candidate["score"] == 100
    assert "exact_amount" in candidate["match_signals"] and "reference_matches" in candidate["match_signals"]
    confirmed = client.post(f"/api/v1/banking/transactions/{transaction['id']}/decision", headers=auth,
                            json={"action": "CONFIRM", "candidate_id": candidate["id"], "explanation": "Synthetic check."})
    assert confirmed.status_code == 200 and confirmed.json()["status"] == "RECONCILED"
    history = client.get(f"/api/v1/banking/transactions/{transaction['id']}/history", headers=auth).json()["items"]
    assert any(row["action"] == "BANK_MATCH_CONFIRMED" for row in history)
    another = b"Date,Narration,Debit,Credit\n2026-12-15,Same amount with no reference,100.00,\n"
    another_batch = client.post(f"/api/v1/banking/accounts/{bank_account['id']}/statement-previews", headers=auth,
                                files={"file": ("second.csv", another, "text/csv")}).json()
    client.post(f"/api/v1/banking/imports/{another_batch['id']}/confirm", headers=auth)
    second_txn = next(row for row in client.get("/api/v1/banking/transactions", headers=auth).json()["items"]
                      if row["reference_number"] is None)
    second_match = client.post(f"/api/v1/banking/transactions/{second_txn['id']}/reconcile", headers=auth).json()
    possible = second_match["candidates"][0]
    duplicate_match = client.post(f"/api/v1/banking/transactions/{second_txn['id']}/decision", headers=auth,
                                  json={"action": "CONFIRM", "candidate_id": possible["id"]})
    assert duplicate_match.status_code == 409
    rejected = client.post(f"/api/v1/banking/transactions/{second_txn['id']}/decision", headers=auth,
                           json={"action": "REJECT", "candidate_id": possible["id"],
                                 "explanation": "This second row is not the ledger payment."})
    assert rejected.status_code == 200
    reopened = client.post(f"/api/v1/banking/transactions/{transaction['id']}/decision", headers=auth,
                           json={"action": "REOPEN", "explanation": "Recheck synthetic record."})
    assert reopened.status_code == 200 and reopened.json()["status"] == "UNMATCHED"
    assert db.execute(select(func.count()).select_from(JournalEntry)).scalar_one() == 1
    assert db.execute(select(func.count()).select_from(Invoice)).scalar_one() == 0
    assert db.execute(select(func.count()).select_from(Voucher)).scalar_one() == 0


def test_bank_tenant_isolation_and_csv_permission(client, db):
    owner = make_user(db, "bank-tenant-a@example.test")
    company_a = make_company(db, owner, number=83)
    ledger_a = db.execute(select(Account).where(Account.company_id == company_a.id, Account.code == "1100")).scalar_one()
    auth_a, account_a = _create_bank_account(client, db, owner, company_a, ledger_a)
    other = make_user(db, "bank-tenant-b@example.test")
    company_b = make_company(db, other, number=84)
    db.commit()
    auth_b = login_headers(client, other.email)
    response = client.put(f"/api/v1/banking/accounts/{account_a['id']}", headers=auth_b, json={
        "display_name": "Intrusion", "bank_name": "Synthetic Bank", "account_identifier": "5678",
    })
    assert response.status_code == 404
    assert client.post(f"/api/v1/banking/accounts/{account_a['id']}/statement-previews", headers=auth_b,
                       files={"file": ("statement.csv", b"Date,Amount\n2026-01-01,1.00\n", "text/csv")}).status_code == 404
    assert client.get("/api/v1/banking/transactions/00000000-0000-0000-0000-000000000000", headers=auth_b).status_code == 404
    viewer = make_user(db, "bank-viewer@example.test")
    from app.models.membership import CompanyMembership, UserRole
    db.add(CompanyMembership(company_id=company_a.id, user_id=viewer.id, role=UserRole.VIEWER.value)); db.commit()
    viewer_auth = login_headers(client, viewer.email)
    denied = client.post(f"/api/v1/banking/accounts/{account_a['id']}/statement-previews", headers=viewer_auth,
                         files={"file": ("statement.csv", b"Date,Amount\n2026-01-01,1.00\n", "text/csv")})
    assert denied.status_code == 403

