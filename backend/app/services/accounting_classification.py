"""Evidence-checked, tenant-scoped proposals for invoice line account classification."""

import json
import logging
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StrictStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.models.account import Account
from app.models.account_classification import InvoiceLineClassification
from app.models.invoice import InvoiceLineItem
from app.models.invoice_processing import InvoiceProcessingJob, ProcessingStatus
from app.services.audit_service import record_audit_event

logger = logging.getLogger(__name__)


class ClassificationProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    invoice_line_id: StrictStr
    account_id: StrictStr | None
    explanation: StrictStr
    confidence: StrictStr | None
    page_number: int | None
    evidence_quote: StrictStr | None


class ClassificationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    classifications: list[ClassificationProposal] = Field(max_length=500)


def _gemini_classify(lines: list[dict[str, Any]], accounts: list[dict[str, str]]) -> dict[str, Any]:
    """Call the configured Gemini provider with only reviewed lines and permitted expense accounts."""
    from app.services.invoice_processing import _gemini_generate_structured

    prompt = (
        "Classify reviewed invoice purchase lines using only the permitted expense account IDs below. "
        "Do not infer GST/ITC eligibility or alter amounts. If descriptions/evidence are inadequate, "
        "return account_id null and explain insufficient evidence. Give a short evidence-grounded reason, "
        "confidence from 0 to 1, and quote/page copied exactly from supplied evidence. Return JSON matching "
        "the schema.\nPERMITTED_ACCOUNTS=" + json.dumps(accounts, ensure_ascii=False) +
        "\nINVOICE_LINES=" + json.dumps(lines, ensure_ascii=False)
    )
    raw = _gemini_generate_structured(prompt, ClassificationResponse.model_json_schema())
    return ClassificationResponse.model_validate(raw).model_dump()


def _valid_evidence(evidence: dict[str, Any]) -> bool:
    quote = evidence.get("evidence_quote")
    source = evidence.get("source_text")
    return bool(isinstance(quote, str) and quote.strip() and isinstance(source, str) and quote.casefold().strip() in source.casefold())


def _description_is_supported(description: str, source_text: Any) -> bool:
    if not isinstance(source_text, str):
        return False
    normalize = lambda value: " ".join(value.casefold().split())
    return bool(normalize(description) and normalize(description) in normalize(source_text))


def _confidence(value: str | None) -> Decimal | None:
    if value is None:
        return None
    try:
        result = Decimal(value)
    except (InvalidOperation, TypeError):
        return None
    return result if result.is_finite() and Decimal("0") <= result <= Decimal("1") else None


def classify_invoice_lines(db: Session, *, company_id: str, invoice_id: str) -> list[dict[str, Any]]:
    from app.models.invoice import Invoice
    invoice = db.execute(select(Invoice).where(Invoice.company_id == company_id, Invoice.id == invoice_id)).scalar_one_or_none()
    if invoice is None:
        raise NotFoundError("Reviewed invoice not found.")
    invoice_lines = db.execute(
        select(InvoiceLineItem).where(InvoiceLineItem.company_id == company_id, InvoiceLineItem.invoice_id == invoice_id)
        .order_by(InvoiceLineItem.line_number)
    ).scalars().all()
    if not invoice_lines:
        return []
    # Invoice review guarantees the source data; access the actual reviewed processing job through invoice.
    job = db.execute(select(InvoiceProcessingJob).where(
        InvoiceProcessingJob.company_id == company_id,
        InvoiceProcessingJob.document_id == invoice.document_id,
        InvoiceProcessingJob.status == ProcessingStatus.REVIEWED.value,
    ).order_by(InvoiceProcessingJob.created_at.desc()).limit(1)).scalar_one_or_none()
    if job is None:
        raise ConflictError("Invoice must complete human extraction review before classification.")

    from app.services.accounting_intelligence import _classify_account, _line_evidence, match_vendor
    vendor_match = match_vendor(db, company_id, invoice)
    from app.models.vendor import Vendor
    vendor = db.get(Vendor, vendor_match["vendor_id"]) if vendor_match["vendor_id"] else None
    existing_rows = db.execute(select(InvoiceLineClassification).where(
        InvoiceLineClassification.company_id == company_id,
        InvoiceLineClassification.invoice_line_id.in_([line.id for line in invoice_lines]),
    )).scalars().all()
    existing = {row.invoice_line_id: row for row in existing_rows}
    eligible_accounts = db.execute(select(Account).where(
        Account.company_id == company_id, Account.is_active.is_(True), Account.account_type == "EXPENSE",
    ).order_by(Account.code)).scalars().all()
    allowed = {account.id: account for account in eligible_accounts}

    eligible: list[dict[str, Any]] = []
    evidence_by_line: dict[str, dict[str, Any]] = {}
    for index, line in enumerate(invoice_lines):
        if existing.get(line.id) and existing[line.id].decision:
            continue  # retries never overwrite a human decision
        evidence = _line_evidence(job, index)
        evidence_by_line[line.id] = evidence
        if not _description_is_supported(line.description, evidence.get("source_text")):
            continue
        eligible.append({"invoice_line_id": line.id, "description": line.description,
                         "evidence": evidence, "taxable_amount": str(line.taxable_amount)})

    provider_results: dict[str, dict[str, Any]] = {}
    ai_error: str | None = None
    if eligible and settings.effective_ai_mode == "gemini" and not settings.gemini_api_key.strip():
        ai_error = "AI classification is enabled but no provider credential is configured; deterministic fallback was used where possible."
    elif eligible and settings.effective_ai_mode == "gemini":
        try:
            raw = _gemini_classify(eligible, [{"id": a.id, "code": a.code, "name": a.name} for a in eligible_accounts])
            response = ClassificationResponse.model_validate(raw)
            if len(response.classifications) != len(eligible) or {p.invoice_line_id for p in response.classifications} != {r["invoice_line_id"] for r in eligible}:
                raise ValueError("Provider omitted or duplicated invoice line classifications.")
            provider_results = {p.invoice_line_id: p.model_dump() for p in response.classifications}
        except Exception as exc:
            logger.warning("Accounting classification provider failed (%s)", type(exc).__name__)
            ai_error = "AI classification unavailable; deterministic fallback was used where possible."

    for line in invoice_lines:
        previous = existing.get(line.id)
        if previous and previous.decision:
            continue
        evidence = evidence_by_line.get(line.id) or _line_evidence(job, invoice_lines.index(line))
        proposal = provider_results.get(line.id)
        source = "DETERMINISTIC"
        account: Account | None = None
        confidence: Decimal | None = None
        explanation = "Deterministic fallback did not find a sufficiently supported account."
        fallback_note = ai_error or ""
        evidence_ref: dict[str, Any] = {key: evidence.get(key) for key in ("page_number", "source_text", "bounding_box", "coordinate_system")}
        if not _description_is_supported(line.description, evidence.get("source_text")):
            source = "INSUFFICIENT_EVIDENCE"
            explanation = "Insufficient invoice line description or supporting source evidence; no account was recommended."
        elif proposal is not None:
            proposal_page = proposal.get("page_number")
            quote = proposal.get("evidence_quote")
            proposal_account_id = proposal.get("account_id")
            conf = _confidence(proposal.get("confidence"))
            if (proposal_page != evidence.get("page_number") or not _valid_evidence({**evidence, "evidence_quote": quote})
                    or conf is None or not isinstance(proposal.get("explanation"), str) or not proposal["explanation"].strip()):
                source = "DETERMINISTIC"
                fallback_note = "AI response failed evidence or structure checks."
            elif proposal_account_id is None:
                source = "INSUFFICIENT_EVIDENCE"
                explanation = proposal["explanation"][:1000]
                evidence_ref["source_text"] = quote
            elif proposal_account_id in allowed:
                account = allowed[proposal_account_id]
                source = "AI"
                confidence = conf
                explanation = proposal["explanation"][:1000]
                evidence_ref["source_text"] = quote
            else:
                source = "DETERMINISTIC"
                fallback_note = "AI selected an account outside the company's permitted chart."
        if account is None and source == "DETERMINISTIC":
            suggestion = _classify_account(db, company_id, vendor, line.description)
            account = allowed.get(suggestion["account_id"])
            confidence = suggestion["confidence"] if account else None
            if account:
                explanation = f"Deterministic fallback: {suggestion['reason']}"
                if fallback_note:
                    explanation += f" {fallback_note}"
            elif fallback_note:
                explanation = fallback_note
        from app.models.base import utcnow
        now = utcnow()
        if previous is None:
            previous = InvoiceLineClassification(company_id=company_id, invoice_line_id=line.id)
            db.add(previous)
        previous.recommended_account_id = account.id if account else None
        previous.explanation = explanation
        previous.evidence_json = evidence_ref
        previous.confidence = confidence
        previous.recommendation_source = source
        previous.provider_name = "gemini" if source == "AI" else ("deterministic-rule" if source == "DETERMINISTIC" else None)
        previous.model_name = settings.gemini_model if source == "AI" else None
        previous.updated_at = now
    db.commit()
    return _classification_output(db, company_id, [line.id for line in invoice_lines])


def _classification_output(db: Session, company_id: str, line_ids: list[str]) -> list[dict[str, Any]]:
    rows = db.execute(select(InvoiceLineClassification).where(
        InvoiceLineClassification.company_id == company_id, InvoiceLineClassification.invoice_line_id.in_(line_ids),
    )).scalars().all()
    accounts = {row.id: row for row in db.execute(select(Account).where(Account.company_id == company_id)).scalars().all()}
    output = []
    for row in rows:
        account = accounts.get(row.recommended_account_id)
        decision_account = accounts.get(row.decision_account_id)
        output.append({"invoice_line_id": row.invoice_line_id, "account_id": account.id if account else None,
                       "account_code": account.code if account else None, "account_name": account.name if account else None,
                       "explanation": row.explanation, "evidence": row.evidence_json,
                       "confidence": str(row.confidence) if row.confidence is not None else None,
                       "source": row.recommendation_source, "provider": row.provider_name, "model": row.model_name,
                       "decision_source": "HUMAN" if row.decision else None,
                       "decision": row.decision,
                       "status": row.decision or ("INSUFFICIENT_EVIDENCE" if row.recommendation_source == "INSUFFICIENT_EVIDENCE" else "PROPOSED"),
                       "decision_account_id": decision_account.id if decision_account else None,
                       "decision_account_code": decision_account.code if decision_account else None,
                       "decision_account_name": decision_account.name if decision_account else None})
    return output


def decide_classification(db: Session, *, company_id: str, invoice_id: str, line_id: str, user_id: str,
                          decision: str, account_id: str | None = None) -> dict[str, Any]:
    from app.models.invoice import Invoice
    invoice = db.execute(select(Invoice).where(Invoice.company_id == company_id, Invoice.id == invoice_id)).scalar_one_or_none()
    if invoice is None:
        raise NotFoundError("Invoice not found.")
    row = db.execute(select(InvoiceLineClassification).join(
        InvoiceLineItem, InvoiceLineItem.id == InvoiceLineClassification.invoice_line_id,
    ).where(InvoiceLineClassification.company_id == company_id, InvoiceLineClassification.invoice_line_id == line_id,
            InvoiceLineItem.invoice_id == invoice_id)).scalar_one_or_none()
    if row is None:
        raise NotFoundError("Invoice line classification not found.")
    decision = decision.upper()
    if decision not in {"ACCEPTED", "REJECTED", "MANUAL_OVERRIDE"}:
        raise ValidationError("Decision must be ACCEPTED, REJECTED, or MANUAL_OVERRIDE.")
    selected_id = account_id
    if decision == "ACCEPTED":
        selected_id = row.recommended_account_id
        if not selected_id:
            raise ValidationError("There is no recommended account to accept.")
    elif decision == "MANUAL_OVERRIDE" and not selected_id:
        raise ValidationError("Select an active expense account for a manual override.")
    elif decision == "REJECTED":
        selected_id = None
    if selected_id:
        account = db.execute(select(Account).where(Account.company_id == company_id, Account.id == selected_id,
                                                   Account.account_type == "EXPENSE", Account.is_active.is_(True))).scalar_one_or_none()
        if account is None:
            raise ValidationError("Selected account must be active and belong to this company's expense chart.")
    old = {"decision": row.decision, "account_id": row.decision_account_id}
    row.decision = decision
    row.decision_account_id = selected_id
    row.decided_by_user_id = user_id
    from app.models.base import utcnow
    row.decided_at = utcnow()
    record_audit_event(db, company_id=company_id, actor_user_id=user_id, actor_type="USER",
                       action="INVOICE_LINE_CLASSIFICATION_DECIDED", entity_type="InvoiceLineClassification",
                       entity_id=row.id, invoice_id=invoice_id, summary=f"Invoice line classification {decision.lower().replace('_', ' ')}.",
                       details_json={"line_id": line_id, "previous": old, "decision": decision, "account_id": selected_id,
                                     "recommendation_source": row.recommendation_source})
    db.commit()
    return _classification_output(db, company_id, [line_id])[0]
