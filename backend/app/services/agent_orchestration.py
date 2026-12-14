"""Bounded, persistent coordination adapters over existing accounting services.

This supervisor only reads domain records and emits proposals. Consequential actions
remain in their established human-authorized workflows.
"""
import hashlib
import json
from datetime import datetime, timezone
from dataclasses import dataclass
from time import monotonic
from typing import Any

from pydantic import ValidationError as SchemaError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError, NotFoundError
from app.models.accounting_workflow import AccountingWorkflow
from app.models.agent_orchestration import AgentTask, AgentTaskAttempt, WorkflowArtifact
from app.models.document import Document
from app.models.invoice import Invoice, InvoiceLineItem
from app.models.invoice_evidence import InvoiceFieldEvidence
from app.models.membership import CompanyMembership
from app.schemas.agent_orchestration import AgentArtifact, AgentInput

@dataclass(frozen=True)
class AgentDefinition:
    name: str
    artifact_type: str
    dependencies: tuple[str, ...]
    version: str = "1.0"
    timeout_seconds: int = 30
    max_retries: int = 2
    provider: str = "deterministic"


AGENT_REGISTRY = (
    AgentDefinition("DOCUMENT_UNDERSTANDING", "DOCUMENT_FACTS", ()),
    AgentDefinition("VENDOR_INTELLIGENCE", "VENDOR_MATCH_PROPOSAL", ("DOCUMENT_UNDERSTANDING",)),
    AgentDefinition("ACCOUNTING_CLASSIFICATION", "ACCOUNT_CLASSIFICATION_PROPOSAL", ("DOCUMENT_UNDERSTANDING",)),
    AgentDefinition("GST_INTELLIGENCE", "GST_VALIDATION_RESULT", ("DOCUMENT_UNDERSTANDING",)),
    AgentDefinition("BANK_RECONCILIATION", "RECONCILIATION_ANALYSIS", ("DOCUMENT_UNDERSTANDING",)),
    AgentDefinition("FINANCIAL_EXCEPTION_INVESTIGATION", "FINANCIAL_EXCEPTION_ANALYSIS", ("DOCUMENT_UNDERSTANDING",)),
    AgentDefinition("ACCOUNTING_WORKFLOW_SUPERVISOR", "WORKFLOW_SUMMARY",
        ("DOCUMENT_UNDERSTANDING", "VENDOR_INTELLIGENCE", "ACCOUNTING_CLASSIFICATION",
         "GST_INTELLIGENCE", "BANK_RECONCILIATION", "FINANCIAL_EXCEPTION_INVESTIGATION")),
)
PLAN = tuple((agent.name, agent.artifact_type, agent.dependencies) for agent in AGENT_REGISTRY)
VERSION = "1.0"


def _now():
    return datetime.now(timezone.utc)


def create_plan(db: Session, *, company_id: str, workflow_id: str, actor_id: str) -> list[AgentTask]:
    workflow = db.execute(select(AccountingWorkflow).where(AccountingWorkflow.company_id == company_id,
        AccountingWorkflow.id == workflow_id)).scalar_one_or_none()
    if workflow is None:
        raise NotFoundError("Accounting workflow not found.")
    if db.execute(select(CompanyMembership.id).where(CompanyMembership.company_id == company_id,
            CompanyMembership.user_id == actor_id)).scalar_one_or_none() is None:
        raise NotFoundError("Workflow requester membership not found.")
    tasks = []
    for definition in AGENT_REGISTRY:
        key, artifact, deps = definition.name, definition.artifact_type, definition.dependencies
        idem = f"{workflow.id}:{key}:v{VERSION}"
        row = db.execute(select(AgentTask).where(AgentTask.company_id == company_id,
            AgentTask.idempotency_key == idem)).scalar_one_or_none()
        if row is None:
            snapshot = AgentInput(workflow_id=workflow.id, document_id=workflow.document_id,
                invoice_id=workflow.invoice_id).model_dump(exclude_none=True)
            row = AgentTask(company_id=company_id, workflow_id=workflow.id, task_key=key,
                task_type=artifact, agent_name=key, agent_version=definition.version, status="PENDING",
                dependencies_json=list(deps), input_reference_json=snapshot, idempotency_key=idem,
                requested_by_user_id=actor_id, max_retries=definition.max_retries,
                timeout_seconds=definition.timeout_seconds)
            try:
                with db.begin_nested():
                    db.add(row)
                    db.flush()
            except IntegrityError:
                row = db.execute(select(AgentTask).where(AgentTask.company_id == company_id,
                    AgentTask.idempotency_key == idem)).scalar_one()
        tasks.append(row)
    db.commit()
    return tasks


def _collect(db: Session, company_id: str, workflow: AccountingWorkflow, agent: str) -> AgentArtifact:
    document = db.execute(select(Document).where(Document.company_id == company_id,
        Document.id == workflow.document_id)).scalar_one_or_none()
    if document is None:
        raise NotFoundError("Workflow document is unavailable.")
    invoice = db.execute(select(Invoice).where(Invoice.company_id == company_id,
        Invoice.document_id == document.id)).scalar_one_or_none()
    facts: list[dict[str, Any]] = []
    refs: list[dict[str, str]] = [{"source_type": "Document", "source_id": document.id}]
    evidence_refs: list[dict[str, Any]] = []
    recommendations: list[dict[str, Any]] = []
    missing: list[str] = []
    interpretations: list[str] = []
    review = False
    provider_name = "deterministic"
    model_name = None
    if agent == "DOCUMENT_UNDERSTANDING":
        facts.append({"document_type": document.mime_type, "page_count": document.page_count,
                      "ingestion_status": document.ingestion_status})
        if invoice:
            refs.append({"source_type": "Invoice", "source_id": invoice.id})
            facts.append({"invoice_number": invoice.invoice_number, "vendor_name": invoice.vendor_name_extracted,
                          "invoice_date": invoice.invoice_date.isoformat(), "total_amount": str(invoice.total_amount),
                          "currency": invoice.currency})
            evs = db.execute(select(InvoiceFieldEvidence).where(InvoiceFieldEvidence.company_id == company_id,
                InvoiceFieldEvidence.invoice_id == invoice.id, InvoiceFieldEvidence.document_id == document.id)
                .order_by(InvoiceFieldEvidence.created_at.asc()).limit(100)).scalars().all()
            for ev in evs:
                if not ev.source_text or not ev.extracted_value or ev.extracted_value.casefold() not in ev.source_text.casefold():
                    continue
                evidence_refs.append({"document_id": document.id, "source_record_id": ev.id,
                    "field_name": ev.field_name, "page_number": ev.page_number,
                    "quote": ev.source_text[:500], "verified_value": ev.extracted_value})
            if not evs:
                missing.append("No persisted field evidence is available.")
            review = bool(missing)
        else:
            missing.append("No reviewed invoice is linked to this document yet.")
            review = True
    elif agent == "VENDOR_INTELLIGENCE":
        if not invoice:
            missing.append("Reviewed invoice is unavailable.")
        else:
            from app.models.vendor import Vendor
            vendor = db.execute(select(Vendor).where(Vendor.company_id == company_id,
                Vendor.id == invoice.vendor_id)).scalar_one_or_none() if invoice.vendor_id else None
            if vendor:
                refs.append({"source_type": "Vendor", "source_id": vendor.id})
                recommendations.append({"vendor_id": vendor.id, "vendor_name": vendor.legal_name,
                    "basis": "Existing invoice vendor link", "requires_human_review": False})
                interpretations.append("This summarizes an existing vendor link; it does not create or merge vendors.")
            else:
                missing.append("No vendor is linked to the invoice.")
                review = True
    elif agent == "ACCOUNTING_CLASSIFICATION":
        if not invoice:
            missing.append("Reviewed invoice is unavailable.")
        else:
            from app.models.account_classification import InvoiceLineClassification
            from app.models.invoice_processing import InvoiceProcessingJob, ProcessingStatus
            lines = db.execute(select(InvoiceLineItem).where(InvoiceLineItem.company_id == company_id,
                InvoiceLineItem.invoice_id == invoice.id).order_by(InvoiceLineItem.line_number).limit(100)).scalars().all()
            reviewed = db.execute(select(InvoiceProcessingJob.id).where(
                InvoiceProcessingJob.company_id == company_id,
                InvoiceProcessingJob.document_id == document.id,
                InvoiceProcessingJob.status == ProcessingStatus.REVIEWED.value).limit(1)).scalar_one_or_none()
            existing_ids = (set(db.execute(select(InvoiceLineClassification.invoice_line_id).where(
                InvoiceLineClassification.company_id == company_id,
                InvoiceLineClassification.invoice_line_id.in_([line.id for line in lines]))).scalars().all())
                if lines else set())
            if reviewed and lines and existing_ids != {line.id for line in lines}:
                # Reuse the Milestone 9 provider, schema and deterministic validation path.
                # Existing human decisions are explicitly preserved by that service.
                from app.services.accounting_classification import classify_invoice_lines
                classify_invoice_lines(db, company_id=company_id, invoice_id=invoice.id)
            from app.services.accounting_classification import _classification_output
            classifications = _classification_output(db, company_id, [line.id for line in lines]) if lines else []
            ai_results = [row for row in classifications if row.get("source") == "AI"]
            if ai_results:
                provider_name = "gemini"
                model_names = {row.get("model") for row in ai_results if row.get("model")}
                model_name = next(iter(model_names)) if len(model_names) == 1 else None
            by_line = {row.id: row for row in lines}
            for result in classifications:
                line = by_line.get(result["invoice_line_id"])
                if not line:
                    continue
                refs.append({"source_type": "InvoiceLineItem", "source_id": line.id})
                evidence = result.get("evidence") or {}
                quote = evidence.get("source_text")
                line_evidence_verified = False
                if quote:
                    ev = db.execute(select(InvoiceFieldEvidence).where(
                        InvoiceFieldEvidence.company_id == company_id,
                        InvoiceFieldEvidence.invoice_id == invoice.id,
                        InvoiceFieldEvidence.document_id == document.id,
                        InvoiceFieldEvidence.source_text == quote,
                        InvoiceFieldEvidence.field_name.ilike("%line%"))
                        .order_by(InvoiceFieldEvidence.created_at).limit(1)).scalar_one_or_none()
                    if ev and ev.extracted_value and ev.extracted_value.casefold() in ev.source_text.casefold():
                        line_evidence_verified = True
                        evidence_refs.append({"document_id": document.id, "source_record_id": ev.id,
                            "field_name": ev.field_name, "page_number": evidence.get("page_number"),
                            "quote": quote[:500], "verified_value": ev.extracted_value})
                recommendations.append({"line_id": line.id, "description": line.description,
                    "account_id": result.get("account_id"), "account_name": result.get("account_name"),
                    "source": result.get("source"), "provider": result.get("provider"),
                    "model": result.get("model"), "explanation": result.get("explanation"),
                    "evidence_available": line_evidence_verified, "human_decision": result.get("decision"),
                    "requires_human_review": not bool(result.get("decision"))})
            if not classifications:
                missing.append("No invoice line classification proposals are available.")
                review = True
            if any(not row.get("human_decision") for row in recommendations):
                review = True
            interpretations.append("Reused the existing evidence-checked classifier; proposals preserve all existing human decisions.")
    elif agent == "GST_INTELLIGENCE":
        if not invoice:
            missing.append("Reviewed invoice is unavailable.")
        else:
            from app.models.gst_reconciliation import GstReconciliation
            rows = db.execute(select(GstReconciliation).where(GstReconciliation.company_id == company_id,
                GstReconciliation.invoice_id == invoice.id).limit(100)).scalars().all()
            facts.append({"taxable_amount": str(invoice.taxable_amount), "cgst": str(invoice.cgst_amount),
                "sgst": str(invoice.sgst_amount), "igst": str(invoice.igst_amount), "cess": str(invoice.cess_amount)})
            for row in rows:
                refs.append({"source_type": "GstReconciliation", "source_id": row.id})
                recommendations.append({"reconciliation_id": row.id, "status": row.match_status,
                    "requires_human_review": row.match_status not in {"MATCHED", "MATCHED_WITH_TOLERANCE"}})
            if not rows:
                missing.append("No persisted GSTR-2B reconciliation is available.")
                review = True
            interpretations.append("GST amounts are read from deterministic invoice records; no legal ITC conclusion is made.")
    elif agent == "BANK_RECONCILIATION":
        if invoice:
            from app.models.banking import BankTransaction
            # Bounded candidate discovery uses exact invoice number in existing narration/reference only.
            txns = db.execute(select(BankTransaction).where(BankTransaction.company_id == company_id,
                BankTransaction.status.in_(["UNMATCHED", "NEEDS_INVESTIGATION"]),
                BankTransaction.description.ilike(f"%{invoice.invoice_number[:80]}%")).limit(20)).scalars().all()
            for txn in txns:
                refs.append({"source_type": "BankTransaction", "source_id": txn.id})
                recommendations.append({"transaction_id": txn.id, "date": txn.transaction_date.isoformat(),
                    "signed_amount_paise": txn.signed_amount_paise, "basis": "Invoice number in transaction narration",
                    "requires_human_review": True})
            if not txns:
                missing.append("No unmatched transaction with an exact invoice-number narration was found.")
        else:
            missing.append("Reviewed invoice is unavailable.")
        interpretations.append("Candidate discovery only; no match score or reconciliation decision was produced.")
    elif agent == "FINANCIAL_EXCEPTION_INVESTIGATION":
        from app.models.financial_intelligence import ExceptionFinding
        rows = db.execute(select(ExceptionFinding).where(ExceptionFinding.company_id == company_id,
            ExceptionFinding.status.in_(["OPEN", "INVESTIGATING"])).order_by(ExceptionFinding.last_seen_at.desc()).limit(100)).scalars().all()
        for finding in rows:
            related = finding.related_records_json or []
            if invoice and any(isinstance(ref, dict) and ref.get("source_id") in {invoice.id, document.id}
                               for ref in related):
                refs.append({"source_type": "ExceptionFinding", "source_id": finding.id})
                recommendations.append({"finding_id": finding.id, "rule_id": finding.rule_id,
                    "severity": finding.severity, "basis": "Existing open finding linked to invoice/document",
                    "requires_human_review": True})
        if not recommendations:
            missing.append("No open finding linked to this invoice/document was found.")
        interpretations.append("Existing findings are surfaced; they are not grouped, merged, or resolved by this agent.")
    else:  # deterministic supervisor aggregation of persisted specialist artifacts
        artifacts = db.execute(select(WorkflowArtifact).where(WorkflowArtifact.company_id == company_id,
            WorkflowArtifact.workflow_id == workflow.id).order_by(WorkflowArtifact.created_at).limit(100)).scalars().all()
        seen: dict[tuple[str, str], str] = {}
        conflicts = []
        for artifact in artifacts:
            refs.append({"source_type": "WorkflowArtifact", "source_id": artifact.id})
            for recommendation in (artifact.payload_json or {}).get("recommendations", []):
                if not isinstance(recommendation, dict):
                    continue
                subject = recommendation.get("line_id") or recommendation.get("invoice_id")
                value = recommendation.get("account_id") or recommendation.get("vendor_id")
                if subject and value:
                    key = (str(subject), "account" if recommendation.get("account_id") else "vendor")
                    if key in seen and seen[key] != str(value):
                        conflicts.append({"subject_id": key[0], "field": key[1],
                            "conflicting_values": [seen[key], str(value)],
                            "artifact_ids": [artifact.id]})
                    else:
                        seen[key] = str(value)
            evidence_refs.extend((artifact.payload_json or {}).get("evidence_references", [])[:20])
            missing.extend((artifact.payload_json or {}).get("missing_information", [])[:10])
        if conflicts:
            recommendations.extend(conflicts)
            review = True
        if any(artifact.human_review_status == "PENDING" or artifact.validation_status != "VALIDATED"
               for artifact in artifacts):
            review = True
        facts.append({"specialist_artifact_count": len(artifacts), "conflict_count": len(conflicts)})
        interpretations.append("Supervisor consolidated persisted specialist proposals; no recommendation was auto-selected or acted upon.")
    return AgentArtifact(artifact_type=dict((name, out) for name, out, _ in PLAN)[agent],
        verified_facts=facts, interpretations=interpretations, missing_information=missing,
        recommendations=recommendations, source_references=refs, evidence_references=evidence_refs,
        confidence_dimensions={"evidence_completeness": "HIGH" if evidence_refs else "INSUFFICIENT_EVIDENCE",
            "deterministic_validation": "HIGH", "conflict_status": "NOT_APPLICABLE"},
        validation_status="REVIEW_REQUIRED" if review else "VALIDATED",
        human_review_status="PENDING" if review or recommendations else "NOT_REQUIRED",
        provider_name=provider_name, model_name=model_name)


def execute_plan(db: Session, *, company_id: str, workflow_id: str, actor_id: str) -> list[AgentTask]:
    tasks = create_plan(db, company_id=company_id, workflow_id=workflow_id, actor_id=actor_id)
    workflow = db.execute(select(AccountingWorkflow).where(AccountingWorkflow.company_id == company_id,
        AccountingWorkflow.id == workflow_id)).scalar_one()
    done: dict[str, str] = {}
    for initial_task in tasks:
        task = db.execute(select(AgentTask).where(AgentTask.company_id == company_id,
            AgentTask.id == initial_task.id).with_for_update()).scalar_one()
        if task.status == "COMPLETED" or task.status == "REVIEW_REQUIRED":
            done[task.task_key] = task.status
            continue
        if task.status == "RUNNING":
            started = task.started_at or task.updated_at
            if started.tzinfo is None:
                started = started.replace(tzinfo=timezone.utc)
            if (_now() - started).total_seconds() <= task.timeout_seconds:
                done[task.task_key] = task.status
                continue
            previous_attempt = db.execute(select(AgentTaskAttempt).where(
                AgentTaskAttempt.company_id == company_id, AgentTaskAttempt.task_id == task.id,
                AgentTaskAttempt.status == "RUNNING").order_by(AgentTaskAttempt.attempt_number.desc()).limit(1)).scalar_one_or_none()
            if previous_attempt:
                previous_attempt.status = "RETRY_PENDING"
                previous_attempt.error_category = "INTERRUPTED"
                previous_attempt.safe_error_message = "Prior agent execution did not finish; safe retry is available."
                previous_attempt.completed_at = _now()
            task.retry_count += 1
            task.status = "RETRY_PENDING" if task.retry_count <= task.max_retries else "FAILED"
            task.error_category = "INTERRUPTED"
            task.safe_error_message = "Prior agent execution did not finish; safe retry is available."
            task.updated_at = _now()
            db.commit()
            if task.status == "FAILED":
                done[task.task_key] = task.status
                continue
        if task.status == "CANCELLED":
            done[task.task_key] = task.status
            continue
        if any(done.get(dep) == "RUNNING" for dep in task.dependencies_json):
            continue
        if any(done.get(dep) not in {"COMPLETED", "REVIEW_REQUIRED"} for dep in task.dependencies_json):
            task.status = "BLOCKED"
            db.commit()
            done[task.task_key] = "BLOCKED"
            continue
        start = monotonic()
        attempt_no = task.retry_count + 1
        task.status, task.started_at, task.updated_at = "RUNNING", _now(), _now()
        attempt = AgentTaskAttempt(company_id=company_id, workflow_id=workflow_id, task_id=task.id,
            attempt_number=attempt_no, agent_name=task.agent_name, agent_version=task.agent_version,
            status="RUNNING", provider_name="deterministic", input_reference_json=task.input_reference_json)
        db.add(attempt)
        from app.services.audit_service import record_audit_event
        record_audit_event(db, company_id=company_id, actor_user_id=actor_id, actor_type="SYSTEM",
            action="ACCOUNTING_AGENT_ATTEMPT_STARTED", entity_type="AgentTask", entity_id=task.id,
            summary=f"Started {task.agent_name} analysis attempt {attempt_no}.",
            details_json={"workflow_id": workflow_id, "agent_name": task.agent_name,
                          "agent_version": task.agent_version, "attempt_number": attempt_no})
        db.commit()
        try:
            payload = _collect(db, company_id, workflow, task.agent_name).model_dump(mode="json")
            # Validate evidence against persisted tenant/document ownership before publication.
            for ev in payload["evidence_references"]:
                valid = db.execute(select(InvoiceFieldEvidence.id).where(InvoiceFieldEvidence.company_id == company_id,
                    InvoiceFieldEvidence.id == ev["source_record_id"], InvoiceFieldEvidence.document_id == workflow.document_id,
                    InvoiceFieldEvidence.source_text.contains(ev["quote"]),
                    InvoiceFieldEvidence.extracted_value == ev["verified_value"])).scalar_one_or_none()
                if valid is None:
                    raise ValueError("Evidence validation failed")
            digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            artifact = WorkflowArtifact(company_id=company_id, workflow_id=workflow_id, task_id=task.id,
                artifact_type=payload["artifact_type"], source_agent=task.agent_name, agent_version=VERSION,
                provider_name=payload.get("provider_name"), model_name=payload.get("model_name"),
                payload_json=payload, source_references_json=payload["source_references"],
                evidence_references_json=payload["evidence_references"],
                confidence_dimensions_json=payload["confidence_dimensions"],
                validation_status=payload["validation_status"], human_review_status=payload["human_review_status"],
                created_by_user_id=actor_id, artifact_hash=digest)
            db.add(artifact); db.flush()
            attempt.artifact_id, attempt.status = artifact.id, "COMPLETED"
            attempt.provider_name = task.provider_name = payload.get("provider_name")
            attempt.model_name = task.model_name = payload.get("model_name")
            attempt.completed_at = _now(); attempt.duration_ms = max(0, int((monotonic()-start)*1000))
            task.status = "REVIEW_REQUIRED" if payload["human_review_status"] == "PENDING" else "COMPLETED"
            task.completed_at, task.updated_at = _now(), _now()
            done[task.task_key] = task.status
            record_audit_event(db, company_id=company_id, actor_user_id=actor_id, actor_type="SYSTEM",
                action="ACCOUNTING_AGENT_ARTIFACT_PERSISTED", entity_type="WorkflowArtifact", entity_id=artifact.id,
                summary=f"Persisted validated proposal from {task.agent_name}.",
                details_json={"workflow_id": workflow_id, "task_id": task.id,
                              "artifact_type": artifact.artifact_type, "validation_status": artifact.validation_status})
            db.commit()
        except Exception as exc:
            db.rollback()
            task = db.execute(select(AgentTask).where(AgentTask.company_id == company_id, AgentTask.id == task.id)).scalar_one()
            attempt = db.execute(select(AgentTaskAttempt).where(AgentTaskAttempt.company_id == company_id,
                AgentTaskAttempt.task_id == task.id, AgentTaskAttempt.attempt_number == attempt_no)).scalar_one()
            task.retry_count += 1; task.status = "RETRY_PENDING" if task.retry_count <= task.max_retries else "FAILED"
            task.error_category = type(exc).__name__[:64]; task.safe_error_message = "Agent analysis failed validation or source lookup."
            task.updated_at = _now(); attempt.status = "FAILED"; attempt.error_category = task.error_category
            attempt.safe_error_message = task.safe_error_message; attempt.completed_at = _now()
            attempt.duration_ms = max(0, int((monotonic()-start)*1000))
            record_audit_event(db, company_id=company_id, actor_user_id=actor_id, actor_type="SYSTEM",
                action="ACCOUNTING_AGENT_ATTEMPT_FAILED", entity_type="AgentTask", entity_id=task.id,
                summary=f"{task.agent_name} analysis attempt failed safely.",
                details_json={"workflow_id": workflow_id, "agent_name": task.agent_name,
                              "error_category": task.error_category, "attempt_number": attempt_no})
            db.commit()
            done[task.task_key] = task.status
    from app.services.accounting_workflows import _step, _set_state
    summary = {"task_count": len(tasks), "completed": sum(t.status == "COMPLETED" for t in tasks),
        "review_required": sum(t.status == "REVIEW_REQUIRED" for t in tasks),
        "failed": sum(t.status == "FAILED" for t in tasks), "blocked": sum(t.status == "BLOCKED" for t in tasks)}
    _step(db, workflow, "AGENT_ORCHESTRATION", "Coordinate accounting intelligence agents",
        "NEEDS_REVIEW" if summary["review_required"] else ("FAILED" if summary["failed"] else "COMPLETED"),
        inputs={"workflow_id": workflow_id}, outputs=summary,
        explanation="Persisted agent proposals are informational; existing human decision gates remain authoritative.",
        human=bool(summary["review_required"]))
    if summary["review_required"] and workflow.status not in {"APPROVED", "COMPLETED", "CANCELLED"}:
        _set_state(db, workflow, "NEEDS_REVIEW", "AGENT_ORCHESTRATION", actor_id=actor_id,
            message="Agent proposals require review in their existing accounting workspaces.")
    db.commit()
    return tasks


def list_tasks(db: Session, company_id: str, workflow_id: str) -> list[AgentTask]:
    if db.execute(select(AccountingWorkflow.id).where(AccountingWorkflow.company_id == company_id,
            AccountingWorkflow.id == workflow_id)).scalar_one_or_none() is None:
        raise NotFoundError("Accounting workflow not found.")
    return db.execute(select(AgentTask).where(AgentTask.company_id == company_id,
        AgentTask.workflow_id == workflow_id).order_by(AgentTask.created_at, AgentTask.task_key)).scalars().all()


def task_artifacts(db: Session, company_id: str, task_id: str) -> list[WorkflowArtifact]:
    if db.execute(select(AgentTask.id).where(AgentTask.company_id == company_id,
            AgentTask.id == task_id)).scalar_one_or_none() is None:
        raise NotFoundError("Agent task not found.")
    return db.execute(select(WorkflowArtifact).where(WorkflowArtifact.company_id == company_id,
        WorkflowArtifact.task_id == task_id).order_by(WorkflowArtifact.created_at)).scalars().all()
