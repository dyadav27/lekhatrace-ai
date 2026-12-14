"""Tenant-scoped invoice processing and evidence review API."""
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

import pymupdf
from fastapi import APIRouter, BackgroundTasks, Depends
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import TenantContext, get_tenant_context
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.models.document import Document
from app.models.invoice import Invoice, InvoiceExtraction, InvoiceLineItem, InvoiceStatus
from app.models.invoice_evidence import InvoiceFieldEvidence
from app.models.invoice_processing import InvoiceProcessingJob, InvoiceReviewHistory, ProcessingStatus
from app.models.voucher import VoucherLine
from app.schemas.invoice_intelligence import ExtractedField, InvoiceExtractionOut, ProcessingJobOut, ProcessingResultOut, ReviewUpdate
from app.services.audit_service import record_audit_event
from app.services.document_storage import LocalDocumentStorage
from app.services.invoice_job_service import run_processing_job

router = APIRouter()
_REQUIRED = ("invoice_number", "invoice_date", "supplier_name", "grand_total")
_AMOUNTS = {"subtotal", "taxable_value", "cgst", "sgst", "igst", "cess", "other_charges", "discount", "round_off", "grand_total", "amount_payable"}


def _get_document(db: Session, document_id: str, company_id: str) -> Document:
    row = db.execute(select(Document).where(Document.id == document_id, Document.company_id == company_id)).scalar_one_or_none()
    if row is None:
        raise NotFoundError("Document not found.")
    return row


def _get_job(db: Session, document_id: str, company_id: str) -> InvoiceProcessingJob:
    row = db.execute(select(InvoiceProcessingJob).where(
        InvoiceProcessingJob.document_id == document_id,
        InvoiceProcessingJob.company_id == company_id,
    ).order_by(InvoiceProcessingJob.created_at.desc()).limit(1)).scalar_one_or_none()
    if row is None:
        raise NotFoundError("Invoice processing job not found.")
    return row


def _job_out(job: InvoiceProcessingJob) -> ProcessingJobOut:
    return ProcessingJobOut.model_validate(job)


def _result_out(db: Session, job: InvoiceProcessingJob) -> ProcessingResultOut:
    history = db.execute(select(InvoiceReviewHistory).where(
        InvoiceReviewHistory.company_id == job.company_id,
        InvoiceReviewHistory.processing_job_id == job.id,
    ).order_by(InvoiceReviewHistory.created_at.asc())).scalars().all()
    return ProcessingResultOut(
        id=job.id, document_id=job.document_id, status=job.status, engine_name=job.engine_name,
        error_code=job.error_code, error_message=job.error_message, created_at=job.created_at, updated_at=job.updated_at,
        extraction=InvoiceExtractionOut.model_validate(job.extraction_json or {}),
        pages=job.pages_json or [], validation=job.validation_json or [],
        review_history=[{"id": row.id, "reviewed_by_user_id": row.reviewed_by_user_id, "changes": row.changes_json, "created_at": row.created_at.isoformat()} for row in history],
    )


def _create_invoice(db: Session, job: InvoiceProcessingJob, reviewer_id: str) -> Invoice:
    fields = job.extraction_json
    values = {key: value.get("value") for key, value in fields.items() if isinstance(value, dict)}
    missing = [key for key in _REQUIRED if values.get(key) in (None, "")]
    if missing:
        raise ValidationError("Complete the required invoice fields before review.", details={"missing_fields": missing})
    if job.validation_json:
        raise ValidationError("Resolve validation exceptions before marking the invoice reviewed.", details={"validation": job.validation_json})
    try:
        invoice_date = date.fromisoformat(str(values["invoice_date"]))
        amounts: dict[str, Decimal] = {}
        for key in _AMOUNTS:
            raw = values.get(key)
            amount = Decimal("0") if raw in (None, "") else Decimal(str(raw))
            if not amount.is_finite() or amount * 100 != (amount * 100).to_integral_value():
                raise ValueError("Currency amounts must have at most two decimal places.")
            amounts[key] = amount
    except (ValueError, InvalidOperation) as exc:
        raise ValidationError("Invoice date or amount is invalid.") from exc
    extraction = db.execute(select(InvoiceExtraction).where(
        InvoiceExtraction.company_id == job.company_id,
        InvoiceExtraction.document_id == job.document_id,
    ).order_by(InvoiceExtraction.created_at.desc()).limit(1)).scalar_one_or_none()
    if extraction is None:
        raise ConflictError("The extraction record is unavailable.")
    invoice = db.execute(select(Invoice).where(
        Invoice.company_id == job.company_id, Invoice.document_id == job.document_id,
    )).scalar_one_or_none()
    if invoice is None:
        invoice = Invoice(
            company_id=job.company_id, document_id=job.document_id, latest_extraction_id=extraction.id,
            invoice_number=str(values["invoice_number"]), invoice_date=invoice_date,
            due_date=date.fromisoformat(str(values["due_date"])) if values.get("due_date") else None,
            vendor_name_extracted=str(values["supplier_name"]), vendor_gstin_extracted=values.get("supplier_gstin"),
            buyer_gstin_extracted=values.get("buyer_gstin"), buyer_name_extracted=values.get("buyer_name"),
            supplier_address_extracted=values.get("supplier_address"), supplier_state_extracted=values.get("supplier_state"),
            supplier_contact_extracted=values.get("supplier_contact"), buyer_address_extracted=values.get("buyer_address"),
            buyer_state_extracted=values.get("buyer_state"), document_type=values.get("document_type"),
            purchase_order_number=values.get("purchase_order_number"),
            reverse_charge=(values.get("reverse_charge") if isinstance(values.get("reverse_charge"), bool) else str(values.get("reverse_charge")).lower() == "true") if values.get("reverse_charge") is not None else None,
            payment_terms=values.get("payment_terms"), place_of_supply_extracted=values.get("place_of_supply"),
            currency=str(values.get("currency") or "INR")[:3],
            taxable_amount=amounts.get("taxable_value") or amounts.get("subtotal") or Decimal("0"),
            cgst_amount=amounts["cgst"], sgst_amount=amounts["sgst"], igst_amount=amounts["igst"],
            cess_amount=amounts["cess"], other_charges=amounts["other_charges"], discount_amount=amounts["discount"],
            amount_payable=amounts["amount_payable"] if values.get("amount_payable") is not None else None,
            round_off=amounts["round_off"], total_amount=amounts["grand_total"],
            workflow_status=InvoiceStatus.EXTRACTED.value,
        )
        db.add(invoice)
        db.flush()
    else:
        invoice.latest_extraction_id = extraction.id
        invoice.invoice_number = str(values["invoice_number"])
        invoice.invoice_date = invoice_date
        invoice.vendor_name_extracted = str(values["supplier_name"])
        invoice.vendor_gstin_extracted = values.get("supplier_gstin")
        invoice.buyer_gstin_extracted = values.get("buyer_gstin")
        invoice.buyer_name_extracted = values.get("buyer_name")
        invoice.due_date = date.fromisoformat(str(values["due_date"])) if values.get("due_date") else None
        invoice.supplier_address_extracted, invoice.supplier_state_extracted = values.get("supplier_address"), values.get("supplier_state")
        invoice.supplier_contact_extracted = values.get("supplier_contact")
        invoice.buyer_address_extracted, invoice.buyer_state_extracted = values.get("buyer_address"), values.get("buyer_state")
        invoice.document_type, invoice.purchase_order_number = values.get("document_type"), values.get("purchase_order_number")
        invoice.payment_terms, invoice.place_of_supply_extracted = values.get("payment_terms"), values.get("place_of_supply")
        invoice.reverse_charge = (values.get("reverse_charge") if isinstance(values.get("reverse_charge"), bool) else str(values.get("reverse_charge")).lower() == "true") if values.get("reverse_charge") is not None else None
        invoice.other_charges, invoice.discount_amount = amounts["other_charges"], amounts["discount"]
        invoice.amount_payable = amounts["amount_payable"] if values.get("amount_payable") is not None else None
        invoice.total_amount = amounts["grand_total"]
        invoice.taxable_amount = amounts.get("taxable_value") or amounts.get("subtotal") or Decimal("0")
        invoice.cgst_amount, invoice.sgst_amount, invoice.igst_amount = amounts["cgst"], amounts["sgst"], amounts["igst"]
        invoice.cess_amount, invoice.round_off = amounts["cess"], amounts["round_off"]
    existing_evidence = db.execute(select(InvoiceFieldEvidence).where(
        InvoiceFieldEvidence.company_id == job.company_id,
        InvoiceFieldEvidence.invoice_id == invoice.id,
    )).scalars().all()
    for field_name, field_data in fields.items():
        if field_name == "line_items" or not isinstance(field_data, dict):
            continue
        for evidence in field_data.get("evidence", []):
            verification = "CORRECTED" if evidence.get("status") == "MANUALLY_CORRECTED" else "UNVERIFIED"
            extracted_value = str(field_data.get("value")) if field_data.get("value") is not None else None
            confidence = evidence.get("confidence", field_data.get("confidence", "0"))
            verified_by = reviewer_id if verification == "CORRECTED" else None
            duplicate = next((row for row in existing_evidence if (
                row.field_name == field_name
                and row.extracted_value == extracted_value
                and row.source_text == evidence.get("source_text")
                and row.page_number == evidence.get("page_number")
                and row.bounding_box == evidence.get("bounding_box")
                and row.verification_status == verification
                and row.verified_by == verified_by
                and Decimal(str(row.extraction_confidence)) == Decimal(str(confidence))
            )), None)
            if duplicate is not None:
                continue
            record = InvoiceFieldEvidence(
                company_id=job.company_id, invoice_id=invoice.id, document_id=job.document_id,
                field_name=field_name, extracted_value=extracted_value,
                source_text=evidence.get("source_text"), page_number=evidence.get("page_number"),
                bounding_box=evidence.get("bounding_box"), extraction_confidence=confidence,
                verification_status=verification,
                verified_by=verified_by,
            )
            db.add(record)
            existing_evidence.append(record)
    current_lines = list(invoice.line_items)
    updated_lines = []
    for index, row in enumerate(fields.get("line_items", []), 1):
        description = row.get("description", {}).get("value")
        if not description:
            continue
        def line_amount(name: str) -> Decimal:
            raw = row.get(name, {}).get("value")
            try:
                return Decimal(str(raw)) if raw is not None else Decimal("0")
            except InvalidOperation:
                return Decimal("0")
        quantity = line_amount("quantity")
        line = current_lines[index - 1] if index <= len(current_lines) else InvoiceLineItem(company_id=job.company_id)
        line.line_number = index
        line.description = str(description)[:500]
        line.hsn_sac_code = row.get("hsn_sac_code", {}).get("value") or None
        line.quantity = quantity if quantity > 0 else Decimal("1")
        line.unit_price = line_amount("unit_price")
        line.unit = row.get("unit", {}).get("value") or None
        line.discount_amount = line_amount("discount")
        line.taxable_amount = line_amount("taxable_value")
        line.gst_rate = line_amount("gst_rate")
        line.cgst_amount = line_amount("cgst")
        line.sgst_amount = line_amount("sgst")
        line.igst_amount = line_amount("igst")
        line.line_total = line_amount("line_total")
        updated_lines.append(line)
    removed_lines = current_lines[len(updated_lines):]
    if removed_lines:
        referenced = db.execute(select(VoucherLine.id).where(
            VoucherLine.company_id == job.company_id,
            VoucherLine.source_invoice_line_id.in_([line.id for line in removed_lines]),
        ).limit(1)).scalar_one_or_none()
        if referenced is not None:
            raise ConflictError("Invoice lines already referenced by an accounting voucher cannot be removed.")
    invoice.line_items = updated_lines
    return invoice


@router.post("/documents/{document_id}/process", response_model=ProcessingJobOut, status_code=202)
def process_document(document_id: str, background_tasks: BackgroundTasks, ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    document = _get_document(db, document_id, ctx.company_id)
    current = db.execute(select(InvoiceProcessingJob).where(
        InvoiceProcessingJob.company_id == ctx.company_id,
        InvoiceProcessingJob.document_id == document_id,
    ).order_by(InvoiceProcessingJob.created_at.desc()).limit(1)).scalar_one_or_none()
    if current:
        if current.status in {ProcessingStatus.QUEUED.value, ProcessingStatus.PROCESSING.value}:
            return _job_out(current)
        if current.status == ProcessingStatus.FAILED.value:
            raise ConflictError("This document's last job failed. Use the explicit retry endpoint.", details={"processing_job_id": current.id, "status": current.status})
        raise ConflictError("This document already has a completed processing job.", details={"processing_job_id": current.id, "status": current.status})
    job = InvoiceProcessingJob(company_id=ctx.company_id, document_id=document.id, status=ProcessingStatus.QUEUED.value, requested_by_user_id=ctx.user.id)
    db.add(job)
    try:
        db.flush()
        record_audit_event(db, company_id=ctx.company_id, actor_user_id=ctx.user.id, actor_type="USER", action="INVOICE_PROCESSING_REQUESTED", entity_type="Document", entity_id=document.id, summary="Requested invoice extraction.", details_json={"processing_job_id": job.id})
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        active = db.execute(select(InvoiceProcessingJob).where(InvoiceProcessingJob.company_id == ctx.company_id, InvoiceProcessingJob.document_id == document.id).order_by(InvoiceProcessingJob.created_at.desc()).limit(1)).scalar_one_or_none()
        if active:
            return _job_out(active)
        raise ConflictError("A processing job already exists for this document.") from exc
    from app.services.accounting_workflows import advance_for_document
    advance_for_document(db, company_id=ctx.company_id, document_id=document.id)
    background_tasks.add_task(run_processing_job, job.id, ctx.company_id)
    db.refresh(job)
    return _job_out(job)


@router.post("/documents/{document_id}/retry", response_model=ProcessingJobOut, status_code=202)
def retry_document(document_id: str, background_tasks: BackgroundTasks, ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    document = _get_document(db, document_id, ctx.company_id)
    current = db.execute(select(InvoiceProcessingJob).where(InvoiceProcessingJob.company_id == ctx.company_id, InvoiceProcessingJob.document_id == document.id).order_by(InvoiceProcessingJob.created_at.desc()).limit(1)).scalar_one_or_none()
    if current is None or current.status != ProcessingStatus.FAILED.value:
        raise ConflictError("Only a failed processing job can be retried.")
    job = InvoiceProcessingJob(company_id=ctx.company_id, document_id=document.id, status=ProcessingStatus.QUEUED.value, requested_by_user_id=ctx.user.id)
    db.add(job)
    try:
        db.flush()
        record_audit_event(db, company_id=ctx.company_id, actor_user_id=ctx.user.id, actor_type="USER", action="INVOICE_PROCESSING_RETRIED", entity_type="Document", entity_id=document.id, summary="Retried invoice extraction.", details_json={"previous_job_id": current.id, "processing_job_id": job.id})
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ConflictError("A processing retry is already pending.") from exc
    from app.services.accounting_workflows import advance_for_document
    advance_for_document(db, company_id=ctx.company_id, document_id=document.id)
    background_tasks.add_task(run_processing_job, job.id, ctx.company_id)
    db.refresh(job)
    return _job_out(job)


@router.get("/documents/{document_id}/processing", response_model=ProcessingResultOut)
def get_processing(document_id: str, ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    _get_document(db, document_id, ctx.company_id)
    return _result_out(db, _get_job(db, document_id, ctx.company_id))


@router.get("/documents/{document_id}/extraction", response_model=InvoiceExtractionOut)
def get_extraction(document_id: str, ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    _get_document(db, document_id, ctx.company_id)
    return InvoiceExtractionOut.model_validate(_get_job(db, document_id, ctx.company_id).extraction_json or {})


@router.get("/documents/{document_id}/evidence")
def get_evidence(document_id: str, ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    _get_document(db, document_id, ctx.company_id)
    extraction = InvoiceExtractionOut.model_validate(_get_job(db, document_id, ctx.company_id).extraction_json or {})
    fields = {
        name: value.evidence
        for name in InvoiceExtractionOut.model_fields
        if isinstance((value := getattr(extraction, name)), ExtractedField)
    }
    return {"document_id": document_id, "fields": fields, "coordinate_system": "normalized_page_0_1"}


@router.put("/documents/{document_id}/extraction/review", response_model=ProcessingResultOut)
def save_review(document_id: str, request: ReviewUpdate, ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    _get_document(db, document_id, ctx.company_id)
    job = _get_job(db, document_id, ctx.company_id)
    was_reviewed = job.status == ProcessingStatus.REVIEWED.value
    if job.status not in {ProcessingStatus.NEEDS_REVIEW.value, ProcessingStatus.EXTRACTED.value, ProcessingStatus.REVIEWED.value}:
        raise ConflictError("This processing job cannot be reviewed in its current state.", details={"status": job.status})
    fields = dict(job.extraction_json or {})
    changes: dict[str, Any] = {}
    for name, raw in request.fields.items():
        item = dict(fields.get(name) or {})
        value = raw.get("value") if isinstance(raw, dict) and "value" in raw else raw
        if value is not None and not isinstance(value, (str, int, Decimal, bool)):
            raise ValidationError(f"Invalid value for {name}.")
        if name == "reverse_charge" and isinstance(value, str):
            normalized_boolean = value.strip().casefold()
            if normalized_boolean in {"true", "yes", "applicable"}:
                value = True
            elif normalized_boolean in {"false", "no", "not applicable"}:
                value = False
            elif normalized_boolean:
                raise ValidationError("Reverse charge must be yes, no, or not found.")
            else:
                value = None
        if name in _AMOUNTS and value not in (None, ""):
            try:
                amount = Decimal(str(value))
                if not amount.is_finite() or amount * 100 != (amount * 100).to_integral_value():
                    raise ValueError
                value = format(amount, "f")
            except (ValueError, InvalidOperation) as exc:
                raise ValidationError(f"{name} must have at most two decimal places.") from exc
        if name in {"invoice_date", "due_date"} and value not in (None, ""):
            try:
                value = date.fromisoformat(str(value)).isoformat()
            except ValueError as exc:
                raise ValidationError(f"{name} must use YYYY-MM-DD format.") from exc
        before = item.get("value")
        if before != value:
            changes[name] = {"before": before, "after": value}
            item.update(value=value, normalized_value=value, manually_corrected=True, human_verification_required=False, validation_status="UNCHECKED" if value is None else "VALID")
            item["evidence"] = [{"page_number": None, "source_text": None, "bounding_box": None, "coordinate_system": "normalized_page_0_1", "extraction_method": "human-review", "confidence": "1", "status": "MANUALLY_CORRECTED"}]
            fields[name] = item
    if request.line_items is not None:
        if len(request.line_items) > 500:
            raise ValidationError("At most 500 line items may be reviewed.")
        old_lines = fields.get("line_items", [])
        normalized_lines: list[dict[str, Any]] = []
        line_fields = {"description", "hsn_sac_code", "quantity", "unit", "unit_price", "discount", "taxable_value", "gst_rate", "cgst", "sgst", "igst", "tax_category", "tax_rate", "tax_amount", "line_total"}
        line_amounts = {"unit_price", "discount", "taxable_value", "cgst", "sgst", "igst", "tax_amount", "line_total"}
        for index, source_line in enumerate(request.line_items):
            if not isinstance(source_line, dict) or set(source_line) - line_fields:
                raise ValidationError("Line item contains unsupported fields.")
            previous = old_lines[index] if index < len(old_lines) and isinstance(old_lines[index], dict) else {}
            normalized_line: dict[str, Any] = {}
            for key in line_fields:
                raw_value = source_line.get(key)
                value = raw_value.get("value") if isinstance(raw_value, dict) and "value" in raw_value else raw_value
                if value == "":
                    value = None
                if value is not None and not isinstance(value, (str, int, Decimal)):
                    raise ValidationError(f"Invalid line item value for {key}.")
                if key in line_amounts and value not in (None, ""):
                    try:
                        numeric = Decimal(str(value))
                        if not numeric.is_finite() or numeric * 100 != (numeric * 100).to_integral_value():
                            raise ValueError
                        value = format(numeric, "f")
                    except (ValueError, InvalidOperation) as exc:
                        raise ValidationError(f"Line item {key} must have at most two decimal places.") from exc
                old_value = previous.get(key, {}).get("value") if isinstance(previous.get(key), dict) else previous.get(key)
                manually_changed = value != old_value
                normalized_line[key] = {
                    "value": value if value != "" else None,
                    "normalized_value": value if value != "" else None,
                    "raw_source_text": None if manually_changed else previous.get(key, {}).get("raw_source_text") if isinstance(previous.get(key), dict) else None,
                    "confidence": "1" if manually_changed else previous.get(key, {}).get("confidence", "0") if isinstance(previous.get(key), dict) else "0",
                    "evidence": [{"page_number": None, "source_text": None, "bounding_box": None, "coordinate_system": "normalized_page_0_1", "extraction_method": "human-review", "confidence": "1", "status": "MANUALLY_CORRECTED"}] if manually_changed else previous.get(key, {}).get("evidence", []) if isinstance(previous.get(key), dict) else [],
                    "validation_status": "VALID" if value not in (None, "") else "MISSING",
                    "manually_corrected": manually_changed or bool(previous.get(key, {}).get("manually_corrected")) if isinstance(previous.get(key), dict) else manually_changed,
                    "human_verification_required": not manually_changed,
                }
            normalized_lines.append(normalized_line)
        if old_lines != normalized_lines:
            changes["line_items"] = {"before": old_lines, "after": normalized_lines}
            fields["line_items"] = normalized_lines
    job.extraction_json = fields
    # Preserve unrelated validation findings; recompute the total and GSTIN checks after edits.
    recomputed_codes = {"TOTAL_MISMATCH", "INVALID_GSTIN", "INVOICE_NUMBER_MISSING", "INVOICE_DATE_MISSING", "SUPPLIER_NAME_MISSING"}
    if request.line_items is not None:
        recomputed_codes.add("POSSIBLE_DUPLICATE_LINE")
    validations = [item for item in (job.validation_json or []) if item.get("code") not in recomputed_codes and item.get("field") not in request.fields]
    amount = lambda key: Decimal(str(fields.get(key, {}).get("value"))) if fields.get(key, {}).get("value") not in (None, "") else Decimal("0")
    net = (amount("taxable_value") or amount("subtotal")) + sum((amount(key) for key in ("cgst", "sgst", "igst", "cess", "other_charges", "round_off")), Decimal("0")) - amount("discount")
    if fields.get("grand_total", {}).get("value") not in (None, "") and (amount("grand_total") - net).copy_abs() > Decimal("0.02"):
        validations.append({"code": "TOTAL_MISMATCH", "field": "grand_total", "severity": "review", "message": "Invoice totals do not reconcile. No amounts were changed."})
    for key, code in (("invoice_number", "INVOICE_NUMBER_MISSING"), ("invoice_date", "INVOICE_DATE_MISSING"), ("supplier_name", "SUPPLIER_NAME_MISSING")):
        if fields.get(key, {}).get("value") in (None, ""):
            validations.append({"code": code, "field": key, "severity": "review", "message": "Complete this required field before marking the invoice reviewed."})
    from app.core.decimal_utils import validate_gstin
    for key in ("supplier_gstin", "buyer_gstin"):
        value = fields.get(key, {}).get("value")
        if value and not validate_gstin(str(value)):
            validations.append({"code": "INVALID_GSTIN", "field": key, "severity": "review", "message": "GSTIN format or check digit is invalid."})
    if request.line_items is not None:
        descriptions = [str(row.get("description", {}).get("value", "")).casefold() for row in fields.get("line_items", []) if row.get("description", {}).get("value")]
        if len(descriptions) != len(set(descriptions)):
            validations.append({"code": "POSSIBLE_DUPLICATE_LINE", "field": "line_items", "severity": "review", "message": "Repeated line descriptions were detected; confirm whether these are separate invoice lines."})
    job.validation_json = validations
    if request.mark_reviewed:
        invoice = _create_invoice(db, job, ctx.user.id)
        job.status = ProcessingStatus.REVIEWED.value
        job.error_code = job.error_message = None
    else:
        job.status = ProcessingStatus.NEEDS_REVIEW.value
    if changes or not (was_reviewed and request.mark_reviewed):
        db.add(InvoiceReviewHistory(company_id=ctx.company_id, processing_job_id=job.id, reviewed_by_user_id=ctx.user.id, changes_json=changes))
    if changes:
        record_audit_event(db, company_id=ctx.company_id, actor_user_id=ctx.user.id, actor_type="USER", action="INVOICE_EXTRACTION_CORRECTED", entity_type="InvoiceProcessingJob", entity_id=job.id, summary="Saved human invoice field corrections.", details_json={"processing_job_id": job.id, "changed_fields": sorted(changes), "change_count": len(changes)})
    if request.mark_reviewed and (not was_reviewed or changes):
        record_audit_event(db, company_id=ctx.company_id, actor_user_id=ctx.user.id, actor_type="USER", action="INVOICE_REVIEW_COMPLETED", entity_type="Invoice", entity_id=invoice.id, summary="Marked extracted invoice information as reviewed.", details_json={"processing_job_id": job.id, "document_id": document_id})
    db.commit()
    db.refresh(job)
    if request.mark_reviewed:
        from app.services.accounting_workflows import advance_for_document
        advance_for_document(db, company_id=ctx.company_id, document_id=document_id)
    else:
        from app.services.accounting_workflows import advance_for_document
        advance_for_document(db, company_id=ctx.company_id, document_id=document_id)
    return _result_out(db, job)


@router.get("/documents/{document_id}/review-history")
def get_review_history(document_id: str, ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    _get_document(db, document_id, ctx.company_id)
    job = _get_job(db, document_id, ctx.company_id)
    rows = db.execute(select(InvoiceReviewHistory).where(InvoiceReviewHistory.company_id == ctx.company_id, InvoiceReviewHistory.processing_job_id == job.id).order_by(InvoiceReviewHistory.created_at.asc())).scalars().all()
    return {"items": [{"id": row.id, "reviewed_by_user_id": row.reviewed_by_user_id, "changes": row.changes_json, "created_at": row.created_at} for row in rows]}


@router.get("/documents/{document_id}/pages/{page_number}/preview")
def page_preview(document_id: str, page_number: int, ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    document = _get_document(db, document_id, ctx.company_id)
    if page_number < 1 or page_number > document.page_count:
        raise NotFoundError("Invoice page not found.")
    path = LocalDocumentStorage().resolve_key(document.storage_path, company_id=ctx.company_id)
    if document.mime_type == "application/pdf":
        try:
            with pymupdf.open(path) as pdf:
                content = pdf.load_page(page_number - 1).get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).tobytes("png")
            media_type = "image/png"
        except Exception as exc:
            raise ValidationError("Invoice page preview is unavailable.") from exc
    elif page_number == 1:
        content, media_type = path.read_bytes(), document.mime_type
    else:
        raise NotFoundError("Invoice page not found.")
    record_audit_event(db, company_id=ctx.company_id, actor_user_id=ctx.user.id, actor_type="USER", action="DOCUMENT_ACCESSED", entity_type="Document", entity_id=document.id, summary="Viewed an authenticated invoice page.", details_json={"access": "page_preview", "page_number": page_number})
    db.commit()
    return StreamingResponse(iter([content]), media_type=media_type, headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/invoices")
def invoice_inbox(ctx: TenantContext = Depends(get_tenant_context), db: Session = Depends(get_db)):
    rows = db.execute(select(Document, InvoiceProcessingJob).outerjoin(
        InvoiceProcessingJob,
        (Document.id == InvoiceProcessingJob.document_id) & (Document.company_id == InvoiceProcessingJob.company_id),
    ).where(Document.company_id == ctx.company_id).order_by(
        Document.created_at.desc(), InvoiceProcessingJob.created_at.desc(),
    )).all()
    latest: dict[str, tuple[Document, InvoiceProcessingJob | None]] = {}
    for document, job in rows:
        latest.setdefault(document.id, (document, job))
    items = []
    for document, job in latest.values():
        fields = (job.extraction_json or {}) if job else {}
        val = lambda key: fields.get(key, {}).get("value")
        items.append({"document_id": document.id, "job_id": job.id if job else None, "filename": document.original_filename, "mime_type": document.mime_type, "page_count": document.page_count, "status": job.status if job else "UPLOADED", "invoice_number": val("invoice_number"), "supplier_name": val("supplier_name"), "invoice_date": val("invoice_date"), "grand_total": val("grand_total"), "currency": val("currency") or "INR", "uploaded_at": document.created_at})
    metrics = {status: sum(1 for item in items if item["status"] == status) for status in ("UPLOADED", "QUEUED", "PROCESSING", "NEEDS_REVIEW", "REVIEWED", "FAILED")}
    return {"items": items, "total": len(items), "metrics": metrics}
