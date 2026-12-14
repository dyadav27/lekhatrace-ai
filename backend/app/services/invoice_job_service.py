"""Background execution for tenant-scoped document extraction jobs."""

import logging

from sqlalchemy import select

from app.core.config import settings
from app.core.database import SessionLocal
from app.models.document import Document
from app.models.invoice import InvoiceExtraction
from app.models.invoice_processing import InvoiceProcessingJob, ProcessingStatus
from app.services.audit_service import record_audit_event
from app.services.document_storage import LocalDocumentStorage
from app.services.invoice_processing import deterministic_extract, extract_invoice_fields, extract_pages, render_ai_vision_pages

logger = logging.getLogger(__name__)


def recover_interrupted_jobs(db) -> int:
    """Mark jobs left queued or processing at restart as retryable failures."""
    jobs = db.execute(select(InvoiceProcessingJob).where(
        InvoiceProcessingJob.status.in_([ProcessingStatus.QUEUED.value, ProcessingStatus.PROCESSING.value]),
    )).scalars().all()
    for job in jobs:
        job.status = ProcessingStatus.FAILED.value
        job.error_code = "PROCESSING_INTERRUPTED"
        job.error_message = "Processing stopped when the application restarted. Retry this invoice to continue."
        document = db.execute(select(Document).where(
            Document.id == job.document_id,
            Document.company_id == job.company_id,
        )).scalar_one_or_none()
        if document is not None:
            document.ingestion_status = "FAILED"
        record_audit_event(
            db, company_id=job.company_id, actor_user_id=None, actor_type="SYSTEM",
            action="INVOICE_PROCESSING_INTERRUPTED", entity_type="InvoiceProcessingJob", entity_id=job.id,
            summary="Marked an interrupted invoice job failed and available for retry.",
            details_json={"processing_job_id": job.id, "error_code": "PROCESSING_INTERRUPTED"},
        )
    if jobs:
        db.commit()
    return len(jobs)


def run_processing_job(job_id: str, company_id: str) -> None:
    """Execute one persisted job in a fresh session; never log source text."""
    db = SessionLocal()
    try:
        job = db.execute(select(InvoiceProcessingJob).where(
            InvoiceProcessingJob.id == job_id,
            InvoiceProcessingJob.company_id == company_id,
        )).scalar_one_or_none()
        if job is None or job.status not in {ProcessingStatus.QUEUED.value, ProcessingStatus.PROCESSING.value}:
            return
        job.status = ProcessingStatus.PROCESSING.value
        db.commit()
        document = db.execute(select(Document).where(
            Document.id == job.document_id,
            Document.company_id == company_id,
        )).scalar_one()
        storage = LocalDocumentStorage()
        path = storage.resolve_key(document.storage_path, company_id=company_id)
        pages, engine = extract_pages(path, document.mime_type, settings.max_pdf_pages)
        page_images = None
        vision_fallback = False
        if settings.effective_ai_mode == "gemini" and settings.gemini_input_mode == "vision":
            try:
                page_images = render_ai_vision_pages(path, document.mime_type)
            except Exception as exc:
                logger.warning("Gemini vision input unavailable; deterministic extraction retained (%s)", type(exc).__name__)
                vision_fallback = True
        if vision_fallback:
            fields, validations = deterministic_extract(pages)
            validations.append({"code": "AI_VISION_INPUT_FALLBACK", "field": "extraction", "severity": "review",
                                "message": "Vision input could not be prepared; deterministic extraction was retained for human review."})
            fields["extraction_method"] = "deterministic-fallback"
            mode = "deterministic-fallback"
        else:
            fields, validations, mode = extract_invoice_fields(pages, page_images=page_images)
        job.pages_json = pages
        job.extraction_json = fields
        job.validation_json = validations
        job.engine_name = f"{engine};{mode}"
        job.status = ProcessingStatus.NEEDS_REVIEW.value
        document.ingestion_status = "EXTRACTED"
        extraction = InvoiceExtraction(
            company_id=company_id,
            document_id=document.id,
            provider_name=mode,
            model_name=settings.gemini_model if mode.startswith("gemini-") else None,
            prompt_version="invoice-fields-v2" if mode.startswith("gemini-") else None,
            raw_structured_json=fields,
            confidence_score=fields.get("overall_confidence", "0"),
            validation_passed=not validations,
            validation_errors=validations,
        )
        db.add(extraction)
        db.flush()
        record_audit_event(
            db, company_id=company_id, actor_user_id=None, actor_type="SYSTEM",
            action="INVOICE_EXTRACTION_COMPLETED", entity_type="InvoiceProcessingJob", entity_id=job.id,
            summary="Invoice text extraction completed and requires human review.",
            details_json={"processing_job_id": job.id, "document_id": document.id, "engine": job.engine_name, "validation_issue_count": len(validations)},
        )
        db.commit()
        try:
            from app.services.accounting_workflows import advance_for_document
            advance_for_document(db, company_id=company_id, document_id=document.id)
        except Exception as workflow_exc:
            db.rollback()
            logger.warning("Accounting workflow checkpoint failed (%s)", type(workflow_exc).__name__)
    except Exception as exc:
        db.rollback()
        logger.warning("Invoice processing job failed (%s)", type(exc).__name__)
        job = db.execute(select(InvoiceProcessingJob).where(
            InvoiceProcessingJob.id == job_id,
            InvoiceProcessingJob.company_id == company_id,
        )).scalar_one_or_none()
        if job is not None:
            from app.core.exceptions import DomainError
            job.status = ProcessingStatus.FAILED.value
            job.error_code = exc.code if isinstance(exc, DomainError) else "PROCESSING_FAILED"
            job.error_message = exc.message if isinstance(exc, DomainError) else "Invoice processing failed. Check the file and processing configuration, then retry."
            document = db.execute(select(Document).where(
                Document.id == job.document_id,
                Document.company_id == company_id,
            )).scalar_one_or_none()
            if document is not None:
                document.ingestion_status = "FAILED"
            record_audit_event(
                db, company_id=company_id, actor_user_id=None, actor_type="SYSTEM",
                action="INVOICE_PROCESSING_FAILED", entity_type="InvoiceProcessingJob", entity_id=job.id,
                summary="Invoice processing failed; no extraction was marked successful.",
                details_json={"processing_job_id": job.id, "error_code": job.error_code},
            )
            db.commit()
            try:
                from app.services.accounting_workflows import advance_for_document
                advance_for_document(db, company_id=company_id, document_id=job.document_id)
            except Exception as workflow_exc:
                db.rollback()
                logger.warning("Accounting workflow failure checkpoint failed (%s)", type(workflow_exc).__name__)
    finally:
        db.close()
