from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.exceptions import ValidationError
from app.core.decimal_utils import compute_gstin_check_digit
from app.models.gst_reconciliation import GstReconciliation
from app.models.audit import AuditLog
from app.models.gstr2b import Gstr2bRecord
from app.models.invoice import Invoice
from app.models.journal import JournalEntry
from app.models.voucher import Voucher
from app.services import gst_reconciliation as gst
from conftest import make_company, make_user


def _invoice(db, company, *, number="INV-100", cgst="9.00", sgst="9.00"):
    invoice = Invoice(company_id=company.id, invoice_number=number, invoice_date=date(2026, 5, 10),
        vendor_name_extracted="Synthetic Supplier", vendor_gstin_extracted=company.gstin,
        taxable_amount=Decimal("100.00"), cgst_amount=Decimal(cgst), sgst_amount=Decimal(sgst),
        igst_amount=Decimal("0.00"), cess_amount=Decimal("0.00"), total_amount=Decimal("118.00"))
    db.add(invoice); db.flush()
    return invoice


def _gstr_record(db, company, *, number="INV-100", cgst="9.00", sgst="9.00"):
    record = Gstr2bRecord(company_id=company.id, return_period="202605", supplier_gstin=company.gstin,
        supplier_name="Synthetic Supplier", invoice_number=number, invoice_date=date(2026, 5, 10),
        taxable_value=Decimal("100.00"), cgst_amount=Decimal(cgst), sgst_amount=Decimal(sgst),
        igst_amount=Decimal("0.00"), cess_amount=Decimal("0.00"), total_tax=Decimal(cgst) + Decimal(sgst),
        itc_availability="AVAILABLE", filing_status="FILED", is_demo=False)
    db.add(record); db.flush()
    return record


def test_csv_preview_confirmation_is_idempotent_and_preserves_invalid_rows(db):
    company = make_company(db, make_user(db, "gst-import@example.test"))
    prefix = "27AABCM4411D1Z"
    gstin = prefix + compute_gstin_check_digit(prefix)
    csv_data = ("supplier_gstin,supplier_name,invoice_number,invoice_date,taxable_value,cgst,sgst,igst,cess\n"
        f"{gstin},Synthetic Vendor,AB-1,10/05/2026,100.00,9.00,9.00,0,0\n"
        f"{gstin},Synthetic Vendor,AB-1,10/05/2026,100.00,9.00,9.00,0,0\n"
        "bad,Missing GSTIN,,,not-money,-1,0,0,0\n").encode()
    preview = gst.preview_import(db, company_id=company.id, user_id=company.memberships[0].user_id,
        filename="synthetic.csv", return_period="202605", content=csv_data)
    assert preview["row_count"] == 3 and preview["valid_count"] == 1 and preview["invalid_count"] == 2
    confirmed = gst.confirm_import(db, company_id=company.id, user_id=company.memberships[0].user_id,
        batch_id=preview["id"])
    again = gst.confirm_import(db, company_id=company.id, user_id=company.memberships[0].user_id,
        batch_id=preview["id"])
    assert confirmed["inserted_count"] == 1 and again["status"] == "CONFIRMED"
    records = db.execute(select(Gstr2bRecord).where(Gstr2bRecord.company_id == company.id)).scalars().all()
    assert len(records) == 1 and records[0].total_tax == Decimal("18.00")


def test_reconciliation_component_mismatch_manual_confirmation_and_repeat_run(db):
    company = make_company(db, make_user(db, "gst-match@example.test"))
    invoice = _invoice(db, company)
    _gstr_record(db, company, cgst="10.00", sgst="8.00")
    summary = gst.run_reconciliation(db, company_id=company.id, user_id=company.memberships[0].user_id,
        return_period="202605")
    assert summary["counts"]["TAX_MISMATCH"] == 1
    result = db.execute(select(GstReconciliation).where(GstReconciliation.company_id == company.id)).scalar_one()
    assert result.invoice_id == invoice.id
    accepted = gst.decide_match(db, company_id=company.id, user_id=company.memberships[0].user_id,
        reconciliation_id=result.id, action="CONFIRM", reason="Reviewed synthetic source values.")
    assert accepted["decision_status"] == "CONFIRMED"
    repeated = gst.run_reconciliation(db, company_id=company.id, user_id=company.memberships[0].user_id,
        return_period="202605")
    assert repeated["counts"]["TAX_MISMATCH"] == 1
    assert gst.get_reconciliation(db, company.id, result.id)["decision_status"] == "CONFIRMED"
    assert invoice.taxable_amount == Decimal("100.00") and invoice.cgst_amount == Decimal("9.00")
    assert db.execute(select(Voucher).where(Voucher.company_id == company.id)).scalars().all() == []
    assert db.execute(select(JournalEntry).where(JournalEntry.company_id == company.id)).scalars().all() == []
    assert len(gst.history(db, company.id, result.id)) >= 1
    assert db.execute(select(AuditLog.id).where(AuditLog.company_id == company.id,
        AuditLog.action == "GSTR2B_RECONCILIATION_RUN")).first() is not None


def test_itc_decision_is_human_audited_and_capped_to_invoice_tax(db):
    company = make_company(db, make_user(db, "gst-itc@example.test"))
    invoice = _invoice(db, company)
    record = _gstr_record(db, company)
    result = gst._save_result(db, company_id=company.id, period="202605", invoice=invoice,
        record=record, status="MATCHED", method="EXACT_GSTIN_INVOICE")
    db.flush()
    decision = gst.decide_itc(db, company_id=company.id, user_id=company.memberships[0].user_id,
        reconciliation_id=result.id, eligibility="PARTIALLY_ELIGIBLE", eligible_amount=Decimal("5.25"),
        reason="Synthetic partial review.")
    assert decision["itc"]["eligible_amount"] == "5.25"
    with pytest.raises(ValidationError):
        gst.decide_itc(db, company_id=company.id, user_id=company.memberships[0].user_id,
            reconciliation_id=result.id, eligibility="PARTIALLY_ELIGIBLE", eligible_amount=Decimal("18.01"),
            reason="Exceeds source invoice tax.")
    assert gst.itc_summary(db, company.id, "202605")["human_decided_amount"] == "5.25"


def test_import_duplicate_hash_and_invalid_precision_are_rejected(db):
    company = make_company(db, make_user(db, "gst-duplicate@example.test"))
    prefix = "27AABCM4411D1Z"; gstin = prefix + compute_gstin_check_digit(prefix)
    content = ("supplier_gstin,supplier_name,invoice_number,invoice_date,taxable_value,cgst,sgst,igst\n"
        f"{gstin},Synthetic,1,2026-05-01,100.001,0,0,0\n").encode()
    preview = gst.preview_import(db, company_id=company.id, user_id=company.memberships[0].user_id,
        filename="bad.csv", return_period="202605", content=content)
    assert preview["invalid_count"] == 1
    repeated = gst.preview_import(db, company_id=company.id, user_id=company.memberships[0].user_id,
        filename="bad.csv", return_period="202605", content=content)
    assert repeated["id"] == preview["id"]


def test_tolerance_boundary_is_one_paise_and_cross_company_results_are_hidden(db):
    company = make_company(db, make_user(db, "gst-tolerance@example.test"), number=8)
    other = make_company(db, make_user(db, "gst-other@example.test"), number=9)
    invoice = _invoice(db, company)
    _gstr_record(db, company, number="INV/100", cgst="9.01", sgst="9.00")
    result = gst.run_reconciliation(db, company_id=company.id, user_id=company.memberships[0].user_id,
        return_period="202605")
    assert result["counts"]["MATCHED_WITH_TOLERANCE"] == 1
    reconciliation = db.execute(select(GstReconciliation).where(
        GstReconciliation.company_id == company.id)).scalar_one()
    with pytest.raises(Exception) as exc:
        gst.get_reconciliation(db, other.id, reconciliation.id)
    assert getattr(exc.value, "status_code", 404) == 404
    assert not db.execute(select(GstReconciliation).where(
        GstReconciliation.company_id == other.id)).scalars().all()


def test_unmatched_gstr_record_never_creates_book_invoice(db):
    company = make_company(db, make_user(db, "gst-missing-book@example.test"), number=10)
    _gstr_record(db, company, number="NO-BOOK-INVOICE")
    result = gst.run_reconciliation(db, company_id=company.id, user_id=company.memberships[0].user_id,
        return_period="202605")
    assert result["counts"]["MISSING_IN_BOOKS"] == 1
    assert db.execute(select(Invoice).where(Invoice.company_id == company.id)).scalars().all() == []
    assert db.execute(select(Voucher).where(Voucher.company_id == company.id)).scalars().all() == []
    assert db.execute(select(JournalEntry).where(JournalEntry.company_id == company.id)).scalars().all() == []


def test_missing_gstr_value_mismatch_duplicate_and_ambiguous_statuses(db):
    company = make_company(db, make_user(db, "gst-statuses@example.test"), number=12)
    missing = _invoice(db, company, number="BOOK-ONLY")
    missing.vendor_gstin_extracted = None
    mismatch = _invoice(db, company, number="VALUE-DIFF")
    _gstr_record(db, company, number="VALUE-DIFF", cgst="9.00", sgst="9.00")
    duplicate_a = _gstr_record(db, company, number="DUP-1")
    duplicate_b = _gstr_record(db, company, number="DUP/1")
    # A plausible date/value candidate with no exact invoice number produces an ambiguous result.
    _invoice(db, company, number="CAND-A")
    _invoice(db, company, number="CAND-B")
    ambiguous = _gstr_record(db, company, number="CAND-UNKNOWN")
    ambiguous.invoice_date = date(2026, 5, 11)
    # Move the exact-value record one rupee from the book value: candidate only, but a real mismatch.
    value_record = db.execute(select(Gstr2bRecord).where(Gstr2bRecord.company_id == company.id,
        Gstr2bRecord.invoice_number == "VALUE-DIFF")).scalar_one()
    value_record.taxable_value = Decimal("101.00")
    summary = gst.run_reconciliation(db, company_id=company.id, user_id=company.memberships[0].user_id,
        return_period="202605")
    assert summary["counts"]["VALUE_MISMATCH"] == 1
    assert summary["counts"]["POSSIBLE_DUPLICATE"] == 2
    assert summary["counts"]["AMBIGUOUS_MATCH"] == 1
    assert summary["counts"]["MISSING_IN_GSTR2B"] >= 1
    assert missing.id
    assert duplicate_a.id != duplicate_b.id


def test_unparseable_import_is_retained_as_failed_audited_batch(db):
    company = make_company(db, make_user(db, "gst-failed-import@example.test"), number=11)
    result = gst.preview_import(db, company_id=company.id, user_id=company.memberships[0].user_id,
        filename="bad-header.csv", return_period="202605", content=b"wrong,headers\n1,2\n")
    assert result["status"] == "FAILED"
    assert result["invalid_count"] == 1
    with pytest.raises(ValidationError):
        gst.confirm_import(db, company_id=company.id, user_id=company.memberships[0].user_id,
            batch_id=result["id"])
