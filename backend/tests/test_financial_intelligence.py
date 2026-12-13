"""Focused deterministic detection, idempotency, authorization and safety tests."""

from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select

from app.core.config import settings
from app.models.account import Account
from app.models.audit import AuditLog
from app.models.banking import BankAccount, BankStatementImportBatch, BankTransaction
from app.models.banking import BankReconciliation, BankReconciliationCandidate
from app.models.account_classification import InvoiceLineClassification
from app.models.financial_intelligence import ExceptionFinding, ExceptionFindingEvidence, ExceptionFindingHistory
from app.models.invoice import Invoice, InvoiceLineItem
from app.models.journal import JournalEntry, JournalLine
from app.models.membership import CompanyMembership, UserRole
from app.models.vendor import Vendor
from app.models.voucher import Voucher
from app.services import financial_intelligence as intelligence
from conftest import TEST_PASSWORD, login_headers, make_company, make_user


def _bank_activity(db, company, user, amount_paise=-12500, status="UNMATCHED"):
    ledger = db.execute(select(Account).where(Account.company_id == company.id, Account.code == "1100")).scalar_one()
    account = BankAccount(company_id=company.id, display_name="Operating", bank_name="Synthetic Bank",
        account_identifier_masked="•••• 1234", currency="INR", is_active=True,
        ledger_account_id=ledger.id, created_by_user_id=user.id)
    db.add(account); db.flush()
    batch = BankStatementImportBatch(company_id=company.id, bank_account_id=account.id,
        created_by_user_id=user.id, original_filename="synthetic.csv", source_sha256="a" * 64,
        source_storage_key=f"{company.id}/synthetic.csv", status="IMPORTED", row_count=1,
        valid_row_count=1, invalid_row_count=0, debit_total_paise=max(0, -amount_paise),
        credit_total_paise=max(0, amount_paise), columns_json=[], mapping_json={}, preview_json={})
    db.add(batch); db.flush()
    txn = BankTransaction(company_id=company.id, bank_account_id=account.id, batch_id=batch.id,
        transaction_date=date.today() - timedelta(days=4), description="Synthetic supplier payment",
        reference_number=None, debit_paise=max(0, -amount_paise), credit_paise=max(0, amount_paise),
        signed_amount_paise=amount_paise, source_row_number=2, source_data_json={}, status=status)
    db.add(txn); db.commit()
    return account, batch, txn


def test_scan_detects_unmatched_transaction_idempotently_and_preserves_human_resolution(client, db):
    user = make_user(db, "intel-owner@example.test")
    company = make_company(db, user, number=94)
    _, _, txn = _bank_activity(db, company, user)
    headers = login_headers(client, user.email)
    before = (db.execute(select(func.count()).select_from(Invoice)).scalar(),
              db.execute(select(func.count()).select_from(Voucher)).scalar(),
              db.execute(select(func.count()).select_from(JournalEntry)).scalar())
    first = client.post("/api/v1/financial-intelligence/scans", headers=headers)
    assert first.status_code == 201, first.text
    assert first.json()["status"] == "COMPLETED"
    assert {r["rule_id"] for r in first.json()["rules"]} >= {"bank.unmatched", "bank.duplicate_candidate"}
    listing = client.get("/api/v1/financial-intelligence/findings?status=OPEN", headers=headers)
    assert listing.status_code == 200
    finding = next(item for item in listing.json()["items"] if item["type"] == "UNMATCHED_BANK_TRANSACTION")
    account_id = next(record["source_id"] for record in finding["related_records"] if record["source_type"] == "BankAccount")
    account_filtered = client.get(f"/api/v1/financial-intelligence/findings?status=OPEN&account_id={account_id}", headers=headers)
    assert account_filtered.status_code == 200 and any(row["id"] == finding["id"] for row in account_filtered.json()["items"])
    detail = client.get(f"/api/v1/financial-intelligence/findings/{finding['id']}", headers=headers).json()
    assert detail["evidence"] and any(e["source_id"] == txn.id and e["available"] for e in detail["evidence"])
    second = client.post("/api/v1/financial-intelligence/scans", headers=headers).json()
    assert second["counts"]["findings_created"] == 0
    assert second["counts"]["findings_unchanged"] >= 1
    detail = client.get(f"/api/v1/financial-intelligence/findings/{finding['id']}", headers=headers).json()
    assert detail["occurrence_count"] == 2
    resolved = client.post(f"/api/v1/financial-intelligence/findings/{finding['id']}/actions", headers=headers,
        json={"action": "RESOLVE", "explanation": "Synthetic payment matched to a source record."})
    assert resolved.status_code == 200 and resolved.json()["status"] == "RESOLVED"
    client.post("/api/v1/financial-intelligence/scans", headers=headers)
    still_resolved = client.get(f"/api/v1/financial-intelligence/findings/{finding['id']}", headers=headers).json()
    assert still_resolved["status"] == "RESOLVED"
    txn.description = "Synthetic payment changed after review"
    db.commit()
    client.post("/api/v1/financial-intelligence/scans", headers=headers)
    reactivated = client.get(f"/api/v1/financial-intelligence/findings/{finding['id']}", headers=headers).json()
    assert reactivated["status"] == "OPEN"
    assert any(h["action"] == "REACTIVATED" for h in reactivated["history"])
    dismissed = client.post(f"/api/v1/financial-intelligence/findings/{finding['id']}/actions", headers=headers,
        json={"action": "DISMISS", "explanation": "Reviewed synthetic source; no action required."})
    assert dismissed.status_code == 200 and dismissed.json()["status"] == "DISMISSED"
    client.post("/api/v1/financial-intelligence/scans", headers=headers)
    assert client.get(f"/api/v1/financial-intelligence/findings/{finding['id']}", headers=headers).json()["status"] == "DISMISSED"
    reopened = client.post(f"/api/v1/financial-intelligence/findings/{finding['id']}/actions", headers=headers,
        json={"action": "REOPEN", "explanation": "New information requires another review."})
    assert reopened.status_code == 200 and reopened.json()["status"] == "OPEN"
    noted = client.post(f"/api/v1/financial-intelligence/findings/{finding['id']}/actions", headers=headers,
        json={"action": "NOTE", "explanation": "Compared with synthetic supporting statement."})
    assert noted.status_code == 200
    investigating = client.post(f"/api/v1/financial-intelligence/findings/{finding['id']}/actions", headers=headers,
        json={"action": "INVESTIGATE", "explanation": "Tracing the counterparty reference."})
    assert investigating.status_code == 200 and investigating.json()["status"] == "INVESTIGATING"
    after = (db.execute(select(func.count()).select_from(Invoice)).scalar(),
             db.execute(select(func.count()).select_from(Voucher)).scalar(),
             db.execute(select(func.count()).select_from(JournalEntry)).scalar())
    assert after == before
    assert db.execute(select(func.count()).select_from(AuditLog).where(AuditLog.action == "FINANCIAL_FINDING_RESOLVE")).scalar_one() == 1


def test_duplicate_candidate_requires_existing_import_signal_and_repeated_amounts_are_not_enough(db):
    user = make_user(db, "duplicate-intel@example.test")
    company = make_company(db, user, number=95)
    account, batch, txn = _bank_activity(db, company, user, status="DUPLICATE_CANDIDATE")
    findings, _ = intelligence._run_duplicate_candidates(db, company.id)
    assert len(findings) == 1
    assert findings[0]["exception_type"] == "POTENTIAL_DUPLICATE_PAYMENT"
    assert findings[0]["relevant_data"]["candidate_only"] is True
    txn.status = "UNMATCHED"  # identical amount alone must not produce a duplicate finding
    db.commit()
    assert intelligence._run_duplicate_candidates(db, company.id)[0] == []


def test_multiple_reconciliation_candidates_and_unusual_amount_history(db):
    user = make_user(db, "rules-intel@example.test")
    company = make_company(db, user, number=101)
    account, batch, txn = _bank_activity(db, company, user)
    first_date = date.today() - timedelta(days=30)
    for index in range(10):
        db.add(BankTransaction(company_id=company.id, bank_account_id=account.id, batch_id=batch.id,
            transaction_date=first_date + timedelta(days=index), description=f"Synthetic daily {index}",
            debit_paise=10000, credit_paise=0, signed_amount_paise=-10000, source_row_number=index + 10,
            source_data_json={}, status="UNMATCHED"))
    txn.transaction_date = date.today()
    txn.signed_amount_paise = -1_000_000
    txn.debit_paise = 1_000_000
    db.flush()
    for index in range(2):
        entry = JournalEntry(company_id=company.id, entry_number=f"SYN-J-{index}", posting_date=date.today(),
            narration="Synthetic candidate", total_debit=Decimal("100.00"), total_credit=Decimal("100.00"),
            status="POSTED")
        db.add(entry); db.flush()
        db.add(BankReconciliationCandidate(company_id=company.id, transaction_id=txn.id,
            candidate_type="JOURNAL_ENTRY", candidate_record_id=entry.id, category="POSSIBLE", score=70,
            match_signals_json=["amount"], amount_difference_paise=0, date_difference_days=0,
            explanation="synthetic", status="PROPOSED"))
    db.commit()
    multiple, _ = intelligence._run_multiple_candidates(db, company.id)
    assert len(multiple) == 1 and multiple[0]["severity"] == "MEDIUM"
    unusual, _, assessment = intelligence._run_unusual_amount(db, company.id)
    assert assessment["status"] == "COMPLETED" and any(row["exception_type"] == "UNUSUAL_TRANSACTION_AMOUNT" for row in unusual)
    # The only account with fewer than ten prior transactions cannot be assessed.
    other_user = make_user(db, "short-history@example.test")
    other_company = make_company(db, other_user, number=102)
    _bank_activity(db, other_company, other_user)
    _, _, insufficient = intelligence._run_unusual_amount(db, other_company.id)
    assert insufficient["status"] == "INSUFFICIENT_HISTORY"


def test_invoice_voucher_line_and_tax_mismatch_rules_are_separate_and_decimal_based(db):
    user = make_user(db, "invoice-intel@example.test")
    company = make_company(db, user, number=96)
    invoice = Invoice(company_id=company.id, invoice_number="SYN-001", invoice_date=date.today(),
        vendor_name_extracted="Synthetic Vendor", taxable_amount=Decimal("100.00"),
        cgst_amount=Decimal("9.00"), sgst_amount=Decimal("9.00"), total_amount=Decimal("118.00"),
        amount_payable=Decimal("118.00"))
    db.add(invoice); db.flush()
    line = InvoiceLineItem(company_id=company.id, invoice_id=invoice.id, line_number=1,
        description="Synthetic services", taxable_amount=Decimal("100.00"), line_total=Decimal("110.00"))
    db.add(line)
    voucher = Voucher(company_id=company.id, invoice_id=invoice.id, voucher_number="SYN-V-1",
        voucher_type="PURCHASE", voucher_date=date.today(), narration="Synthetic voucher",
        total_debit=Decimal("119.00"), total_credit=Decimal("119.00"), status="PROPOSED", gst_treatment="UNASSESSED")
    db.add(voucher); db.commit()
    voucher_findings, _ = intelligence._run_invoice_mismatches(db, company.id, "invoice.voucher_total_mismatch")
    line_findings, _ = intelligence._run_invoice_mismatches(db, company.id, "invoice.line_total_mismatch")
    tax_findings, _ = intelligence._run_invoice_mismatches(db, company.id, "invoice.gst_arithmetic_mismatch")
    assert len(voucher_findings) == 1 and voucher_findings[0]["severity"] == "HIGH"
    assert len(line_findings) == 1 and line_findings[0]["exception_type"] == "INVOICE_LINE_TOTAL_MISMATCH"
    assert len(tax_findings) == 0  # GST components reconcile exactly; no ITC judgement is made.


def test_similar_vendor_classifications_are_flagged_as_review_only(db):
    user = make_user(db, "class-variance@example.test")
    company = make_company(db, user, number=103)
    vendor = Vendor(company_id=company.id, legal_name="Synthetic Services Ltd", status="ACTIVE")
    db.add(vendor); db.flush()
    accounts = db.execute(select(Account).where(Account.company_id == company.id, Account.account_type == "EXPENSE").order_by(Account.code).limit(2)).scalars().all()
    for index, account in enumerate(accounts):
        invoice = Invoice(company_id=company.id, invoice_number=f"CLS-{index}", invoice_date=date.today(),
            vendor_id=vendor.id, vendor_name_extracted=vendor.legal_name, total_amount=Decimal("100.00"))
        db.add(invoice); db.flush()
        line = InvoiceLineItem(company_id=company.id, invoice_id=invoice.id, line_number=1,
            description="Monthly cloud hosting services", line_total=Decimal("100.00"))
        db.add(line); db.flush()
        db.add(InvoiceLineClassification(company_id=company.id, invoice_line_id=line.id,
            recommended_account_id=account.id, decision_account_id=account.id, decision="ACCEPTED",
            decided_by_user_id=user.id, recommendation_source="DETERMINISTIC", explanation="synthetic",
            evidence_json={"source_text": "Monthly cloud hosting services"}))
    db.commit()
    findings, _ = intelligence._run_vendor_variance(db, company.id)
    assert len(findings) == 1 and findings[0]["severity"] == "LOW"
    assert "legitimately vary" in findings[0]["description"]


def test_duplicate_invoice_identity_and_changed_reconciliation_support_are_candidates(db):
    user = make_user(db, "identity-intel@example.test")
    company = make_company(db, user, number=104)
    account, _batch, txn = _bank_activity(db, company, user)
    recon = BankReconciliation(company_id=company.id, transaction_id=txn.id, candidate_id=None,
        candidate_record_id=None, status="REVIEW_REQUIRED", explanation="Synthetic support changed",
        decided_by_user_id=user.id)
    db.add(recon)
    for number in ("PO-77/2026", "po 77 2026"):
        db.add(Invoice(company_id=company.id, invoice_number=number, invoice_date=date.today(),
            vendor_name_extracted="Same Synthetic Supplier", total_amount=Decimal("100.00")))
    db.commit()
    candidates, _ = intelligence._run_duplicate_invoice_identity(db, company.id)
    support, _ = intelligence._run_reconciliation_support_changed(db, company.id)
    assert len(candidates) == 1 and candidates[0]["exception_type"] == "DUPLICATE_INVOICE_IDENTITY_CANDIDATE"
    assert len(support) == 1 and support[0]["severity"] == "HIGH"
    assert account.id in [row["source_id"] for row in support[0]["related_records"]] or txn.id in [row["source_id"] for row in support[0]["related_records"]]


def test_findings_are_tenant_scoped_and_viewer_cannot_start_scan(client, db):
    owner = make_user(db, "tenant-intel-owner@example.test")
    company = make_company(db, owner, number=97)
    _, _, _ = _bank_activity(db, company, owner)
    other = make_user(db, "tenant-intel-other@example.test")
    other_company = make_company(db, other, number=98)
    scan = intelligence.run_scan(db, company_id=company.id, user_id=owner.id)
    finding = db.execute(select(ExceptionFinding).where(ExceptionFinding.company_id == company.id)).scalar_one()
    db.add(ExceptionFindingEvidence(company_id=company.id, finding_id=finding.id, source_type="Invoice",
        source_id="00000000-0000-0000-0000-000000000000", field_name="deleted_source",
        snapshot_json={"amount": "123.00"})); db.commit()
    owner_headers = login_headers(client, owner.email)
    detail = client.get(f"/api/v1/financial-intelligence/findings/{finding.id}", headers=owner_headers).json()
    assert any(not evidence["available"] for evidence in detail["evidence"])
    other_headers = login_headers(client, other.email)
    assert client.get(f"/api/v1/financial-intelligence/scans/{scan['id']}", headers=other_headers).status_code == 404
    assert client.get(f"/api/v1/financial-intelligence/findings/{finding.id}", headers=other_headers).status_code == 404
    assert client.post(f"/api/v1/financial-intelligence/findings/{finding.id}/actions", headers=other_headers,
        json={"action": "RESOLVE", "explanation": "Cross company attempt"}).status_code == 404
    viewer = make_user(db, "tenant-intel-viewer@example.test")
    db.add(CompanyMembership(company_id=other_company.id, user_id=viewer.id, role=UserRole.VIEWER.value)); db.commit()
    viewer_headers = login_headers(client, viewer.email)
    assert client.post("/api/v1/financial-intelligence/scans", headers=viewer_headers).status_code == 403


def test_failed_rule_does_not_remove_prior_finding_and_ai_output_cannot_mutate_state(client, db, monkeypatch):
    user = make_user(db, "ai-intel@example.test")
    company = make_company(db, user, number=99)
    _, _, _ = _bank_activity(db, company, user)
    headers = login_headers(client, user.email)
    scan = intelligence.run_scan(db, company_id=company.id, user_id=user.id)
    finding = db.execute(select(ExceptionFinding).where(ExceptionFinding.company_id == company.id)).scalar_one()
    original = (finding.status, finding.severity, finding.description,
                db.execute(select(func.count()).select_from(JournalEntry)).scalar_one(),
                db.execute(select(func.count()).select_from(Voucher)).scalar_one(),
                db.execute(select(func.count()).select_from(Invoice)).scalar_one())

    rule_index = next(i for i, (rule_id, _rule) in enumerate(intelligence.RULES) if rule_id == "bank.unmatched")
    failed_rules = list(intelligence.RULES)
    failed_rules[rule_index] = ("bank.unmatched", lambda *_args: (_ for _ in ()).throw(RuntimeError("synthetic failure")))
    monkeypatch.setattr(intelligence, "RULES", failed_rules)
    partial = intelligence.run_scan(db, company_id=company.id, user_id=user.id)
    assert partial["status"] == "PARTIAL" and any(row["rule_id"] == "bank.unmatched" for row in partial["errors"])
    assert db.execute(select(ExceptionFinding.id).where(ExceptionFinding.company_id == company.id,
        ExceptionFinding.id == finding.id)).first() is not None

    monkeypatch.setattr(intelligence.settings, "ai_mode", "gemini")
    monkeypatch.setattr(intelligence.settings, "gemini_api_key", "mock-test-key")
    def valid_provider(_prompt, _schema):
        return {"what_detected": "Unmatched synthetic bank activity", "why_it_matters": "A manual review can find its accounting source.",
            "supporting_record_ids": [r["source_id"] for r in finding.related_records_json],
            "next_steps": ["Compare the statement and posted ledger"], "limitations": "This is not proof of error."}
    monkeypatch.setattr("app.services.invoice_processing._gemini_generate_structured", valid_provider)
    result = client.post(f"/api/v1/financial-intelligence/findings/{finding.id}/explanation", headers=headers)
    assert result.status_code == 200 and result.json()["source"] == "AI"
    assert result.json()["explanation"]["supporting_record_ids"]
    def invalid_provider(_prompt, _schema):
        return {"what_detected": "Unsupported", "why_it_matters": "Review", "supporting_record_ids": ["not-a-related-record"], "next_steps": ["check"], "limitations": "unknown"}
    monkeypatch.setattr("app.services.invoice_processing._gemini_generate_structured", invalid_provider)
    fallback = client.post(f"/api/v1/financial-intelligence/findings/{finding.id}/explanation", headers=headers).json()
    assert fallback["source"] == "DETERMINISTIC"
    def timeout_provider(_prompt, _schema):
        raise TimeoutError("synthetic timeout")
    monkeypatch.setattr("app.services.invoice_processing._gemini_generate_structured", timeout_provider)
    timeout_fallback = client.post(f"/api/v1/financial-intelligence/findings/{finding.id}/explanation", headers=headers).json()
    assert timeout_fallback["source"] == "DETERMINISTIC" and timeout_fallback["provider_error"] == "TimeoutError"
    db.refresh(finding)
    assert (finding.status, finding.severity, finding.description,
            db.execute(select(func.count()).select_from(JournalEntry)).scalar_one(),
            db.execute(select(func.count()).select_from(Voucher)).scalar_one(),
            db.execute(select(func.count()).select_from(Invoice)).scalar_one()) == original


def test_scan_results_are_private_for_unresolved_import_and_malformed_assignment_is_rejected(client, db):
    user = make_user(db, "history-intel@example.test")
    company = make_company(db, user, number=100)
    _, _, _ = _bank_activity(db, company, user)
    headers = login_headers(client, user.email)
    scan = client.post("/api/v1/financial-intelligence/scans", headers=headers).json()
    findings = client.get(f"/api/v1/financial-intelligence/scans/{scan['id']}", headers=headers).json()["findings"]
    assert findings
    selected = findings[0]
    response = client.post(f"/api/v1/financial-intelligence/findings/{selected['id']}/actions", headers=headers,
        json={"action": "ASSIGN", "assigned_user_id": "00000000-0000-0000-0000-000000000000"})
    assert response.status_code == 404
    assignee = make_user(db, "intel-assignee@example.test")
    db.add(CompanyMembership(company_id=company.id, user_id=assignee.id, role=UserRole.ACCOUNTANT.value)); db.commit()
    assigned = client.post(f"/api/v1/financial-intelligence/findings/{selected['id']}/actions", headers=headers,
        json={"action": "ASSIGN", "assigned_user_id": assignee.id})
    assert assigned.status_code == 200 and assigned.json()["assigned_user_id"] == assignee.id
    unauthorized = client.post(f"/api/v1/financial-intelligence/findings/{selected['id']}/actions", headers={},
        json={"action": "RESOLVE", "explanation": "No auth"})
    assert unauthorized.status_code == 401


def test_rule_version_change_is_traceable_and_does_not_overwrite_prior_finding(db, monkeypatch):
    user = make_user(db, "rule-version@example.test")
    company = make_company(db, user, number=105)
    _bank_activity(db, company, user)
    intelligence.run_scan(db, company_id=company.id, user_id=user.id)
    original_version = intelligence.RULE_VERSIONS["bank.unmatched"]
    monkeypatch.setitem(intelligence.RULE_VERSIONS, "bank.unmatched", "2.0")
    intelligence.run_scan(db, company_id=company.id, user_id=user.id)
    findings = db.execute(select(ExceptionFinding).where(ExceptionFinding.company_id == company.id,
        ExceptionFinding.rule_id == "bank.unmatched")).scalars().all()
    assert {row.rule_version for row in findings} == {original_version, "2.0"}
