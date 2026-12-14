"""Durable orchestration checkpoints over existing invoice/accounting services."""

from datetime import datetime, timezone
from datetime import timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.exceptions import ConflictError, NotFoundError
from app.models.accounting_workflow import AccountingWorkflow, AccountingWorkflowStep
from app.models.audit import AuditLog
from app.models.document import Document
from app.models.invoice import Invoice
from app.models.invoice_processing import InvoiceProcessingJob, ProcessingStatus
from app.models.voucher import Voucher
from app.services.audit_service import record_audit_event

TERMINAL = {"COMPLETED", "CANCELLED"}
ACTIVE = {"QUEUED", "PROCESSING", "NEEDS_REVIEW", "READY_FOR_VOUCHER", "VOUCHER_DRAFTED", "APPROVED", "FAILED"}
TRANSITIONS = {
    "QUEUED": {"PROCESSING", "NEEDS_REVIEW", "FAILED", "CANCELLED"},
    "PROCESSING": {"PROCESSING", "NEEDS_REVIEW", "READY_FOR_VOUCHER", "VOUCHER_DRAFTED", "APPROVED", "COMPLETED", "FAILED", "CANCELLED"},
    "NEEDS_REVIEW": {"PROCESSING", "NEEDS_REVIEW", "READY_FOR_VOUCHER", "VOUCHER_DRAFTED", "APPROVED", "FAILED", "CANCELLED"},
    "READY_FOR_VOUCHER": {"PROCESSING", "NEEDS_REVIEW", "READY_FOR_VOUCHER", "VOUCHER_DRAFTED", "APPROVED", "CANCELLED"},
    "VOUCHER_DRAFTED": {"NEEDS_REVIEW", "VOUCHER_DRAFTED", "APPROVED", "COMPLETED", "CANCELLED"},
    "APPROVED": {"COMPLETED"},
    "FAILED": {"PROCESSING", "NEEDS_REVIEW", "FAILED", "CANCELLED"},
    "COMPLETED": set(),
    "CANCELLED": set(),
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def get_workflow(db: Session, company_id: str, workflow_id: str, *, lock: bool = False) -> AccountingWorkflow:
    query = select(AccountingWorkflow).options(selectinload(AccountingWorkflow.steps)).where(
        AccountingWorkflow.company_id == company_id, AccountingWorkflow.id == workflow_id,
    )
    if lock:
        query = query.with_for_update()
    row = db.execute(query).scalar_one_or_none()
    if row is None:
        raise NotFoundError("Accounting workflow not found.")
    return row


def _step(db: Session, workflow: AccountingWorkflow, key: str, name: str, status: str, *,
          inputs: dict[str, Any] | None = None, outputs: dict[str, Any] | None = None,
          explanation: str = "", human: bool = False) -> AccountingWorkflowStep:
    previous = db.execute(select(AccountingWorkflowStep).where(
        AccountingWorkflowStep.company_id == workflow.company_id,
        AccountingWorkflowStep.workflow_id == workflow.id,
        AccountingWorkflowStep.step_key == key,
    ).order_by(AccountingWorkflowStep.attempt_number.desc()).limit(1)).scalar_one_or_none()
    if previous and previous.status == status and previous.output_references == (outputs or {}) and previous.explanation == explanation:
        return previous
    attempt = (previous.attempt_number + 1) if previous else 1
    row = AccountingWorkflowStep(company_id=workflow.company_id, workflow_id=workflow.id,
        step_key=key, step_name=name, status=status, attempt_number=attempt,
        input_references=inputs or {}, output_references=outputs or {}, explanation=explanation,
        requires_human=human, created_at=_now(), finished_at=_now() if status != "STARTED" else None)
    workflow.steps.append(row)
    db.add(row)
    db.flush()
    record_audit_event(db, company_id=workflow.company_id, actor_user_id=None, actor_type="SYSTEM",
        action="ACCOUNTING_WORKFLOW_STEP_RECORDED", entity_type="AccountingWorkflowStep", entity_id=row.id,
        invoice_id=workflow.invoice_id, summary=f"Workflow step {key} recorded as {status}.",
        details_json={"workflow_id": workflow.id, "step_key": key, "status": status,
                      "attempt_number": attempt, "requires_human": human})
    return row


def create_for_document(db: Session, *, company_id: str, document_id: str, user_id: str) -> AccountingWorkflow:
    document = db.execute(select(Document).where(Document.company_id == company_id, Document.id == document_id)).scalar_one_or_none()
    if document is None:
        raise NotFoundError("Uploaded document not found.")
    existing = db.execute(select(AccountingWorkflow).where(
        AccountingWorkflow.company_id == company_id, AccountingWorkflow.document_id == document_id,
    )).scalar_one_or_none()
    if existing:
        return existing
    row = AccountingWorkflow(company_id=company_id, document_id=document_id, initiated_by_user_id=user_id)
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
    except IntegrityError:
        winner = db.execute(select(AccountingWorkflow).where(
            AccountingWorkflow.company_id == company_id, AccountingWorkflow.document_id == document_id,
        )).scalar_one_or_none()
        if winner is not None:
            return winner
        raise
    _step(db, row, "DOCUMENT_READINESS", "Document uploaded and validated", "COMPLETED",
          outputs={"document_id": document_id}, explanation="Document was stored and passed upload validation.")
    record_audit_event(db, company_id=company_id, actor_user_id=user_id, actor_type="USER",
        action="ACCOUNTING_WORKFLOW_CREATED", entity_type="AccountingWorkflow", entity_id=row.id,
        summary="Started an invoice accounting workflow.", details_json={"document_id": document_id})
    return row


def _set_state(db: Session, row: AccountingWorkflow, status: str, step: str, *, actor_id: str | None = None,
               message: str | None = None, error_category: str | None = None) -> None:
    if row.status in TERMINAL and row.status != status:
        raise ConflictError("A completed or cancelled workflow cannot be resumed.")
    old = row.status
    if status != old and status not in TRANSITIONS.get(old, set()):
        raise ConflictError(f"Workflow cannot transition from {old} to {status}.")
    if old == status and row.current_step == step and row.safe_error_message == message and row.error_category == error_category:
        return
    row.status, row.current_step, row.updated_at = status, step, _now()
    row.safe_error_message, row.error_category = message, error_category
    row.attempt_count += 1
    if status == "COMPLETED":
        row.completed_at = _now()
    record_audit_event(db, company_id=row.company_id, actor_user_id=actor_id,
        actor_type="USER" if actor_id else "SYSTEM", action="ACCOUNTING_WORKFLOW_STATE_CHANGED",
        entity_type="AccountingWorkflow", entity_id=row.id, invoice_id=row.invoice_id,
        summary=f"Workflow state changed from {old} to {status}.",
        details_json={"from": old, "to": status, "current_step": step, "reason": message})


def advance_workflow(db: Session, *, company_id: str, workflow_id: str, actor_id: str | None = None) -> AccountingWorkflow:
    """Reconcile current domain records into safe workflow checkpoints; human gates remain authoritative."""
    row = get_workflow(db, company_id, workflow_id, lock=True)
    if row.status in TERMINAL:
        return row
    now = _now()
    updated_at = row.updated_at.replace(tzinfo=timezone.utc) if row.updated_at.tzinfo is None else row.updated_at
    if row.status == "PROCESSING" and row.current_step not in {"EXTRACTION"} and now - updated_at < timedelta(minutes=5):
        return row
    document = db.execute(select(Document).where(Document.company_id == company_id, Document.id == row.document_id)).scalar_one_or_none()
    if document is None:
        _step(db, row, "DOCUMENT_READINESS", "Document readiness", "FAILED", explanation="Source document is unavailable.")
        _set_state(db, row, "FAILED", "DOCUMENT_READINESS", actor_id=actor_id, message="Source document is unavailable.", error_category="MISSING_SOURCE")
        db.commit(); return row
    job = db.execute(select(InvoiceProcessingJob).where(
        InvoiceProcessingJob.company_id == company_id, InvoiceProcessingJob.document_id == document.id,
    ).order_by(InvoiceProcessingJob.created_at.desc()).limit(1)).scalar_one_or_none()
    if job is None or job.status in {ProcessingStatus.QUEUED.value, ProcessingStatus.PROCESSING.value}:
        _set_state(db, row, "PROCESSING" if job else "QUEUED", "EXTRACTION",
                   message="Waiting for the existing invoice extraction job." if job else "Start invoice extraction from the invoice inbox.")
        _step(db, row, "EXTRACTION", "Invoice extraction", "STARTED" if job else "SKIPPED",
              inputs={"document_id": document.id}, explanation="Waiting for the existing invoice extraction job." if job else "Start extraction from the invoice inbox.")
        db.commit(); return row
    if job.status == ProcessingStatus.FAILED.value:
        _step(db, row, "EXTRACTION", "Invoice extraction", "FAILED", inputs={"processing_job_id": job.id},
              explanation="Invoice extraction failed. Retry using the existing invoice processing action.")
        _set_state(db, row, "FAILED", "EXTRACTION", actor_id=actor_id,
                   message="Invoice extraction failed; retry through invoice processing.", error_category=job.error_code or "EXTRACTION_FAILED")
        db.commit(); return row
    if job.status != ProcessingStatus.REVIEWED.value:
        _step(db, row, "EXTRACTION", "Invoice extraction", "COMPLETED",
              inputs={"document_id": document.id},
              outputs={"processing_job_id": job.id, "engine": job.engine_name,
                       "validation_issue_count": len(job.validation_json or [])},
              explanation="Extraction completed; the result and supporting evidence are awaiting human verification.")
        _step(db, row, "EXTRACTION_REVIEW", "Review extracted invoice and evidence", "NEEDS_REVIEW",
              inputs={"processing_job_id": job.id}, explanation="Extraction is ready; a human must verify fields and evidence.", human=True)
        row.invoice_id = None
        _set_state(db, row, "NEEDS_REVIEW", "EXTRACTION_REVIEW", actor_id=actor_id,
                   message="Human review of extracted fields and supporting evidence is required.")
        db.commit(); return row

    invoice = db.execute(select(Invoice).where(Invoice.company_id == company_id, Invoice.document_id == document.id)).scalar_one_or_none()
    if invoice is None:
        _set_state(db, row, "FAILED", "INVOICE_LINK", actor_id=actor_id, message="Reviewed invoice record is unavailable.", error_category="MISSING_INVOICE")
        db.commit(); return row
    row.invoice_id = invoice.id
    _step(db, row, "EXTRACTION_REVIEW", "Review extracted invoice and evidence", "COMPLETED",
          inputs={"processing_job_id": job.id}, outputs={"invoice_id": invoice.id}, explanation="A company user completed invoice review.")

    from app.services.accounting_intelligence import get_accounting_proposal
    proposal = get_accounting_proposal(db, company_id, invoice.id)
    vendor = proposal.get("vendor_match", {})
    existing_voucher = db.execute(select(Voucher).where(Voucher.company_id == company_id, Voucher.invoice_id == invoice.id)).scalar_one_or_none()
    vendor_resolved = vendor.get("status") == "EXACT" or bool(existing_voucher and existing_voucher.vendor_id)
    if vendor_resolved:
        _step(db, row, "VENDOR_MATCH", "Identify vendor", "COMPLETED", outputs={"vendor_id": vendor.get("vendor_id")}, explanation="Existing deterministic vendor match is exact.")
    else:
        _step(db, row, "VENDOR_MATCH", "Identify vendor", "NEEDS_REVIEW", outputs={"status": vendor.get("status")}, explanation="Vendor match is uncertain; resolve it in accounting review.", human=True)
        _set_state(db, row, "NEEDS_REVIEW", "VENDOR_MATCH", actor_id=actor_id, message="Vendor match needs human review.")
        db.commit(); return row

    prior_scan_step = db.execute(select(AccountingWorkflowStep).where(
        AccountingWorkflowStep.company_id == company_id, AccountingWorkflowStep.workflow_id == row.id,
        AccountingWorkflowStep.step_key == "FINANCIAL_SCAN", AccountingWorkflowStep.status == "COMPLETED",
    ).order_by(AccountingWorkflowStep.attempt_number.desc()).limit(1)).scalar_one_or_none()
    if prior_scan_step:
        scan_id = prior_scan_step.output_references.get("scan_id")
    else:
        try:
            from app.services.financial_intelligence import run_scan
            scan_result = run_scan(db, company_id=company_id, user_id=actor_id or row.initiated_by_user_id)
            scan_id = scan_result["id"]
            if scan_result["status"] != "COMPLETED":
                _step(db, row, "FINANCIAL_SCAN", "Run existing financial intelligence checks", "FAILED",
                      inputs={"invoice_id": invoice.id}, outputs={"scan_id": scan_id, "status": scan_result["status"]},
                      explanation="One or more deterministic financial intelligence checks failed; voucher drafting is paused.")
                _set_state(db, row, "FAILED", "FINANCIAL_SCAN", actor_id=actor_id,
                           message="Financial intelligence checks were incomplete. Review the scan before retrying.",
                           error_category="CHECKS_INCOMPLETE")
                db.commit(); return row
            _step(db, row, "FINANCIAL_SCAN", "Run existing financial intelligence checks", "COMPLETED",
                  inputs={"invoice_id": invoice.id}, outputs={"scan_id": scan_id, "status": scan_result["status"]},
                  explanation="Ran the existing deterministic company financial intelligence scan once for this workflow.")
            db.commit()
        except Exception as exc:
            db.rollback()
            row = get_workflow(db, company_id, workflow_id, lock=True)
            _step(db, row, "FINANCIAL_SCAN", "Run existing financial intelligence checks", "FAILED",
                  inputs={"invoice_id": invoice.id}, explanation="Financial checks could not complete; no voucher will be drafted.")
            _set_state(db, row, "FAILED", "FINANCIAL_SCAN", actor_id=actor_id,
                       message="Financial intelligence checks failed safely.", error_category=type(exc).__name__[:64])
            db.commit(); return row

    from app.models.financial_intelligence import ExceptionFinding
    open_findings = db.execute(select(ExceptionFinding).where(
        ExceptionFinding.company_id == company_id,
        ExceptionFinding.status.in_(["OPEN", "INVESTIGATING"]),
    )).scalars().all()
    invoice_findings = [finding for finding in open_findings if any(
        ref.get("source_type") == "Invoice" and ref.get("source_id") == invoice.id
        for ref in (finding.related_records_json or []) if isinstance(ref, dict)
    )]
    duplicate_findings = [finding for finding in invoice_findings
                          if finding.rule_id == "invoice.duplicate_identity_candidate"]
    _step(db, row, "DUPLICATE_CHECK", "Check for possible duplicate invoices",
          "NEEDS_REVIEW" if duplicate_findings else ("COMPLETED" if invoice_findings else "SKIPPED"),
          outputs={"finding_ids": [finding.id for finding in duplicate_findings]},
          explanation="Existing financial intelligence identified a possible duplicate; review its linked records." if duplicate_findings else "Existing invoice findings were checked. No prior finding linked to this invoice was found; no new broad scan was triggered.",
          human=bool(duplicate_findings))
    if duplicate_findings:
        _set_state(db, row, "NEEDS_REVIEW", "DUPLICATE_CHECK", actor_id=actor_id, message="Review the possible duplicate invoice finding.")
        db.commit(); return row

    _set_state(db, row, "PROCESSING", "CLASSIFICATION", actor_id=actor_id,
               message="Running the existing evidence-grounded classification service.")
    _step(db, row, "CLASSIFICATION", "Recommend and review accounting classification", "STARTED",
          inputs={"invoice_id": invoice.id}, explanation="Starting the existing evidence-grounded classification service.")
    db.commit()
    from app.models.account_classification import InvoiceLineClassification
    from app.models.invoice import InvoiceLineItem
    from app.services.accounting_classification import _classification_output, classify_invoice_lines
    line_ids = db.execute(select(InvoiceLineItem.id).where(
        InvoiceLineItem.company_id == company_id, InvoiceLineItem.invoice_id == invoice.id,
    )).scalars().all()
    existing_line_ids = set(db.execute(select(InvoiceLineClassification.invoice_line_id).where(
        InvoiceLineClassification.company_id == company_id,
        InvoiceLineClassification.invoice_line_id.in_(line_ids),
    )).scalars().all()) if line_ids else set()
    try:
        classifications = (_classification_output(db, company_id, line_ids)
                           if set(line_ids) == existing_line_ids
                           else classify_invoice_lines(db, company_id=company_id, invoice_id=invoice.id))
    except Exception as exc:
        db.rollback()
        row = get_workflow(db, company_id, workflow_id, lock=True)
        _step(db, row, "CLASSIFICATION", "Recommend and review accounting classification", "FAILED",
              inputs={"invoice_id": invoice.id}, explanation="Classification could not complete; retry after checking invoice readiness.")
        _set_state(db, row, "FAILED", "CLASSIFICATION", actor_id=actor_id,
                   message="Classification could not complete safely.", error_category=type(exc).__name__[:64])
        db.commit(); return row
    unresolved = [item for item in classifications if item.get("status") not in {"ACCEPTED", "MANUAL_OVERRIDE"}]
    _step(db, row, "CLASSIFICATION", "Recommend and review accounting classification", "NEEDS_REVIEW" if unresolved else "COMPLETED",
          outputs={"classification_count": len(classifications), "unresolved_count": len(unresolved),
                   "sources": {source: sum(1 for item in classifications if item.get("source") == source)
                               for source in sorted({item.get("source") for item in classifications if item.get("source")})}},
          explanation="Line recommendations use the existing classifier; each usable recommendation requires human acceptance or override." if unresolved else "All line classifications have human decisions.", human=bool(unresolved))
    if unresolved:
        _set_state(db, row, "NEEDS_REVIEW", "CLASSIFICATION", actor_id=actor_id, message="Review invoice line account classifications.")
        db.commit(); return row

    from app.models.gst_reconciliation import GstReconciliation
    gst_rows = db.execute(select(GstReconciliation).where(
        GstReconciliation.company_id == company_id, GstReconciliation.invoice_id == invoice.id,
    )).scalars().all()
    gst_needs_review = any(item.decision_status == "PENDING" or item.itc_eligibility == "PENDING_REVIEW" for item in gst_rows)
    _step(db, row, "GST_CHECK", "Check invoice GST and reconciliation", "NEEDS_REVIEW" if gst_needs_review else ("COMPLETED" if gst_rows else "SKIPPED"),
          outputs={"invoice_id": invoice.id, "reconciliation_ids": [item.id for item in gst_rows], "match_statuses": [item.match_status for item in gst_rows]},
          explanation=("Existing GST reconciliation has a pending human match decision. ITC remains a separate human decision." if gst_needs_review else "Existing GST reconciliation records were inspected; invoice tax values were not changed." if gst_rows else "No GSTR-2B reconciliation exists for this invoice. Run the existing GST reconciliation workflow when return data applies; absence is not treated as purchase rejection."), human=gst_needs_review)
    if gst_needs_review:
        _set_state(db, row, "NEEDS_REVIEW", "GST_CHECK", actor_id=actor_id, message="Review the pending GST reconciliation decision.")
        db.commit(); return row
    critical_findings = [finding for finding in invoice_findings if finding.severity == "CRITICAL"]
    _step(db, row, "FINANCIAL_CHECKS", "Check financial intelligence findings",
          "NEEDS_REVIEW" if critical_findings else ("COMPLETED" if invoice_findings else "SKIPPED"),
          outputs={"scan_id": scan_id, "finding_ids": [finding.id for finding in invoice_findings]},
          explanation="An unresolved critical financial intelligence finding requires review." if critical_findings else "Existing invoice-linked financial intelligence findings were inspected." if invoice_findings else "No current invoice-linked findings were available; the workflow does not launch a broad financial scan automatically.", human=bool(critical_findings))
    if critical_findings:
        _set_state(db, row, "NEEDS_REVIEW", "FINANCIAL_CHECKS", actor_id=actor_id, message="Review critical financial intelligence findings before voucher drafting.")
        db.commit(); return row
    if existing_voucher:
        row.current_step = "VOUCHER_APPROVAL"
        _step(db, row, "DRAFT_VOUCHER", "Generate draft voucher", "COMPLETED", outputs={"voucher_id": existing_voucher.id}, explanation="Linked the existing idempotent voucher draft.")
        if existing_voucher.status == "APPROVED":
            _step(db, row, "HUMAN_APPROVAL", "Human voucher approval", "COMPLETED", outputs={"voucher_id": existing_voucher.id}, explanation="Voucher was approved by an authorized reviewer; no journal posting is implied.")
            _set_state(db, row, "APPROVED", "HUMAN_APPROVAL", actor_id=actor_id,
                       message="Authorized human approved the draft voucher. No journal entry was posted.")
            _set_state(db, row, "COMPLETED", "OUTCOME", actor_id=actor_id, message="Voucher approved. No journal entry was posted by this workflow.")
        else:
            _set_state(db, row, "VOUCHER_DRAFTED", "VOUCHER_APPROVAL", actor_id=actor_id, message="Draft voucher awaits authorized human review.")
    else:
        _step(db, row, "DRAFT_VOUCHER", "Generate draft voucher", "NEEDS_REVIEW", outputs={},
              explanation="Create a draft in Accounting Review after confirming vendor, account mappings, and GST treatment.", human=True)
        _set_state(db, row, "READY_FOR_VOUCHER", "DRAFT_VOUCHER", actor_id=actor_id,
                   message="Accounting inputs and human classification decisions are required before drafting a voucher.")
    db.commit()
    return row


def workflow_out(row: AccountingWorkflow, db: Session | None = None) -> dict[str, Any]:
    invoice = db.execute(select(Invoice).where(Invoice.company_id == row.company_id, Invoice.id == row.invoice_id)).scalar_one_or_none() if db and row.invoice_id else None
    document = db.execute(select(Document).where(Document.company_id == row.company_id, Document.id == row.document_id)).scalar_one_or_none() if db else None
    voucher_id = next((step.output_references.get("voucher_id") for step in reversed(row.steps)
                       if step.step_key == "DRAFT_VOUCHER" and step.output_references.get("voucher_id")), None)
    audit_history = []
    if db:
        entity_ids = [row.id, *(step.id for step in row.steps)]
        audit_filter = [AuditLog.entity_id.in_(entity_ids)]
        if row.invoice_id:
            audit_filter.append(AuditLog.invoice_id == row.invoice_id)
        logs = db.execute(select(AuditLog).where(AuditLog.company_id == row.company_id,
            or_(*audit_filter)).order_by(AuditLog.created_at, AuditLog.id)).scalars().all()
        audit_history = [{"id": log.id, "actor_user_id": log.actor_user_id, "actor_type": log.actor_type,
            "action": log.action, "summary": log.summary,
            "decision_context": {key: log.details_json[key] for key in ("decision", "reason", "comments", "action")
                                 if key in (log.details_json or {})},
            "created_at": log.created_at.isoformat()}
            for log in logs]
    return {"id": row.id, "company_id": row.company_id, "document_id": row.document_id,
        "original_filename": document.original_filename if document else None,
        "invoice_number": invoice.invoice_number if invoice else None,
        "vendor_name": invoice.vendor_name_extracted if invoice else None,
        "voucher_id": voucher_id,
        "invoice_id": row.invoice_id, "status": row.status, "current_step": row.current_step,
        "attempt_count": row.attempt_count, "workflow_version": row.workflow_version,
        "correlation_id": row.correlation_id, "error_category": row.error_category,
        "message": row.safe_error_message, "started_at": row.started_at.isoformat(),
        "updated_at": row.updated_at.isoformat(), "completed_at": row.completed_at.isoformat() if row.completed_at else None,
        "audit_history": audit_history,
        "steps": [{"id": step.id, "key": step.step_key, "name": step.step_name, "status": step.status,
            "attempt": step.attempt_number, "inputs": step.input_references, "outputs": step.output_references,
            "explanation": step.explanation, "error_category": step.error_category,
            "message": step.safe_error_message, "requires_human": step.requires_human,
            "created_at": step.created_at.isoformat(), "finished_at": step.finished_at.isoformat() if step.finished_at else None}
            for step in row.steps]}


def record_human_action(db: Session, *, company_id: str, invoice_id: str, actor_id: str, action: str) -> None:
    row = db.execute(select(AccountingWorkflow).where(AccountingWorkflow.company_id == company_id, AccountingWorkflow.invoice_id == invoice_id)).scalar_one_or_none()
    if row is None or row.status in TERMINAL:
        return
    _step(db, row, "HUMAN_DECISION", "Human accounting decision", "COMPLETED",
          outputs={"action": action, "invoice_id": invoice_id}, explanation="Recorded through the existing company-authorized business workflow.")
    db.commit()
    advance_workflow(db, company_id=company_id, workflow_id=row.id, actor_id=actor_id)


def advance_for_document(db: Session, *, company_id: str, document_id: str) -> None:
    row = db.execute(select(AccountingWorkflow).where(AccountingWorkflow.company_id == company_id,
                                                       AccountingWorkflow.document_id == document_id)).scalar_one_or_none()
    if row is not None and row.status not in TERMINAL:
        advance_workflow(db, company_id=company_id, workflow_id=row.id)
