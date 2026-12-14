"""Deterministic, evidence-linked monthly GST return preparation."""

from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
import re
import calendar
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.decimal_utils import validate_gstin
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.models.company import Company
from app.models.gst_reconciliation import GstReconciliation
from app.models.gst_returns import GstRegistration, GstReturnPreparation, GstReturnReviewDecision
from app.models.invoice import Invoice, InvoiceLineItem
from app.models.invoice_evidence import InvoiceFieldEvidence
from app.models.gstr2b import Gstr2bRecord
from app.services.audit_service import record_audit_event
from app.models.base import new_uuid, utcnow

RULESET_VERSION = "gst-preparation-1.0"
CENT = Decimal("0.01")
TAX_COMPONENTS = ("igst", "cgst", "sgst", "cess")
REVIEW_ROLES = {"OWNER", "ACCOUNTANT", "CA_REVIEWER"}


def period_bounds(period: str) -> tuple[date, date]:
    if not re.fullmatch(r"20\d{4}", period or "") or not 1 <= int(period[4:]) <= 12:
        raise ValidationError("Tax period must use YYYYMM format.")
    year, month = int(period[:4]), int(period[4:])
    start = date(year, month, 1)
    end = date(year, month, calendar.monthrange(year, month)[1])
    return start, end


def _money(value: Decimal | None) -> str | None:
    return str(Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)) if value is not None else None


def _issue(rule_id: str, severity: str, explanation: str, source_id: str | None = None,
           expected: Any = None, actual: Any = None) -> dict[str, Any]:
    return {"rule_id": rule_id, "rule_version": RULESET_VERSION, "severity": severity,
            "explanation": explanation, "source_ids": [source_id] if source_id else [],
            "evidence": {"source_id": source_id} if source_id else {},
            "expected": expected, "actual": actual, "resolution_status": "OPEN"}


def ensure_registration(db: Session, company_id: str, *, user_id: str, gstin: str | None = None,
                        state_code: str | None = None, display_name: str | None = None) -> GstRegistration:
    company = db.execute(select(Company).where(Company.id == company_id)).scalar_one_or_none()
    if not company:
        raise NotFoundError("Company not found.")
    value = (gstin or company.gstin).strip().upper()
    state = state_code or (value[:2] if len(value) >= 2 else company.state_code)
    if not validate_gstin(value) or not re.fullmatch(r"\d{2}", state) or value[:2] != state:
        raise ValidationError("Provide a valid GSTIN and two-digit registration state code.")
    existing = db.execute(select(GstRegistration).where(GstRegistration.company_id == company_id,
        GstRegistration.gstin == value)).scalar_one_or_none()
    if existing:
        return existing
    registration = GstRegistration(id=new_uuid(), company_id=company_id, gstin=value, state_code=state,
        display_name=display_name, is_active=True)
    db.add(registration)
    try:
        db.flush()
        record_audit_event(db, company_id=company_id, actor_user_id=user_id, actor_type="USER", action="GST_REGISTRATION_CREATED",
            entity_type="GstRegistration", entity_id=registration.id,
            summary="GST registration added for return preparation", details_json={"gstin": value})
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.execute(select(GstRegistration).where(GstRegistration.company_id == company_id,
            GstRegistration.gstin == value)).scalar_one_or_none()
        if existing:
            return existing
        raise ConflictError("GST registration changed concurrently; retry the request.") from None
    db.refresh(registration)
    return registration


def list_registrations(db: Session, company_id: str) -> list[dict[str, Any]]:
    rows = db.execute(select(GstRegistration).where(GstRegistration.company_id == company_id)
                      .order_by(GstRegistration.gstin)).scalars().all()
    return [{"id": x.id, "gstin": x.gstin, "state_code": x.state_code,
             "display_name": x.display_name, "is_active": x.is_active} for x in rows]


def _financial_year(period: str) -> str:
    year, month = int(period[:4]), int(period[4:])
    start = year if month >= 4 else year - 1
    return f"{start}-{str(start + 1)[-2:]}"


def _snapshot(db: Session, company_id: str, registration: GstRegistration, period: str,
              return_type: str) -> tuple[dict[str, Any], list[dict[str, Any]], str, list[dict[str, Any]]]:
    start, end = period_bounds(period)
    issues: list[dict[str, Any]] = []
    sources: list[dict[str, Any]] = []
    by_category: dict[str, dict[str, Any]] = {}
    tax_totals = {key: Decimal("0.00") for key in TAX_COMPONENTS}
    taxable_total = Decimal("0.00")

    if return_type == "GSTR1":
        invoices = db.execute(select(Invoice).where(Invoice.company_id == company_id,
            Invoice.invoice_date >= start, Invoice.invoice_date <= end,
            Invoice.vendor_gstin_extracted == registration.gstin,
            Invoice.workflow_status.in_(("RECONCILED", "READY_FOR_APPROVAL", "APPROVED_POSTED")))
            .order_by(Invoice.invoice_date, Invoice.invoice_number, Invoice.id)).scalars().all()
        if not invoices:
            issues.append(_issue("gstr1.source_population_unverified", "REVIEW_REQUIRED",
                "No supported outward invoices were found. The current model cannot prove that the outward supply population is complete."))
        else:
            issues.append(_issue("gstr1.outward_direction_requires_review", "REVIEW_REQUIRED",
                "The current invoice model has no explicit sales/purchase direction field. Supplier GSTIN matching identifies candidate outward records for human verification."))
        seen: set[str] = set()
        identities: set[tuple[str, str]] = set()
        for invoice in invoices:
            if invoice.id in seen:
                issues.append(_issue("return.duplicate_source", "ERROR", "Invoice source appears more than once.", invoice.id))
                continue
            seen.add(invoice.id)
            identity = ((invoice.buyer_gstin_extracted or "").strip().upper(),
                        re.sub(r"[^A-Z0-9]", "", invoice.invoice_number.upper()))
            if identity in identities:
                issues.append(_issue("invoice.duplicate_identity", "ERROR",
                    "More than one outward source has the same recipient and normalized invoice number.", invoice.id))
            identities.add(identity)
            notes = (invoice.document_type or "").upper()
            if notes not in {"INVOICE", "TAX_INVOICE", "CREDIT_NOTE", "DEBIT_NOTE"}:
                issues.append(_issue("return.unsupported_document_type", "REVIEW_REQUIRED",
                    "Document type is absent or unsupported for GSTR-1 preparation.", invoice.id, actual=invoice.document_type))
                continue
            sign = Decimal("-1") if notes == "CREDIT_NOTE" else Decimal("1")
            recipient = (invoice.buyer_gstin_extracted or "").strip().upper()
            if recipient and validate_gstin(recipient):
                category = "B2B"
            elif not recipient:
                category = "REVIEW_REQUIRED"
                issues.append(_issue("gstr1.recipient_classification_missing", "REVIEW_REQUIRED",
                    "Recipient GSTIN is missing; unregistered/B2C treatment cannot be assumed.", invoice.id))
            else:
                category = "REVIEW_REQUIRED"
                issues.append(_issue("gstr1.recipient_gstin_invalid", "ERROR",
                    "Recipient GSTIN is present but invalid.", invoice.id, actual=recipient))
            pos = invoice.place_of_supply_state_code
            if not pos:
                issues.append(_issue("gstr1.place_of_supply_missing", "REVIEW_REQUIRED",
                    "Place of supply is not available; tax treatment cannot be determined safely.", invoice.id))
            taxes = {"igst": invoice.igst_amount, "cgst": invoice.cgst_amount,
                     "sgst": invoice.sgst_amount, "cess": invoice.cess_amount}
            source_tax = sum(taxes.values(), Decimal("0.00"))
            if invoice.taxable_amount is None:
                issues.append(_issue("invoice.taxable_value_missing", "ERROR", "Taxable value is unavailable.", invoice.id))
            if taxes["igst"] and (taxes["cgst"] or taxes["sgst"]):
                issues.append(_issue("gst.tax_component_conflict", "ERROR",
                    "IGST and CGST/SGST are both present on one invoice.", invoice.id))
            if pos and pos != registration.state_code:
                if not taxes["igst"] or taxes["cgst"] or taxes["sgst"]:
                    issues.append(_issue("gst.interstate_component_mismatch", "REVIEW_REQUIRED",
                        "Place-of-supply state differs from registration state but source tax components are not clearly interstate.", invoice.id))
            elif pos and pos == registration.state_code and taxes["igst"]:
                issues.append(_issue("gst.intrastate_component_mismatch", "REVIEW_REQUIRED",
                    "Place-of-supply state matches registration but IGST is present.", invoice.id))
            evidences = db.execute(select(InvoiceFieldEvidence.id, InvoiceFieldEvidence.field_name)
                .where(InvoiceFieldEvidence.company_id == company_id, InvoiceFieldEvidence.invoice_id == invoice.id)
                .order_by(InvoiceFieldEvidence.field_name, InvoiceFieldEvidence.id)).all()
            evidence_versions = db.execute(select(InvoiceFieldEvidence.id, InvoiceFieldEvidence.field_name,
                InvoiceFieldEvidence.extracted_value, InvoiceFieldEvidence.source_text,
                InvoiceFieldEvidence.verification_status).where(
                InvoiceFieldEvidence.company_id == company_id, InvoiceFieldEvidence.invoice_id == invoice.id)
                .order_by(InvoiceFieldEvidence.field_name, InvoiceFieldEvidence.id)).all()
            evidence_digest = hashlib.sha256(json.dumps([{
                "id": item.id, "field": item.field_name,
                "value_hash": hashlib.sha256((item.extracted_value or "").encode()).hexdigest(),
                "source_hash": hashlib.sha256((item.source_text or "").encode()).hexdigest(),
                "verification_status": item.verification_status,
            } for item in evidence_versions], sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            if not evidences:
                issues.append(_issue("invoice.supporting_evidence_missing", "REVIEW_REQUIRED",
                    "No field-level evidence records are linked to this invoice.", invoice.id))
            lines = db.execute(select(InvoiceLineItem).where(InvoiceLineItem.company_id == company_id,
                InvoiceLineItem.invoice_id == invoice.id).order_by(InvoiceLineItem.line_number)).scalars().all()
            if not lines:
                issues.append(_issue("invoice.lines_missing", "REVIEW_REQUIRED",
                    "Invoice has no line-level HSN/SAC evidence for detailed classification.", invoice.id))
            else:
                for field, header_amount in (("taxable_amount", invoice.taxable_amount),
                    ("cgst_amount", invoice.cgst_amount), ("sgst_amount", invoice.sgst_amount),
                    ("igst_amount", invoice.igst_amount)):
                    line_total = sum((getattr(line, field) for line in lines), Decimal("0.00"))
                    if line_total != header_amount:
                        issues.append(_issue("invoice.line_header_tax_mismatch", "WARNING",
                            f"Line item {field} total differs from the invoice header.", invoice.id,
                            expected=_money(header_amount), actual=_money(line_total)))
            for line in lines:
                if not line.hsn_sac_code:
                    issues.append(_issue("invoice.hsn_sac_missing", "REVIEW_REQUIRED",
                        "Line item HSN/SAC is missing.", line.id))
                if line.taxable_amount > 0 and line.gst_rate == 0:
                    issues.append(_issue("invoice.zero_rate_treatment_unclassified", "REVIEW_REQUIRED",
                        "A zero tax rate is present, but the source model cannot distinguish zero-rated, nil-rated, exempt, or missing rate treatment.", line.id))
                expected_line_total = line.taxable_amount + line.cgst_amount + line.sgst_amount + line.igst_amount
                if line.line_total != expected_line_total:
                    issues.append(_issue("invoice.line_tax_arithmetic_mismatch", "WARNING",
                        "Line total differs from taxable value plus available CGST, SGST, and IGST components.", line.id,
                        expected=_money(expected_line_total), actual=_money(line.line_total)))
            row = {"source_type": "Invoice", "source_id": invoice.id, "invoice_number": invoice.invoice_number,
                "invoice_date": invoice.invoice_date.isoformat(), "registration_gstin": registration.gstin,
                "recipient_gstin": recipient or None, "place_of_supply_state_code": pos,
                "category": category, "document_type": notes,
                "taxable_value": _money(invoice.taxable_amount * sign),
                "tax_rate": None, "cgst": _money(invoice.cgst_amount * sign),
                "sgst": _money(invoice.sgst_amount * sign), "igst": _money(invoice.igst_amount * sign),
                "cess": _money(invoice.cess_amount * sign), "evidence_ids": [x.id for x in evidences],
                "line_items": [{"id": line.id, "description": line.description, "hsn_sac": line.hsn_sac_code,
                    "taxable_value": _money(line.taxable_amount * sign), "tax_rate": str(line.gst_rate),
                    "cgst": _money(line.cgst_amount * sign), "sgst": _money(line.sgst_amount * sign),
                    "igst": _money(line.igst_amount * sign), "cess": None,
                    "quantity": str(line.quantity)} for line in lines],
                "evidence_digest": evidence_digest, "workflow_status": invoice.workflow_status,
                "source_updated_at": invoice.updated_at.isoformat() if invoice.updated_at else None,
                "document_id": invoice.document_id}
            sources.append(row)
            bucket = by_category.setdefault(category, {"invoice_count": 0, "taxable_value": Decimal("0.00"),
                **{key: Decimal("0.00") for key in TAX_COMPONENTS}, "source_ids": []})
            bucket["invoice_count"] += 1
            bucket["taxable_value"] += invoice.taxable_amount * sign
            bucket["source_ids"].append(invoice.id)
            taxable_total += invoice.taxable_amount * sign
            for key, value in taxes.items():
                bucket[key] += value * sign
                tax_totals[key] += value * sign
            if notes == "CREDIT_NOTE":
                issues.append(_issue("gstr1.credit_note_original_reference_missing", "REVIEW_REQUIRED",
                    "The current invoice model does not link a credit note to its original invoice.", invoice.id))
        summary = {"taxable_turnover": _money(taxable_total), "tax_components": {k: _money(v) for k, v in tax_totals.items()},
            "categories": {name: {**{k: v for k, v in bucket.items() if k not in {"taxable_value", *TAX_COMPONENTS}},
                "taxable_value": _money(bucket["taxable_value"]), **{k: _money(bucket[k]) for k in TAX_COMPONENTS}}
                for name, bucket in sorted(by_category.items())}, "invoice_count": len(sources)}
    else:
        reconciliations = db.execute(select(GstReconciliation, Invoice).join(Invoice,
            (Invoice.company_id == GstReconciliation.company_id) & (Invoice.id == GstReconciliation.invoice_id))
            .where(GstReconciliation.company_id == company_id, GstReconciliation.return_period == period)
            .order_by(Invoice.invoice_date, Invoice.invoice_number, Invoice.id)).all()
        books_tax = {key: Decimal("0.00") for key in TAX_COMPONENTS}
        gstr2b_tax = {key: Decimal("0.00") for key in TAX_COMPONENTS}
        matched_gstr2b_tax = {key: Decimal("0.00") for key in TAX_COMPONENTS}
        mismatched_gstr2b_tax = {key: Decimal("0.00") for key in TAX_COMPONENTS}
        eligible = {key: Decimal("0.00") for key in TAX_COMPONENTS}
        ineligible = {key: Decimal("0.00") for key in TAX_COMPONENTS}
        pending = 0
        included = 0
        missing_2b = 0
        missing_books_2b = 0
        matched_2b = 0
        mismatched_2b = 0
        ambiguous_2b = 0
        matched_record_ids: set[str] = set()
        ambiguous_record_ids: set[str] = set()
        other_mismatch_record_ids: set[str] = set()
        if not reconciliations:
            issues.append(_issue("gstr3b.purchase_population_unverified", "REVIEW_REQUIRED",
                "No reviewed purchase reconciliation records were found; absence of records is not treated as a zero ITC balance."))
        for reconciliation, invoice in reconciliations:
            tax = {"igst": invoice.igst_amount, "cgst": invoice.cgst_amount,
                   "sgst": invoice.sgst_amount, "cess": invoice.cess_amount}
            if invoice.workflow_status not in {"RECONCILED", "READY_FOR_APPROVAL", "APPROVED_POSTED"}:
                issues.append(_issue("itc.purchase_invoice_unreviewed", "REVIEW_REQUIRED",
                    "Purchase invoice has not reached an existing reviewed accounting workflow state.", invoice.id,
                    actual=invoice.workflow_status))
            if start <= invoice.invoice_date <= end:
                for key, value in tax.items(): books_tax[key] += value
            else:
                issues.append(_issue("itc.invoice_period_differs", "REVIEW_REQUIRED",
                    "The invoice date is outside the selected GSTR-2B period. Invoice-period recognition and ITC period are kept distinct for review.", invoice.id,
                    expected=period, actual=invoice.invoice_date.isoformat()))
            external = db.get(Gstr2bRecord, reconciliation.gstr2b_record_id) if reconciliation.gstr2b_record_id else None
            if external:
                if reconciliation.match_status in {"MATCHED", "MATCHED_WITH_TOLERANCE"}:
                    matched_record_ids.add(external.id)
                elif reconciliation.match_status == "AMBIGUOUS_MATCH": ambiguous_record_ids.add(external.id)
                else: other_mismatch_record_ids.add(external.id)
            else:
                missing_2b += 1
            if reconciliation.itc_eligibility == "ELIGIBLE":
                amount = reconciliation.eligible_itc_amount
                if amount is None:
                    pending += 1
                    issues.append(_issue("itc.eligible_amount_missing", "REVIEW_REQUIRED",
                        "Human eligibility decision has no eligible amount.", invoice.id))
                elif amount == sum(tax.values(), Decimal("0.00")):
                    for key in TAX_COMPONENTS: eligible[key] += tax[key]
                    included += 1
                else:
                    pending += 1
                    issues.append(_issue("itc.component_allocation_missing", "REVIEW_REQUIRED",
                        "Human-approved ITC total does not equal source tax components; component allocation is unavailable.", invoice.id,
                        expected=_money(sum(tax.values(), Decimal("0.00"))), actual=_money(amount)))
            elif reconciliation.itc_eligibility == "PARTIALLY_ELIGIBLE":
                if reconciliation.eligible_itc_amount is None:
                    pending += 1
                    issues.append(_issue("itc.partial_amount_missing", "ERROR",
                        "Partial ITC decision is missing the human-approved amount.", invoice.id))
                else:
                    pending += 1
                    issues.append(_issue("itc.partial_component_allocation_missing", "REVIEW_REQUIRED",
                        "Partial eligible ITC is recorded as a total; component allocation is unavailable for return summary.", invoice.id,
                        actual=_money(reconciliation.eligible_itc_amount)))
            elif reconciliation.itc_eligibility == "INELIGIBLE":
                for key in TAX_COMPONENTS: ineligible[key] += tax[key]
            else:
                pending += 1
                issues.append(_issue("itc.pending_human_decision", "REVIEW_REQUIRED",
                    "ITC eligibility has not been approved by a human reviewer.", invoice.id,
                    actual=reconciliation.itc_eligibility))
            sources.append({"source_type": "GstReconciliation", "source_id": reconciliation.id,
                "invoice_id": invoice.id, "invoice_number": invoice.invoice_number,
                "purchase_tax": {k: _money(v) for k, v in tax.items()},
                "gstr2b_id": reconciliation.gstr2b_record_id,
                "gstr2b_tax": {k: _money(getattr(external, f"{k}_amount")) for k in TAX_COMPONENTS} if external else None,
                "match_status": reconciliation.match_status, "decision_status": reconciliation.decision_status,
                "itc_eligibility": reconciliation.itc_eligibility,
                "eligible_itc_amount": _money(reconciliation.eligible_itc_amount),
                "itc_decision_reason": reconciliation.itc_decision_reason})
            if not external:
                issues.append(_issue("itc.gstr2b_missing", "REVIEW_REQUIRED",
                    "Purchase record has no linked GSTR-2B source.", invoice.id))
            elif reconciliation.match_status not in {"MATCHED", "MATCHED_WITH_TOLERANCE"}:
                issues.append(_issue("itc.gstr2b_mismatch", "REVIEW_REQUIRED",
                    "GSTR-2B reconciliation is not a clean match; this does not itself determine legal eligibility.", invoice.id,
                    actual=reconciliation.match_status))
        reconciled_invoice_ids = {invoice.id for _reconciliation, invoice in reconciliations}
        purchase_invoices = db.execute(select(Invoice).where(Invoice.company_id == company_id,
            Invoice.buyer_gstin_extracted == registration.gstin,
            Invoice.invoice_date >= start, Invoice.invoice_date <= end,
            Invoice.workflow_status.in_(("RECONCILED", "READY_FOR_APPROVAL", "APPROVED_POSTED")))
            .order_by(Invoice.invoice_date, Invoice.invoice_number, Invoice.id)).scalars().all()
        for invoice in purchase_invoices:
            if invoice.id in reconciled_invoice_ids:
                continue
            tax = {"igst": invoice.igst_amount, "cgst": invoice.cgst_amount,
                   "sgst": invoice.sgst_amount, "cess": invoice.cess_amount}
            for key, value in tax.items(): books_tax[key] += value
            missing_2b += 1
            pending += 1
            issues.append(_issue("itc.purchase_not_reconciled", "REVIEW_REQUIRED",
                "Reviewed purchase invoice has no GSTR-2B reconciliation or human ITC decision.", invoice.id))
            sources.append({"source_type": "Invoice", "source_id": invoice.id,
                "invoice_number": invoice.invoice_number, "invoice_date": invoice.invoice_date.isoformat(),
                "purchase_tax": {k: _money(v) for k, v in tax.items()}, "gstr2b_id": None,
                "itc_eligibility": "PENDING_REVIEW", "document_id": invoice.document_id})
        for record in db.execute(select(Gstr2bRecord).where(Gstr2bRecord.company_id == company_id,
                Gstr2bRecord.return_period == period)).scalars():
            for key in TAX_COMPONENTS:
                amount = getattr(record, f"{key}_amount")
                gstr2b_tax[key] += amount
                if record.id in matched_record_ids and record.id not in ambiguous_record_ids and record.id not in other_mismatch_record_ids:
                    matched_gstr2b_tax[key] += amount
                else:
                    mismatched_gstr2b_tax[key] += amount
            # GSTR-2B can include records without a company-book match; keep those visible.
            if not any(source.get("gstr2b_id") == record.id for source in sources):
                missing_books_2b += 1
                mismatched_2b += 1
                pending += 1
                issues.append(_issue("itc.unmatched_gstr2b_record", "REVIEW_REQUIRED",
                    "GSTR-2B record has no linked purchase reconciliation.", record.id))
                sources.append({"source_type": "Gstr2bRecord", "source_id": record.id,
                    "supplier_gstin": record.supplier_gstin, "invoice_number": record.invoice_number,
                    "taxable_value": _money(record.taxable_value),
                    "gstr2b_tax": {k: _money(getattr(record, f"{k}_amount")) for k in TAX_COMPONENTS},
                    "itc_availability": record.itc_availability})
            elif record.id in ambiguous_record_ids:
                ambiguous_2b += 1
            elif record.id in matched_record_ids and record.id not in other_mismatch_record_ids:
                matched_2b += 1
            else:
                mismatched_2b += 1
        net_itc = {k: eligible[k] for k in TAX_COMPONENTS}
        outward_summary, outward_issues, _, outward_sources = _snapshot(
            db, company_id, registration, period, "GSTR1")
        issues.extend(outward_issues)
        sources.extend(outward_sources)
        has_purchase_sources = bool(purchase_invoices or any(start <= invoice.invoice_date <= end
            for _reconciliation, invoice in reconciliations))
        has_itc_sources = bool(reconciliations)
        summary = {"outward_supplies": outward_summary,
            "purchase_invoice_tax": {k: _money(v) for k, v in books_tax.items()} if has_purchase_sources else {k: None for k in TAX_COMPONENTS},
            "gstr2b_tax": {k: _money(v) for k, v in gstr2b_tax.items()} if reconciliations or missing_books_2b else {k: None for k in TAX_COMPONENTS},
            "matched_gstr2b_tax": {k: _money(v) for k, v in matched_gstr2b_tax.items()} if reconciliations else {k: None for k in TAX_COMPONENTS},
            "mismatched_gstr2b_tax": {k: _money(v) for k, v in mismatched_gstr2b_tax.items()} if reconciliations or missing_books_2b else {k: None for k in TAX_COMPONENTS},
            "matched_gstr2b_records": matched_2b, "missing_gstr2b_records": missing_2b,
            "missing_books_gstr2b_records": missing_books_2b, "mismatched_gstr2b_records": mismatched_2b,
            "ambiguous_gstr2b_records": ambiguous_2b,
            "human_approved_eligible_itc": {k: _money(v) for k, v in eligible.items()} if has_itc_sources else {k: None for k in TAX_COMPONENTS},
            "itc_reversals": {k: None for k in TAX_COMPONENTS},
            "human_rejected_ineligible_itc": {k: _money(v) for k, v in ineligible.items()} if has_purchase_sources else {k: None for k in TAX_COMPONENTS},
            "net_itc": {k: _money(v) for k, v in net_itc.items()} if has_itc_sources else {k: None for k in TAX_COMPONENTS},
            "indicative_net_tax_before_adjustments": None,
            "pending_itc_reviews": pending, "eligible_source_count": included,
            "outward_taxable_supply": None,
            "net_tax_liability_status": "NOT_CALCULATED",
            "note": "Net tax liability is not calculated. The current workflow does not model statutory ITC set-off order, reversals, reverse charge, payment offsets, or a complete posted sales/purchase population."}
    fingerprint = {"registration_id": registration.id, "registration_gstin": registration.gstin,
        "registration_state_code": registration.state_code, "tax_period": period,
        "return_type": return_type, "ruleset_version": RULESET_VERSION, "sources": sources}
    source_hash = hashlib.sha256(json.dumps(fingerprint, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()
    return summary, issues, source_hash, sources


def _out(row: GstReturnPreparation, registration: GstRegistration, *, stale: bool = False) -> dict[str, Any]:
    return {"id": row.id, "registration_id": row.registration_id, "gstin": registration.gstin,
        "financial_year": row.financial_year, "tax_period": row.tax_period, "return_type": row.return_type,
        "version": row.version, "status": row.status, "ruleset_version": row.ruleset_version,
        "calculation_at": row.calculation_at.isoformat(), "prepared_by_user_id": row.prepared_by_user_id,
        "reviewed_by_user_id": row.reviewed_by_user_id, "approved_by_user_id": row.approved_by_user_id,
        "approved_at": row.approved_at.isoformat() if row.approved_at else None,
        "summary": row.summary_json, "sources": row.sources_json, "issues": row.issues_json,
        "source_hash": row.source_hash, "is_stale": stale}


def prepare(db: Session, *, company_id: str, user_id: str, registration_id: str,
            tax_period: str, return_type: str, controlled_revision: bool = False) -> dict[str, Any]:
    # Flush pending review edits first so the snapshot hash reflects the transaction's actual source state.
    db.flush()
    period_bounds(tax_period)
    if return_type not in {"GSTR1", "GSTR3B"}:
        raise ValidationError("Return type must be GSTR1 or GSTR3B.")
    registration = db.execute(select(GstRegistration).where(GstRegistration.company_id == company_id,
        GstRegistration.id == registration_id, GstRegistration.is_active.is_(True))).scalar_one_or_none()
    if not registration: raise NotFoundError("Active GST registration not found.")
    summary, issues, source_hash, sources = _snapshot(db, company_id, registration, tax_period, return_type)
    existing = db.execute(select(GstReturnPreparation).where(
        GstReturnPreparation.company_id == company_id,
        GstReturnPreparation.registration_id == registration_id,
        GstReturnPreparation.tax_period == tax_period,
        GstReturnPreparation.return_type == return_type)
        .order_by(GstReturnPreparation.version.desc()).limit(1)).scalar_one_or_none()
    if existing and existing.source_hash == source_hash and not controlled_revision:
        return _out(existing, registration)
    if existing and not controlled_revision:
        raise ConflictError("Source records changed since this preparation. Use controlled revision to create a new version.")
    if existing and existing.status in {"APPROVED", "LOCKED"} and not controlled_revision:
        raise ConflictError("Approved preparations are immutable; use controlled revision.")
    if existing and existing.status not in {"APPROVED", "LOCKED"}:
        old_status = existing.status
        existing.status = "SUPERSEDED"
        db.add(GstReturnReviewDecision(company_id=company_id, preparation_id=existing.id,
            actor_user_id=user_id, action="SUPERSEDE", previous_status=old_status,
            new_status="SUPERSEDED", comments="Superseded by controlled recalculation."))
    error_count = sum(x["severity"] == "ERROR" for x in issues)
    review_count = sum(x["severity"] == "REVIEW_REQUIRED" for x in issues)
    status = "VALIDATION_REQUIRED" if error_count or review_count else "READY_FOR_REVIEW"
    version = (existing.version + 1) if existing else 1
    row = GstReturnPreparation(id=new_uuid(), company_id=company_id, registration_id=registration_id,
        financial_year=_financial_year(tax_period), tax_period=tax_period, return_type=return_type,
        version=version, status=status, ruleset_version=RULESET_VERSION, calculation_at=utcnow(),
        prepared_by_user_id=user_id, summary_json=summary, sources_json=sources,
        issues_json=issues, source_hash=source_hash)
    db.add(row)
    db.flush()
    record_audit_event(db, company_id=company_id, actor_user_id=user_id, actor_type="USER", action="GST_RETURN_PREPARED",
        entity_type="GstReturnPreparation", entity_id=row.id,
        summary=f"Prepared {return_type} for {tax_period} version {version}",
        details_json={"registration_id": registration_id, "source_hash": source_hash,
                 "ruleset_version": RULESET_VERSION, "issue_count": len(issues)})
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        winner = db.execute(select(GstReturnPreparation).where(
            GstReturnPreparation.company_id == company_id,
            GstReturnPreparation.registration_id == registration_id,
            GstReturnPreparation.tax_period == tax_period,
            GstReturnPreparation.return_type == return_type)
            .order_by(GstReturnPreparation.version.desc()).limit(1)).scalar_one_or_none()
        if winner and winner.source_hash == source_hash:
            return _out(winner, registration)
        raise ConflictError("A concurrent return preparation was created; refresh the preparation list.") from None
    db.refresh(row)
    return _out(row, registration)


def list_preparations(db: Session, company_id: str, *, registration_id: str | None = None,
                      tax_period: str | None = None, offset: int = 0, limit: int = 50) -> dict[str, Any]:
    query = select(GstReturnPreparation, GstRegistration).join(GstRegistration,
        (GstRegistration.company_id == GstReturnPreparation.company_id) &
        (GstRegistration.id == GstReturnPreparation.registration_id)).where(GstReturnPreparation.company_id == company_id)
    if registration_id: query = query.where(GstReturnPreparation.registration_id == registration_id)
    if tax_period: period_bounds(tax_period); query = query.where(GstReturnPreparation.tax_period == tax_period)
    total = len(db.execute(query).all())
    rows = db.execute(query.order_by(GstReturnPreparation.tax_period.desc(), GstReturnPreparation.return_type,
        GstReturnPreparation.version.desc()).offset(offset).limit(limit)).all()
    items = []
    for row, registration in rows:
        _, _, current_hash, _ = _snapshot(db, company_id, registration, row.tax_period, row.return_type)
        items.append(_out(row, registration, stale=current_hash != row.source_hash))
    return {"items": items, "total": total,
            "offset": offset, "limit": limit}


def detail(db: Session, company_id: str, preparation_id: str) -> dict[str, Any]:
    result = db.execute(select(GstReturnPreparation, GstRegistration).join(GstRegistration,
        (GstRegistration.company_id == GstReturnPreparation.company_id) &
        (GstRegistration.id == GstReturnPreparation.registration_id)).where(
            GstReturnPreparation.company_id == company_id, GstReturnPreparation.id == preparation_id)).one_or_none()
    if not result: raise NotFoundError("GST return preparation not found.")
    row, registration = result
    _, _, current_hash, _ = _snapshot(db, company_id, registration, row.tax_period, row.return_type)
    return _out(row, registration, stale=current_hash != row.source_hash)


def transition(db: Session, *, company_id: str, user_id: str, role: str,
               preparation_id: str, action: str, comments: str | None = None) -> dict[str, Any]:
    row = db.execute(select(GstReturnPreparation).where(GstReturnPreparation.company_id == company_id,
        GstReturnPreparation.id == preparation_id).with_for_update()).scalar_one_or_none()
    if not row: raise NotFoundError("GST return preparation not found.")
    previous = row.status
    registration = db.execute(select(GstRegistration).where(GstRegistration.company_id == company_id,
        GstRegistration.id == row.registration_id)).scalar_one()
    _, _, current_hash, _ = _snapshot(db, company_id, registration, row.tax_period, row.return_type)
    if current_hash != row.source_hash:
        raise ConflictError("Source records changed after preparation. Recalculate with a controlled revision before review.")
    if action in {"SUBMIT_REVIEW", "APPROVE"} and len((comments or "").strip()) < 3:
        raise ValidationError("A review comment is required for submission and approval.")
    if action == "SUBMIT_REVIEW":
        if role not in REVIEW_ROLES or previous != "READY_FOR_REVIEW":
            raise ConflictError("Only an authorized reviewer may submit a validation-clean preparation for review.")
        row.status = "REVIEWED"; row.reviewed_by_user_id = user_id
    elif action == "APPROVE":
        if role not in REVIEW_ROLES or previous != "REVIEWED":
            raise ConflictError("Only an authorized reviewer may approve a preparation already submitted for review.")
        if row.reviewed_by_user_id == user_id:
            raise ConflictError("The reviewer who submitted this preparation cannot approve it.")
        row.status = "APPROVED"; row.approved_by_user_id = user_id; row.approved_at = utcnow()
    elif action == "LOCK":
        if role not in REVIEW_ROLES or previous != "APPROVED":
            raise ConflictError("Only an approved preparation can be locked.")
        row.status = "LOCKED"
    else:
        raise ValidationError("Unsupported preparation review action.")
    db.add(GstReturnReviewDecision(company_id=company_id, preparation_id=row.id,
        actor_user_id=user_id, action=action, previous_status=previous, new_status=row.status,
        comments=(comments or "").strip() or None))
    record_audit_event(db, company_id=company_id, actor_user_id=user_id, actor_type="USER", action=f"GST_RETURN_{action}",
        entity_type="GstReturnPreparation", entity_id=row.id,
        summary=f"GST return preparation {action.lower().replace('_', ' ')}",
        details_json={"previous_status": previous, "new_status": row.status, "version": row.version,
                 "comments": comments})
    db.commit(); db.refresh(row)
    return detail(db, company_id, row.id)


def resolve_issue(db: Session, *, company_id: str, user_id: str, role: str,
                  preparation_id: str, issue_index: int, comments: str) -> dict[str, Any]:
    row = db.execute(select(GstReturnPreparation).where(GstReturnPreparation.company_id == company_id,
        GstReturnPreparation.id == preparation_id).with_for_update()).scalar_one_or_none()
    if not row: raise NotFoundError("GST return preparation not found.")
    if role not in REVIEW_ROLES: raise ConflictError("Only an authorized reviewer may acknowledge a validation item.")
    if row.status in {"APPROVED", "LOCKED", "SUPERSEDED"}:
        raise ConflictError("Approved, locked, or superseded preparations are immutable.")
    registration = db.execute(select(GstRegistration).where(GstRegistration.company_id == company_id,
        GstRegistration.id == row.registration_id)).scalar_one()
    _, _, current_hash, _ = _snapshot(db, company_id, registration, row.tax_period, row.return_type)
    if current_hash != row.source_hash:
        raise ConflictError("Source records changed after preparation. Create a controlled revision first.")
    if issue_index < 0 or issue_index >= len(row.issues_json): raise NotFoundError("Validation item not found.")
    issues = [dict(x) for x in row.issues_json]
    issue = issues[issue_index]
    if issue.get("severity") == "ERROR":
        raise ConflictError("Blocking errors require corrected source data and a new controlled calculation.")
    if issue.get("resolution_status") == "ACKNOWLEDGED":
        return detail(db, company_id, row.id)
    issue["resolution_status"] = "ACKNOWLEDGED"
    issue["resolution"] = {"actor_user_id": user_id, "comments": comments.strip(), "at": utcnow().isoformat()}
    row.issues_json = issues
    previous = row.status
    blocking = any(x.get("severity") == "ERROR" or
        (x.get("severity") == "REVIEW_REQUIRED" and x.get("resolution_status") != "ACKNOWLEDGED") for x in issues)
    if not blocking: row.status = "READY_FOR_REVIEW"
    db.add(GstReturnReviewDecision(company_id=company_id, preparation_id=row.id,
        actor_user_id=user_id, action="ACKNOWLEDGE_ISSUE", previous_status=previous,
        new_status=row.status, comments=f"Issue {issue_index}: {comments.strip()}"))
    record_audit_event(db, company_id=company_id, actor_user_id=user_id, actor_type="USER",
        action="GST_RETURN_ISSUE_ACKNOWLEDGED", entity_type="GstReturnPreparation", entity_id=row.id,
        summary="GST return validation item acknowledged by reviewer",
        details_json={"issue_index": issue_index, "rule_id": issue.get("rule_id"),
            "previous_status": previous, "new_status": row.status, "comments": comments.strip()})
    db.commit(); db.refresh(row)
    return detail(db, company_id, row.id)


def history(db: Session, company_id: str, preparation_id: str) -> list[dict[str, Any]]:
    if not db.execute(select(GstReturnPreparation.id).where(GstReturnPreparation.company_id == company_id,
            GstReturnPreparation.id == preparation_id)).scalar_one_or_none():
        raise NotFoundError("GST return preparation not found.")
    return [{"id": x.id, "action": x.action, "previous_status": x.previous_status,
        "new_status": x.new_status, "actor_user_id": x.actor_user_id,
        "comments": x.comments, "decided_at": x.decided_at.isoformat()}
        for x in db.execute(select(GstReturnReviewDecision).where(
            GstReturnReviewDecision.company_id == company_id,
            GstReturnReviewDecision.preparation_id == preparation_id)
            .order_by(GstReturnReviewDecision.decided_at, GstReturnReviewDecision.id)).scalars()]
