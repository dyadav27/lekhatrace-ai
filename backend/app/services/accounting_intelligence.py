"""Explainable, tenant-scoped vendor matching and purchase voucher preparation."""

from difflib import SequenceMatcher
from decimal import Decimal
import re
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core.decimal_utils import INDIAN_STATE_CODES, calculate_tax, is_balanced, round_money
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.models.account import Account
from app.models.account_classification import InvoiceLineClassification
from app.models.account_classification import InvoiceLineClassification
from app.models.approval import ApprovalDecision
from app.models.company import Company
from app.models.gstr2b import Gstr2bRecord
from app.models.invoice import Invoice
from app.models.invoice_evidence import InvoiceFieldEvidence
from app.models.invoice_processing import InvoiceProcessingJob, ProcessingStatus
from app.models.vendor import Vendor
from app.models.vendor_rule import VendorAccountingRule
from app.models.voucher import Voucher, VoucherLine, VoucherStatus
from app.services.audit_service import record_audit_event

ZERO = Decimal("0.00")
_WORDS = re.compile(r"[^a-z0-9]+")


def _normalize_name(value: str | None) -> str:
    return " ".join(_WORDS.sub(" ", (value or "").casefold()).split())


def _normalize_invoice_number(value: str | None) -> str:
    return re.sub(r"[^A-Z0-9]", "", (value or "").upper())


def _amount(value: Decimal | None) -> Decimal:
    return round_money(value or ZERO)


def _get_reviewed_invoice(db: Session, company_id: str, invoice_id: str) -> tuple[Invoice, InvoiceProcessingJob]:
    invoice = db.execute(
        select(Invoice).options(selectinload(Invoice.line_items)).where(
            Invoice.id == invoice_id, Invoice.company_id == company_id,
        )
    ).scalar_one_or_none()
    if invoice is None:
        raise NotFoundError("Reviewed invoice not found.")
    job = db.execute(select(InvoiceProcessingJob).where(
        InvoiceProcessingJob.company_id == company_id,
        InvoiceProcessingJob.document_id == invoice.document_id,
        InvoiceProcessingJob.status == ProcessingStatus.REVIEWED.value,
    ).order_by(InvoiceProcessingJob.created_at.desc()).limit(1)).scalar_one_or_none()
    if job is None:
        raise ConflictError("Invoice must complete human extraction review before accounting classification.")
    return invoice, job


def match_vendor(db: Session, company_id: str, invoice: Invoice) -> dict[str, Any]:
    vendors = db.execute(select(Vendor).where(
        Vendor.company_id == company_id, Vendor.status == "ACTIVE",
    ).order_by(Vendor.id)).scalars().all()
    gstin = (invoice.vendor_gstin_extracted or "").strip().upper()
    if gstin:
        exact_gstin = [vendor for vendor in vendors if (vendor.gstin or "").upper() == gstin]
        if len(exact_gstin) == 1:
            vendor = exact_gstin[0]
            return {"status": "EXACT", "vendor_id": vendor.id, "vendor_name": vendor.legal_name,
                    "confidence": Decimal("1.0000"), "reason": "Supplier GSTIN exactly matches an active company vendor."}
    wanted = _normalize_name(invoice.vendor_name_extracted)
    if wanted:
        exact_names = [vendor for vendor in vendors if wanted in {
            _normalize_name(vendor.legal_name), _normalize_name(vendor.trade_name),
        }]
        if len(exact_names) == 1:
            vendor = exact_names[0]
            return {"status": "EXACT", "vendor_id": vendor.id, "vendor_name": vendor.legal_name,
                    "confidence": Decimal("0.9600"), "reason": "Normalized supplier name exactly matches one active company vendor."}
        ranked = sorted(
            ((max(SequenceMatcher(None, wanted, candidate).ratio() for candidate in {
                _normalize_name(vendor.legal_name), _normalize_name(vendor.trade_name),
            } if candidate), vendor) for vendor in vendors), key=lambda item: item[0], reverse=True,
        )
        if ranked and ranked[0][0] >= 0.68 and (len(ranked) == 1 or ranked[0][0] - ranked[1][0] >= 0.08):
            score, vendor = ranked[0]
            return {"status": "PROBABLE", "vendor_id": vendor.id, "vendor_name": vendor.legal_name,
                    "confidence": Decimal(str(round(score, 4))), "reason": "Supplier name is similar, but needs human confirmation."}
    return {"status": "UNRESOLVED", "vendor_id": None, "vendor_name": None,
            "confidence": Decimal("0.0000"), "reason": "No sufficiently reliable active company vendor match was found."}


def _classify_account(
    db: Session, company_id: str, vendor: Vendor | None, description: str,
) -> dict[str, Any]:
    accounts = db.execute(select(Account).where(
        Account.company_id == company_id, Account.is_active.is_(True), Account.account_type == "EXPENSE",
    ).order_by(Account.code)).scalars().all()
    by_id = {account.id: account for account in accounts}
    if vendor is not None:
        rule = db.execute(select(VendorAccountingRule).where(
            VendorAccountingRule.company_id == company_id,
            VendorAccountingRule.vendor_id == vendor.id,
            VendorAccountingRule.is_active.is_(True),
        ).order_by(VendorAccountingRule.confidence.desc(), VendorAccountingRule.id)).scalars().first()
        if rule and rule.account_id in by_id and rule.confidence >= Decimal("0.8000"):
            account = by_id[rule.account_id]
            return {"account_id": account.id, "account_code": account.code, "account_name": account.name,
                    "confidence": rule.confidence, "reason": "Matches a previously approved, active vendor accounting rule."}
        historical = db.execute(
            select(VoucherLine.account_id, func.count(VoucherLine.id).label("usage_count"))
            .join(Voucher, (Voucher.company_id == VoucherLine.company_id) & (Voucher.id == VoucherLine.voucher_id))
            .where(Voucher.company_id == company_id, Voucher.vendor_id == vendor.id,
                   Voucher.status == VoucherStatus.APPROVED.value, VoucherLine.account_id.in_(list(by_id)))
            .group_by(VoucherLine.account_id).order_by(func.count(VoucherLine.id).desc(), VoucherLine.account_id)
        ).all()
        usage = sum(int(row.usage_count) for row in historical)
        if historical and usage >= 2 and historical[0].usage_count / usage >= 0.75:
            account = by_id[historical[0].account_id]
            confidence = Decimal(str(round(historical[0].usage_count / usage, 4)))
            return {"account_id": account.id, "account_code": account.code, "account_name": account.name,
                    "confidence": confidence, "reason": f"Used in {historical[0].usage_count} of {usage} previously approved vouchers for this vendor."}
        if vendor.default_expense_account_id in by_id:
            account = by_id[vendor.default_expense_account_id]
            return {"account_id": account.id, "account_code": account.code, "account_name": account.name,
                    "confidence": Decimal("0.9000"), "reason": "Uses the vendor's configured default expense account."}

    # A simple token match is intentionally conservative; it never creates or changes an account.
    tokens = set(_normalize_name(description).split())
    ranked: list[tuple[float, Account, list[str]]] = []
    for account in accounts:
        account_tokens = set(_normalize_name(f"{account.code} {account.name} {account.sub_type or ''}").split())
        shared = sorted(tokens & account_tokens)
        if shared:
            score = len(shared) / max(1, len(tokens | account_tokens))
            ranked.append((score, account, shared))
    ranked.sort(key=lambda row: row[0], reverse=True)
    if ranked and ranked[0][0] >= 0.25 and (len(ranked) == 1 or ranked[0][0] - ranked[1][0] >= 0.08):
        score, account, shared = ranked[0]
        confidence = Decimal(str(min(0.79, round(0.45 + score, 4))))
        return {"account_id": account.id, "account_code": account.code, "account_name": account.name,
                "confidence": confidence, "reason": f"Description keywords matched: {', '.join(shared)}."}
    return {"account_id": None, "account_code": None, "account_name": None,
            "confidence": Decimal("0.0000"), "reason": "No approved vendor rule or clear chart-of-accounts match was found."}


def _line_evidence(job: InvoiceProcessingJob, index: int) -> dict[str, Any]:
    fields = (job.extraction_json or {}).get("line_items", [])
    if index >= len(fields):
        return {"page_number": None, "source_text": None, "bounding_box": None}
    row = fields[index]
    for key in ("description", "taxable_value", "line_total"):
        field = row.get(key, {}) if isinstance(row, dict) else {}
        evidence = field.get("evidence", []) if isinstance(field, dict) else []
        if evidence:
            source = evidence[0]
            return {name: source.get(name) for name in ("page_number", "source_text", "bounding_box", "coordinate_system")}
    return {"page_number": None, "source_text": None, "bounding_box": None}


def _accounting_proposal(db: Session, company_id: str, invoice: Invoice, job: InvoiceProcessingJob) -> dict[str, Any]:
    vendor_match = match_vendor(db, company_id, invoice)
    matched_vendor = None
    if vendor_match["status"] in {"EXACT", "PROBABLE"}:
        matched_vendor = db.get(Vendor, vendor_match["vendor_id"])
    rows = []
    line_ids = [line.id for line in invoice.line_items]
    saved_classifications = {row.invoice_line_id: row for row in db.execute(select(InvoiceLineClassification).where(
        InvoiceLineClassification.company_id == company_id,
        InvoiceLineClassification.invoice_line_id.in_(line_ids) if line_ids else InvoiceLineClassification.invoice_line_id == "",
    )).scalars().all()}
    active_accounts = {row.id: row for row in db.execute(select(Account).where(Account.company_id == company_id)).scalars().all()}
    for index, line in enumerate(invoice.line_items):
        suggestion = _classify_account(db, company_id, matched_vendor, line.description)
        saved = saved_classifications.get(line.id)
        proposed_account = active_accounts.get(saved.recommended_account_id) if saved and saved.recommended_account_id else None
        chosen_account = active_accounts.get(saved.decision_account_id) if saved and saved.decision_account_id else None
        rows.append({
            "source_invoice_line_id": line.id, "line_number": line.line_number,
            "description": line.description, "taxable_amount": str(_amount(line.taxable_amount)),
            "cgst_amount": str(_amount(line.cgst_amount)), "sgst_amount": str(_amount(line.sgst_amount)),
            "igst_amount": str(_amount(line.igst_amount)), "line_total": str(_amount(line.line_total)),
            "suggestion": suggestion, "evidence": _line_evidence(job, index),
            "classification": ({"account_id": proposed_account.id if proposed_account else None,
                                "account_code": proposed_account.code if proposed_account else None,
                                "account_name": proposed_account.name if proposed_account else None,
                                "explanation": saved.explanation, "evidence": saved.evidence_json,
                                "confidence": str(saved.confidence) if saved.confidence is not None else None,
                                "source": saved.recommendation_source, "provider": saved.provider_name,
                                "model": saved.model_name, "status": saved.decision or ("INSUFFICIENT_EVIDENCE" if saved.recommendation_source == "INSUFFICIENT_EVIDENCE" else "PROPOSED"),
                                "decision_account_id": chosen_account.id if chosen_account else None,
                                "decision_account_code": chosen_account.code if chosen_account else None,
                                "decision_account_name": chosen_account.name if chosen_account else None} if saved else None),
        })
    if not rows:
        suggestion = _classify_account(db, company_id, matched_vendor, invoice.vendor_name_extracted)
        rows.append({"source_invoice_line_id": None, "line_number": 1,
                     "description": f"Purchase invoice {invoice.invoice_number}",
                     "taxable_amount": str(_amount(invoice.taxable_amount)),
                     "cgst_amount": str(_amount(invoice.cgst_amount)), "sgst_amount": str(_amount(invoice.sgst_amount)),
                     "igst_amount": str(_amount(invoice.igst_amount)), "line_total": str(_amount(invoice.total_amount)),
                     "suggestion": suggestion, "evidence": {"page_number": None, "source_text": None, "bounding_box": None}})

    warnings: list[dict[str, str]] = []
    flagged_gst_evidence = db.execute(select(InvoiceFieldEvidence.id).where(
        InvoiceFieldEvidence.company_id == company_id, InvoiceFieldEvidence.invoice_id == invoice.id,
        InvoiceFieldEvidence.field_name.in_({"supplier_gstin", "place_of_supply", "taxable_value", "cgst", "sgst", "igst"}),
        InvoiceFieldEvidence.verification_status == "FLAGGED",
    ).limit(1)).scalar_one_or_none()
    if flagged_gst_evidence:
        warnings.append({"code": "GST_EVIDENCE_CONFLICT", "message": "A GST or taxable-value source field is flagged for manual verification."})
    if vendor_match["status"] != "EXACT":
        warnings.append({"code": "VENDOR_REVIEW", "message": "Confirm an existing company vendor before approval."})
    if any(not row["suggestion"]["account_id"] for row in rows):
        warnings.append({"code": "ACCOUNT_REVIEW", "message": "Choose an existing expense account for every purchase line."})

    company = db.get(Company, company_id)
    cgst, sgst, igst = _amount(invoice.cgst_amount), _amount(invoice.sgst_amount), _amount(invoice.igst_amount)
    cess = _amount(invoice.cess_amount)
    tax = cgst + sgst + igst + cess
    if cgst > ZERO and sgst > ZERO and igst > ZERO:
        warnings.append({"code": "GST_SPLIT_CONFLICT", "message": "CGST/SGST and IGST are all present; verify the invoice tax treatment."})
    if (cgst == ZERO) != (sgst == ZERO):
        warnings.append({"code": "GST_SPLIT_INCOMPLETE", "message": "CGST and SGST should both be present or both be zero."})
    if tax > ZERO and not invoice.vendor_gstin_extracted:
        warnings.append({"code": "GSTIN_MISSING", "message": "Supplier GSTIN is missing; verify registration and the tax invoice."})
    place = (invoice.place_of_supply_state_code or "").strip()
    if len(place) != 2 or not place.isdigit():
        place = next((code for code, name in INDIAN_STATE_CODES.items() if name.casefold() == (invoice.place_of_supply_extracted or "").strip().casefold()), "")
    if tax > ZERO and not place:
        warnings.append({"code": "PLACE_OF_SUPPLY_MISSING", "message": "Place of supply is missing; confirm intra-state or inter-state GST."})
    elif place and company and ((place == company.state_code and igst > ZERO) or (place != company.state_code and (cgst > ZERO or sgst > ZERO))):
        warnings.append({"code": "GST_PLACE_MISMATCH", "message": "Tax components do not agree with the company's state and place of supply."})

    computed_total = _amount(invoice.taxable_amount) + tax + _amount(invoice.other_charges) - _amount(invoice.discount_amount) + _amount(invoice.round_off)
    if computed_total < ZERO or abs(computed_total - _amount(invoice.total_amount)) > Decimal("0.01"):
        warnings.append({"code": "INVOICE_TOTAL_MISMATCH", "message": "Taxable value and GST/charges do not reconcile to the invoice total."})
    line_taxable = sum((_amount(line.taxable_amount) for line in invoice.line_items), ZERO)
    if invoice.line_items and abs(line_taxable - _amount(invoice.taxable_amount)) > Decimal("0.01"):
        warnings.append({"code": "LINE_TAXABLE_MISMATCH", "message": "Line taxable amounts do not equal the invoice taxable value."})
    line_taxes = tuple(sum((_amount(getattr(line, field)) for line in invoice.line_items), ZERO) for field in ("cgst_amount", "sgst_amount", "igst_amount"))
    header_taxes = (cgst, sgst, igst)
    if invoice.line_items and any(abs(lines - header) > Decimal("0.01") for lines, header in zip(line_taxes, header_taxes)):
        warnings.append({"code": "LINE_TAX_MISMATCH", "message": "Line GST amounts do not equal the invoice header tax breakdown."})
    line_rate_conflict = False
    for line in invoice.line_items:
        if line.gst_rate and line.gst_rate > ZERO:
            observed = _amount(line.cgst_amount) + _amount(line.sgst_amount) + _amount(line.igst_amount)
            if abs(calculate_tax(_amount(line.taxable_amount), line.gst_rate) - observed) > Decimal("0.02"):
                line_rate_conflict = True
                break
    if line_rate_conflict:
        warnings.append({"code": "LINE_GST_RATE_MISMATCH", "message": "A line GST amount does not agree with its extracted GST rate."})

    gstr = None
    if invoice.vendor_gstin_extracted:
        candidates = db.execute(select(Gstr2bRecord).where(
            Gstr2bRecord.company_id == company_id,
            Gstr2bRecord.supplier_gstin == invoice.vendor_gstin_extracted,
        ).order_by(Gstr2bRecord.return_period.desc(), Gstr2bRecord.id)).scalars().all()
        gstr = next((row for row in candidates if _normalize_invoice_number(row.invoice_number) == _normalize_invoice_number(invoice.invoice_number)), None)
    gstr2b_status = "NOT_FOUND"
    if gstr is None:
        warnings.append({"code": "GSTR2B_NOT_RECONCILED", "message": "No matching GSTR-2B record was found; purchase recognition remains separate from ITC reconciliation."})
    elif any(abs(_amount(getattr(gstr, field)) - amount) > Decimal("0.01") for field, amount in zip(
            ("taxable_value", "cgst_amount", "sgst_amount", "igst_amount", "cess_amount"),
            (_amount(invoice.taxable_amount), cgst, sgst, igst, cess))):
        gstr2b_status = "MISMATCH"
        warnings.append({"code": "GSTR2B_MISMATCH", "message": "GSTR-2B amounts differ from the invoice; reconcile separately. Purchase recognition remains available."})
    else:
        gstr2b_status = "MATCHED"

    return {
        "invoice": {"id": invoice.id, "document_id": invoice.document_id, "invoice_number": invoice.invoice_number,
                    "invoice_date": invoice.invoice_date.isoformat(), "supplier_name": invoice.vendor_name_extracted,
                    "supplier_gstin": invoice.vendor_gstin_extracted, "total_amount": str(_amount(invoice.total_amount)),
                    "taxable_amount": str(_amount(invoice.taxable_amount))},
        "vendor_match": vendor_match,
        "classifications": rows,
        "gst": {"taxable_amount": str(_amount(invoice.taxable_amount)), "cgst": str(cgst), "sgst": str(sgst),
                "igst": str(igst), "cess": str(cess), "other_charges": str(_amount(invoice.other_charges)),
                "discount": str(_amount(invoice.discount_amount)), "round_off": str(_amount(invoice.round_off)),
                "total": str(_amount(invoice.total_amount)), "gstr2b_matched": gstr2b_status == "MATCHED",
                "gstr2b_status": gstr2b_status},
        "warnings": warnings,
        "existing_voucher_id": db.execute(select(Voucher.id).where(
            Voucher.company_id == company_id, Voucher.invoice_id == invoice.id,
        )).scalar_one_or_none(),
    }


def get_accounting_proposal(db: Session, company_id: str, invoice_id: str) -> dict[str, Any]:
    invoice, job = _get_reviewed_invoice(db, company_id, invoice_id)
    proposal = _accounting_proposal(db, company_id, invoice, job)
    proposal["vendors"] = [{"id": row.id, "legal_name": row.legal_name, "gstin": row.gstin}
                            for row in db.execute(select(Vendor).where(
                                Vendor.company_id == company_id, Vendor.status == "ACTIVE",
                            ).order_by(Vendor.legal_name)).scalars().all()]
    proposal["expense_accounts"] = [{"id": row.id, "code": row.code, "name": row.name}
                                    for row in db.execute(select(Account).where(
                                        Account.company_id == company_id, Account.is_active.is_(True),
                                        Account.account_type == "EXPENSE",
                                    ).order_by(Account.code)).scalars().all()]
    return proposal


def _input_tax_account(db: Session, company_id: str, code: str) -> Account:
    account = db.execute(select(Account).where(
        Account.company_id == company_id, Account.code == code, Account.is_active.is_(True),
        Account.account_type == "ASSET", Account.sub_type == "INPUT_TAX_CREDIT",
    )).scalar_one_or_none()
    if account is None:
        raise ValidationError(f"The company's chart of accounts has no active input GST account {code}.")
    return account


def create_draft_voucher(
    db: Session, *, company_id: str, invoice_id: str, user_id: str,
    vendor_id: str | None, account_mappings: dict[str, str], gst_treatment: str,
) -> Voucher:
    invoice, job = _get_reviewed_invoice(db, company_id, invoice_id)
    existing = db.execute(select(Voucher).options(selectinload(Voucher.lines)).where(
        Voucher.company_id == company_id, Voucher.invoice_id == invoice_id,
    )).scalar_one_or_none()
    if existing:
        return existing
    proposal = _accounting_proposal(db, company_id, invoice, job)
    auto_match = proposal["vendor_match"]
    selected_vendor_id = vendor_id or (auto_match["vendor_id"] if auto_match["status"] == "EXACT" else None)
    vendor = None
    if selected_vendor_id:
        vendor = db.execute(select(Vendor).where(
            Vendor.company_id == company_id, Vendor.id == selected_vendor_id, Vendor.status == "ACTIVE",
        )).scalar_one_or_none()
        if vendor is None:
            raise ValidationError("Selected vendor must be active and belong to the current company.")

    expected_mapping_keys = {row["source_invoice_line_id"] or "invoice" for row in proposal["classifications"]}
    unexpected_mapping_keys = set(account_mappings) - expected_mapping_keys
    if unexpected_mapping_keys:
        raise ValidationError("Account mappings contain line identifiers outside this invoice.")
    selected_accounts: dict[str, Account] = {}
    for row in proposal["classifications"]:
        line_id = row["source_invoice_line_id"] or "invoice"
        account_id = account_mappings.get(line_id) or row["suggestion"]["account_id"]
        account = db.execute(select(Account).where(
            Account.company_id == company_id, Account.id == account_id, Account.is_active.is_(True),
            Account.account_type == "EXPENSE",
        )).scalar_one_or_none() if account_id else None
        if account is None:
            raise ValidationError("Choose an active expense account from this company's chart for every line.", details={"line_id": line_id})
        if row["source_invoice_line_id"]:
            persisted_classification = db.execute(select(InvoiceLineClassification).where(
                InvoiceLineClassification.company_id == company_id,
                InvoiceLineClassification.invoice_line_id == row["source_invoice_line_id"],
            )).scalar_one_or_none()
            if persisted_classification:
                if persisted_classification.decision not in {"ACCEPTED", "MANUAL_OVERRIDE"}:
                    raise ValidationError("Accept or manually override each invoice line classification before creating a voucher draft.", details={"line_id": line_id})
                if persisted_classification.decision_account_id != account.id:
                    raise ValidationError("The selected account differs from the recorded human classification decision. Save a manual override first.", details={"line_id": line_id})
        selected_accounts[line_id] = account

    treatment = gst_treatment.upper()
    tax_total = sum((_amount(getattr(invoice, name)) for name in ("cgst_amount", "sgst_amount", "igst_amount", "cess_amount")), ZERO)
    if treatment not in {"ELIGIBLE", "INELIGIBLE"} and tax_total > ZERO:
        raise ValidationError("Confirm whether input GST is eligible or ineligible before generating the draft.")
    if treatment not in {"ELIGIBLE", "INELIGIBLE"}:
        treatment = "INELIGIBLE"
    blocking = [warning for warning in proposal["warnings"] if warning["code"] in {
        "GST_SPLIT_CONFLICT", "GST_SPLIT_INCOMPLETE", "GST_PLACE_MISMATCH", "GST_EVIDENCE_CONFLICT", "INVOICE_TOTAL_MISMATCH", "LINE_TAXABLE_MISMATCH", "LINE_TAX_MISMATCH", "LINE_GST_RATE_MISMATCH",
    }]
    if blocking:
        raise ValidationError("Resolve invoice arithmetic and GST conflicts before generating a voucher.", details={"warnings": blocking})

    payable = _amount(invoice.amount_payable if invoice.amount_payable is not None else invoice.total_amount)
    if payable <= ZERO:
        raise ValidationError("Invoice payable must be greater than zero.")
    # Explicitly assessed eligible tax goes to existing input-tax asset accounts.
    # Ineligible GST is part of purchase expense and never represented as ITC.
    expense_lines: list[dict[str, Any]] = []
    for row in proposal["classifications"]:
        line_id = row["source_invoice_line_id"] or "invoice"
        account = selected_accounts[line_id]
        amount = _amount(Decimal(row["taxable_amount"]))
        expense_lines.append({"account": account, "amount": amount, "description": row["description"],
                              "source_invoice_line_id": row["source_invoice_line_id"], "evidence": row["evidence"],
                              "reason": row["suggestion"]["reason"] if account.id == row["suggestion"]["account_id"] else "Selected by authorized reviewer."})
    primary_expense = expense_lines[0]["account"]
    for label, value in (("Other charges", _amount(invoice.other_charges)), ("Discount", -_amount(invoice.discount_amount)), ("Round off", _amount(invoice.round_off))):
        if value:
            expense_lines.append({"account": primary_expense, "amount": abs(value), "credit": value < ZERO,
                                  "description": label, "source_invoice_line_id": None, "evidence": {}, "reason": "Invoice header amount."})
    tax_accounts = {"cgst_amount": "1410", "sgst_amount": "1420", "igst_amount": "1430"}
    if treatment == "ELIGIBLE":
        for field, code in tax_accounts.items():
            amount = _amount(getattr(invoice, field))
            if amount:
                expense_lines.append({"account": _input_tax_account(db, company_id, code), "amount": amount,
                                      "description": f"Input {field.replace('_amount', '').upper()}", "source_invoice_line_id": None,
                                      "evidence": {}, "reason": "Human-confirmed eligible input GST."})
        if _amount(invoice.cess_amount):
            raise ValidationError("Cess ITC account is not configured; choose ineligible treatment or configure an existing account.")
    elif tax_total:
        expense_lines.append({"account": primary_expense, "amount": tax_total, "description": "Ineligible GST included in purchase expense",
                              "source_invoice_line_id": None, "evidence": {}, "reason": "Human-confirmed ineligible GST; not claimed as input tax credit."})

    debits = sum((line["amount"] for line in expense_lines if not line.get("credit")), ZERO)
    credits = sum((line["amount"] for line in expense_lines if line.get("credit")), ZERO) + payable
    if debits != credits or not is_balanced(debits, credits):
        raise ValidationError("Draft voucher does not balance to the invoice payable.", details={"debit": str(debits), "credit": str(credits)})

    voucher = Voucher(
        company_id=company_id, invoice_id=invoice.id, vendor_id=vendor.id if vendor else None,
        vendor_match_confidence=proposal["vendor_match"]["confidence"] if vendor and vendor.id == auto_match["vendor_id"] else (Decimal("1.0000") if vendor else Decimal("0.0000")),
        voucher_number=f"PUR-{invoice.invoice_date:%Y%m}-{invoice.invoice_number}-{invoice.id[:8]}"[:64], voucher_type="PURCHASE",
        voucher_date=invoice.invoice_date, narration=f"Purchase {invoice.invoice_number} from {invoice.vendor_name_extracted}",
        total_debit=debits, total_credit=credits, status=VoucherStatus.PROPOSED.value, generated_by=user_id,
        gst_treatment=treatment,
    )
    db.add(voucher)
    db.flush()
    for line_number, line in enumerate(expense_lines, 1):
        is_credit = line.get("credit", False)
        db.add(VoucherLine(
            company_id=company_id, voucher_id=voucher.id, line_number=line_number,
            account_id=line["account"].id, debit_amount=ZERO if is_credit else line["amount"],
            credit_amount=line["amount"] if is_credit else ZERO, description=line["description"],
            source_invoice_line_id=line["source_invoice_line_id"], source_evidence_json=line["evidence"],
            classification_reason=line["reason"],
        ))
    db.add(VoucherLine(
        company_id=company_id, voucher_id=voucher.id, line_number=len(expense_lines) + 1,
        account_id=_payables_account(db, company_id).id, debit_amount=ZERO, credit_amount=payable,
        description="Accounts payable", source_evidence_json={"invoice_id": invoice.id},
        classification_reason="Invoice gross payable.",
    ))
    record_audit_event(db, company_id=company_id, actor_user_id=user_id, actor_type="USER",
                       action="PURCHASE_VOUCHER_DRAFT_CREATED", entity_type="Voucher", entity_id=voucher.id,
                       invoice_id=invoice.id, summary="Generated a balanced purchase voucher draft; no ledger posting occurred.",
                       details_json={"invoice_id": invoice.id, "gst_treatment": treatment, "total": str(payable)})
    try:
        db.commit()
    except Exception:
        db.rollback()
        winner = db.execute(select(Voucher).options(selectinload(Voucher.lines)).where(
            Voucher.company_id == company_id, Voucher.invoice_id == invoice_id,
        )).scalar_one_or_none()
        if winner:
            return winner
        raise
    db.refresh(voucher)
    return voucher


def _payables_account(db: Session, company_id: str) -> Account:
    account = db.execute(select(Account).where(
        Account.company_id == company_id, Account.code == "2100", Account.is_active.is_(True),
        Account.account_type == "LIABILITY",
    )).scalar_one_or_none()
    if account is None:
        raise ValidationError("The company's chart of accounts has no active accounts-payable account 2100.")
    return account


def voucher_out(db: Session, voucher: Voucher) -> dict[str, Any]:
    rows = db.execute(select(VoucherLine, Account).join(Account, Account.id == VoucherLine.account_id).where(
        VoucherLine.company_id == voucher.company_id, VoucherLine.voucher_id == voucher.id,
    ).order_by(VoucherLine.line_number)).all()
    decisions = db.execute(select(ApprovalDecision).where(
        ApprovalDecision.company_id == voucher.company_id, ApprovalDecision.voucher_id == voucher.id,
    ).order_by(ApprovalDecision.decided_at)).scalars().all()
    invoice = db.get(Invoice, voucher.invoice_id) if voucher.invoice_id else None
    return {
        "id": voucher.id, "company_id": voucher.company_id, "invoice_id": voucher.invoice_id,
        "invoice_number": invoice.invoice_number if invoice else None, "vendor_id": voucher.vendor_id,
        "voucher_number": voucher.voucher_number, "voucher_date": voucher.voucher_date.isoformat(),
        "narration": voucher.narration, "status": voucher.status, "gst_treatment": voucher.gst_treatment,
        "vendor_match_confidence": str(voucher.vendor_match_confidence or ZERO),
        "total_debit": str(_amount(voucher.total_debit)), "total_credit": str(_amount(voucher.total_credit)),
        "balanced": is_balanced(voucher.total_debit, voucher.total_credit),
        "lines": [{"id": line.id, "line_number": line.line_number, "account_id": account.id, "account_code": account.code,
                   "account_name": account.name, "debit_amount": str(_amount(line.debit_amount)),
                   "credit_amount": str(_amount(line.credit_amount)), "description": line.description,
                   "source_invoice_line_id": line.source_invoice_line_id, "source_evidence": line.source_evidence_json,
                   "classification_reason": line.classification_reason} for line, account in rows],
        "decisions": [{"id": decision.id, "decision": decision.decision, "comments": decision.comments,
                       "decided_by_user_id": decision.decided_by_user_id, "decided_at": decision.decided_at.isoformat()} for decision in decisions],
        "evidence_url": f"/documents/{invoice.document_id}/processing" if invoice and invoice.document_id else None,
    }


def decide_voucher(db: Session, *, company_id: str, voucher_id: str, user_id: str, decision: str, comments: str | None) -> Voucher:
    voucher = db.execute(select(Voucher).where(Voucher.company_id == company_id, Voucher.id == voucher_id)).scalar_one_or_none()
    if voucher is None:
        raise NotFoundError("Voucher not found.")
    if voucher.status != VoucherStatus.PROPOSED.value:
        raise ConflictError("Only a proposed voucher can be approved or rejected.")
    decision = decision.upper()
    if decision not in {"APPROVED", "REJECTED"}:
        raise ValidationError("Decision must be APPROVED or REJECTED.")
    if decision == "APPROVED":
        if not voucher.vendor_id:
            raise ValidationError("Resolve the vendor match before approving this voucher.")
        if not is_balanced(voucher.total_debit, voucher.total_credit) or voucher.total_debit <= ZERO:
            raise ValidationError("Only a nonzero balanced voucher can be approved.")
        if voucher.gst_treatment == "UNASSESSED":
            raise ValidationError("Assess input GST eligibility before approving this voucher.")
    voucher.status = decision
    row = ApprovalDecision(company_id=company_id, invoice_id=voucher.invoice_id, voucher_id=voucher.id,
                           decided_by_user_id=user_id, decision=decision, comments=comments)
    db.add(row)
    record_audit_event(db, company_id=company_id, actor_user_id=user_id, actor_type="USER",
                       action=f"PURCHASE_VOUCHER_{decision}", entity_type="Voucher", entity_id=voucher.id,
                       invoice_id=voucher.invoice_id, summary=f"{decision.title()} purchase voucher draft; ledger remains unposted.",
                       details_json={"decision": decision, "comments": comments})
    db.commit()
    db.refresh(voucher)
    return voucher
