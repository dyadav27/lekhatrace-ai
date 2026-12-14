"""Deterministic monitoring, durable event processing, and operational work items."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import threading
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError, NotFoundError
from app.models.accounting_workflow import AccountingWorkflow
from app.models.agent_orchestration import AgentTask
from app.models.banking import BankTransaction
from app.models.company import Company
from app.models.document import Document
from app.models.financial_intelligence import ExceptionFinding
from app.models.gst_reconciliation import GstReconciliation
from app.models.gst_returns import GstReturnPreparation
from app.models.invoice import Invoice
from app.models.invoice import Invoice, InvoiceLineItem
from app.models.invoice_processing import InvoiceProcessingJob
from app.models.inventory import InventoryItem, StockMovement
from app.models.journal import JournalEntry
from app.models.membership import CompanyMembership
from app.models.operations import (OperationalEvent, OperationalNotification, OperationalWorkerRun,
                                   OperationalWorkItem, OperationalWorkItemHistory)
from app.models.voucher import Voucher
from app.services.audit_service import record_audit_event

_SQLITE_CLAIM_LOCK = threading.Lock()
LEASE_SECONDS = 90
MAX_EVENT_ATTEMPTS = 5
WORK_TYPES = {
    "INVOICE_REVIEW_REQUIRED": ("INVOICE_REVIEW", "Invoice requires review"),
    "VENDOR_MATCH_REQUIRED": ("VENDOR_REVIEW", "Vendor match requires review"),
    "CLASSIFICATION_REVIEW_REQUIRED": ("ACCOUNT_CLASSIFICATION_REVIEW", "Account classification requires review"),
    "VOUCHER_APPROVAL_REQUIRED": ("VOUCHER_APPROVAL", "Voucher awaits approval"),
    "BANK_RECONCILIATION_REQUIRED": ("BANK_RECONCILIATION", "Bank transaction requires investigation"),
    "GST_RECONCILIATION_EXCEPTION": ("GST_RECONCILIATION", "GST reconciliation requires review"),
    "GST_REVIEW_REQUIRED": ("GST_RETURN_REVIEW", "GST return preparation requires review"),
    "GST_PREPARATION_STALE": ("GST_RETURN_REVIEW", "GST preparation may be stale"),
    "FINANCIAL_FINDING_CREATED": ("FINANCIAL_EXCEPTION", "Financial finding requires investigation"),
    "AGENT_TASK_FAILED": ("AGENT_FAILURE", "Agent task failed"),
    "WORKFLOW_STALLED": ("STALE_WORKFLOW", "Accounting workflow appears stalled"),
    "INVENTORY_LOW_STOCK": ("INVENTORY_REVIEW", "Inventory item is below reorder level"),
}
EVENT_SOURCE_MODELS = {
    "INVOICE_UPLOADED": ("Document", Document),
    "INVOICE_REVIEW_REQUIRED": ("InvoiceProcessingJob", InvoiceProcessingJob),
    "VENDOR_MATCH_REQUIRED": ("Invoice", Invoice),
    "CLASSIFICATION_REVIEW_REQUIRED": ("Invoice", Invoice),
    "VOUCHER_APPROVAL_REQUIRED": ("Voucher", Voucher),
    "BANK_RECONCILIATION_REQUIRED": ("BankTransaction", BankTransaction),
    "GST_RECONCILIATION_EXCEPTION": ("GstReconciliation", GstReconciliation),
    "GST_REVIEW_REQUIRED": ("GstReturnPreparation", GstReturnPreparation),
    "GST_PREPARATION_STALE": ("GstReturnPreparation", GstReturnPreparation),
    "FINANCIAL_FINDING_CREATED": ("ExceptionFinding", ExceptionFinding),
    "AGENT_TASK_FAILED": ("AgentTask", AgentTask),
    "WORKFLOW_STALLED": ("AccountingWorkflow", AccountingWorkflow),
    "INVENTORY_LOW_STOCK": ("InventoryItem", InventoryItem),
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stable(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str, separators=(",", ":")).encode()).hexdigest()


def _age_days(value: datetime | None) -> int:
    if value is None:
        return 0
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return max(0, (_now() - value).days)


def enqueue_event(db: Session, *, company_id: str, event_type: str, source_module: str,
                  source_record_id: str, metadata: dict[str, Any] | None = None,
                  idempotency_key: str | None = None) -> OperationalEvent:
    """Insert an event before processing; only internal fixed handlers may consume it."""
    if event_type != "INVOICE_UPLOADED" and event_type not in WORK_TYPES:
        raise ValueError("Unsupported operational event type.")
    safe = metadata or {}
    key = idempotency_key or f"{event_type}:{source_record_id}:{_stable(safe)[:20]}"
    existing = db.execute(select(OperationalEvent).where(OperationalEvent.company_id == company_id,
        OperationalEvent.idempotency_key == key)).scalar_one_or_none()
    if existing:
        return existing
    row = OperationalEvent(company_id=company_id, event_type=event_type, source_module=source_module,
        source_record_id=source_record_id, idempotency_key=key, schema_version=1,
        safe_metadata_json=safe, max_attempts=MAX_EVENT_ATTEMPTS, available_at=_now())
    try:
        with db.begin_nested():
            db.add(row); db.flush()
    except IntegrityError:
        return db.execute(select(OperationalEvent).where(OperationalEvent.company_id == company_id,
            OperationalEvent.idempotency_key == key)).scalar_one()
    return row


def _priority(work_type: str, metadata: dict[str, Any], age_days: int) -> tuple[str, str]:
    severity = str(metadata.get("severity", "")).upper()
    if severity == "CRITICAL":
        return "CRITICAL", "Existing financial finding is explicitly marked critical."
    if work_type == "STALE_WORKFLOW" and age_days >= 1:
        return "HIGH", "Workflow has remained processing beyond the monitored stall threshold."
    if work_type in {"AGENT_FAILURE", "VOUCHER_APPROVAL"}:
        return "HIGH", "This item blocks an existing accounting workflow or approval."
    if work_type in {"FINANCIAL_EXCEPTION", "GST_RECONCILIATION"} and severity == "HIGH":
        return "HIGH", "Existing source record is explicitly marked high severity."
    if age_days >= 14:
        return "HIGH", "Unresolved work has aged at least fourteen days."
    if age_days >= 7:
        return "MEDIUM", "Unresolved work has aged at least seven days."
    if metadata.get("evidence_incomplete") is True:
        return "MEDIUM", "Source evidence is incomplete and requires a human check."
    return "LOW", "No deterministic severity or blockage rule raises this item above low priority."


def _notify(db: Session, item: OperationalWorkItem) -> None:
    if item.priority not in {"CRITICAL", "HIGH"} or item.status in {"RESOLVED", "DISMISSED"}:
        return
    members = db.execute(select(CompanyMembership.user_id).where(
        CompanyMembership.company_id == item.company_id,
        CompanyMembership.role.in_(["OWNER", "ACCOUNTANT", "CA_REVIEWER"]))
        .order_by(CompanyMembership.user_id).limit(100)).scalars().all()
    for user_id in members:
        key = f"{item.id}:{user_id}:{item.priority}"
        exists = db.execute(select(OperationalNotification.id).where(
            OperationalNotification.company_id == item.company_id,
            OperationalNotification.idempotency_key == key)).scalar_one_or_none()
        if not exists:
            db.add(OperationalNotification(company_id=item.company_id, user_id=user_id,
                work_item_id=item.id, notification_type=item.work_type, title=item.title,
                idempotency_key=key, navigation_path=f"/app/workflows?work_item={item.id}"))


def _upsert_work_item(db: Session, event: OperationalEvent) -> OperationalWorkItem:
    descriptor = WORK_TYPES.get(event.event_type)
    if descriptor is None:
        raise ValueError("No registered work-item handler for event.")
    work_type, default_title = descriptor
    metadata = event.safe_metadata_json or {}
    base_key = f"{work_type}:{event.source_module}:{event.source_record_id}"
    row = db.execute(select(OperationalWorkItem).where(OperationalWorkItem.company_id == event.company_id,
        OperationalWorkItem.idempotency_key == base_key).with_for_update()).scalar_one_or_none()
    fingerprint_metadata = {k: v for k, v in metadata.items() if k not in {"age_days", "age_band"}}
    fingerprint = _stable({"event_type": event.event_type, "metadata": fingerprint_metadata})
    age_days = int(metadata.get("age_days", _age_days(event.created_at)))
    priority, reason = _priority(work_type, metadata, age_days)
    source_changed = row is None or row.source_fingerprint != fingerprint
    priority_changed = row is not None and row.priority != priority and not row.priority_is_manual
    if row is None:
        row = OperationalWorkItem(company_id=event.company_id, work_type=work_type,
            title=str(metadata.get("title") or default_title)[:240],
            explanation=str(metadata.get("explanation") or "Review the linked source record in its existing workspace.")[:1000],
            source_references_json=[{"source_type": event.source_module, "source_id": event.source_record_id}],
            workflow_id=metadata.get("workflow_id"), source_fingerprint=fingerprint,
            idempotency_key=base_key, priority=priority, priority_reason=reason, status="OPEN")
        db.add(row); db.flush()
        db.add(OperationalWorkItemHistory(company_id=event.company_id, work_item_id=row.id,
            actor_user_id=None, action="CREATED",
            details_json={"source_event_id": event.id, "priority": priority,
                          "priority_reason": reason}))
    elif source_changed:
        row.source_fingerprint = fingerprint
        row.priority_is_manual = False
        row.title = str(metadata.get("title") or default_title)[:240]
        row.explanation = str(metadata.get("explanation") or "Review the linked source record in its existing workspace.")[:1000]
        row.source_references_json = [{"source_type": event.source_module, "source_id": event.source_record_id}]
        row.workflow_id = metadata.get("workflow_id")
        row.priority, row.priority_reason = priority, reason
        row.updated_at = _now()
        if row.status in {"RESOLVED", "DISMISSED"}:
            row.status, row.resolution_details = "OPEN", None
        db.add(OperationalWorkItemHistory(company_id=event.company_id, work_item_id=row.id,
            actor_user_id=None, action="SOURCE_CHANGED",
            details_json={"fingerprint": fingerprint, "status": row.status}))
    elif priority_changed and row.status not in {"RESOLVED", "DISMISSED"}:
        row.priority, row.priority_reason, row.updated_at = priority, reason, _now()
        db.add(OperationalWorkItemHistory(company_id=event.company_id, work_item_id=row.id,
            actor_user_id=None, action="PRIORITY_RECALCULATED",
            details_json={"priority": priority, "priority_reason": reason}))
    _notify(db, row)
    return row


def _record_dead_letter(db: Session, event: OperationalEvent) -> None:
    key = f"DEAD_EVENT:{event.id}"
    if db.execute(select(OperationalWorkItem.id).where(OperationalWorkItem.company_id == event.company_id,
            OperationalWorkItem.idempotency_key == key)).scalar_one_or_none():
        return
    item = OperationalWorkItem(company_id=event.company_id, work_type="AGENT_FAILURE",
        title="Operational event requires investigation",
        explanation="A supported operational event reached its retry limit and needs an authorized reviewer.",
        source_references_json=[{"source_type": "OperationalEvent", "source_id": event.id}],
        source_fingerprint=_stable({"event_id": event.id, "category": event.last_error_category}),
        idempotency_key=key, priority="HIGH", priority_reason="Operational event exhausted its bounded retry policy.", status="OPEN")
    db.add(item); db.flush()
    db.add(OperationalWorkItemHistory(company_id=event.company_id, work_item_id=item.id,
        actor_user_id=None, action="CREATED", details_json={"source_event_id": event.id,
            "event_type": event.event_type, "error_category": event.last_error_category}))
    _notify(db, item)


def _process_one(db: Session, event: OperationalEvent) -> None:
    expected = EVENT_SOURCE_MODELS.get(event.event_type)
    if expected is None or expected[0] != event.source_module:
        raise ValueError("Unsupported event source for registered handler.")
    source = db.execute(select(expected[1].id).where(expected[1].company_id == event.company_id,
        expected[1].id == event.source_record_id)).scalar_one_or_none()
    if source is None:
        raise NotFoundError("Operational event source was not found in its company scope.")
    if event.event_type == "INVOICE_UPLOADED":
        document = db.execute(select(Document).where(Document.company_id == event.company_id,
            Document.id == event.source_record_id)).scalar_one_or_none()
        if document:
            from app.services.accounting_workflows import create_for_document
            create_for_document(db, company_id=event.company_id, document_id=document.id,
                user_id=document.uploaded_by_user_id)
        return
    _upsert_work_item(db, event)


def process_pending_events(db: Session, *, company_id: str, worker_id: str, batch_size: int = 25) -> int:
    """Claim bounded events with leases; PostgreSQL workers use SKIP LOCKED."""
    batch_size = max(1, min(batch_size, 100))
    guard = _SQLITE_CLAIM_LOCK if db.bind.dialect.name == "sqlite" else threading.Lock()
    with guard:
        now = _now()
        query = select(OperationalEvent).where(OperationalEvent.company_id == company_id,
            OperationalEvent.available_at <= now,
            or_(OperationalEvent.status.in_(["PENDING", "RETRY_PENDING"]),
                (OperationalEvent.status == "PROCESSING") & (OperationalEvent.lease_expires_at < now)))
        if db.bind.dialect.name == "postgresql":
            query = query.with_for_update(skip_locked=True)
        rows = db.execute(query.order_by(OperationalEvent.created_at, OperationalEvent.id).limit(batch_size)).scalars().all()
        for event in rows:
            event.status, event.lease_owner = "PROCESSING", worker_id
            event.lease_expires_at = now + timedelta(seconds=LEASE_SECONDS)
            event.attempt_count += 1
        db.commit()
    for event in rows:
        try:
            _process_one(db, event)
            current = db.execute(select(OperationalEvent).where(OperationalEvent.company_id == company_id,
                OperationalEvent.id == event.id).with_for_update()).scalar_one()
            lease_expires = current.lease_expires_at
            if lease_expires is not None and lease_expires.tzinfo is None:
                lease_expires = lease_expires.replace(tzinfo=timezone.utc)
            if current.lease_owner != worker_id or lease_expires is None or lease_expires <= _now():
                db.rollback()
                continue
            event = current
            event.status, event.completed_at = "COMPLETED", _now()
            event.lease_owner, event.lease_expires_at = None, None
            event.safe_last_error = event.last_error_category = None
            record_audit_event(db, company_id=company_id, actor_user_id=None, actor_type="SYSTEM",
                action="OPERATIONAL_EVENT_PROCESSED", entity_type="OperationalEvent", entity_id=event.id,
                summary=f"Processed operational event {event.event_type}.",
                details_json={"source_module": event.source_module, "source_record_id": event.source_record_id,
                              "attempt_count": event.attempt_count})
            db.commit()
        except Exception as exc:
            db.rollback()
            event = db.execute(select(OperationalEvent).where(OperationalEvent.company_id == company_id,
                OperationalEvent.id == event.id).with_for_update()).scalar_one()
            if event.lease_owner != worker_id:
                db.rollback()
                continue
            event.last_error_category = type(exc).__name__[:64]
            event.safe_last_error = "Event processing failed; retry is scheduled safely."
            event.lease_owner, event.lease_expires_at = None, None
            if event.attempt_count >= event.max_attempts:
                event.status = "DEAD"
                _record_dead_letter(db, event)
            else:
                event.status = "RETRY_PENDING"
                event.available_at = _now() + timedelta(seconds=min(3600, 2 ** event.attempt_count * 5))
            db.commit()
    return len(rows)


def _observe(db: Session, company_id: str, event_type: str, module: str, record_id: str,
             title: str, explanation: str, *, severity: str | None = None,
             workflow_id: str | None = None, evidence_incomplete: bool = False,
             source_version: str | None = None, age_days: int = 0) -> None:
    metadata = {"title": title, "explanation": explanation, "severity": severity,
        "workflow_id": workflow_id, "evidence_incomplete": evidence_incomplete,
        "source_version": source_version, "age_days": min(max(age_days, 0), 10000),
        "age_band": 0 if age_days < 7 else (1 if age_days < 14 else 2)}
    metadata = {k: v for k, v in metadata.items() if v is not None}
    enqueue_event(db, company_id=company_id, event_type=event_type, source_module=module,
        source_record_id=record_id, metadata=metadata,
        idempotency_key=f"{event_type}:{record_id}:{_stable({k: v for k, v in metadata.items() if k != 'age_days'})[:16]}")


def monitor_company(db: Session, *, company_id: str, batch_size: int = 100) -> int:
    """Bounded, repeatable deterministic scan that emits events only for outstanding work."""
    limit = max(1, min(batch_size, 200)); found = 0
    jobs = db.execute(select(InvoiceProcessingJob).where(InvoiceProcessingJob.company_id == company_id,
        InvoiceProcessingJob.status.in_(["NEEDS_REVIEW", "EXTRACTED"])).order_by(InvoiceProcessingJob.created_at).limit(limit)).scalars().all()
    for job in jobs:
        _observe(db, company_id, "INVOICE_REVIEW_REQUIRED", "InvoiceProcessingJob", job.id,
            "Invoice extraction requires review", "Review extracted values and evidence in the invoice workspace.",
            source_version=job.updated_at.isoformat() if job.updated_at else job.status,
            age_days=_age_days(job.created_at)); found += 1
    workflows = db.execute(select(AccountingWorkflow).where(AccountingWorkflow.company_id == company_id,
        AccountingWorkflow.status.in_(["PROCESSING", "QUEUED"]), AccountingWorkflow.updated_at < _now()-timedelta(minutes=30))
        .order_by(AccountingWorkflow.updated_at).limit(limit)).scalars().all()
    for workflow in workflows:
        _observe(db, company_id, "WORKFLOW_STALLED", "AccountingWorkflow", workflow.id,
            "Accounting workflow stalled", f"Workflow has remained at {workflow.current_step} for over 30 minutes.",
            workflow_id=workflow.id, source_version=workflow.updated_at.isoformat(),
            age_days=_age_days(workflow.updated_at)); found += 1
    findings = db.execute(select(ExceptionFinding).where(ExceptionFinding.company_id == company_id,
        ExceptionFinding.status.in_(["OPEN", "INVESTIGATING"])).order_by(ExceptionFinding.last_seen_at.desc()).limit(limit)).scalars().all()
    for finding in findings:
        _observe(db, company_id, "FINANCIAL_FINDING_CREATED", "ExceptionFinding", finding.id,
            finding.title, finding.description[:500], severity=finding.severity,
            source_version=finding.source_hash, age_days=_age_days(finding.first_seen_at)); found += 1
    txns = db.execute(select(BankTransaction).where(BankTransaction.company_id == company_id,
        BankTransaction.status.in_(["UNMATCHED", "NEEDS_INVESTIGATION", "DUPLICATE_CANDIDATE"]))
        .order_by(BankTransaction.transaction_date).limit(limit)).scalars().all()
    for txn in txns:
        _observe(db, company_id, "BANK_RECONCILIATION_REQUIRED", "BankTransaction", txn.id,
            "Bank transaction needs review", f"Transaction status is {txn.status}; inspect candidates in bank reconciliation.",
            source_version=txn.status + ":" + txn.imported_at.isoformat(),
            age_days=_age_days(txn.imported_at)); found += 1
    gst = db.execute(select(GstReconciliation).where(GstReconciliation.company_id == company_id,
        or_(GstReconciliation.match_status.not_in(["MATCHED", "MATCHED_WITH_TOLERANCE"]),
            GstReconciliation.decision_status == "PENDING"))
        .order_by(GstReconciliation.reconciled_at).limit(limit)).scalars().all()
    for row in gst:
        _observe(db, company_id, "GST_RECONCILIATION_EXCEPTION", "GstReconciliation", row.id,
            "GST reconciliation requires review", f"Existing reconciliation status: {row.match_status}; human decision: {row.decision_status}.",
            source_version=f"{row.match_status}:{row.decision_status}:{row.itc_eligibility}",
            age_days=_age_days(row.reconciled_at)); found += 1
    tasks = db.execute(select(AgentTask).where(AgentTask.company_id == company_id,
        AgentTask.status == "FAILED").order_by(AgentTask.updated_at).limit(limit)).scalars().all()
    for task in tasks:
        _observe(db, company_id, "AGENT_TASK_FAILED", "AgentTask", task.id,
            f"{task.agent_name} agent task failed", task.safe_error_message or "Retry or investigate the failed task.",
            workflow_id=task.workflow_id, source_version=f"{task.status}:{task.retry_count}",
            age_days=_age_days(task.updated_at)); found += 1
    vouchers = db.execute(select(Voucher).where(Voucher.company_id == company_id,
        Voucher.status == "PROPOSED").order_by(Voucher.created_at).limit(limit)).scalars().all()
    for voucher in vouchers:
        _observe(db, company_id, "VOUCHER_APPROVAL_REQUIRED", "Voucher", voucher.id,
            f"Voucher {voucher.voucher_number} awaits approval", "Review the draft voucher in accounting; no approval was performed.",
            source_version=voucher.status, age_days=_age_days(voucher.created_at)); found += 1
    stale = db.execute(select(GstReturnPreparation).where(GstReturnPreparation.company_id == company_id,
        GstReturnPreparation.status.in_(["DRAFT", "VALIDATION_REQUIRED", "READY_FOR_REVIEW"]),
        GstReturnPreparation.updated_at < _now()-timedelta(days=7)).order_by(GstReturnPreparation.updated_at).limit(limit)).scalars().all()
    for prep in stale:
        _observe(db, company_id, "GST_PREPARATION_STALE", "GstReturnPreparation", prep.id,
            "GST preparation may be stale", "Preparation has not been updated for at least seven days; verify source changes and recalculate if needed.",
            source_version=f"{prep.status}:{prep.source_hash}:{prep.updated_at.isoformat()}",
            age_days=_age_days(prep.updated_at)); found += 1
    inventory_items = db.execute(select(InventoryItem).where(InventoryItem.company_id == company_id,
        InventoryItem.is_active.is_(True), InventoryItem.stock_tracking_enabled.is_(True),
        InventoryItem.reorder_level > 0).order_by(InventoryItem.sku).limit(limit)).scalars().all()
    for item in inventory_items:
        signed_qty = db.execute(select(StockMovement.movement_type, StockMovement.quantity).where(
            StockMovement.company_id == company_id, StockMovement.item_id == item.id)).all()
        qty = sum((row.quantity if row.movement_type in {"OPENING_STOCK", "PURCHASE_RECEIPT", "SALES_RETURN", "STOCK_ADJUSTMENT_IN", "STOCK_TRANSFER_IN"} else -row.quantity for row in signed_qty), start=0)
        if qty < item.reorder_level:
            _observe(db, company_id, "INVENTORY_LOW_STOCK", "InventoryItem", item.id,
                f"{item.name} is below its reorder level", f"Current ledger quantity {qty} is below configured threshold {item.reorder_level}.",
                severity="MEDIUM", source_version=f"{qty}:{item.reorder_level}")
            found += 1
    db.commit()
    return found


def run_company_cycle(db: Session, *, company_id: str, worker_id: str, batch_size: int = 25) -> OperationalWorkerRun:
    run = OperationalWorkerRun(company_id=company_id, worker_id=worker_id, status="RUNNING")
    db.add(run); db.commit()
    try:
        run.work_items_refreshed = monitor_company(db, company_id=company_id, batch_size=batch_size * 4)
        run.events_claimed = process_pending_events(db, company_id=company_id, worker_id=worker_id, batch_size=batch_size)
        run.status = "COMPLETED"
    except Exception as exc:
        db.rollback()
        run = db.execute(select(OperationalWorkerRun).where(OperationalWorkerRun.company_id == company_id,
            OperationalWorkerRun.id == run.id)).scalar_one()
        run.status, run.safe_error = "FAILED", f"Operational cycle failed ({type(exc).__name__})."
    run.completed_at = _now(); db.commit()
    return run


def investigate(db: Session, *, company_id: str, work_item_id: str) -> dict[str, Any]:
    item = db.execute(select(OperationalWorkItem).where(OperationalWorkItem.company_id == company_id,
        OperationalWorkItem.id == work_item_id)).scalar_one_or_none()
    if item is None:
        raise NotFoundError("Operational work item not found.")
    refs = []
    seen: set[tuple[str, str]] = set()
    def add_ref(kind: str, record_id: str, **details: Any) -> None:
        key = (kind, record_id)
        if key not in seen:
            refs.append({"source_type": kind, "source_id": record_id, **details})
            seen.add(key)
    for ref in item.source_references_json:
        if not isinstance(ref, dict):
            continue
        typ, rid = ref.get("source_type"), ref.get("source_id")
        model = {"Document": Document, "InvoiceProcessingJob": InvoiceProcessingJob,
            "AccountingWorkflow": AccountingWorkflow, "ExceptionFinding": ExceptionFinding,
            "BankTransaction": BankTransaction, "GstReconciliation": GstReconciliation,
            "AgentTask": AgentTask, "Voucher": Voucher,
            "GstReturnPreparation": GstReturnPreparation,
            "OperationalEvent": OperationalEvent}.get(typ)
        if model is None or not rid:
            continue
        row = db.execute(select(model).where(model.company_id == company_id, model.id == rid)).scalar_one_or_none()
        if row is None:
            continue
        add_ref(typ, row.id,
            status=getattr(row, "status", getattr(row, "workflow_status", getattr(row, "ingestion_status", None))),
            label=getattr(row, "title", getattr(row, "invoice_number", getattr(row, "voucher_number", getattr(row, "original_filename", rid[:8])))))
        if typ == "InvoiceProcessingJob":
            add_ref("Document", row.document_id)
            invoice = db.execute(select(Invoice).where(Invoice.company_id == company_id,
                Invoice.document_id == row.document_id)).scalar_one_or_none()
            if invoice:
                add_ref("Invoice", invoice.id, label=invoice.invoice_number, vendor=invoice.vendor_name_extracted)
                if invoice.vendor_id:
                    from app.models.vendor import Vendor
                    vendor = db.execute(select(Vendor).where(Vendor.company_id == company_id,
                        Vendor.id == invoice.vendor_id)).scalar_one_or_none()
                    if vendor:
                        add_ref("Vendor", vendor.id, label=vendor.legal_name)
                from app.models.account_classification import InvoiceLineClassification
                from app.models.invoice import InvoiceLineItem
                line_ids = select(InvoiceLineItem.id).where(InvoiceLineItem.company_id == company_id,
                    InvoiceLineItem.invoice_id == invoice.id)
                class_rows = db.execute(select(InvoiceLineClassification).where(
                    InvoiceLineClassification.company_id == company_id,
                    InvoiceLineClassification.invoice_line_id.in_(line_ids)).limit(100)).scalars().all()
                for classification in class_rows:
                    add_ref("InvoiceLineClassification", classification.id,
                        status=classification.decision or classification.recommendation_source)
                voucher = db.execute(select(Voucher).where(Voucher.company_id == company_id,
                    Voucher.invoice_id == invoice.id)).scalar_one_or_none()
                if voucher:
                    add_ref("Voucher", voucher.id, label=voucher.voucher_number, status=voucher.status)
                reconciliations = db.execute(select(GstReconciliation).where(
                    GstReconciliation.company_id == company_id, GstReconciliation.invoice_id == invoice.id).limit(50)).scalars().all()
                for reconciliation in reconciliations:
                    add_ref("GstReconciliation", reconciliation.id,
                        status=reconciliation.match_status, decision_status=reconciliation.decision_status)
                    if reconciliation.gstr2b_record_id:
                        from app.models.gstr2b import Gstr2bRecord
                        record = db.execute(select(Gstr2bRecord).where(Gstr2bRecord.company_id == company_id,
                            Gstr2bRecord.id == reconciliation.gstr2b_record_id)).scalar_one_or_none()
                        if record:
                            add_ref("Gstr2bRecord", record.id)
        if typ == "BankTransaction":
            from app.models.banking import BankReconciliation, BankReconciliationCandidate
            candidates = db.execute(select(BankReconciliationCandidate).where(
                BankReconciliationCandidate.company_id == company_id,
                BankReconciliationCandidate.transaction_id == row.id).limit(50)).scalars().all()
            for candidate in candidates:
                add_ref("BankReconciliationCandidate", candidate.id, status=candidate.status,
                    journal_entry_id=candidate.candidate_record_id)
                journal = db.execute(select(JournalEntry).where(JournalEntry.company_id == company_id,
                    JournalEntry.id == candidate.candidate_record_id)).scalar_one_or_none()
                if journal:
                    add_ref("JournalEntry", journal.id, status=journal.status)
            reconciliation = db.execute(select(BankReconciliation).where(
                BankReconciliation.company_id == company_id,
                BankReconciliation.transaction_id == row.id)).scalar_one_or_none()
            if reconciliation:
                add_ref("BankReconciliation", reconciliation.id, status=reconciliation.status)
        if typ == "ExceptionFinding":
            from app.models.vendor import Vendor
            related_models = {"Invoice": Invoice, "Voucher": Voucher, "BankTransaction": BankTransaction,
                "GstReconciliation": GstReconciliation, "JournalEntry": JournalEntry, "Vendor": Vendor}
            for related in (row.related_records_json or [])[:50]:
                if not isinstance(related, dict):
                    continue
                related_type, related_id = related.get("source_type"), related.get("source_id")
                related_model = related_models.get(related_type)
                if related_model is None or not isinstance(related_id, str):
                    continue
                linked = db.execute(select(related_model).where(related_model.company_id == company_id,
                    related_model.id == related_id)).scalar_one_or_none()
                if linked:
                    add_ref(related_type, linked.id,
                        status=getattr(linked, "status", getattr(linked, "workflow_status", None)))
    if item.workflow_id:
        workflow = db.execute(select(AccountingWorkflow).where(AccountingWorkflow.company_id == company_id,
            AccountingWorkflow.id == item.workflow_id)).scalar_one_or_none()
        if workflow:
            add_ref("AccountingWorkflow", workflow.id, status=workflow.status)
    return {"work_item_id": item.id, "explanation": item.explanation,
        "relationships": refs, "relationship_basis": "Persisted tenant-scoped foreign references only; no record merging."}
