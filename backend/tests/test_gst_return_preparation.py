from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.models.gst_reconciliation import GstReconciliation
from app.models.gst_returns import GstRegistration, GstReturnPreparation
from app.models.base import new_uuid, utcnow
from app.models.gstr2b import Gstr2bRecord
from app.models.invoice import Invoice, InvoiceLineItem
from app.services import gst_return_preparation as returns
from app.services import accounting_copilot
from app.schemas.copilot import CopilotIntent, CopilotIntentRequest
from conftest import make_company, make_user


def _registration(db, company):
    return returns.ensure_registration(db, company.id, user_id=company.memberships[0].user_id)


def _outward_invoice(db, company, *, number="S-1", document_type="INVOICE"):
    from app.core.decimal_utils import compute_gstin_check_digit
    prefix = "29AABCS7777F1Z"
    buyer_gstin = prefix + compute_gstin_check_digit(prefix)
    invoice = Invoice(company_id=company.id, invoice_number=number, invoice_date=date(2026, 5, 12),
        vendor_name_extracted="Synthetic Seller", vendor_gstin_extracted=company.gstin,
        buyer_gstin_extracted=buyer_gstin, place_of_supply_state_code=company.state_code,
        document_type=document_type, taxable_amount=Decimal("100.00"), cgst_amount=Decimal("9.00"),
        sgst_amount=Decimal("9.00"), igst_amount=Decimal("0.00"), cess_amount=Decimal("0.00"),
        total_amount=Decimal("118.00"), workflow_status="READY_FOR_APPROVAL")
    db.add(invoice); db.flush()
    db.add(InvoiceLineItem(company_id=company.id, invoice_id=invoice.id, line_number=1,
        description="Synthetic service", hsn_sac_code="9983", quantity=Decimal("1"),
        unit_price=Decimal("100.00"), taxable_amount=Decimal("100.00"), gst_rate=Decimal("18"),
        cgst_amount=Decimal("9.00"), sgst_amount=Decimal("9.00"), igst_amount=Decimal("0.00"),
        line_total=Decimal("118.00")))
    return invoice


def test_monthly_gstr1_is_deterministic_and_marks_missing_evidence_for_review(db):
    user = make_user(db, "gst-return-sales@example.test")
    company = make_company(db, user, number=41)
    registration = _registration(db, company)
    invoice = _outward_invoice(db, company)
    result = returns.prepare(db, company_id=company.id, user_id=user.id,
        registration_id=registration.id, tax_period="202605", return_type="GSTR1")
    assert result["financial_year"] == "2026-27"
    assert result["summary"]["categories"]["B2B"]["taxable_value"] == "100.00"
    assert result["summary"]["tax_components"] == {"igst": "0.00", "cgst": "9.00", "sgst": "9.00", "cess": "0.00"}
    assert result["status"] == "VALIDATION_REQUIRED"
    assert any(issue["rule_id"] == "invoice.supporting_evidence_missing" for issue in result["issues"])
    repeated = returns.prepare(db, company_id=company.id, user_id=user.id,
        registration_id=registration.id, tax_period="202605", return_type="GSTR1")
    assert repeated["id"] == result["id"]
    assert repeated["source_hash"] == result["source_hash"]
    assert result["sources"][0]["source_id"] == invoice.id


def test_registration_scoping_and_revision_preserve_prior_snapshot(db):
    user = make_user(db, "gst-return-tenant@example.test")
    company = make_company(db, user, number=42)
    other = make_company(db, make_user(db, "gst-return-other@example.test"), number=43)
    registration = _registration(db, company)
    result = returns.prepare(db, company_id=company.id, user_id=user.id,
        registration_id=registration.id, tax_period="202605", return_type="GSTR1")
    with pytest.raises(NotFoundError): returns.detail(db, other.id, result["id"])
    with pytest.raises(NotFoundError): returns.prepare(db, company_id=other.id, user_id=user.id,
        registration_id=registration.id, tax_period="202605", return_type="GSTR1")
    _outward_invoice(db, company, number="S-2")
    with pytest.raises(ConflictError): returns.prepare(db, company_id=company.id, user_id=user.id,
        registration_id=registration.id, tax_period="202605", return_type="GSTR1")
    revised = returns.prepare(db, company_id=company.id, user_id=user.id,
        registration_id=registration.id, tax_period="202605", return_type="GSTR1", controlled_revision=True)
    assert revised["version"] == 2
    versions = db.execute(select(GstReturnPreparation).where(
        GstReturnPreparation.company_id == company.id).order_by(GstReturnPreparation.version)).scalars().all()
    assert len(versions) == 2 and versions[0].status == "SUPERSEDED"


def test_company_can_have_multiple_state_scoped_gst_registrations(db):
    from app.core.decimal_utils import compute_gstin_check_digit
    user = make_user(db, "gst-return-multiple-regs@example.test")
    company = make_company(db, user, number=49)
    first = _registration(db, company)
    prefix = "29AABCS8888F1Z"
    second_gstin = prefix + compute_gstin_check_digit(prefix)
    second = returns.ensure_registration(db, company.id, user_id=user.id, gstin=second_gstin,
        state_code="29", display_name="Synthetic second state")
    assert first.id != second.id
    assert {item["gstin"] for item in returns.list_registrations(db, company.id)} == {company.gstin, second_gstin}
    with pytest.raises(ValidationError):
        returns.ensure_registration(db, company.id, user_id=user.id, gstin=second_gstin, state_code="27")


def test_gstr3b_keeps_purchase_matching_distinct_from_human_itc_and_approval(db):
    user = make_user(db, "gst-return-itc@example.test")
    company = make_company(db, user, number=44)
    registration = _registration(db, company)
    invoice = Invoice(company_id=company.id, invoice_number="P-1", invoice_date=date(2026, 5, 5),
        vendor_name_extracted="Synthetic Vendor", vendor_gstin_extracted=company.gstin,
        buyer_gstin_extracted=company.gstin, taxable_amount=Decimal("100"), cgst_amount=Decimal("9"),
        sgst_amount=Decimal("9"), igst_amount=Decimal("0"), cess_amount=Decimal("0"), total_amount=Decimal("118"))
    db.add(invoice); db.flush()
    gstr = Gstr2bRecord(company_id=company.id, return_period="202605", supplier_gstin=company.gstin,
        supplier_name="Synthetic Vendor", invoice_number="P-1", invoice_date=invoice.invoice_date,
        taxable_value=Decimal("100"), cgst_amount=Decimal("9"), sgst_amount=Decimal("9"),
        igst_amount=Decimal("0"), cess_amount=Decimal("0"), total_tax=Decimal("18"))
    db.add(gstr); db.flush()
    recon = GstReconciliation(company_id=company.id, invoice_id=invoice.id, gstr2b_record_id=gstr.id,
        match_status="MATCHED", tax_variance=Decimal("0"), taxable_variance=Decimal("0"),
        mismatch_reasons=[], return_period="202605", reconciliation_key="synthetic-p1",
        match_method="TEST", comparison_json={}, decision_status="CONFIRMED",
        itc_eligibility="PENDING_REVIEW", itc_decision_source="HUMAN_REQUIRED")
    db.add(recon); db.flush()
    result = returns.prepare(db, company_id=company.id, user_id=user.id,
        registration_id=registration.id, tax_period="202605", return_type="GSTR3B")
    assert result["summary"]["purchase_invoice_tax"]["cgst"] == "9.00"
    assert result["summary"]["human_approved_eligible_itc"]["cgst"] == "0.00"
    assert result["summary"]["pending_itc_reviews"] == 1
    assert any(issue["rule_id"] == "itc.pending_human_decision" for issue in result["issues"])
    assert result["summary"]["outward_supplies"]["invoice_count"] == 0


def test_review_state_machine_requires_distinct_human_approval(db):
    user = make_user(db, "gst-return-review@example.test")
    company = make_company(db, user, number=45)
    registration = _registration(db, company)
    _, _, snapshot_hash, snapshot_sources = returns._snapshot(db, company.id, registration, "202605", "GSTR3B")
    # Seed a clean synthetic snapshot to exercise the review transition guard independently.
    preparation = GstReturnPreparation(id=new_uuid(), company_id=company.id,
        registration_id=registration.id, financial_year="2026-27", tax_period="202605",
        return_type="GSTR3B", version=1, status="READY_FOR_REVIEW",
        ruleset_version=returns.RULESET_VERSION, calculation_at=utcnow(), prepared_by_user_id=user.id,
        summary_json={}, sources_json=snapshot_sources, issues_json=[], source_hash=snapshot_hash)
    db.add(preparation); db.flush()
    result = {"id": preparation.id}
    reviewed = returns.transition(db, company_id=company.id, user_id=user.id, role="OWNER",
        preparation_id=result["id"], action="SUBMIT_REVIEW", comments="Initial reviewer check.")
    assert reviewed["status"] == "REVIEWED"
    with pytest.raises(ConflictError): returns.transition(db, company_id=company.id, user_id=user.id,
        role="OWNER", preparation_id=result["id"], action="APPROVE", comments="Attempt approval.")
    approver = make_user(db, "gst-return-approver@example.test")
    from app.models.membership import CompanyMembership, UserRole
    db.add(CompanyMembership(company_id=company.id, user_id=approver.id, role=UserRole.ACCOUNTANT.value)); db.flush()
    approved = returns.transition(db, company_id=company.id, user_id=approver.id, role="ACCOUNTANT",
        preparation_id=result["id"], action="APPROVE", comments="Reviewed synthetic preparation.")
    assert approved["status"] == "APPROVED"
    locked = returns.transition(db, company_id=company.id, user_id=approver.id, role="ACCOUNTANT",
        preparation_id=result["id"], action="LOCK")
    assert locked["status"] == "LOCKED"
    assert len(returns.history(db, company.id, result["id"])) == 3


def test_copilot_reads_saved_return_status_and_is_company_scoped(db):
    user = make_user(db, "gst-return-copilot@example.test")
    company = make_company(db, user, number=46)
    registration = _registration(db, company)
    prepared = returns.prepare(db, company_id=company.id, user_id=user.id,
        registration_id=registration.id, tax_period="202605", return_type="GSTR3B")
    intent = CopilotIntentRequest(intent=CopilotIntent.GET_GSTR3B_RETURN_SUMMARY,
        tax_period="202605", return_type_filter="GSTR3B")
    tool = accounting_copilot.TOOL_REGISTRY[intent.intent]
    response = tool.handler(db, company.id, intent)
    assert response.records[0]["preparation_id"] == prepared["id"]
    assert response.records[0]["status"] == prepared["status"]
    assert response.records[0]["summary"] == prepared["summary"]
    assert accounting_copilot._deterministic_intent("show my GSTR-3B summary for 2026-05", 4).intent == CopilotIntent.GET_GSTR3B_RETURN_SUMMARY
    other = make_company(db, make_user(db, "gst-return-copilot-other@example.test"), number=47)
    assert tool.handler(db, other.id, intent).records == []


def test_review_required_item_acknowledgement_is_audited_and_errors_remain_blocking(db):
    user = make_user(db, "gst-return-issue@example.test")
    company = make_company(db, user, number=48)
    registration = _registration(db, company)
    _, _, snapshot_hash, snapshot_sources = returns._snapshot(db, company.id, registration, "202605", "GSTR3B")
    preparation = GstReturnPreparation(id=new_uuid(), company_id=company.id,
        registration_id=registration.id, financial_year="2026-27", tax_period="202605",
        return_type="GSTR3B", version=1, status="VALIDATION_REQUIRED",
        ruleset_version=returns.RULESET_VERSION, calculation_at=utcnow(), prepared_by_user_id=user.id,
        summary_json={}, sources_json=snapshot_sources, issues_json=[{
            "rule_id": "test.review", "severity": "REVIEW_REQUIRED", "resolution_status": "OPEN"}],
        source_hash=snapshot_hash)
    db.add(preparation); db.flush()
    acknowledged = returns.resolve_issue(db, company_id=company.id, user_id=user.id, role="OWNER",
        preparation_id=preparation.id, issue_index=0, comments="Reviewed synthetic evidence.")
    assert acknowledged["issues"][0]["resolution_status"] == "ACKNOWLEDGED"
    assert acknowledged["status"] == "READY_FOR_REVIEW"
    assert returns.history(db, company.id, preparation.id)[0]["action"] == "ACKNOWLEDGE_ISSUE"
    acknowledged["issues"][0]["severity"] = "ERROR"
    preparation.issues_json = acknowledged["issues"]
    preparation.status = "VALIDATION_REQUIRED"
    db.flush()
    with pytest.raises(ConflictError): returns.resolve_issue(db, company_id=company.id, user_id=user.id,
        role="OWNER", preparation_id=preparation.id, issue_index=0, comments="Cannot waive blocking error.")
