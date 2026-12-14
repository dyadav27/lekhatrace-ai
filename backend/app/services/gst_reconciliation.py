"""Private GSTR-2B CSV preview, deterministic matching, and human ITC review."""

import csv
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import io
import re
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.decimal_utils import paise, validate_gstin
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.models.audit import AuditLog
from app.models.gst_reconciliation import GstReconciliation
from app.models.gstr2b import Gstr2bImportBatch, Gstr2bRecord
from app.models.invoice import Invoice
from app.services.audit_service import record_audit_event

MAX_IMPORT_BYTES = 10 * 1024 * 1024
MAX_IMPORT_ROWS = 5000
MONEY_TOLERANCE = Decimal("0.01")  # One paise accommodates storage precision only.
DATE_CANDIDATE_DAYS = 3
REQUIRED_COLUMNS = {"supplier_gstin", "supplier_name", "invoice_number", "invoice_date",
                    "taxable_value", "cgst", "sgst", "igst"}
TAX_FIELDS = ("cgst", "sgst", "igst", "cess")


def _period(value: str) -> str:
    if not re.fullmatch(r"20\d{4}", value or "") or not 1 <= int(value[4:]) <= 12:
        raise ValidationError("Return period must use YYYYMM format.")
    return value


def normalize_gstin(value: str | None) -> str:
    return "".join((value or "").upper().split())


def normalize_invoice_number(value: str | None) -> str:
    return "".join(re.findall(r"[A-Z0-9]", (value or "").upper()))


def _amount(raw: Any, name: str) -> Decimal:
    try:
        value = Decimal(str(raw).strip())
    except (InvalidOperation, ValueError, AttributeError):
        raise ValueError(f"{name} must be a decimal amount.") from None
    if not value.is_finite() or value < 0:
        raise ValueError(f"{name} must be finite and nonnegative.")
    if value != value.quantize(Decimal("0.01")):
        raise ValueError(f"{name} supports at most two decimal places.")
    return Decimal(paise(value)) / Decimal(100)


def _invoice_date(raw: Any) -> date:
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(str(raw).strip(), fmt).date()
        except ValueError:
            continue
    raise ValueError("invoice_date must be YYYY-MM-DD or DD/MM/YYYY.")


def _parse_rows(content: bytes) -> list[dict[str, Any]]:
    if len(content) > MAX_IMPORT_BYTES:
        raise ValidationError("Import file exceeds the 10 MiB size limit.")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValidationError("CSV must be UTF-8 encoded.") from None
    reader = csv.DictReader(io.StringIO(text))
    headers = {str(h or "").strip().lower() for h in (reader.fieldnames or [])}
    if not REQUIRED_COLUMNS.issubset(headers):
        raise ValidationError("CSV headers must include: " + ", ".join(sorted(REQUIRED_COLUMNS)) + ".")
    # Use normalized headers but retain each original cell value.
    parsed = []
    for index, raw in enumerate(reader, start=2):
        if index > MAX_IMPORT_ROWS + 1:
            raise ValidationError(f"CSV may contain at most {MAX_IMPORT_ROWS} data rows.")
        parse_errors = ["Row contains unexpected extra columns."] if None in raw else []
        parsed.append({"row_number": index, "parse_errors": parse_errors,
                       "source_values": {str(k or "").strip(): v for k, v in raw.items()},
                       "values": {str(k or "").strip().lower(): v for k, v in raw.items()}})
    if not parsed:
        raise ValidationError("CSV contains no data rows.")
    return parsed


def _validate_row(item: dict[str, Any], return_period: str) -> dict[str, Any]:
    values = item["values"]
    errors: list[str] = list(item.get("parse_errors", []))
    gstin = normalize_gstin(values.get("supplier_gstin"))
    if not validate_gstin(gstin):
        errors.append("supplier_gstin is not a valid GSTIN.")
    supplier = (values.get("supplier_name") or "").strip()
    number = (values.get("invoice_number") or "").strip()
    if not supplier:
        errors.append("supplier_name is required.")
    if not number:
        errors.append("invoice_number is required.")
    try:
        invoice_date = _invoice_date(values.get("invoice_date"))
    except ValueError as exc:
        errors.append(str(exc)); invoice_date = None
    amounts: dict[str, Decimal] = {}
    for name in ("taxable_value", *TAX_FIELDS):
        raw = values.get(name, "0" if name == "cess" else None)
        try:
            amounts[name] = _amount(raw, name)
        except ValueError as exc:
            errors.append(str(exc)); amounts[name] = Decimal("0.00")
    if sum((amounts[k] for k in TAX_FIELDS), Decimal("0.00")) < 0:
        errors.append("Tax amount is invalid.")
    return {"row_number": item["row_number"], "source_values": item["source_values"],
        "valid": not errors, "errors": errors, "return_period": return_period,
        "supplier_gstin": gstin, "normalized_supplier_gstin": gstin,
        "supplier_name": supplier, "invoice_number": number,
        "normalized_invoice_number": normalize_invoice_number(number),
        "invoice_date": invoice_date.isoformat() if invoice_date else None,
        "taxable_value": str(amounts["taxable_value"]), "cgst_amount": str(amounts["cgst"]),
        "sgst_amount": str(amounts["sgst"]), "igst_amount": str(amounts["igst"]),
        "cess_amount": str(amounts["cess"]),
        "total_tax": str(sum((amounts[k] for k in TAX_FIELDS), Decimal("0.00")))}


def preview_import(db: Session, *, company_id: str, user_id: str, filename: str,
                   return_period: str, content: bytes) -> dict[str, Any]:
    return_period = _period(return_period)
    digest = hashlib.sha256(content).hexdigest()
    existing = db.execute(select(Gstr2bImportBatch).where(Gstr2bImportBatch.company_id == company_id,
        Gstr2bImportBatch.content_sha256 == digest)).scalar_one_or_none()
    if existing:
        if existing.return_period != return_period:
            raise ConflictError("This file hash was already imported for another return period.")
        return import_out(existing)
    try:
        if not filename.lower().endswith(".csv"):
            raise ValidationError("Only the documented GSTR-2B CSV format is supported in this milestone.")
        rows = [_validate_row(item, return_period) for item in _parse_rows(content)]
    except ValidationError as exc:
        batch = Gstr2bImportBatch(company_id=company_id, return_period=return_period,
            original_filename=(filename or "gstr2b.csv")[:255], content_sha256=digest,
            imported_by_user_id=user_id, status="FAILED", rows_json=[{"row_number": 0,
                "valid": False, "errors": [exc.message], "source_values": {}}])
        db.add(batch); db.flush()
        record_audit_event(db, company_id=company_id, actor_user_id=user_id, actor_type="USER",
            action="GSTR2B_IMPORT_FAILED", entity_type="Gstr2bImportBatch", entity_id=batch.id,
            summary="GSTR-2B import could not be parsed.", details_json={"return_period": return_period,
                "content_sha256": digest, "error": exc.message})
        db.commit(); db.refresh(batch)
        return import_out(batch)
    seen: dict[tuple[str, str, str], int] = {}
    for row in rows:
        identity = (row["supplier_gstin"], row["normalized_invoice_number"], row["invoice_date"] or "")
        if row["valid"] and identity in seen:
            row["valid"] = False
            row["errors"].append(f"Duplicate of CSV row {seen[identity]}.")
        elif row["valid"]:
            seen[identity] = row["row_number"]
    batch = Gstr2bImportBatch(company_id=company_id, return_period=return_period,
        original_filename=(filename or "gstr2b.csv")[:255], content_sha256=digest,
        imported_by_user_id=user_id, status="PREVIEW", rows_json=rows)
    db.add(batch); db.flush()
    record_audit_event(db, company_id=company_id, actor_user_id=user_id, actor_type="USER",
        action="GSTR2B_IMPORT_PREVIEWED", entity_type="Gstr2bImportBatch", entity_id=batch.id,
        summary="GSTR-2B CSV import preview created.", details_json={"return_period": return_period,
            "content_sha256": digest, "rows": len(rows), "invalid_rows": sum(not r["valid"] for r in rows)})
    db.commit(); db.refresh(batch)
    return import_out(batch)


def import_out(batch: Gstr2bImportBatch) -> dict[str, Any]:
    return {"id": batch.id, "return_period": batch.return_period, "filename": batch.original_filename,
        "content_sha256": batch.content_sha256, "status": batch.status,
        "created_at": batch.created_at, "confirmed_at": batch.confirmed_at,
        "row_count": len(batch.rows_json), "valid_count": sum(bool(r.get("valid")) for r in batch.rows_json),
        "invalid_count": sum(not r.get("valid") for r in batch.rows_json), "rows": batch.rows_json}


def get_import(db: Session, company_id: str, batch_id: str) -> Gstr2bImportBatch:
    batch = db.execute(select(Gstr2bImportBatch).where(Gstr2bImportBatch.company_id == company_id,
        Gstr2bImportBatch.id == batch_id)).scalar_one_or_none()
    if batch is None:
        raise NotFoundError("GSTR-2B import not found.")
    return batch


def confirm_import(db: Session, *, company_id: str, user_id: str, batch_id: str) -> dict[str, Any]:
    batch = db.execute(select(Gstr2bImportBatch).where(Gstr2bImportBatch.company_id == company_id,
        Gstr2bImportBatch.id == batch_id)).scalar_one_or_none()
    if batch is None:
        raise NotFoundError("GSTR-2B import not found.")
    if batch.status == "CONFIRMED":
        return import_out(batch)
    if batch.status == "FAILED":
        raise ValidationError("A failed import preview cannot be confirmed. Correct the source and preview a new file.")
    inserted, duplicates = 0, 0
    for row in batch.rows_json:
        if not row.get("valid"):
            continue
        exists = db.execute(select(Gstr2bRecord.id).where(Gstr2bRecord.company_id == company_id,
            Gstr2bRecord.return_period == batch.return_period,
            Gstr2bRecord.supplier_gstin == row["supplier_gstin"],
            Gstr2bRecord.invoice_date == date.fromisoformat(row["invoice_date"]))).scalars().all()
        duplicate = False
        if exists:
            old_rows = db.execute(select(Gstr2bRecord).where(Gstr2bRecord.id.in_(exists))).scalars().all()
            duplicate = any(normalize_invoice_number(old.invoice_number) == row["normalized_invoice_number"] for old in old_rows)
        if duplicate:
            row["valid"] = False
            row["errors"].append("This supplier, invoice number and date already exist for the return period.")
            duplicates += 1
            continue
        db.add(Gstr2bRecord(company_id=company_id, import_batch_id=batch.id, return_period=batch.return_period,
            source_batch=batch.id, supplier_gstin=row["supplier_gstin"], supplier_name=row["supplier_name"],
            invoice_number=row["invoice_number"], invoice_date=date.fromisoformat(row["invoice_date"]),
            taxable_value=Decimal(row["taxable_value"]), cgst_amount=Decimal(row["cgst_amount"]),
            sgst_amount=Decimal(row["sgst_amount"]), igst_amount=Decimal(row["igst_amount"]),
            cess_amount=Decimal(row["cess_amount"]), total_tax=Decimal(row["total_tax"]),
            source_values=row["source_values"], itc_availability="UNKNOWN", filing_status="UNKNOWN", is_demo=False))
        inserted += 1
    batch.rows_json = list(batch.rows_json)
    batch.status = "CONFIRMED"; batch.confirmed_at = datetime.now(timezone.utc)
    db.flush()
    record_audit_event(db, company_id=company_id, actor_user_id=user_id, actor_type="USER",
        action="GSTR2B_IMPORT_CONFIRMED", entity_type="Gstr2bImportBatch", entity_id=batch.id,
        summary="GSTR-2B import confirmation completed.", details_json={"inserted": inserted, "duplicates": duplicates,
            "invalid": sum(not r.get("valid") for r in batch.rows_json)})
    db.commit(); db.refresh(batch)
    return {**import_out(batch), "inserted_count": inserted, "duplicate_count": duplicates}


def list_imports(db: Session, company_id: str, *, offset: int = 0, limit: int = 50) -> dict[str, Any]:
    rows = db.execute(select(Gstr2bImportBatch).where(Gstr2bImportBatch.company_id == company_id)
        .order_by(Gstr2bImportBatch.created_at.desc()).offset(offset).limit(limit)).scalars().all()
    return {"items": [import_out(row) | {"rows": []} for row in rows], "offset": offset, "limit": limit}


def _book_values(invoice: Invoice) -> dict[str, Any]:
    return {"supplier_gstin": normalize_gstin(invoice.vendor_gstin_extracted),
        "invoice_number": invoice.invoice_number, "invoice_date": invoice.invoice_date,
        "taxable_value": Decimal(invoice.taxable_amount),
        "cgst_amount": Decimal(invoice.cgst_amount), "sgst_amount": Decimal(invoice.sgst_amount),
        "igst_amount": Decimal(invoice.igst_amount), "cess_amount": Decimal(invoice.cess_amount)}


def _compare(invoice: Invoice, record: Gstr2bRecord) -> tuple[str, dict[str, Any], list[str]]:
    book = _book_values(invoice)
    external = {"supplier_gstin": normalize_gstin(record.supplier_gstin), "invoice_number": record.invoice_number,
        "invoice_date": record.invoice_date, "taxable_value": Decimal(record.taxable_value),
        "cgst_amount": Decimal(record.cgst_amount), "sgst_amount": Decimal(record.sgst_amount),
        "igst_amount": Decimal(record.igst_amount), "cess_amount": Decimal(record.cess_amount)}
    deltas = {field: str(book[field] - external[field]) for field in
        ("taxable_value", "cgst_amount", "sgst_amount", "igst_amount", "cess_amount")}
    details = {"book": {k: (v.isoformat() if isinstance(v, date) else str(v)) for k, v in book.items()},
        "gstr2b": {k: (v.isoformat() if isinstance(v, date) else str(v)) for k, v in external.items()}, "variance": deltas,
        "tolerance_rupees": str(MONEY_TOLERANCE)}
    reasons = []
    if book["supplier_gstin"] != external["supplier_gstin"]:
        reasons.append("Supplier GSTIN differs.")
    if normalize_invoice_number(book["invoice_number"]) != normalize_invoice_number(external["invoice_number"]):
        reasons.append("Invoice number differs.")
    if book["invoice_date"] != external["invoice_date"]:
        reasons.append("Invoice date differs.")
    amount_diff = abs(book["taxable_value"] - external["taxable_value"]) > MONEY_TOLERANCE
    tax_diff = any(abs(book[k] - external[k]) > MONEY_TOLERANCE for k in
        ("cgst_amount", "sgst_amount", "igst_amount", "cess_amount"))
    if amount_diff:
        reasons.append("Taxable value differs beyond one-paise tolerance.")
    if tax_diff:
        reasons.append("One or more GST components differ beyond one-paise tolerance.")
    if book["supplier_gstin"] != external["supplier_gstin"] or normalize_invoice_number(book["invoice_number"]) != normalize_invoice_number(external["invoice_number"]):
        status = "INVOICE_DETAILS_MISMATCH"
    elif amount_diff:
        status = "VALUE_MISMATCH"
    elif tax_diff:
        status = "TAX_MISMATCH"
    elif reasons:
        status = "INVOICE_DETAILS_MISMATCH"
    elif any(Decimal(value) != 0 for value in deltas.values()):
        status = "MATCHED_WITH_TOLERANCE"
    else:
        status = "MATCHED"
    return status, details, reasons


def _candidate_invoices(db: Session, company_id: str, record: Gstr2bRecord) -> list[Invoice]:
    supplier = normalize_gstin(record.supplier_gstin)
    invoices = db.execute(select(Invoice).where(Invoice.company_id == company_id,
        func.replace(func.upper(Invoice.vendor_gstin_extracted), " ", "") == supplier)).scalars().all()
    normalized = normalize_invoice_number(record.invoice_number)
    exact = [i for i in invoices if normalize_gstin(i.vendor_gstin_extracted) == supplier
             and normalize_invoice_number(i.invoice_number) == normalized]
    if exact:
        return exact
    candidates = []
    for invoice in invoices:
        if normalize_gstin(invoice.vendor_gstin_extracted) != supplier:
            continue
        if abs((invoice.invoice_date - record.invoice_date).days) > DATE_CANDIDATE_DAYS:
            continue
        if abs(Decimal(invoice.taxable_amount) - Decimal(record.taxable_value)) > Decimal("1.00"):
            continue
        candidates.append(invoice)
    return candidates


def _recon_key(record_id: str | None, invoice_id: str | None, period: str) -> str:
    return f"2B:{record_id}" if record_id else f"BOOK:{period}:{invoice_id}"


def _save_result(db: Session, *, company_id: str, period: str, invoice: Invoice | None,
                 record: Gstr2bRecord | None, status: str, method: str,
                 comparison: dict[str, Any] | None = None, reasons: list[str] | None = None) -> GstReconciliation:
    key = _recon_key(record.id if record else None, invoice.id if invoice else None, period)
    result = db.execute(select(GstReconciliation).where(GstReconciliation.company_id == company_id,
        GstReconciliation.reconciliation_key == key)).scalar_one_or_none()
    if result is None:
        result = GstReconciliation(company_id=company_id, reconciliation_key=key,
            invoice_id=invoice.id if invoice else None, gstr2b_record_id=record.id if record else None,
            return_period=period, match_status=status, match_method=method,
            comparison_json=comparison or {}, mismatch_reasons=reasons or [], itc_eligibility="PENDING_REVIEW")
        db.add(result)
    elif result.decision_status not in {"CONFIRMED", "REJECTED"}:
        result.invoice_id = invoice.id if invoice else None
        result.gstr2b_record_id = record.id if record else None
        result.return_period = period; result.match_status = status; result.match_method = method
        result.comparison_json = comparison or {}; result.mismatch_reasons = reasons or []
        result.reconciled_at = datetime.now(timezone.utc)
    if invoice and record:
        result.taxable_variance = Decimal(invoice.taxable_amount) - Decimal(record.taxable_value)
        result.tax_variance = sum((Decimal(getattr(invoice, f)) - Decimal(getattr(record, f))
            for f in ("cgst_amount", "sgst_amount", "igst_amount", "cess_amount")), Decimal("0.00"))
    return result


def run_reconciliation(db: Session, *, company_id: str, user_id: str, return_period: str) -> dict[str, Any]:
    period = _period(return_period)
    year, month = int(period[:4]), int(period[4:])
    next_month = date(year + (month == 12), month % 12 + 1, 1)
    records = db.execute(select(Gstr2bRecord).where(Gstr2bRecord.company_id == company_id,
        Gstr2bRecord.return_period == period).order_by(Gstr2bRecord.id)).scalars().all()
    invoices = db.execute(select(Invoice).where(Invoice.company_id == company_id,
        Invoice.invoice_date >= date(year, month, 1), Invoice.invoice_date < next_month)).scalars().all()
    # Book-period membership uses invoice month as a transparent proxy because the
    # project has no GSTR filing-period assignment on purchase invoices.
    matched_invoices: set[str] = set()
    results: list[GstReconciliation] = []
    groups: dict[tuple[str, str, str], list[Gstr2bRecord]] = {}
    for record in records:
        groups.setdefault((normalize_gstin(record.supplier_gstin), normalize_invoice_number(record.invoice_number), record.invoice_date.isoformat()), []).append(record)
    duplicate_ids = {record.id for group in groups.values() if len(group) > 1 for record in group}
    for record in records:
        if record.id in duplicate_ids:
            results.append(_save_result(db, company_id=company_id, period=period, invoice=None, record=record,
                status="POSSIBLE_DUPLICATE", method="DUPLICATE_KEY", reasons=["Duplicate supplier, invoice number and date appears in GSTR-2B."]))
            continue
        candidates = _candidate_invoices(db, company_id, record)
        if len(candidates) > 1:
            matched_invoices.update(item.id for item in candidates)
            exact_duplicates = all(normalize_gstin(item.vendor_gstin_extracted) == normalize_gstin(record.supplier_gstin)
                and normalize_invoice_number(item.invoice_number) == normalize_invoice_number(record.invoice_number)
                for item in candidates)
            results.append(_save_result(db, company_id=company_id, period=period, invoice=None, record=record,
                status="POSSIBLE_DUPLICATE" if exact_duplicates else "AMBIGUOUS_MATCH",
                method="EXACT_DUPLICATE" if exact_duplicates else "CANDIDATE",
                reasons=["More than one book invoice is a plausible match." if not exact_duplicates else
                    "Multiple book invoices share this supplier GSTIN and normalized invoice number."]))
        elif len(candidates) == 1:
            invoice = candidates[0]
            status, comparison, reasons = _compare(invoice, record)
            method = "EXACT_GSTIN_INVOICE" if normalize_invoice_number(invoice.invoice_number) == normalize_invoice_number(record.invoice_number) else "GSTIN_DATE_VALUE_CANDIDATE"
            results.append(_save_result(db, company_id=company_id, period=period, invoice=invoice,
                record=record, status=status, method=method, comparison=comparison, reasons=reasons))
            if results[-1].invoice_id:
                matched_invoices.add(results[-1].invoice_id)
        else:
            results.append(_save_result(db, company_id=company_id, period=period, invoice=None, record=record,
                status="MISSING_IN_BOOKS", method="NO_CANDIDATE", reasons=["No plausible purchase invoice found in the selected company."]))
    for invoice in invoices:
        if invoice.id not in matched_invoices and not any(r.invoice_id == invoice.id for r in results):
            results.append(_save_result(db, company_id=company_id, period=period, invoice=invoice, record=None,
                status="MISSING_IN_GSTR2B", method="BOOK_PERIOD_PROXY", reasons=["No GSTR-2B record matched this invoice. Return-period scope uses invoice month as a proxy."]))
    db.flush()
    record_audit_event(db, company_id=company_id, actor_user_id=user_id, actor_type="USER",
        action="GSTR2B_RECONCILIATION_RUN", entity_type="Gstr2bReconciliationRun", entity_id=company_id,
        summary="GSTR-2B reconciliation run completed.", details_json={"return_period": period, "records": len(results)})
    db.commit()
    return reconciliation_summary(db, company_id, period)


def _result_out(db: Session, row: GstReconciliation) -> dict[str, Any]:
    invoice = db.execute(select(Invoice).where(Invoice.company_id == row.company_id,
        Invoice.id == row.invoice_id)).scalar_one_or_none() if row.invoice_id else None
    record = db.execute(select(Gstr2bRecord).where(Gstr2bRecord.company_id == row.company_id,
        Gstr2bRecord.id == row.gstr2b_record_id)).scalar_one_or_none() if row.gstr2b_record_id else None
    return {"id": row.id, "return_period": row.return_period, "status": row.match_status,
        "match_method": row.match_method, "decision_status": row.decision_status,
        "decision_reason": row.decision_reason, "mismatch_reasons": row.mismatch_reasons,
        "comparison": row.comparison_json, "invoice": ({"id": invoice.id, "invoice_number": invoice.invoice_number,
            "invoice_date": invoice.invoice_date.isoformat(), "supplier_name": invoice.vendor_name_extracted,
            "supplier_gstin": invoice.vendor_gstin_extracted, "document_id": invoice.document_id,
            "taxable_value": str(invoice.taxable_amount), "cgst": str(invoice.cgst_amount),
            "sgst": str(invoice.sgst_amount), "igst": str(invoice.igst_amount),
            "cess": str(invoice.cess_amount)} if invoice else None),
        "gstr2b": ({"id": record.id, "invoice_number": record.invoice_number, "invoice_date": record.invoice_date.isoformat(),
            "supplier_name": record.supplier_name, "supplier_gstin": record.supplier_gstin,
            "taxable_value": str(record.taxable_value), "cgst": str(record.cgst_amount), "sgst": str(record.sgst_amount),
            "igst": str(record.igst_amount), "cess": str(record.cess_amount), "total_tax": str(record.total_tax)} if record else None),
        "itc": {"eligibility": ("PENDING_REVIEW" if row.itc_decision_source == "LEGACY_UNVERIFIED" else row.itc_eligibility), "source": row.itc_decision_source,
            "eligible_amount": str(row.eligible_itc_amount) if row.eligible_itc_amount is not None else None,
            "reason": row.itc_decision_reason}}


def reconciliation_summary(db: Session, company_id: str, period: str, *, status: str | None = None,
                           offset: int = 0, limit: int = 100) -> dict[str, Any]:
    period = _period(period)
    base = [GstReconciliation.company_id == company_id, GstReconciliation.return_period == period]
    rows = db.execute(select(GstReconciliation).where(*base)
        .order_by(GstReconciliation.match_status, GstReconciliation.id)).scalars().all()
    counts: dict[str, int] = {}
    for row in rows:
        counts[row.match_status] = counts.get(row.match_status, 0) + 1
    eligible = sum((Decimal(row.eligible_itc_amount or 0) for row in rows), Decimal("0.00"))
    visible_query = select(GstReconciliation).where(*base)
    count_query = select(func.count(GstReconciliation.id)).where(*base)
    if status:
        visible_query = visible_query.where(GstReconciliation.match_status == status)
        count_query = count_query.where(GstReconciliation.match_status == status)
    visible = db.execute(visible_query.order_by(GstReconciliation.match_status, GstReconciliation.id)
        .offset(offset).limit(limit)).scalars().all()
    total_visible = db.execute(count_query).scalar_one()
    return {"return_period": period, "counts": counts, "total_records": total_visible,
        "eligible_itc_amount": str(eligible), "offset": offset, "limit": limit,
        "items": [_result_out(db, row) for row in visible]}


def get_reconciliation(db: Session, company_id: str, reconciliation_id: str) -> dict[str, Any]:
    row = db.execute(select(GstReconciliation).where(GstReconciliation.company_id == company_id,
        GstReconciliation.id == reconciliation_id)).scalar_one_or_none()
    if row is None:
        raise NotFoundError("GST reconciliation item not found.")
    return _result_out(db, row)


def list_records(db: Session, company_id: str, period: str, *, offset: int = 0, limit: int = 100) -> dict[str, Any]:
    period = _period(period)
    rows = db.execute(select(Gstr2bRecord).where(Gstr2bRecord.company_id == company_id,
        Gstr2bRecord.return_period == period).order_by(Gstr2bRecord.invoice_date, Gstr2bRecord.id)
        .offset(offset).limit(limit)).scalars().all()
    return {"items": [{"id": row.id, "return_period": row.return_period, "supplier_gstin": row.supplier_gstin,
        "supplier_name": row.supplier_name, "invoice_number": row.invoice_number,
        "invoice_date": row.invoice_date.isoformat(), "taxable_value": str(row.taxable_value),
        "cgst": str(row.cgst_amount), "sgst": str(row.sgst_amount), "igst": str(row.igst_amount),
        "cess": str(row.cess_amount), "total_tax": str(row.total_tax)} for row in rows],
        "offset": offset, "limit": limit}


def book_invoices(db: Session, company_id: str, period: str) -> dict[str, Any]:
    period = _period(period); year, month = int(period[:4]), int(period[4:])
    next_month = date(year + (month == 12), month % 12 + 1, 1)
    period_invoices = db.execute(select(Invoice).where(Invoice.company_id == company_id,
        Invoice.invoice_date >= date(year, month, 1), Invoice.invoice_date < next_month)
        .order_by(Invoice.invoice_date, Invoice.invoice_number, Invoice.id)).scalars().all()
    ids = {invoice.id for invoice in period_invoices}
    records = db.execute(select(Gstr2bRecord).where(Gstr2bRecord.company_id == company_id,
        Gstr2bRecord.return_period == period)).scalars().all()
    for record in records:
        ids.update(invoice.id for invoice in _candidate_invoices(db, company_id, record))
    rows = db.execute(select(Invoice).where(Invoice.company_id == company_id, Invoice.id.in_(ids))
        .order_by(Invoice.invoice_date, Invoice.invoice_number, Invoice.id)).scalars().all() if ids else []
    return {"items": [{"id": row.id, "invoice_number": row.invoice_number,
        "invoice_date": row.invoice_date.isoformat(), "supplier_name": row.vendor_name_extracted,
        "supplier_gstin": row.vendor_gstin_extracted, "taxable_value": str(row.taxable_amount),
        "total_tax": str(sum((Decimal(getattr(row, key)) for key in
            ("cgst_amount", "sgst_amount", "igst_amount", "cess_amount")), Decimal("0.00")))} for row in rows]}


def decide_match(db: Session, *, company_id: str, user_id: str, reconciliation_id: str,
                 action: str, reason: str, invoice_id: str | None = None) -> dict[str, Any]:
    row = db.execute(select(GstReconciliation).where(GstReconciliation.company_id == company_id,
        GstReconciliation.id == reconciliation_id)).scalar_one_or_none()
    if row is None:
        raise NotFoundError("GST reconciliation item not found.")
    old = {"decision_status": row.decision_status, "invoice_id": row.invoice_id, "match_status": row.match_status}
    if action == "MANUAL_MATCH":
        if row.gstr2b_record_id is None:
            raise ValidationError("Manual matching requires a GSTR-2B record.")
        invoice = db.execute(select(Invoice).where(Invoice.company_id == company_id, Invoice.id == invoice_id)).scalar_one_or_none()
        if invoice is None:
            raise NotFoundError("Purchase invoice not found in this company.")
        already_linked = db.execute(select(GstReconciliation.id).where(
            GstReconciliation.company_id == company_id, GstReconciliation.invoice_id == invoice.id,
            GstReconciliation.id != row.id, GstReconciliation.decision_status != "REJECTED")).scalar_one_or_none()
        if already_linked:
            raise ConflictError("This invoice is already linked to another active reconciliation item.")
        row.invoice_id = invoice.id; row.match_method = "MANUAL"; row.decision_status = "CONFIRMED"
        if row.gstr2b_record_id:
            rec = db.execute(select(Gstr2bRecord).where(Gstr2bRecord.company_id == company_id,
                Gstr2bRecord.id == row.gstr2b_record_id)).scalar_one()
            row.match_status, row.comparison_json, row.mismatch_reasons = _compare(invoice, rec)
    elif action == "CONFIRM":
        if row.invoice_id is None or row.gstr2b_record_id is None:
            raise ValidationError("A proposed invoice-to-GSTR-2B pair is required before confirmation.")
        row.decision_status = "CONFIRMED"
    elif action == "REOPEN":
        row.decision_status = "PENDING"
        row.match_method = "DETERMINISTIC"
    else:
        row.decision_status = "REJECTED"
        row.match_status = "NEEDS_REVIEW"
        if row.gstr2b_record_id is not None:
            row.invoice_id = None
        row.match_method = "HUMAN_REJECTED"
    row.decision_reason = reason
    record_audit_event(db, company_id=company_id, actor_user_id=user_id, actor_type="USER",
        action="GSTR2B_MATCH_DECISION", entity_type="GstReconciliation", entity_id=row.id,
        summary=f"GSTR-2B match action recorded: {action.lower()}.", invoice_id=row.invoice_id,
        details_json={"previous": old, "new": {"decision_status": row.decision_status,
            "invoice_id": row.invoice_id, "match_status": row.match_status}, "reason": reason})
    db.commit(); db.refresh(row)
    return _result_out(db, row)


def decide_itc(db: Session, *, company_id: str, user_id: str, reconciliation_id: str,
               eligibility: str, eligible_amount: Decimal | None, reason: str) -> dict[str, Any]:
    row = db.execute(select(GstReconciliation).where(GstReconciliation.company_id == company_id,
        GstReconciliation.id == reconciliation_id)).scalar_one_or_none()
    if row is None:
        raise NotFoundError("GST reconciliation item not found.")
    if eligibility != "PENDING_REVIEW" and row.invoice_id is None:
        raise ValidationError("Link a purchase invoice before recording an ITC eligibility decision.")
    invoice = db.execute(select(Invoice).where(Invoice.company_id == company_id,
        Invoice.id == row.invoice_id)).scalar_one_or_none() if row.invoice_id else None
    available = sum((Decimal(getattr(invoice, name)) for name in
        ("cgst_amount", "sgst_amount", "igst_amount", "cess_amount")), Decimal("0.00")) if invoice else Decimal("0.00")
    if eligibility == "ELIGIBLE":
        eligible_amount = available
    elif eligibility == "INELIGIBLE":
        eligible_amount = Decimal("0.00")
    elif eligibility == "PENDING_REVIEW":
        eligible_amount = None
    elif eligible_amount is None or eligible_amount <= 0:
        raise ValidationError("Partial eligibility requires an eligible amount greater than zero.")
    elif eligible_amount >= available and available > 0:
        raise ValidationError("A partial eligible amount must be less than the full invoice tax amount.")
    if eligible_amount is not None:
        if Decimal(paise(eligible_amount)) / 100 != eligible_amount:
            raise ValidationError("Eligible ITC amount must use paise precision.")
        if eligible_amount > available:
            raise ValidationError("Eligible ITC amount cannot exceed tax recorded on the purchase invoice.")
    old = {"eligibility": row.itc_eligibility, "eligible_amount": str(row.eligible_itc_amount) if row.eligible_itc_amount is not None else None,
           "reason": row.itc_decision_reason}
    row.itc_eligibility = eligibility; row.eligible_itc_amount = eligible_amount
    row.itc_decision_reason = reason; row.itc_decision_source = "HUMAN"
    record_audit_event(db, company_id=company_id, actor_user_id=user_id, actor_type="USER",
        action="GSTR2B_ITC_DECISION", entity_type="GstReconciliation", entity_id=row.id,
        summary="Human ITC review decision recorded.", invoice_id=row.invoice_id,
        details_json={"previous": old, "new": {"eligibility": eligibility,
            "eligible_amount": str(eligible_amount) if eligible_amount is not None else None,
            "reason": reason}, "available_invoice_tax": str(available)})
    db.commit(); db.refresh(row)
    return _result_out(db, row)


def history(db: Session, company_id: str, reconciliation_id: str) -> list[dict[str, Any]]:
    row = db.execute(select(GstReconciliation).where(GstReconciliation.company_id == company_id,
        GstReconciliation.id == reconciliation_id)).scalar_one_or_none()
    if row is None:
        raise NotFoundError("GST reconciliation item not found.")
    logs = db.execute(select(AuditLog).where(AuditLog.company_id == company_id,
        AuditLog.entity_type == "GstReconciliation", AuditLog.entity_id == row.id)
        .order_by(AuditLog.created_at, AuditLog.id)).scalars().all()
    return [{"id": log.id, "actor_user_id": log.actor_user_id, "action": log.action,
        "summary": log.summary, "details": log.details_json, "created_at": log.created_at} for log in logs]


def itc_summary(db: Session, company_id: str, period: str) -> dict[str, Any]:
    period = _period(period)
    rows = db.execute(select(GstReconciliation).where(GstReconciliation.company_id == company_id,
        GstReconciliation.return_period == period)).scalars().all()
    totals: dict[str, Decimal] = {}
    counts: dict[str, int] = {}
    for row in rows:
        eligibility = "PENDING_REVIEW" if row.itc_decision_source == "LEGACY_UNVERIFIED" else row.itc_eligibility
        counts[eligibility] = counts.get(eligibility, 0) + 1
        if row.itc_decision_source == "HUMAN" and row.itc_eligibility == "ELIGIBLE":
            totals["ELIGIBLE"] = totals.get("ELIGIBLE", Decimal("0.00")) + Decimal(row.eligible_itc_amount or 0)
        elif row.itc_decision_source == "HUMAN" and row.itc_eligibility == "PARTIALLY_ELIGIBLE":
            totals["PARTIALLY_ELIGIBLE"] = totals.get("PARTIALLY_ELIGIBLE", Decimal("0.00")) + Decimal(row.eligible_itc_amount or 0)
    return {"return_period": period, "decision_counts": counts, "total_records": len(rows),
        "human_decided_amount": str(totals.get("ELIGIBLE", Decimal("0.00")) + totals.get("PARTIALLY_ELIGIBLE", Decimal("0.00"))),
        "eligibility_is_not_a_claim_or_filing": True}
