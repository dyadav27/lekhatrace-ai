"""Deterministic, explainable financial exception detection and investigation."""

from collections import Counter
from datetime import date, datetime, timezone
from decimal import Decimal
import hashlib
import json
import logging
import re
from statistics import median
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.config import settings
from app.core.exceptions import NotFoundError, ValidationError
from app.models.account import Account
from app.models.account_classification import InvoiceLineClassification
from app.models.banking import (BankAccount, BankReconciliation, BankReconciliationCandidate,
                                BankStatementImportBatch, BankTransaction)
from app.models.company import Company
from app.models.financial_intelligence import (ExceptionFinding, ExceptionFindingEvidence,
                                               ExceptionFindingHistory, FinancialIntelligenceScan)
from app.models.invoice import Invoice, InvoiceLineItem
from app.models.invoice_processing import InvoiceProcessingJob, ProcessingStatus
from app.models.journal import JournalEntry
from app.models.membership import CompanyMembership, UserRole
from app.models.vendor import Vendor
from app.models.voucher import Voucher, VoucherStatus
from app.services.audit_service import record_audit_event
from app.schemas.financial_intelligence import ExplanationOutput

logger = logging.getLogger(__name__)
RULE_VERSIONS = {
    "bank.unmatched": "1.0",
    "bank.duplicate_candidate": "1.0",
    "bank.multiple_reconciliation_candidates": "1.0",
    "bank.reconciliation_support_changed": "1.0",
    "invoice.duplicate_identity_candidate": "1.0",
    "invoice.voucher_total_mismatch": "1.0",
    "invoice.line_total_mismatch": "1.0",
    "invoice.gst_arithmetic_mismatch": "1.0",
    "invoice.classification_incomplete": "1.0",
    "classification.vendor_account_variance": "1.0",
    "bank.unusual_amount": "1.0",
    "bank.running_balance_movement": "1.0",
}
_SPACE = re.compile(r"\s+")


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _bounded_text(value: Any, limit: int = 1000) -> Any:
    """Keep external explanation input bounded and avoid sending full source documents."""
    if isinstance(value, str):
        return value[:limit]
    if isinstance(value, list):
        return [_bounded_text(item, limit) for item in value[:30]]
    if isinstance(value, dict):
        return {str(key)[:100]: _bounded_text(item, limit) for key, item in list(value.items())[:40]}
    if value is None or isinstance(value, (int, float, bool)):
        return value
    return str(value)[:limit]


def _hash(value: Any) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _reference(source_type: str, source_id: str, **extra: Any) -> dict[str, Any]:
    return {"source_type": source_type, "source_id": source_id, **extra}


def _finding(rule: str, exception_type: str, severity: str, title: str, description: str,
             records: list[dict[str, Any]], evidence: list[dict[str, Any]], relevant: dict[str, Any],
             *, confidence: str | None = None) -> dict[str, Any]:
    rule_version = RULE_VERSIONS[rule]
    identity = {"rule": rule, "version": rule_version,
                "records": sorted((r["source_type"], r["source_id"]) for r in records)}
    fingerprint = _hash(identity)
    return {"fingerprint": fingerprint, "source_hash": _hash({"evidence": evidence, "relevant": relevant}),
            "rule_id": rule, "rule_version": rule_version, "exception_type": exception_type,
            "severity": severity, "title": title, "description": description,
            "related_records": json.loads(_json(records)), "evidence": json.loads(_json(evidence)),
            "relevant_data": json.loads(_json({**relevant, **({"match_strength": confidence} if confidence else {})}))}


def _run_unmatched(db: Session, company_id: str) -> tuple[list[dict[str, Any]], int]:
    rows = db.execute(select(BankTransaction, BankAccount).join(
        BankAccount, (BankAccount.company_id == BankTransaction.company_id) & (BankAccount.id == BankTransaction.bank_account_id)
    ).where(BankTransaction.company_id == company_id,
            BankTransaction.status.in_(["UNMATCHED", "NEEDS_INVESTIGATION", "DUPLICATE_CANDIDATE"]))).all()
    today = date.today()
    findings = []
    for txn, account in rows:
        age = max(0, (today - txn.transaction_date).days)
        rec = _reference("BankTransaction", txn.id)
        findings.append(_finding("bank.unmatched", "UNMATCHED_BANK_TRANSACTION", "MEDIUM" if age > 30 else "LOW",
            "Unmatched bank transaction", f"This imported transaction remains {txn.status.lower().replace('_', ' ')} {age} days after its transaction date. It is a review item, not evidence of an accounting error.",
            [rec, _reference("BankAccount", account.id)],
            [{**rec, "field_name": "transaction", "snapshot": {"date": txn.transaction_date, "description": txn.description[:300], "reference": txn.reference_number, "amount_paise": txn.signed_amount_paise, "status": txn.status, "age_days": age}},
             {"source_type": "BankAccount", "source_id": account.id, "field_name": "account", "snapshot": {"name": account.display_name, "masked_identifier": account.account_identifier_masked}}],
            {"transaction_date": txn.transaction_date, "description": txn.description[:300], "reference": txn.reference_number,
             "signed_amount_paise": txn.signed_amount_paise, "status": txn.status, "age_days": age,
             "bank_account": account.display_name}))
    return findings, len(rows)


def _run_duplicate_candidates(db: Session, company_id: str) -> tuple[list[dict[str, Any]], int]:
    rows = db.execute(select(BankTransaction).where(
        BankTransaction.company_id == company_id, BankTransaction.status == "DUPLICATE_CANDIDATE",
    ).order_by(BankTransaction.transaction_date, BankTransaction.id)).scalars().all()
    findings = []
    for txn in rows:
        # The import pipeline marks these only when it found a matching reference or
        # an identical no-reference date/amount/description row. Amount alone is not enough.
        rec = _reference("BankTransaction", txn.id)
        account = db.execute(select(BankAccount).where(BankAccount.company_id == company_id,
            BankAccount.id == txn.bank_account_id)).scalar_one_or_none()
        account_evidence = ({"source_type": "BankAccount", "source_id": account.id, "field_name": "account",
            "snapshot": {"name": account.display_name, "masked_identifier": account.account_identifier_masked}}
            if account else None)
        related = [rec, _reference("BankStatementImportBatch", txn.batch_id),
                   _reference("BankAccount", txn.bank_account_id)]
        candidate_evidence = []
        candidate_rows = db.execute(select(BankReconciliationCandidate).where(
            BankReconciliationCandidate.company_id == company_id,
            BankReconciliationCandidate.transaction_id == txn.id)).scalars().all()
        for candidate in candidate_rows:
            entry = db.execute(select(JournalEntry).where(JournalEntry.company_id == company_id,
                JournalEntry.id == candidate.candidate_record_id,
                JournalEntry.status == "POSTED")).scalar_one_or_none()
            if entry is None:
                continue
            related.extend([_reference("JournalEntry", entry.id),
                            _reference("BankReconciliationCandidate", candidate.id)])
            candidate_evidence.append({"source_type": "BankReconciliationCandidate", "source_id": candidate.id,
                "field_name": "posted_journal_candidate", "snapshot": {"journal_entry_id": entry.id,
                "entry_number": entry.entry_number, "posting_date": entry.posting_date,
                "candidate_status": candidate.status, "category": candidate.category,
                "signals": candidate.match_signals_json}})
            if entry.voucher_id:
                related.append(_reference("Voucher", entry.voucher_id))
                voucher = db.execute(select(Voucher).where(Voucher.company_id == company_id,
                    Voucher.id == entry.voucher_id)).scalar_one_or_none()
                if voucher and voucher.vendor_id:
                    vendor = db.execute(select(Vendor).where(Vendor.company_id == company_id,
                        Vendor.id == voucher.vendor_id)).scalar_one_or_none()
                    if vendor:
                        related.append(_reference("Vendor", vendor.id))
                        candidate_evidence.append({"source_type": "Vendor", "source_id": vendor.id,
                            "field_name": "counterparty", "snapshot": {"name": vendor.legal_name}})
        related = list({(record["source_type"], record["source_id"]): record for record in related}.values())
        is_debit = txn.debit_paise > 0
        findings.append(_finding("bank.duplicate_candidate",
            "POTENTIAL_DUPLICATE_PAYMENT" if is_debit else "POTENTIAL_DUPLICATE_TRANSACTION", "MEDIUM",
            "Potential duplicate payment" if is_debit else "Potential duplicate bank transaction",
            "The statement import identified a repeated reference or a same-date, same-amount, same-description transaction without a unique reference. Existing posted-journal reconciliation candidates are included as context where available. Review source records; this is not a confirmed duplicate.",
            related,
            [{**rec, "field_name": "duplicate_signals", "snapshot": {"date": txn.transaction_date, "description": txn.description[:300], "reference": txn.reference_number, "debit_paise": txn.debit_paise, "source_row_number": txn.source_row_number}},
             {"source_type": "BankStatementImportBatch", "source_id": txn.batch_id, "field_name": "source_row", "snapshot": {"row_number": txn.source_row_number}},
             *([account_evidence] if account_evidence else []), *candidate_evidence],
            {"transaction_date": txn.transaction_date, "description": txn.description[:300], "reference": txn.reference_number,
             "debit_paise": txn.debit_paise, "candidate_only": True}, confidence="RULE_SIGNAL"))
    return findings, len(rows)


def _run_running_balance_movement(db: Session, company_id: str) -> tuple[list[dict[str, Any]], int]:
    rows = db.execute(select(BankTransaction).where(
        BankTransaction.company_id == company_id,
    ).order_by(BankTransaction.bank_account_id, BankTransaction.batch_id,
               BankTransaction.source_row_number, BankTransaction.id)).scalars().all()
    groups: dict[tuple[str, str], list[BankTransaction]] = {}
    for row in rows:
        groups.setdefault((row.bank_account_id, row.batch_id), []).append(row)
    findings = []
    for (account_id, batch_id), transactions in groups.items():
        previous = None
        for transaction in transactions:
            if previous is not None and previous.running_balance_paise is not None and transaction.running_balance_paise is not None:
                expected = previous.running_balance_paise + transaction.signed_amount_paise
                actual = transaction.running_balance_paise
                if expected != actual:
                    current_ref = _reference("BankTransaction", transaction.id)
                    previous_ref = _reference("BankTransaction", previous.id)
                    account_ref = _reference("BankAccount", account_id)
                    difference = actual - expected
                    findings.append(_finding("bank.running_balance_movement", "BANK_RUNNING_BALANCE_MISMATCH", "MEDIUM",
                        "Statement running balance does not follow transaction movement",
                        "The imported row's running balance differs from the previous row balance plus this transaction amount. Verify statement ordering and original values; no accounting record was changed.",
                        [current_ref, previous_ref, account_ref, _reference("BankStatementImportBatch", batch_id)],
                        [{**previous_ref, "field_name": "previous_running_balance", "snapshot": {
                            "source_row_number": previous.source_row_number, "running_balance_paise": previous.running_balance_paise}},
                         {**current_ref, "field_name": "balance_movement", "snapshot": {
                            "source_row_number": transaction.source_row_number,
                            "previous_balance_paise": previous.running_balance_paise,
                            "transaction_amount_paise": transaction.signed_amount_paise,
                            "expected_balance_paise": expected, "reported_balance_paise": actual,
                            "difference_paise": difference, "original_values": transaction.source_data_json}}],
                        {"bank_account_id": account_id, "batch_id": batch_id,
                         "expected_balance_paise": expected, "reported_balance_paise": actual,
                         "difference_paise": difference}))
            previous = transaction if transaction.running_balance_paise is not None else None
    return findings, len(rows)


def _run_multiple_candidates(db: Session, company_id: str) -> tuple[list[dict[str, Any]], int]:
    candidates = db.execute(select(BankReconciliationCandidate).where(
        BankReconciliationCandidate.company_id == company_id,
        BankReconciliationCandidate.status == "PROPOSED",
    ).order_by(BankReconciliationCandidate.transaction_id)).scalars().all()
    by_txn: dict[str, list[BankReconciliationCandidate]] = {}
    for candidate in candidates:
        by_txn.setdefault(candidate.transaction_id, []).append(candidate)
    findings = []
    for transaction_id, group in by_txn.items():
        if len(group) < 2:
            continue
        related = [_reference("BankTransaction", transaction_id)] + [_reference("JournalEntry", row.candidate_record_id) for row in group]
        evidence = [{"source_type": "BankReconciliationCandidate", "source_id": row.id, "field_name": "candidate", "snapshot": {"journal_entry_id": row.candidate_record_id, "score": row.score, "category": row.category, "signals": row.match_signals_json}} for row in group]
        findings.append(_finding("bank.multiple_reconciliation_candidates", "MULTIPLE_RECONCILIATION_CANDIDATES", "MEDIUM",
            "Multiple plausible reconciliation candidates", f"{len(group)} posted journal entries remain proposed for one bank transaction. Human review is needed to select or reject candidates.",
            related, evidence, {"candidate_count": len(group), "candidate_ids": [x.id for x in group]}))
    return findings, len(candidates)


def _run_reconciliation_support_changed(db: Session, company_id: str) -> tuple[list[dict[str, Any]], int]:
    rows = db.execute(select(BankReconciliation, BankTransaction).join(
        BankTransaction, (BankTransaction.company_id == BankReconciliation.company_id) & (BankTransaction.id == BankReconciliation.transaction_id)
    ).where(BankReconciliation.company_id == company_id,
            BankReconciliation.status == "REVIEW_REQUIRED")).all()
    findings = []
    for reconciliation, txn in rows:
        txref = _reference("BankTransaction", txn.id)
        records = [txref, _reference("BankReconciliation", reconciliation.id)]
        if reconciliation.candidate_record_id:
            records.append(_reference("JournalEntry", reconciliation.candidate_record_id))
        findings.append(_finding("bank.reconciliation_support_changed", "RECONCILIATION_SUPPORT_CHANGED", "HIGH",
            "Confirmed reconciliation needs renewed review", "The existing banking workflow detected that source signals for a confirmed match changed. Financial intelligence reports the state and does not reopen or alter the reconciliation.",
            records, [{"source_type": "BankReconciliation", "source_id": reconciliation.id, "field_name": "reconciliation", "snapshot": {"status": reconciliation.status, "candidate_record_id": reconciliation.candidate_record_id, "explanation": reconciliation.explanation[:500]}},
                      {**txref, "field_name": "transaction", "snapshot": {"date": txn.transaction_date, "amount_paise": txn.signed_amount_paise, "reference": txn.reference_number}}],
            {"reconciliation_status": reconciliation.status, "transaction_status": txn.status}))
    return findings, len(rows)


def _run_duplicate_invoice_identity(db: Session, company_id: str) -> tuple[list[dict[str, Any]], int]:
    invoices = db.execute(select(Invoice).where(Invoice.company_id == company_id)).scalars().all()
    groups: dict[tuple[str, str], list[Invoice]] = {}
    for invoice in invoices:
        number = re.sub(r"[^a-z0-9]", "", invoice.invoice_number.casefold())
        vendor = invoice.vendor_id or _SPACE.sub(" ", invoice.vendor_name_extracted.casefold()).strip()
        if number and vendor:
            groups.setdefault((vendor, number), []).append(invoice)
    findings = []
    for (vendor, normalized_number), group in groups.items():
        if len(group) < 2:
            continue
        for left_index, left in enumerate(group):
            for right in group[left_index + 1:]:
                refs = [_reference("Invoice", left.id), _reference("Invoice", right.id)]
                evidence = [{"source_type": "Invoice", "source_id": inv.id, "field_name": "invoice_identity",
                    "snapshot": {"invoice_number": inv.invoice_number, "vendor_name": inv.vendor_name_extracted,
                                 "invoice_date": inv.invoice_date, "total_amount": str(inv.total_amount)}}
                    for inv in (left, right)]
                findings.append(_finding("invoice.duplicate_identity_candidate", "DUPLICATE_INVOICE_IDENTITY_CANDIDATE", "MEDIUM",
                    "Possible duplicate invoice identity", "These invoices have the same normalized invoice number and supplier identity. Verify the original source documents; this candidate is not a confirmed duplicate.",
                    refs, evidence, {"normalized_invoice_number": normalized_number, "vendor_identity": vendor,
                        "invoice_ids": [left.id, right.id], "amounts": [str(left.total_amount), str(right.total_amount)]}))
    return findings, len(invoices)


def _run_invoice_mismatches(db: Session, company_id: str, target_rule: str) -> tuple[list[dict[str, Any]], int]:
    invoices = db.execute(select(Invoice).options(selectinload(Invoice.line_items)).where(Invoice.company_id == company_id)).scalars().all()
    findings = []
    for invoice in invoices:
        invoice_total = Decimal(str(invoice.amount_payable if invoice.amount_payable is not None else invoice.total_amount))
        if target_rule == "invoice.voucher_total_mismatch":
            vouchers = db.execute(select(Voucher).where(Voucher.company_id == company_id, Voucher.invoice_id == invoice.id,
                                                        Voucher.status != VoucherStatus.REJECTED.value)).scalars().all()
            for voucher in vouchers:
                voucher_total = Decimal(str(voucher.total_debit))
                difference = voucher_total - invoice_total
                if abs(difference) <= Decimal("0.02"):
                    continue
                iref, vref = _reference("Invoice", invoice.id), _reference("Voucher", voucher.id)
                findings.append(_finding("invoice.voucher_total_mismatch", "INVOICE_VOUCHER_TOTAL_MISMATCH", "HIGH",
                    "Invoice and voucher totals differ", f"Voucher {voucher.voucher_number} total {voucher_total:.2f} differs from invoice {invoice.invoice_number} payable {invoice_total:.2f} by {difference:.2f}.",
                    [iref, vref], [{**iref, "field_name": "amount_payable", "snapshot": {"amount": str(invoice_total), "currency": invoice.currency}},
                                   {**vref, "field_name": "total_debit", "snapshot": {"amount": str(voucher_total), "status": voucher.status}}],
                    {"invoice_total": str(invoice_total), "voucher_total": str(voucher_total), "difference": str(difference), "voucher_status": voucher.status}))
        if target_rule == "invoice.line_total_mismatch" and invoice.line_items:
            line_total = sum((Decimal(str(line.line_total)) for line in invoice.line_items), Decimal("0"))
            difference = line_total - invoice_total
            if abs(difference) > Decimal("0.02"):
                iref = _reference("Invoice", invoice.id)
                findings.append(_finding("invoice.line_total_mismatch", "INVOICE_LINE_TOTAL_MISMATCH", "MEDIUM",
                    "Invoice lines do not reconcile to invoice total", f"The sum of {len(invoice.line_items)} stored line totals is {line_total:.2f}, differing from invoice total {invoice_total:.2f} by {difference:.2f}.",
                    [iref] + [_reference("InvoiceLineItem", line.id) for line in invoice.line_items],
                    [{"source_type": "InvoiceLineItem", "source_id": line.id, "field_name": "line_total", "snapshot": {"line_number": line.line_number, "amount": str(line.line_total), "description": line.description[:200]}} for line in invoice.line_items],
                    {"line_total": str(line_total), "invoice_total": str(invoice_total), "difference": str(difference), "line_count": len(invoice.line_items)}))
        if target_rule == "invoice.gst_arithmetic_mismatch":
            tax_sum = sum((Decimal(str(getattr(invoice, field))) for field in ("cgst_amount", "sgst_amount", "igst_amount", "cess_amount")), Decimal("0"))
            calculated = Decimal(str(invoice.taxable_amount)) + tax_sum + Decimal(str(invoice.other_charges)) - Decimal(str(invoice.discount_amount)) + Decimal(str(invoice.round_off))
            gst_difference = calculated - invoice_total
            if abs(gst_difference) <= Decimal("0.02"):
                continue
            iref = _reference("Invoice", invoice.id)
            findings.append(_finding("invoice.gst_arithmetic_mismatch", "INVOICE_TAX_ARITHMETIC_MISMATCH", "MEDIUM",
                "Invoice tax arithmetic needs review", f"Taxable amount plus recorded GST components, charges, discount and round-off differs from invoice total by {gst_difference:.2f}. This does not determine ITC eligibility.",
                [iref], [{**iref, "field_name": "tax_components", "snapshot": {"taxable": str(invoice.taxable_amount), "cgst": str(invoice.cgst_amount), "sgst": str(invoice.sgst_amount), "igst": str(invoice.igst_amount), "cess": str(invoice.cess_amount), "other_charges": str(invoice.other_charges), "discount": str(invoice.discount_amount), "round_off": str(invoice.round_off), "total": str(invoice_total)}}],
                {"calculated_total": str(calculated), "invoice_total": str(invoice_total), "difference": str(gst_difference)}))
    return findings, len(invoices)


def _run_classification_incomplete(db: Session, company_id: str) -> tuple[list[dict[str, Any]], int]:
    jobs = db.execute(select(InvoiceProcessingJob).where(InvoiceProcessingJob.company_id == company_id,
        InvoiceProcessingJob.status == ProcessingStatus.REVIEWED.value)).scalars().all()
    findings, inspected = [], 0
    for job in jobs:
        invoice = db.execute(select(Invoice).options(selectinload(Invoice.line_items)).where(
            Invoice.company_id == company_id, Invoice.document_id == job.document_id)).scalar_one_or_none()
        if invoice is None or not invoice.line_items:
            continue
        classifications = db.execute(select(InvoiceLineClassification).where(
            InvoiceLineClassification.company_id == company_id,
            InvoiceLineClassification.invoice_line_id.in_([line.id for line in invoice.line_items]))).scalars().all()
        indexed = {row.invoice_line_id: row for row in classifications}
        missing = [line for line in invoice.line_items if line.id not in indexed or
                   indexed[line.id].decision is None or not indexed[line.id].evidence_json]
        inspected += len(invoice.line_items)
        if not missing:
            continue
        iref = _reference("Invoice", invoice.id)
        records = [iref] + [_reference("InvoiceLineItem", line.id) for line in missing]
        evidence = []
        for line in missing:
            classification = indexed.get(line.id)
            evidence.append({"source_type": "InvoiceLineItem", "source_id": line.id, "field_name": "classification", "snapshot": {"description": line.description[:200], "classification_source": classification.recommendation_source if classification else "MISSING", "decision": classification.decision if classification else None, "evidence": classification.evidence_json if classification else {}}})
        findings.append(_finding("invoice.classification_incomplete", "INCOMPLETE_ACCOUNT_CLASSIFICATION", "LOW",
            "Invoice line classifications need review", f"{len(missing)} of {len(invoice.line_items)} invoice lines do not have a human classification decision. This is a workflow completeness reminder, not a ledger error.",
            records, evidence, {"invoice_number": invoice.invoice_number, "incomplete_line_count": len(missing), "line_count": len(invoice.line_items)}))
    return findings, inspected


def _run_vendor_variance(db: Session, company_id: str) -> tuple[list[dict[str, Any]], int]:
    # Join through the actual invoice line table to avoid inferring account treatment from descriptions alone.
    from app.models.invoice import InvoiceLineItem
    rows = db.execute(select(InvoiceLineClassification, Invoice, InvoiceLineItem, Vendor)
        .join(InvoiceLineItem, (InvoiceLineItem.company_id == InvoiceLineClassification.company_id) & (InvoiceLineItem.id == InvoiceLineClassification.invoice_line_id))
        .join(Invoice, (Invoice.company_id == InvoiceLineItem.company_id) & (Invoice.id == InvoiceLineItem.invoice_id))
        .join(Vendor, (Vendor.company_id == Invoice.company_id) & (Vendor.id == Invoice.vendor_id))
        .where(InvoiceLineClassification.company_id == company_id, InvoiceLineClassification.decision.is_not(None)))
    records = rows.all()
    groups: dict[tuple[str, str], list[tuple[Any, ...]]] = {}
    for classification, invoice, line, vendor in records:
        words = sorted(set(re.findall(r"[a-z0-9]{3,}", line.description.casefold())))
        key = (vendor.id, " ".join(words[:5]))
        groups.setdefault(key, []).append((classification, invoice, line, vendor))
    findings = []
    for (_, description_key), group in groups.items():
        accounts = {row[0].decision_account_id or row[0].recommended_account_id for row in group}
        if len(group) < 2 or len(accounts) < 2 or not description_key:
            continue
        refs = []
        evidence = []
        for classification, invoice, line, vendor in group:
            refs.extend([_reference("Invoice", invoice.id), _reference("InvoiceLineItem", line.id)])
            evidence.append({"source_type": "InvoiceLineClassification", "source_id": classification.id, "field_name": "account_decision", "snapshot": {"vendor": vendor.legal_name, "description": line.description[:200], "account_id": classification.decision_account_id or classification.recommended_account_id, "decision": classification.decision}})
        unique_refs = list({(r["source_type"], r["source_id"]): r for r in refs}.values())
        findings.append(_finding("classification.vendor_account_variance", "SIMILAR_CLASSIFICATION_VARIANCE", "LOW",
            "Similar vendor lines use different accounts", "Similar descriptions from the same vendor have different account decisions. Accounting treatment can legitimately vary; review the linked lines and evidence before changing anything.",
            unique_refs, evidence, {"vendor_name": group[0][3].legal_name, "description_terms": description_key, "account_ids": sorted(str(x) for x in accounts), "record_count": len(group)}))
    return findings, len(records)


def _run_unusual_amount(db: Session, company_id: str) -> tuple[list[dict[str, Any]], int, dict[str, Any]]:
    accounts = db.execute(select(BankAccount).where(BankAccount.company_id == company_id, BankAccount.ledger_account_id.is_not(None))).scalars().all()
    findings, inspected, notes = [], 0, {"status": "INSUFFICIENT_HISTORY", "minimum_history": 10, "accounts_assessed": 0}
    for account in accounts:
        rows = db.execute(select(BankTransaction).where(BankTransaction.company_id == company_id,
            BankTransaction.bank_account_id == account.id).order_by(BankTransaction.transaction_date)).scalars().all()
        inspected += len(rows)
        for row in rows:
            prior = [abs(int(previous.signed_amount_paise)) for previous in rows
                     if previous.transaction_date < row.transaction_date]
            if len(prior) < 10:
                continue
            baseline = Decimal(str(median(prior)))
            if baseline <= 0:
                continue
            notes["accounts_assessed"] += 1
            amount = Decimal(str(abs(int(row.signed_amount_paise))))
            # Relative rule against this company's own account history; not a probability.
            if amount >= baseline * Decimal("5"):
                rec = _reference("BankTransaction", row.id)
                findings.append(_finding("bank.unusual_amount", "UNUSUAL_TRANSACTION_AMOUNT", "MEDIUM",
                    "Transaction is unusually large for this account", f"The absolute amount {amount / 100:.2f} is at least five times the account's historical median {baseline / 100:.2f} across {len(prior)} transactions. Size alone does not establish an error.",
                    [rec, _reference("BankAccount", account.id)], [{**rec, "field_name": "amount", "snapshot": {"amount_paise": row.signed_amount_paise, "date": row.transaction_date, "description": row.description[:200]}},
                    {"source_type": "BankAccount", "source_id": account.id, "field_name": "historical_median", "snapshot": {"median_paise": int(baseline), "sample_count": len(prior)}}],
                    {"amount_paise": int(amount), "median_paise": int(baseline), "sample_count": len(prior), "ratio": str((amount / baseline).quantize(Decimal("0.01")))}))
    if notes["accounts_assessed"]:
        notes["status"] = "COMPLETED"
    return findings, inspected, notes


RULES = [
    ("bank.unmatched", _run_unmatched),
    ("bank.duplicate_candidate", _run_duplicate_candidates),
    ("bank.multiple_reconciliation_candidates", _run_multiple_candidates),
    ("bank.reconciliation_support_changed", _run_reconciliation_support_changed),
    ("bank.running_balance_movement", _run_running_balance_movement),
    ("invoice.duplicate_identity_candidate", _run_duplicate_invoice_identity),
    ("invoice.voucher_total_mismatch", lambda db, company: _run_invoice_mismatches(db, company, "invoice.voucher_total_mismatch")),
    ("invoice.line_total_mismatch", lambda db, company: _run_invoice_mismatches(db, company, "invoice.line_total_mismatch")),
    ("invoice.gst_arithmetic_mismatch", lambda db, company: _run_invoice_mismatches(db, company, "invoice.gst_arithmetic_mismatch")),
    ("invoice.classification_incomplete", _run_classification_incomplete),
    ("classification.vendor_account_variance", _run_vendor_variance),
]


def _history(db: Session, *, company_id: str, finding_id: str, actor_id: str | None,
             action: str, previous: str | None, new: str | None, explanation: str | None,
             actor_type: str = "USER", details: dict[str, Any] | None = None) -> None:
    db.add(ExceptionFindingHistory(company_id=company_id, finding_id=finding_id, actor_user_id=actor_id,
        actor_type=actor_type, action=action, previous_status=previous, new_status=new,
        explanation=explanation, details_json=details or {}))


def run_scan(db: Session, *, company_id: str, user_id: str) -> dict[str, Any]:
    # PostgreSQL serializes scans per tenant. SQLite ignores FOR UPDATE and is only
    # supported here for local development and disposable tests.
    db.execute(select(Company.id).where(Company.id == company_id).with_for_update()).first()
    scan = FinancialIntelligenceScan(company_id=company_id, started_by_user_id=user_id, status="RUNNING")
    db.add(scan)
    db.flush()
    findings_created = findings_updated = findings_unchanged = inspected = 0
    executed: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    outputs: list[dict[str, Any]] = []
    for rule_id, rule in RULES:
        try:
            with db.begin_nested():
                detected, count = rule(db, company_id)
            outputs.extend(detected)
            inspected += count
            executed.append({"rule_id": rule_id, "version": RULE_VERSIONS[rule_id], "status": "COMPLETED", "findings": len(detected), "records_inspected": count})
        except Exception as exc:
            logger.warning("Financial intelligence rule failed (%s): %s", rule_id, type(exc).__name__)
            errors.append({"rule_id": rule_id, "error_type": type(exc).__name__})
            executed.append({"rule_id": rule_id, "version": RULE_VERSIONS[rule_id], "status": "FAILED"})
    try:
        with db.begin_nested():
            unusual, count, unusual_note = _run_unusual_amount(db, company_id)
        outputs.extend(unusual)
        inspected += count
        executed.append({"rule_id": "bank.unusual_amount", "version": RULE_VERSIONS["bank.unusual_amount"], **unusual_note, "findings": len(unusual), "records_inspected": count})
    except Exception as exc:
        logger.warning("Financial intelligence rule failed (bank.unusual_amount): %s", type(exc).__name__)
        errors.append({"rule_id": "bank.unusual_amount", "error_type": type(exc).__name__})
        executed.append({"rule_id": "bank.unusual_amount", "version": RULE_VERSIONS["bank.unusual_amount"], "status": "FAILED"})

    for item in outputs:
        finding = db.execute(select(ExceptionFinding).where(
            ExceptionFinding.company_id == company_id, ExceptionFinding.fingerprint == item["fingerprint"]
        )).scalar_one_or_none()
        now = datetime.now(timezone.utc)
        if finding is None:
            finding = ExceptionFinding(company_id=company_id, latest_scan_id=scan.id, fingerprint=item["fingerprint"], source_hash=item["source_hash"],
                rule_id=item["rule_id"], rule_version=item["rule_version"], exception_type=item["exception_type"], severity=item["severity"],
                title=item["title"], description=item["description"], related_records_json=item["related_records"],
                relevant_data_json=item["relevant_data"], explanation_json={"text": item["description"], "source": "DETERMINISTIC"},
                explanation_source="DETERMINISTIC", first_seen_at=now, last_seen_at=now)
            db.add(finding)
            db.flush()
            _history(db, company_id=company_id, finding_id=finding.id, actor_id=None, actor_type="SYSTEM", action="DETECTED", previous=None, new="OPEN", explanation="Deterministic rule created this finding.", details={"rule_id": item["rule_id"], "rule_version": item["rule_version"]})
            findings_created += 1
        else:
            previous_hash, previous_status = finding.source_hash, finding.status
            finding.latest_scan_id = scan.id
            finding.last_seen_at = now
            finding.occurrence_count += 1
            if previous_hash == item["source_hash"]:
                findings_unchanged += 1
            else:
                finding.source_hash = item["source_hash"]
                finding.severity = item["severity"]
                finding.title = item["title"]
                finding.description = item["description"]
                finding.related_records_json = item["related_records"]
                finding.relevant_data_json = item["relevant_data"]
                finding.explanation_json = {"text": item["description"], "source": "DETERMINISTIC"}
                finding.explanation_source = "DETERMINISTIC"
                findings_updated += 1
                _history(db, company_id=company_id, finding_id=finding.id, actor_id=None,
                    actor_type="SYSTEM", action="SOURCE_UPDATED", previous=previous_status,
                    new=previous_status, explanation="A later scan detected changed source evidence for this rule.",
                    details={"previous_source_hash": previous_hash, "new_source_hash": item["source_hash"],
                             "rule_id": item["rule_id"], "rule_version": item["rule_version"]})
                if previous_status in {"RESOLVED", "DISMISSED"}:
                    finding.status = "OPEN"
                    finding.resolved_at = None
                    _history(db, company_id=company_id, finding_id=finding.id, actor_id=None, actor_type="SYSTEM", action="REACTIVATED", previous=previous_status, new="OPEN", explanation="Supporting source data changed; deterministic finding was reactivated.", details={"rule_id": item["rule_id"]})
            # Refresh current evidence snapshots without removing prior human history.
            existing = db.execute(select(ExceptionFindingEvidence).where(ExceptionFindingEvidence.company_id == company_id, ExceptionFindingEvidence.finding_id == finding.id)).scalars().all()
            existing_map = {(e.source_type, e.source_id, e.field_name): e for e in existing}
            active_keys = set()
            for ev in item["evidence"]:
                key = (ev["source_type"], ev["source_id"], ev.get("field_name"))
                active_keys.add(key)
                if key in existing_map:
                    existing_map[key].snapshot_json = ev.get("snapshot", {})
                else:
                    db.add(ExceptionFindingEvidence(company_id=company_id, finding_id=finding.id,
                        source_type=key[0], source_id=key[1], field_name=key[2], snapshot_json=ev.get("snapshot", {})))
            for key, evidence in existing_map.items():
                if key not in active_keys:
                    db.delete(evidence)
    # Store evidence for newly inserted findings after assigned PKs are available.
    db.flush()
    for item in outputs:
        finding = db.execute(select(ExceptionFinding).where(ExceptionFinding.company_id == company_id,
            ExceptionFinding.fingerprint == item["fingerprint"])).scalar_one()
        if db.execute(select(ExceptionFindingEvidence.id).where(ExceptionFindingEvidence.company_id == company_id,
                ExceptionFindingEvidence.finding_id == finding.id).limit(1)).first():
            continue
        for ev in item["evidence"]:
            db.add(ExceptionFindingEvidence(company_id=company_id, finding_id=finding.id, source_type=ev["source_type"],
                source_id=ev["source_id"], field_name=ev.get("field_name"), snapshot_json=ev.get("snapshot", {})))
    scan.status = "PARTIAL" if errors else "COMPLETED"
    scan.rules_json = executed
    scan.errors_json = errors
    scan.records_inspected = inspected
    scan.counts_json = {"findings_created": findings_created, "findings_updated": findings_updated,
                        "findings_unchanged": findings_unchanged, "findings_detected": len(outputs)}
    scan.completed_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(scan)
    return scan_out(scan)


def scan_out(scan: FinancialIntelligenceScan) -> dict[str, Any]:
    return {"id": scan.id, "status": scan.status, "started_at": scan.started_at, "completed_at": scan.completed_at,
            "rules": scan.rules_json, "counts": scan.counts_json, "records_inspected": scan.records_inspected,
            "errors": scan.errors_json}


def _finding_query(db: Session, company_id: str):
    return select(ExceptionFinding).where(ExceptionFinding.company_id == company_id)


def finding_out(db: Session, finding: ExceptionFinding, company_id: str, *, detail: bool = False) -> dict[str, Any]:
    evidence = db.execute(select(ExceptionFindingEvidence).where(
        ExceptionFindingEvidence.company_id == company_id, ExceptionFindingEvidence.finding_id == finding.id
    ).order_by(ExceptionFindingEvidence.created_at)).scalars().all()
    result = {"id": finding.id, "type": finding.exception_type, "severity": finding.severity, "status": finding.status,
        "title": finding.title, "description": finding.description, "rule_id": finding.rule_id,
        "rule_version": finding.rule_version, "first_seen_at": finding.first_seen_at, "last_seen_at": finding.last_seen_at,
        "occurrence_count": finding.occurrence_count, "related_records": finding.related_records_json,
        "relevant_data": finding.relevant_data_json, "explanation": finding.explanation_json,
        "explanation_source": finding.explanation_source, "assigned_user_id": finding.assigned_user_id,
        "source_hash": finding.source_hash}
    if detail:
        result["evidence"] = [{"id": e.id, "source_type": e.source_type, "source_id": e.source_id,
                               "field_name": e.field_name, "snapshot": e.snapshot_json,
                               "available": _source_exists(db, company_id, e.source_type, e.source_id)} for e in evidence]
        history = db.execute(select(ExceptionFindingHistory).where(
            ExceptionFindingHistory.company_id == company_id, ExceptionFindingHistory.finding_id == finding.id
        ).order_by(ExceptionFindingHistory.created_at)).scalars().all()
        result["history"] = [{"id": h.id, "actor_user_id": h.actor_user_id, "actor_type": h.actor_type,
            "action": h.action, "previous_status": h.previous_status, "new_status": h.new_status,
            "explanation": h.explanation, "details": h.details_json, "created_at": h.created_at} for h in history]
    return result


_SOURCE_MODELS = {"BankTransaction": BankTransaction, "BankAccount": BankAccount,
    "BankStatementImportBatch": BankStatementImportBatch, "JournalEntry": JournalEntry, "Invoice": Invoice,
    "InvoiceLineItem": InvoiceLineItem, "Voucher": Voucher, "BankReconciliationCandidate": BankReconciliationCandidate,
    "BankReconciliation": BankReconciliation, "InvoiceLineClassification": InvoiceLineClassification,
    "Vendor": Vendor, "Account": Account}


def _source_exists(db: Session, company_id: str, source_type: str, source_id: str) -> bool:
    model = _SOURCE_MODELS.get(source_type)
    if model is None:
        return False
    return db.execute(select(model.id).where(model.company_id == company_id, model.id == source_id)).first() is not None


def list_findings(db: Session, company_id: str, *, status: str | None = None, severity: str | None = None,
                  exception_type: str | None = None, start_date: date | None = None, end_date: date | None = None,
                  account_id: str | None = None, limit: int = 100, offset: int = 0) -> dict[str, Any]:
    query = _finding_query(db, company_id)
    if status: query = query.where(ExceptionFinding.status == status)
    if severity: query = query.where(ExceptionFinding.severity == severity)
    if exception_type: query = query.where(ExceptionFinding.exception_type == exception_type)
    if start_date: query = query.where(ExceptionFinding.last_seen_at >= datetime.combine(start_date, datetime.min.time(), tzinfo=timezone.utc))
    if end_date: query = query.where(ExceptionFinding.last_seen_at < datetime.combine(end_date, datetime.max.time(), tzinfo=timezone.utc))
    if account_id:
        account_findings = select(ExceptionFindingEvidence.finding_id).where(
            ExceptionFindingEvidence.company_id == company_id,
            ExceptionFindingEvidence.source_type.in_(["BankAccount", "Account"]),
            ExceptionFindingEvidence.source_id == account_id,
        )
        query = query.where(ExceptionFinding.id.in_(account_findings))
    count = len(db.execute(query.with_only_columns(ExceptionFinding.id)).all())
    rows = db.execute(query.order_by(ExceptionFinding.last_seen_at.desc()).offset(offset).limit(limit)).scalars().all()
    all_rows = db.execute(_finding_query(db, company_id)).scalars().all()
    overview = Counter(row.status for row in all_rows)
    return {"items": [finding_out(db, row, company_id) for row in rows], "total": count,
            "overview": {"open": overview["OPEN"], "investigating": overview["INVESTIGATING"],
                         "resolved": overview["RESOLVED"], "dismissed": overview["DISMISSED"],
                         "high_critical": sum(1 for row in all_rows if row.status in {"OPEN", "INVESTIGATING"} and row.severity in {"HIGH", "CRITICAL"})}}


def get_scan(db: Session, company_id: str, scan_id: str) -> dict[str, Any]:
    scan = db.execute(select(FinancialIntelligenceScan).where(FinancialIntelligenceScan.company_id == company_id,
        FinancialIntelligenceScan.id == scan_id)).scalar_one_or_none()
    if not scan: raise NotFoundError("Financial intelligence scan not found.")
    findings = db.execute(select(ExceptionFinding).where(ExceptionFinding.company_id == company_id,
        ExceptionFinding.latest_scan_id == scan_id).order_by(ExceptionFinding.severity.desc())).scalars().all()
    return {**scan_out(scan), "findings": [finding_out(db, row, company_id) for row in findings]}


def get_finding(db: Session, company_id: str, finding_id: str) -> dict[str, Any]:
    finding = db.execute(_finding_query(db, company_id).where(ExceptionFinding.id == finding_id)).scalar_one_or_none()
    if finding is None: raise NotFoundError("Financial finding not found.")
    return finding_out(db, finding, company_id, detail=True)


def investigate(db: Session, *, company_id: str, user_id: str, finding_id: str, action: str,
                explanation: str | None, assigned_user_id: str | None = None) -> dict[str, Any]:
    finding = db.execute(_finding_query(db, company_id).where(ExceptionFinding.id == finding_id)).scalar_one_or_none()
    if finding is None: raise NotFoundError("Financial finding not found.")
    action = action.upper()
    if action in {"RESOLVE", "DISMISS", "REOPEN", "INVESTIGATE", "NOTE"} and not (explanation and explanation.strip()):
        raise ValidationError("An explanation is required for this investigation action.")
    previous = finding.status
    next_status = previous
    if action == "INVESTIGATE":
        if previous in {"RESOLVED", "DISMISSED"}: raise ValidationError("Reopen this finding before investigating it.")
        next_status = "INVESTIGATING"
    elif action == "RESOLVE":
        if previous == "RESOLVED":
            return finding_out(db, finding, company_id, detail=True)
        if previous == "DISMISSED": raise ValidationError("Reopen a dismissed finding before resolving it.")
        next_status = "RESOLVED"
    elif action == "DISMISS":
        if previous == "DISMISSED":
            return finding_out(db, finding, company_id, detail=True)
        next_status = "DISMISSED"
    elif action == "REOPEN":
        if previous not in {"RESOLVED", "DISMISSED"}: raise ValidationError("Only resolved or dismissed findings can be reopened.")
        next_status = "OPEN"
    elif action == "ASSIGN":
        if assigned_user_id is None: raise ValidationError("Select a company member for assignment.")
        member = db.execute(select(CompanyMembership).where(CompanyMembership.company_id == company_id,
            CompanyMembership.user_id == assigned_user_id)).scalar_one_or_none()
        if member is None: raise NotFoundError("Company member not found.")
        finding.assigned_user_id = assigned_user_id
    elif action != "NOTE":
        raise ValidationError("Unsupported investigation action.")
    finding.status = next_status
    finding.resolved_at = datetime.now(timezone.utc) if next_status in {"RESOLVED", "DISMISSED"} else None
    _history(db, company_id=company_id, finding_id=finding.id, actor_id=user_id, action=action,
        previous=previous, new=next_status, explanation=explanation.strip() if explanation else None,
        details={"assigned_user_id": assigned_user_id} if action == "ASSIGN" else {})
    record_audit_event(db, company_id=company_id, actor_user_id=user_id, actor_type="USER",
        action=f"FINANCIAL_FINDING_{action}", entity_type="ExceptionFinding", entity_id=finding.id,
        summary=f"User {action.lower()} financial intelligence finding.", details_json={"previous_status": previous,
        "new_status": next_status, "explanation": explanation, "assigned_user_id": assigned_user_id})
    db.commit()
    db.refresh(finding)
    return finding_out(db, finding, company_id, detail=True)


def explain_finding(db: Session, *, company_id: str, finding_id: str, user_id: str) -> dict[str, Any]:
    finding = db.execute(_finding_query(db, company_id).where(ExceptionFinding.id == finding_id)).scalar_one_or_none()
    if finding is None: raise NotFoundError("Financial finding not found.")
    deterministic = {"text": finding.description, "source": "DETERMINISTIC"}
    if settings.effective_ai_mode != "gemini" or not settings.gemini_api_key.strip():
        return {"source": "DETERMINISTIC", "explanation": deterministic}
    evidence = db.execute(select(ExceptionFindingEvidence).where(ExceptionFindingEvidence.company_id == company_id,
        ExceptionFindingEvidence.finding_id == finding.id)).scalars().all()
    available_evidence = [e for e in evidence if _source_exists(db, company_id, e.source_type, e.source_id)]
    bounded_evidence = []
    for row in available_evidence[:12]:
        snapshot_json = _json(row.snapshot_json)
        snapshot = (row.snapshot_json if len(snapshot_json) <= 1500 else
                    {"truncated": True, "preview": snapshot_json[:1500]})
        bounded_evidence.append({"source_type": row.source_type, "source_id": row.source_id,
            "field_name": row.field_name, "snapshot": snapshot})
    payload = _bounded_text({"type": finding.exception_type, "rule_id": finding.rule_id, "rule_version": finding.rule_version,
        "rule_explanation": finding.description, "related_records": finding.related_records_json[:30],
        "evidence": bounded_evidence,
        "relevant_data": finding.relevant_data_json}, limit=500)
    schema = ExplanationOutput.model_json_schema()
    prompt = ("Explain this already-detected accounting review finding for a human accountant. "
        "Return concise JSON matching the schema. Do not infer fraud, create findings, alter severity/status, "
        "or recommend automatic accounting changes. Only cite supporting_record_ids present in related_records. "
        "State uncertainty and a practical manual next step. Data: " + _json(payload))
    try:
        from app.services.invoice_processing import _gemini_generate_structured
        result = ExplanationOutput.model_validate(_gemini_generate_structured(prompt, schema)).model_dump()
        valid_ids = {e.source_id for e in available_evidence}
        if not result["supporting_record_ids"] or not set(result["supporting_record_ids"]) <= valid_ids:
            raise ValueError("unsupported evidence references")
        finding.explanation_json = result
        finding.explanation_source = "AI"
        db.add(finding)
        record_audit_event(db, company_id=company_id, actor_user_id=user_id, actor_type="USER",
            action="FINANCIAL_FINDING_AI_EXPLANATION_REQUESTED", entity_type="ExceptionFinding",
            entity_id=finding.id, summary="Requested an AI explanation for an existing deterministic finding.",
            details_json={"source": "AI", "rule_id": finding.rule_id})
        db.commit()
        return {"source": "AI", "explanation": result}
    except Exception as exc:
        logger.warning("AI finding explanation failed (%s)", type(exc).__name__)
        return {"source": "DETERMINISTIC", "explanation": deterministic,
                "provider_error": type(exc).__name__}
