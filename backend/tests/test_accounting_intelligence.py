"""Accounting intelligence workflow integration tests using synthetic tenant data."""

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from app.core.decimal_utils import compute_gstin_check_digit
from app.models.account import Account
from app.models.account_classification import InvoiceLineClassification
from app.models.audit import AuditLog
from app.models.approval import ApprovalDecision
from app.models.document import Document
from app.models.gstr2b import Gstr2bRecord
from app.models.invoice import Invoice, InvoiceLineItem
from app.models.invoice_processing import InvoiceProcessingJob, ProcessingStatus
from app.models.journal import JournalEntry
from app.models.membership import CompanyMembership, UserRole
from app.models.voucher import Voucher
from app.services.accounting_intelligence import _classify_account, match_vendor
from app.services import accounting_classification
from tests.conftest import add_vendor, login_headers, make_company, make_user


def _gstin(prefix: str) -> str:
    return f"{prefix}{compute_gstin_check_digit(prefix)}"


def _reviewed_invoice(db, user, company, *, number="INV-ACCT-1", vendor_name="Northwind Office Supplies", gstin=None,
                      taxable=Decimal("1000.00"), cgst=Decimal("90.00"), sgst=Decimal("90.00"), igst=Decimal("0.00"),
                      total=Decimal("1180.00"), line_items=None):
    document = Document(
        company_id=company.id, uploaded_by_user_id=user.id, original_filename=f"{number}.pdf",
        mime_type="application/pdf", file_size_bytes=120, sha256_hash=f"{number: <64}"[:64],
        storage_path=f"{company.id}/{number}.pdf", page_count=1, ingestion_status="EXTRACTED",
    )
    db.add(document); db.flush()
    invoice = Invoice(
        company_id=company.id, document_id=document.id, invoice_number=number,
        invoice_date=date(2026, 6, 10), vendor_name_extracted=vendor_name, vendor_gstin_extracted=gstin,
        place_of_supply_state_code=company.state_code, place_of_supply_extracted="Maharashtra",
        taxable_amount=taxable, cgst_amount=cgst, sgst_amount=sgst, igst_amount=igst,
        total_amount=total, workflow_status="EXTRACTED",
    )
    db.add(invoice); db.flush()
    rows = line_items if line_items is not None else [("Office supplies", taxable, cgst, sgst, igst, total)]
    extracted_rows = []
    for index, (description, base, row_cgst, row_sgst, row_igst, row_total) in enumerate(rows, 1):
        line = InvoiceLineItem(
            company_id=company.id, invoice_id=invoice.id, line_number=index, description=description,
            quantity=Decimal("1.0000"), unit_price=base, taxable_amount=base,
            cgst_amount=row_cgst, sgst_amount=row_sgst, igst_amount=row_igst, line_total=row_total,
        )
        db.add(line); db.flush()
        extracted_rows.append({"description": {"value": description, "evidence": [{"page_number": 1, "source_text": description, "bounding_box": [0.1, 0.2, 0.4, 0.3]}]}})
    db.add(InvoiceProcessingJob(
        company_id=company.id, document_id=document.id, status=ProcessingStatus.REVIEWED.value,
        engine_name="synthetic-test", pages_json=[], extraction_json={"line_items": extracted_rows},
        validation_json=[], requested_by_user_id=user.id,
    ))
    db.flush()
    return document, invoice


def test_reviewed_invoice_proposal_draft_idempotency_approval_and_tenant_isolation(client, db):
    user = make_user(db, "accounting-owner@example.test")
    company = make_company(db, user, number=31)
    expense = db.execute(select(Account).where(Account.company_id == company.id, Account.code == "5300")).scalar_one()
    vendor_gstin = _gstin("27AACCM1234F1Z")
    vendor = add_vendor(db, company, "Northwind Office Supplies")
    vendor.gstin = vendor_gstin; vendor.default_expense_account_id = expense.id
    document, invoice = _reviewed_invoice(db, user, company, gstin=vendor_gstin)
    db.add(Gstr2bRecord(company_id=company.id, return_period="202606", source_batch="SYNTHETIC",
                        supplier_gstin=vendor_gstin, supplier_name=vendor.legal_name,
                        invoice_number=invoice.invoice_number, invoice_date=invoice.invoice_date,
                        taxable_value=Decimal("1000"), cgst_amount=Decimal("80"), sgst_amount=Decimal("90"),
                        igst_amount=Decimal("0"), total_tax=Decimal("170"), itc_availability="AVAILABLE",
                        filing_status="FILED", is_demo=False))
    other_user = make_user(db, "other-accounting-owner@example.test")
    other_company = make_company(db, other_user, number=32)
    db.commit()
    auth = login_headers(client, user.email)
    other_auth = login_headers(client, other_user.email)

    proposal_response = client.get(f"/api/v1/accounting/documents/{document.id}/proposal", headers=auth)
    assert proposal_response.status_code == 200, proposal_response.text
    proposal = proposal_response.json()
    assert proposal["vendor_match"]["status"] == "EXACT"
    assert proposal["vendor_match"]["vendor_id"] == vendor.id
    assert proposal["classifications"][0]["suggestion"]["account_id"] == expense.id
    assert proposal["gst"]["cgst"] == "90.00" and proposal["gst"]["sgst"] == "90.00"
    assert proposal["gst"]["gstr2b_status"] == "MISMATCH"
    assert any(warning["code"] == "GSTR2B_MISMATCH" for warning in proposal["warnings"])
    assert proposal["classifications"][0]["evidence"]["page_number"] == 1

    response = client.post(f"/api/v1/accounting/invoices/{invoice.id}/draft", headers=auth, json={
        "gst_treatment": "ELIGIBLE", "account_mappings": {invoice.line_items[0].id: expense.id},
    })
    assert response.status_code == 201, response.text
    draft = response.json()
    assert draft["status"] == "PROPOSED" and draft["balanced"] is True
    assert draft["total_debit"] == draft["total_credit"] == "1180.00"
    assert {line["account_code"] for line in draft["lines"]} >= {"5300", "1410", "1420", "2100"}
    assert any(line["source_evidence"].get("page_number") == 1 for line in draft["lines"])
    assert client.post(f"/api/v1/accounting/invoices/{invoice.id}/draft", headers=auth, json={
        "gst_treatment": "ELIGIBLE", "account_mappings": {invoice.line_items[0].id: expense.id},
    }).json()["id"] == draft["id"]
    assert client.get(f"/api/v1/accounting/vouchers/{draft['id']}", headers=other_auth).status_code == 404
    assert client.post(f"/api/v1/accounting/invoices/{invoice.id}/draft", headers=other_auth, json={
        "gst_treatment": "ELIGIBLE", "account_mappings": {"invoice": expense.id},
    }).status_code == 404

    decision = client.post(f"/api/v1/accounting/vouchers/{draft['id']}/decision", headers=auth,
                           json={"decision": "APPROVED", "comments": "Reviewed synthetic voucher."})
    assert decision.status_code == 200, decision.text
    assert decision.json()["status"] == "APPROVED"
    assert db.execute(select(JournalEntry).where(JournalEntry.company_id == company.id)).scalars().all() == []
    assert db.execute(select(ApprovalDecision).where(ApprovalDecision.company_id == company.id)).scalars().one().decision == "APPROVED"
    actions = set(db.execute(select(AuditLog.action).where(AuditLog.company_id == company.id)).scalars())
    assert "PURCHASE_VOUCHER_DRAFT_CREATED" in actions and "PURCHASE_VOUCHER_APPROVED" in actions


def test_vendor_matching_exact_probable_unresolved_and_company_scope(db):
    user = make_user(db, "vendor-match@example.test")
    company = make_company(db, user, number=33)
    other = make_company(db, user, number=34)
    vendor = add_vendor(db, company, "Acme Office Supplies Pvt Ltd")
    other_vendor = add_vendor(db, other, "Globex Office Supplies")
    _, invoice = _reviewed_invoice(db, user, company, number="MATCH-EXACT", vendor_name="ACME Office Supplies Pvt. Ltd.")
    assert match_vendor(db, company.id, invoice)["status"] == "EXACT"
    invoice.vendor_name_extracted = "Acme Office Supply"
    assert match_vendor(db, company.id, invoice)["status"] == "PROBABLE"
    invoice.vendor_name_extracted = "Unrelated vendor name"
    result = match_vendor(db, company.id, invoice)
    assert result["status"] == "UNRESOLVED" and result["vendor_id"] is None
    assert result["vendor_id"] != other_vendor.id
    ambiguous = _classify_account(db, company.id, None, "one-off consultancy service")
    assert ambiguous["account_id"] is None


def test_igst_eligibility_required_and_rejected_voucher_does_not_post(client, db):
    user = make_user(db, "igst-accounting@example.test")
    company = make_company(db, user, number=35)
    expense = db.execute(select(Account).where(Account.company_id == company.id, Account.code == "5100")).scalar_one()
    vendor = add_vendor(db, company, "Interstate Services")
    prefix = "29AAACM1234F1Z"
    vendor.gstin = _gstin(prefix)
    document, invoice = _reviewed_invoice(db, user, company, number="INV-IGST", vendor_name=vendor.legal_name,
                                          gstin=vendor.gstin, cgst=Decimal("0"), sgst=Decimal("0"),
                                          igst=Decimal("180"), total=Decimal("1180"),
                                          line_items=[("General services", Decimal("1000"), Decimal("0"), Decimal("0"), Decimal("180"), Decimal("1180"))])
    invoice.place_of_supply_state_code = "29"
    db.commit()
    auth = login_headers(client, user.email)
    unresolved = client.post(f"/api/v1/accounting/invoices/{invoice.id}/draft", headers=auth,
                             json={"account_mappings": {invoice.line_items[0].id: expense.id}})
    assert unresolved.status_code == 422 and "input gst" in unresolved.json()["message"].lower()
    draft = client.post(f"/api/v1/accounting/invoices/{invoice.id}/draft", headers=auth,
                        json={"gst_treatment": "INELIGIBLE", "account_mappings": {invoice.line_items[0].id: expense.id}})
    assert draft.status_code == 201, draft.text
    assert draft.json()["balanced"] and any("Ineligible GST" in (line["description"] or "") for line in draft.json()["lines"])
    rejected = client.post(f"/api/v1/accounting/vouchers/{draft.json()['id']}/decision", headers=auth,
                           json={"decision": "REJECTED"})
    assert rejected.status_code == 200 and rejected.json()["status"] == "REJECTED"
    assert db.execute(select(JournalEntry).where(JournalEntry.company_id == company.id)).scalars().all() == []


def test_invoice_total_mismatch_blocks_draft_without_writes(client, db):
    user = make_user(db, "accounting-mismatch@example.test")
    company = make_company(db, user, number=38)
    expense = db.execute(select(Account).where(Account.company_id == company.id, Account.code == "5300")).scalar_one()
    _, invoice = _reviewed_invoice(db, user, company, number="INV-MISMATCH", total=Decimal("1181.00"))
    db.commit()
    auth = login_headers(client, user.email)
    result = client.post(f"/api/v1/accounting/invoices/{invoice.id}/draft", headers=auth,
                         json={"gst_treatment": "INELIGIBLE", "account_mappings": {invoice.line_items[0].id: expense.id}})
    assert result.status_code == 422 and "arithmetic" in result.json()["message"].lower()
    assert db.execute(select(Voucher).where(Voucher.company_id == company.id)).scalars().all() == []


def test_viewer_cannot_generate_or_approve_and_foreign_expense_account_is_rejected(client, db):
    owner = make_user(db, "accounting-permission@example.test")
    company = make_company(db, owner, number=36)
    viewer = make_user(db, "accounting-viewer@example.test")
    db.add(CompanyMembership(company_id=company.id, user_id=viewer.id, role=UserRole.VIEWER.value))
    accountant = make_user(db, "accounting-classifier@example.test")
    db.add(CompanyMembership(company_id=company.id, user_id=accountant.id, role=UserRole.ACCOUNTANT.value))
    other = make_company(db, make_user(db, "accounting-other@example.test"), number=37)
    _, invoice = _reviewed_invoice(db, owner, company)
    foreign_expense = db.execute(select(Account).where(Account.company_id == other.id, Account.code == "5100")).scalar_one()
    db.commit()
    auth = login_headers(client, viewer.email)
    forbidden = client.post(f"/api/v1/accounting/invoices/{invoice.id}/draft", headers=auth,
                            json={"gst_treatment": "INELIGIBLE", "account_mappings": {invoice.line_items[0].id: foreign_expense.id}})
    assert forbidden.status_code == 403
    owner_auth = login_headers(client, owner.email)
    rejected_foreign = client.post(f"/api/v1/accounting/invoices/{invoice.id}/draft", headers=owner_auth,
                                   json={"gst_treatment": "INELIGIBLE", "account_mappings": {invoice.line_items[0].id: foreign_expense.id}})
    assert rejected_foreign.status_code == 422
    assert db.execute(select(Voucher).where(Voucher.company_id == company.id)).scalars().all() == []
    expense = db.execute(select(Account).where(Account.company_id == company.id, Account.code == "5300")).scalar_one()
    generated = client.post(f"/api/v1/accounting/invoices/{invoice.id}/draft", headers=owner_auth,
                            json={"gst_treatment": "INELIGIBLE", "account_mappings": {invoice.line_items[0].id: expense.id}})
    assert generated.status_code == 201, generated.text
    accountant_auth = login_headers(client, accountant.email)
    assert client.post(f"/api/v1/accounting/vouchers/{generated.json()['id']}/decision", headers=accountant_auth,
                       json={"decision": "APPROVED"}).status_code == 403


def test_ai_classification_human_decisions_retry_and_tenant_account_validation(client, db, monkeypatch):
    from app.core.config import settings

    owner = make_user(db, "classification-owner@example.test")
    company = make_company(db, owner, number=51)
    other_company = make_company(db, owner, number=52)
    account = db.execute(select(Account).where(Account.company_id == company.id, Account.code == "5300")).scalar_one()
    alternative = db.execute(select(Account).where(Account.company_id == company.id, Account.code == "5100")).scalar_one()
    foreign = db.execute(select(Account).where(Account.company_id == other_company.id, Account.code == "5100")).scalar_one()
    vendor = add_vendor(db, company, "Northwind Office Supplies")
    _document, invoice = _reviewed_invoice(db, owner, company, number="INV-CLASSIFY")
    line = invoice.line_items[0]
    db.commit()
    monkeypatch.setattr(settings, "ai_mode", "gemini")
    monkeypatch.setattr(settings, "gemini_api_key", "mock-classifier-key")
    calls = []

    def provider(lines, permitted_accounts):
        calls.append((lines, permitted_accounts))
        return {"classifications": [{"invoice_line_id": line.id, "account_id": account.id,
                                     "explanation": "Office supplies are evidenced on the invoice line.",
                                     "confidence": "0.91", "page_number": 1,
                                     "evidence_quote": "Office supplies"}]}

    monkeypatch.setattr(accounting_classification, "_gemini_classify", provider)
    auth = login_headers(client, owner.email)
    endpoint = f"/api/v1/accounting/invoices/{invoice.id}/classifications/recommend"
    response = client.post(endpoint, headers=auth)
    assert response.status_code == 200, response.text
    result = response.json()["items"][0]
    assert result["source"] == "AI" and result["account_id"] == account.id
    assert result["account_name"] == account.name and result["evidence"]["source_text"] == "Office supplies"
    assert Decimal(result["confidence"]) == Decimal("0.91") and result["status"] == "PROPOSED"
    assert calls and account.id in {row["id"] for row in calls[0][1]}
    draft_before_acceptance = client.post(f"/api/v1/accounting/invoices/{invoice.id}/draft", headers=auth, json={
        "vendor_id": vendor.id, "gst_treatment": "INELIGIBLE", "account_mappings": {line.id: account.id},
    })
    assert draft_before_acceptance.status_code == 422
    assert "classification" in draft_before_acceptance.json()["message"].lower()
    assert db.execute(select(Voucher).where(Voucher.company_id == company.id)).scalars().all() == []

    decisions = f"/api/v1/accounting/invoices/{invoice.id}/lines/{line.id}/classification-decision"
    accepted = client.post(decisions, headers=auth, json={"decision": "ACCEPTED"})
    assert accepted.status_code == 200 and accepted.json()["decision_source"] == "HUMAN"
    # A retry cannot overwrite an accepted account, even if the provider changes its answer.
    monkeypatch.setattr(accounting_classification, "_gemini_classify", lambda *_args: pytest.fail("decided lines must not be reclassified"))
    retried = client.post(endpoint, headers=auth)
    assert retried.status_code == 200 and retried.json()["items"][0]["decision_account_id"] == account.id
    override = client.post(decisions, headers=auth, json={"decision": "MANUAL_OVERRIDE", "account_id": alternative.id})
    assert override.status_code == 200 and override.json()["decision_account_id"] == alternative.id
    assert override.json()["source"] == "AI" and override.json()["decision_source"] == "HUMAN"
    assert client.post(decisions, headers=auth, json={"decision": "MANUAL_OVERRIDE", "account_id": foreign.id}).status_code == 422
    rejected = client.post(decisions, headers=auth, json={"decision": "REJECTED"})
    assert rejected.status_code == 200 and rejected.json()["status"] == "REJECTED"
    assert db.execute(select(InvoiceLineClassification).where(InvoiceLineClassification.invoice_line_id == line.id)).scalar_one().decision == "REJECTED"
    history = db.execute(select(AuditLog).where(AuditLog.company_id == company.id,
                                                 AuditLog.action == "INVOICE_LINE_CLASSIFICATION_DECIDED")).scalars().all()
    assert len(history) == 3
    assert db.execute(select(Voucher).where(Voucher.company_id == company.id)).scalars().all() == []
    assert db.execute(select(JournalEntry).where(JournalEntry.company_id == company.id)).scalars().all() == []
    foreign_scope = {**auth, "X-Company-ID": other_company.id}
    assert client.post(endpoint, headers=foreign_scope).status_code == 404


def test_invalid_provider_evidence_and_missing_description_fail_safely(client, db, monkeypatch):
    from app.core.config import settings
    from app.models.invoice_processing import InvoiceProcessingJob

    owner = make_user(db, "classification-fallback@example.test")
    company = make_company(db, owner, number=53)
    account = db.execute(select(Account).where(Account.company_id == company.id, Account.code == "5300")).scalar_one()
    vendor = add_vendor(db, company, "Northwind Office Supplies")
    vendor.default_expense_account_id = account.id
    _document, invoice = _reviewed_invoice(db, owner, company, number="INV-CLASSIFY-FALLBACK", vendor_name=vendor.legal_name)
    line = invoice.line_items[0]
    job = db.execute(select(InvoiceProcessingJob).where(InvoiceProcessingJob.company_id == company.id)).scalar_one()
    db.commit()
    monkeypatch.setattr(settings, "ai_mode", "gemini")
    monkeypatch.setattr(settings, "gemini_api_key", "mock-classifier-key")
    monkeypatch.setattr(accounting_classification, "_gemini_classify", lambda *_args: {"unexpected": "shape"})
    auth = login_headers(client, owner.email)
    path = f"/api/v1/accounting/invoices/{invoice.id}/classifications/recommend"
    malformed = client.post(path, headers=auth)
    assert malformed.status_code == 200
    malformed_item = malformed.json()["items"][0]
    assert malformed_item["source"] == "DETERMINISTIC" and "unavailable" in malformed_item["explanation"]

    monkeypatch.setattr(accounting_classification, "_gemini_classify", lambda *_args: {
        "classifications": [{"invoice_line_id": line.id, "account_id": "foreign-or-invented-account",
                             "explanation": "Unsupported claim", "confidence": "0.99",
                             "page_number": 9, "evidence_quote": "not present"}]
    })
    bad = client.post(path, headers=auth)
    assert bad.status_code == 200
    fallback = bad.json()["items"][0]
    assert fallback["source"] == "DETERMINISTIC" and fallback["account_id"] == account.id
    assert "evidence or structure checks" in fallback["explanation"]

    monkeypatch.setattr(accounting_classification, "_gemini_classify", lambda *_args: {
        "classifications": [{"invoice_line_id": line.id, "account_id": "foreign-or-invented-account",
                             "explanation": "Unsupported account", "confidence": "0.99",
                             "page_number": 1, "evidence_quote": "Office supplies"}]
    })
    foreign_choice = client.post(path, headers=auth).json()["items"][0]
    assert foreign_choice["source"] == "DETERMINISTIC" and foreign_choice["account_id"] == account.id
    assert "outside the company's permitted chart" in foreign_choice["explanation"]

    job.extraction_json = {"line_items": [{"description": {"value": "", "evidence": []}}]}
    line.description = "   "
    db.commit()
    result = client.post(path, headers=auth)
    assert result.status_code == 200
    insufficient = result.json()["items"][0]
    assert insufficient["source"] == "INSUFFICIENT_EVIDENCE" and insufficient["account_id"] is None
    assert "Insufficient" in insufficient["explanation"]


def test_classifier_provider_failure_uses_distinguished_deterministic_fallback(client, db, monkeypatch):
    from app.core.config import settings

    owner = make_user(db, "classification-error@example.test")
    company = make_company(db, owner, number=54)
    account = db.execute(select(Account).where(Account.company_id == company.id, Account.code == "5300")).scalar_one()
    vendor = add_vendor(db, company, "Northwind Office Supplies")
    vendor.default_expense_account_id = account.id
    _document, invoice = _reviewed_invoice(db, owner, company, number="INV-CLASSIFY-ERROR", vendor_name=vendor.legal_name)
    db.commit()
    monkeypatch.setattr(settings, "ai_mode", "gemini")
    monkeypatch.setattr(settings, "gemini_api_key", "mock-classifier-key")
    monkeypatch.setattr(accounting_classification, "_gemini_classify", lambda *_args: (_ for _ in ()).throw(TimeoutError()))
    auth = login_headers(client, owner.email)
    response = client.post(f"/api/v1/accounting/invoices/{invoice.id}/classifications/recommend", headers=auth)
    assert response.status_code == 200
    item = response.json()["items"][0]
    assert item["source"] == "DETERMINISTIC" and item["provider"] == "deterministic-rule"
    assert "unavailable" in item["explanation"]
    monkeypatch.setattr(settings, "ai_mode", "demo")
    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(accounting_classification, "_gemini_classify", lambda *_args: pytest.fail("deterministic mode must not invoke Gemini"))
    deterministic = client.post(f"/api/v1/accounting/invoices/{invoice.id}/classifications/recommend", headers=auth)
    assert deterministic.status_code == 200 and deterministic.json()["items"][0]["source"] == "DETERMINISTIC"
