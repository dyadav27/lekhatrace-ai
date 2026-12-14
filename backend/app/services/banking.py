"""Company-scoped bank statement preview, import, deterministic matching, and human decisions."""

from datetime import date, datetime, timezone
from decimal import Decimal
import hashlib
import re
from difflib import SequenceMatcher
from typing import Any

from sqlalchemy import case, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.decimal_utils import MAX_PAISE
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.models.account import Account
from app.models.audit import AuditLog
from app.models.banking import (BankAccount, BankReconciliation, BankReconciliationCandidate,
                                BankStatementImportBatch, BankTransaction)
from app.models.invoice import Invoice
from app.models.journal import JournalEntry, JournalLine, JournalStatus
from app.models.membership import UserRole
from app.models.voucher import Voucher
from app.models.vendor import Vendor
from app.services.audit_service import record_audit_event
from app.services.bank_statement_csv import CSVStatementError, parse_statement_csv
from app.services.bank_statement_storage import read_statement, remove_statement, store_statement
from app.services.document_storage import safe_original_filename
from app.services.accounting_intelligence import ZERO

_MANAGE_ROLES = {UserRole.OWNER.value, UserRole.ACCOUNTANT.value}
_REVIEW_ROLES = _MANAGE_ROLES | {UserRole.CA_REVIEWER.value}


def _money_from_paise(value: int | None) -> str | None:
    return f"{Decimal(value) / 100:.2f}" if value is not None else None


def _bank_account(db: Session, company_id: str, account_id: str) -> BankAccount:
    account = db.execute(select(BankAccount).where(BankAccount.company_id == company_id,
                                                    BankAccount.id == account_id)).scalar_one_or_none()
    if account is None:
        raise NotFoundError("Bank account not found.")
    return account


def bank_account_out(account: BankAccount) -> dict[str, Any]:
    return {"id": account.id, "display_name": account.display_name, "bank_name": account.bank_name,
            "account_identifier": account.account_identifier_masked, "ifsc": account.ifsc,
            "currency": account.currency, "is_active": account.is_active,
            "ledger_account_id": account.ledger_account_id, "created_at": account.created_at.isoformat(),
            "updated_at": account.updated_at.isoformat()}


def list_bank_accounts(db: Session, company_id: str) -> list[dict[str, Any]]:
    rows = db.execute(select(BankAccount).where(BankAccount.company_id == company_id)
                      .order_by(BankAccount.bank_name, BankAccount.display_name)).scalars().all()
    return [bank_account_out(row) for row in rows]


def list_bank_ledger_accounts(db: Session, company_id: str) -> list[dict[str, str]]:
    rows = db.execute(select(Account).where(Account.company_id == company_id, Account.is_active.is_(True),
                                            Account.account_type == "ASSET").order_by(Account.code)).scalars().all()
    return [{"id": row.id, "code": row.code, "name": row.name} for row in rows]


def save_bank_account(db: Session, *, company_id: str, user_id: str, payload: Any,
                      account_id: str | None = None) -> dict[str, Any]:
    if account_id:
        account = _bank_account(db, company_id, account_id)
    else:
        account = BankAccount(company_id=company_id, created_by_user_id=user_id)
        db.add(account)
    if payload.ledger_account_id:
        ledger_account = db.execute(select(Account).where(
            Account.company_id == company_id, Account.id == payload.ledger_account_id,
            Account.account_type == "ASSET", Account.is_active.is_(True),
        )).scalar_one_or_none()
        if ledger_account is None:
            raise ValidationError("Linked ledger account must be an active asset account in this company.")
    account.display_name = payload.display_name
    account.bank_name = payload.bank_name
    account.account_identifier_masked = payload.account_identifier
    account.ifsc = payload.ifsc
    account.currency = payload.currency
    account.is_active = payload.is_active
    account.ledger_account_id = payload.ledger_account_id
    db.flush()
    record_audit_event(db, company_id=company_id, actor_user_id=user_id, actor_type="USER",
                       action="BANK_ACCOUNT_UPDATED" if account_id else "BANK_ACCOUNT_CREATED",
                       entity_type="BankAccount", entity_id=account.id,
                       summary="Updated bank account metadata; only a masked identifier is retained.",
                       details_json={"bank_name": account.bank_name, "display_name": account.display_name,
                                     "currency": account.currency, "is_active": account.is_active,
                                     "ledger_account_id": account.ledger_account_id})
    db.commit()
    db.refresh(account)
    return bank_account_out(account)


def _get_batch(db: Session, company_id: str, batch_id: str) -> BankStatementImportBatch:
    batch = db.execute(select(BankStatementImportBatch).where(
        BankStatementImportBatch.company_id == company_id, BankStatementImportBatch.id == batch_id,
    )).scalar_one_or_none()
    if batch is None:
        raise NotFoundError("Statement import batch not found.")
    return batch


def batch_out(batch: BankStatementImportBatch, *, include_rows: bool = True) -> dict[str, Any]:
    preview = batch.preview_json or {}
    return {"id": batch.id, "bank_account_id": batch.bank_account_id, "filename": batch.original_filename,
            "status": batch.status, "columns": batch.columns_json, "mapping": batch.mapping_json,
            "row_count": batch.row_count, "valid_row_count": batch.valid_row_count,
            "invalid_row_count": batch.invalid_row_count,
            "debit_total_paise": batch.debit_total_paise, "credit_total_paise": batch.credit_total_paise,
            "debit_total": _money_from_paise(batch.debit_total_paise),
            "credit_total": _money_from_paise(batch.credit_total_paise),
            "statement_start_date": batch.statement_start_date.isoformat() if batch.statement_start_date else None,
            "statement_end_date": batch.statement_end_date.isoformat() if batch.statement_end_date else None,
            "rows": preview.get("rows", []) if include_rows else [],
            "import_result": batch.import_result_json,
            "created_at": batch.created_at.isoformat(),
            "imported_at": batch.imported_at.isoformat() if batch.imported_at else None}


def _apply_parsed(batch: BankStatementImportBatch, parsed: dict[str, Any]) -> None:
    batch.columns_json = parsed["columns"]
    batch.mapping_json = parsed["mapping"]
    batch.preview_json = {"rows": parsed["rows"]}
    batch.row_count = parsed["row_count"]
    batch.valid_row_count = parsed["valid_row_count"]
    batch.invalid_row_count = parsed["invalid_row_count"]
    batch.debit_total_paise = parsed["debit_total_paise"]
    batch.credit_total_paise = parsed["credit_total_paise"]
    batch.statement_start_date = date.fromisoformat(parsed["statement_start_date"]) if parsed["statement_start_date"] else None
    batch.statement_end_date = date.fromisoformat(parsed["statement_end_date"]) if parsed["statement_end_date"] else None


def _mark_existing_duplicates(db: Session, company_id: str, bank_account_id: str,
                              parsed: dict[str, Any]) -> None:
    """Annotate likely cross-import duplicates without dropping ambiguous rows."""
    for row in parsed["rows"]:
        if not row.get("valid"):
            continue
        fingerprint = row.get("duplicate_fingerprint")
        known = None
        if fingerprint:
            known = db.execute(select(BankTransaction.id).where(
                BankTransaction.company_id == company_id,
                BankTransaction.bank_account_id == bank_account_id,
                BankTransaction.reference_fingerprint == fingerprint,
            )).scalar_one_or_none()
        else:
            potential = db.execute(select(BankTransaction).where(
                BankTransaction.company_id == company_id,
                BankTransaction.bank_account_id == bank_account_id,
                BankTransaction.transaction_date == date.fromisoformat(row["transaction_date"]),
                BankTransaction.signed_amount_paise == row["signed_amount_paise"],
            )).scalars().all()
            known = next((item.id for item in potential if not item.reference_number and
                          _normal(item.description) == _normal(row["description"])), None)
        if known:
            warning = ("This exact transaction reference was imported earlier and will be skipped."
                       if fingerprint else
                       "A similar transaction without a unique bank reference exists; it will be retained and marked for review.")
            row.setdefault("warnings", []).append(warning)


def preview_statement(db: Session, *, company_id: str, user_id: str, bank_account_id: str,
                      filename: str, content: bytes) -> dict[str, Any]:
    account = _bank_account(db, company_id, bank_account_id)
    if not account.is_active:
        raise ValidationError("Activate the bank account before importing a new statement.")
    if len(content) > settings.max_bank_statement_size_bytes:
        raise ValidationError("Statement CSV exceeds the configured upload size limit.")
    name = safe_original_filename(filename)
    if not name.casefold().endswith(".csv"):
        raise ValidationError("Only CSV bank statements are supported.")
    try:
        parsed = parse_statement_csv(content, max_rows=settings.max_bank_statement_rows,
                                     max_field_bytes=settings.max_bank_statement_field_bytes)
    except CSVStatementError as exc:
        raise ValidationError(str(exc)) from exc
    _mark_existing_duplicates(db, company_id, bank_account_id, parsed)
    digest = hashlib.sha256(content).hexdigest()
    prior = db.execute(select(BankStatementImportBatch).where(
        BankStatementImportBatch.company_id == company_id,
        BankStatementImportBatch.bank_account_id == bank_account_id,
        BankStatementImportBatch.source_sha256 == digest,
    )).scalar_one_or_none()
    if prior:
        return batch_out(prior)

    from app.models.base import new_uuid
    batch_id = new_uuid()
    storage_key, _ = store_statement(company_id, batch_id, content)
    batch = BankStatementImportBatch(company_id=company_id, id=batch_id, bank_account_id=bank_account_id,
                                     created_by_user_id=user_id, original_filename=name, source_sha256=digest,
                                     source_storage_key=storage_key, status="PREVIEW")
    _apply_parsed(batch, parsed)
    db.add(batch)
    record_audit_event(db, company_id=company_id, actor_user_id=user_id, actor_type="USER",
                       action="BANK_STATEMENT_PREVIEW_CREATED", entity_type="BankStatementImportBatch",
                       entity_id=batch.id, summary="Created a private CSV statement preview; no transactions imported.",
                       details_json={"filename": name, "sha256": digest, "rows": batch.row_count,
                                     "valid_rows": batch.valid_row_count, "invalid_rows": batch.invalid_row_count})
    try:
        db.commit()
    except Exception:
        db.rollback()
        remove_statement(company_id, storage_key)
        existing = db.execute(select(BankStatementImportBatch).where(
            BankStatementImportBatch.company_id == company_id,
            BankStatementImportBatch.bank_account_id == bank_account_id,
            BankStatementImportBatch.source_sha256 == digest,
        )).scalar_one_or_none()
        if existing:
            return batch_out(existing)
        raise
    db.refresh(batch)
    return batch_out(batch)


def update_mapping(db: Session, *, company_id: str, user_id: str, batch_id: str,
                   mapping: dict[str, str]) -> dict[str, Any]:
    batch = _get_batch(db, company_id, batch_id)
    if batch.status != "PREVIEW":
        raise ConflictError("Only a statement preview can be remapped.")
    content = read_statement(company_id, batch.source_storage_key, batch.source_sha256)
    try:
        parsed = parse_statement_csv(content, mapping=mapping, max_rows=settings.max_bank_statement_rows,
                                     max_field_bytes=settings.max_bank_statement_field_bytes)
    except CSVStatementError as exc:
        raise ValidationError(str(exc)) from exc
    _apply_parsed(batch, parsed)
    record_audit_event(db, company_id=company_id, actor_user_id=user_id, actor_type="USER",
                       action="BANK_STATEMENT_MAPPING_UPDATED", entity_type="BankStatementImportBatch",
                       entity_id=batch.id, summary="Updated CSV transaction column mapping before import.",
                       details_json={"mapping": batch.mapping_json})
    db.commit()
    db.refresh(batch)
    return batch_out(batch)


def get_batch(db: Session, company_id: str, batch_id: str) -> dict[str, Any]:
    return batch_out(_get_batch(db, company_id, batch_id))


def list_batches(db: Session, company_id: str, bank_account_id: str | None = None) -> list[dict[str, Any]]:
    query = select(BankStatementImportBatch).where(BankStatementImportBatch.company_id == company_id)
    if bank_account_id:
        query = query.where(BankStatementImportBatch.bank_account_id == bank_account_id)
    rows = db.execute(query.order_by(BankStatementImportBatch.created_at.desc()).limit(100)).scalars().all()
    return [batch_out(row, include_rows=False) for row in rows]


def confirm_import(db: Session, *, company_id: str, user_id: str, batch_id: str) -> dict[str, Any]:
    batch = db.execute(select(BankStatementImportBatch).where(
        BankStatementImportBatch.company_id == company_id,
        BankStatementImportBatch.id == batch_id,
    ).with_for_update()).scalar_one_or_none()
    if batch is None:
        raise NotFoundError("Statement import batch not found.")
    if batch.status == "IMPORTED":
        return batch_out(batch)
    if batch.status != "PREVIEW":
        raise ConflictError("This statement batch cannot be imported in its current state.")
    content = read_statement(company_id, batch.source_storage_key, batch.source_sha256)
    try:
        parsed = parse_statement_csv(content, mapping=batch.mapping_json,
                                     max_rows=settings.max_bank_statement_rows,
                                     max_field_bytes=settings.max_bank_statement_field_bytes)
    except CSVStatementError as exc:
        raise ValidationError("The stored statement could not be safely revalidated.") from exc
    _mark_existing_duplicates(db, company_id, batch.bank_account_id, parsed)
    _apply_parsed(batch, parsed)
    rows = parsed["rows"]
    if not parsed["valid_row_count"]:
        raise ValidationError("No valid statement rows are available to import.", details={"invalid_rows": parsed["invalid_row_count"]})
    imported = 0
    duplicate_skipped = 0
    imported_debits = 0
    imported_credits = 0
    seen_fingerprints: set[str] = set()
    for row in rows:
        if not row.get("valid"):
            continue
        fingerprint = row.get("duplicate_fingerprint")
        if fingerprint and fingerprint in seen_fingerprints:
            duplicate_skipped += 1
            continue
        if fingerprint:
            seen_fingerprints.add(fingerprint)
            existing = db.execute(select(BankTransaction.id).where(
                BankTransaction.company_id == company_id,
                BankTransaction.bank_account_id == batch.bank_account_id,
                BankTransaction.reference_fingerprint == fingerprint,
            )).scalar_one_or_none()
            if existing:
                duplicate_skipped += 1
                continue
        warnings = row.get("warnings", [])
        possible_duplicate = any("Possible duplicate" in warning or "similar transaction" in warning.casefold()
                                 for warning in warnings)
        txn = BankTransaction(
            company_id=company_id, bank_account_id=batch.bank_account_id, batch_id=batch.id,
            transaction_date=date.fromisoformat(row["transaction_date"]),
            value_date=date.fromisoformat(row["value_date"]) if row.get("value_date") else None,
            description=row["description"], reference_number=row.get("reference_number"),
            debit_paise=row["debit_paise"], credit_paise=row["credit_paise"],
            signed_amount_paise=row["signed_amount_paise"], running_balance_paise=row.get("running_balance_paise"),
            currency="INR", source_row_number=row["source_row_number"], source_data_json=row.get("source_data", {}),
            reference_fingerprint=fingerprint, status="DUPLICATE_CANDIDATE" if possible_duplicate else "UNMATCHED",
        )
        db.add(txn)
        imported += 1
        imported_debits += row["debit_paise"]
        imported_credits += row["credit_paise"]
    result = {"accepted_rows": imported, "invalid_rows": parsed["invalid_row_count"],
              "known_duplicate_rows_skipped": duplicate_skipped,
              "accepted_debit_total_paise": imported_debits, "accepted_credit_total_paise": imported_credits}
    batch.status = "IMPORTED"
    batch.import_result_json = result
    batch.imported_at = datetime.now(timezone.utc)
    record_audit_event(db, company_id=company_id, actor_user_id=user_id, actor_type="USER",
                       action="BANK_STATEMENT_IMPORTED", entity_type="BankStatementImportBatch",
                       entity_id=batch.id, summary="Imported the explicitly confirmed valid statement rows.",
                       details_json=result)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        imported_batch = db.execute(select(BankStatementImportBatch).where(
            BankStatementImportBatch.company_id == company_id, BankStatementImportBatch.id == batch_id)).scalar_one_or_none()
        if imported_batch and imported_batch.status == "IMPORTED":
            return batch_out(imported_batch)
        raise ConflictError("The statement import conflicted with another request; retry to see its final state.") from exc
    db.refresh(batch)
    return batch_out(batch)


def _fingerprint_reference(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.casefold())


def _journal_reference_matches(reference: str, entry: JournalEntry, voucher: Voucher | None) -> bool:
    needle = _fingerprint_reference(reference)
    if not needle:
        return False
    corpus = _fingerprint_reference(f"{entry.entry_number} {entry.narration} {voucher.voucher_number if voucher else ''}")
    return needle in corpus


def _normal(value: str) -> str:
    normalized = " ".join(re.sub(r"[^a-z0-9]+", " ", value.casefold()).split())
    return re.sub(r"^(?:(?:neft|imps|rtgs|upi|ach|ecs|nach|pos|atm)\s+)+", "", normalized).strip()


_MATCH_WINDOW_DAYS = 30
_NARRATION_SUGGESTION_THRESHOLD = 0.68
MATCHING_ENGINE_VERSION = "2.0"


def _build_candidates(db: Session, company_id: str, txn: BankTransaction) -> list[dict[str, Any]]:
    bank = _bank_account(db, company_id, txn.bank_account_id)
    if not bank.ledger_account_id:
        return []
    rows = db.execute(select(JournalEntry, JournalLine, Voucher, Vendor).join(
        JournalLine, (JournalLine.company_id == JournalEntry.company_id) & (JournalLine.journal_entry_id == JournalEntry.id)
    ).outerjoin(Voucher, (Voucher.company_id == JournalEntry.company_id) & (Voucher.id == JournalEntry.voucher_id))
     .outerjoin(Vendor, (Vendor.company_id == Voucher.company_id) & (Vendor.id == Voucher.vendor_id))
     .where(JournalEntry.company_id == company_id, JournalEntry.status == JournalStatus.POSTED.value,
            JournalLine.company_id == company_id, JournalLine.account_id == bank.ledger_account_id)).all()
    results = []
    txn_dates = [txn.transaction_date] + ([txn.value_date] if txn.value_date else [])
    tx_ref = txn.reference_number or ""
    grouped: dict[str, tuple[JournalEntry, Voucher | None, Vendor | None, int]] = {}
    for entry, line, voucher, vendor in rows:
        debit_paise = int((Decimal(line.debit_amount) * 100).to_integral_value())
        credit_paise = int((Decimal(line.credit_amount) * 100).to_integral_value())
        prior = grouped.get(entry.id)
        grouped[entry.id] = (entry, voucher, vendor, (prior[3] if prior else 0) + debit_paise - credit_paise)
    already_reconciled = set(db.execute(select(BankReconciliation.candidate_record_id).where(
        BankReconciliation.company_id == company_id, BankReconciliation.status == "CONFIRMED",
        BankReconciliation.transaction_id != txn.id,
    )).scalars().all())
    for entry, voucher, vendor, journal_signed in grouped.values():
        if entry.id in already_reconciled:
            continue
        txn_signed = txn.signed_amount_paise
        amount_equal = abs(journal_signed) == abs(txn_signed)
        direction_equal = (journal_signed > 0) == (txn_signed > 0)
        if journal_signed == 0 or txn_signed == 0 or not direction_equal:
            # A reference is useful evidence but can never override debit/credit direction.
            continue
        ref_equal = _journal_reference_matches(tx_ref, entry, voucher)
        days = min(abs((transaction_date - entry.posting_date).days) for transaction_date in txn_dates)
        vendor_equal = bool(vendor and _normal(vendor.legal_name) and _normal(vendor.legal_name) in _normal(txn.description))
        narration = _normal(txn.description)
        entry_text = _normal(f"{entry.narration} {vendor.legal_name if vendor else ''}")
        narration_similarity = SequenceMatcher(None, narration, entry_text, autojunk=False).ratio() if narration and entry_text else 0.0
        # Narration may broaden candidate discovery, but never replaces amount/direction.
        if not ref_equal and not (amount_equal and days <= _MATCH_WINDOW_DAYS) and not (
                amount_equal and days <= 7 and narration_similarity >= _NARRATION_SUGGESTION_THRESHOLD):
            continue
        signals = []
        breakdown = {"amount": 0, "direction": 0, "reference": 0, "date": 0, "narration": 0, "counterparty": 0}
        if amount_equal:
            signals.append("exact_amount"); breakdown["amount"] = 40
        else:
            signals.append("amount_mismatch")
        if direction_equal:
            signals.append("direction_matches"); breakdown["direction"] = 20
        if ref_equal:
            signals.append("reference_matches"); breakdown["reference"] = 30
        if days <= 3:
            signals.append("date_within_3_days"); breakdown["date"] = 10
        elif days <= 7:
            signals.append("date_within_7_days"); breakdown["date"] = 7
        elif days <= _MATCH_WINDOW_DAYS:
            signals.append("date_within_30_days"); breakdown["date"] = 3
        else:
            signals.append("date_outside_30_days")
        if narration_similarity >= _NARRATION_SUGGESTION_THRESHOLD:
            signals.append("narration_similar"); breakdown["narration"] = 5
        elif narration_similarity >= 0.40:
            signals.append("narration_partially_similar"); breakdown["narration"] = 3
        if vendor_equal:
            signals.append("vendor_name_matches"); breakdown["counterparty"] = 5
        breakdown["narration_similarity_percent"] = round(narration_similarity * 100)
        score = min(sum(breakdown.values()), 100)
        category = "STRONG" if score >= 85 else "POSSIBLE" if score >= 60 else "WEAK"
        reason = ("Posted journal entry matches amount, bank direction, and transaction reference." if amount_equal and ref_equal
                  else "Transaction reference matches a posted journal entry; verify date and source details." if ref_equal
                  else "Amount, bank direction, and date proximity align with a posted journal entry; confirm the source reference.")
        results.append({"candidate_record_id": entry.id, "category": category, "score": score,
                        "match_signals": signals, "score_breakdown": breakdown,
                        "amount_difference_paise": abs(abs(txn_signed) - abs(journal_signed)),
                        "date_difference_days": days, "explanation": reason})
    results.sort(key=lambda row: (-row["score"], row["date_difference_days"], row["candidate_record_id"]))
    return results


def reconcile_transaction(db: Session, *, company_id: str, transaction_id: str, user_id: str) -> dict[str, Any]:
    txn = db.execute(select(BankTransaction).where(BankTransaction.company_id == company_id,
                                                   BankTransaction.id == transaction_id).with_for_update()).scalar_one_or_none()
    if txn is None:
        raise NotFoundError("Bank transaction not found.")
    if txn.status in {"IGNORED", "NEEDS_INVESTIGATION"}:
        raise ConflictError("This transaction has a human-set status; reopen it before rerunning reconciliation.")
    reconciliation = db.execute(select(BankReconciliation).where(
        BankReconciliation.company_id == company_id, BankReconciliation.transaction_id == txn.id,
    )).scalar_one_or_none()
    proposed = _build_candidates(db, company_id, txn)
    existing = {row.candidate_record_id: row for row in db.execute(select(BankReconciliationCandidate).where(
        BankReconciliationCandidate.company_id == company_id,
        BankReconciliationCandidate.transaction_id == txn.id,
    )).scalars().all()}
    current_ids = set()
    changed_confirmed = False
    for item in proposed:
        current_ids.add(item["candidate_record_id"])
        candidate = existing.get(item["candidate_record_id"])
        if candidate and candidate.status in {"REJECTED", "CONFIRMED"}:
            stable_signals = {"exact_amount", "amount_mismatch", "direction_matches", "reference_matches",
                "date_within_3_days", "date_within_7_days", "date_within_30_days", "date_outside_30_days", "vendor_name_matches"}
            old_core = set(candidate.match_signals_json or []) & stable_signals
            new_core = set(item["match_signals"]) & stable_signals
            if candidate.status == "CONFIRMED" and (old_core != new_core
                    or candidate.amount_difference_paise != item["amount_difference_paise"]
                    or candidate.date_difference_days != item["date_difference_days"]
                    or (candidate.score_breakdown_json and candidate.score_breakdown_json != item["score_breakdown"])):
                changed_confirmed = True
            continue
        if candidate is None:
            candidate = BankReconciliationCandidate(company_id=company_id, transaction_id=txn.id,
                                                    candidate_type="JOURNAL_ENTRY", candidate_record_id=item["candidate_record_id"])
            db.add(candidate)
        candidate.category = item["category"]
        candidate.score = item["score"]
        candidate.match_signals_json = item["match_signals"]
        candidate.amount_difference_paise = item["amount_difference_paise"]
        candidate.date_difference_days = item["date_difference_days"]
        candidate.score_breakdown_json = item["score_breakdown"]
        candidate.explanation = item["explanation"]
        candidate.status = "PROPOSED"
    for record_id, candidate in existing.items():
        if record_id not in current_ids and candidate.status == "PROPOSED":
            candidate.status = "STALE"
    if reconciliation and reconciliation.status == "CONFIRMED":
        if changed_confirmed or (reconciliation.candidate_id and reconciliation.candidate_id not in current_ids):
            reconciliation.status = "REVIEW_REQUIRED"
            txn.status = "NEEDS_INVESTIGATION"
            record_audit_event(db, company_id=company_id, actor_user_id=None, actor_type="SYSTEM",
                               action="BANK_RECONCILIATION_REVIEW_REQUIRED", entity_type="BankReconciliation",
                               entity_id=reconciliation.id, summary="Confirmed reconciliation candidate changed and requires human review.",
                               details_json={"transaction_id": txn.id, "candidate_id": reconciliation.candidate_id})
        db.commit()
        return transaction_out(db, company_id, txn)
    if txn.status not in {"DUPLICATE_CANDIDATE", "NEEDS_INVESTIGATION"}:
        txn.status = "UNMATCHED"
    record_audit_event(db, company_id=company_id, actor_user_id=user_id, actor_type="USER",
                       action="BANK_RECONCILIATION_RERUN", entity_type="BankTransaction", entity_id=txn.id,
                       summary="Ran deterministic matching against eligible posted journal lines.",
                       details_json={"candidate_count": len(proposed), "match_source": "POSTED_JOURNAL_LINE",
                                     "matching_engine_version": MATCHING_ENGINE_VERSION})
    db.commit()
    return transaction_out(db, company_id, txn)


def transaction_out(db: Session, company_id: str, txn: BankTransaction) -> dict[str, Any]:
    candidates = db.execute(select(BankReconciliationCandidate).where(
        BankReconciliationCandidate.company_id == company_id,
        BankReconciliationCandidate.transaction_id == txn.id,
    ).order_by(BankReconciliationCandidate.score.desc(), BankReconciliationCandidate.id)).scalars().all()
    result = db.execute(select(BankReconciliation).where(
        BankReconciliation.company_id == company_id, BankReconciliation.transaction_id == txn.id,
    )).scalar_one_or_none()
    entries = {row.id: row for row in db.execute(select(JournalEntry).where(
        JournalEntry.company_id == company_id,
        JournalEntry.id.in_([candidate.candidate_record_id for candidate in candidates]),
    )).scalars().all()} if candidates else {}
    vouchers = {row.id: row for row in db.execute(select(Voucher).where(
        Voucher.company_id == company_id,
        Voucher.id.in_([entry.voucher_id for entry in entries.values() if entry.voucher_id]),
    )).scalars().all()} if entries else {}
    bank_account = _bank_account(db, company_id, txn.bank_account_id)
    entry_amounts: dict[str, int] = {}
    if entries and bank_account.ledger_account_id:
        for entry_id, debit, credit in db.execute(select(JournalLine.journal_entry_id,
                JournalLine.debit_amount, JournalLine.credit_amount).where(
                    JournalLine.company_id == company_id, JournalLine.account_id == bank_account.ledger_account_id,
                    JournalLine.journal_entry_id.in_(entries))):
            entry_amounts[entry_id] = entry_amounts.get(entry_id, 0) + int((Decimal(debit) - Decimal(credit)) * 100)
    proposed = [row for row in candidates if row.status == "PROPOSED"]
    if result and result.status == "CONFIRMED":
        outcome = "ALREADY_RECONCILED"
    elif len(proposed) > 1 and proposed[0].score - proposed[1].score <= 10:
        outcome = "AMBIGUOUS_MATCH"
    elif proposed and proposed[0].score == 100:
        outcome = "EXACT_MATCH_CANDIDATE"
    elif proposed and proposed[0].score >= 85:
        outcome = "HIGH_CONFIDENCE_CANDIDATE"
    elif proposed:
        outcome = "POSSIBLE_MATCH"
    elif txn.status in {"NEEDS_INVESTIGATION", "DUPLICATE_CANDIDATE"}:
        outcome = "REVIEW_REQUIRED"
    else:
        outcome = "NO_MATCH"
    batch = db.execute(select(BankStatementImportBatch).where(
        BankStatementImportBatch.company_id == company_id, BankStatementImportBatch.id == txn.batch_id)).scalar_one_or_none()
    return {"id": txn.id, "bank_account_id": txn.bank_account_id, "batch_id": txn.batch_id,
            "transaction_date": txn.transaction_date.isoformat(), "value_date": txn.value_date.isoformat() if txn.value_date else None,
            "description": txn.description, "reference_number": txn.reference_number,
            "debit_paise": txn.debit_paise, "credit_paise": txn.credit_paise,
            "signed_amount_paise": txn.signed_amount_paise,
            "debit": _money_from_paise(txn.debit_paise), "credit": _money_from_paise(txn.credit_paise),
            "signed_amount": _money_from_paise(txn.signed_amount_paise),
            "running_balance_paise": txn.running_balance_paise,
            "running_balance": _money_from_paise(txn.running_balance_paise),
            "currency": txn.currency, "source_row_number": txn.source_row_number, "status": txn.status,
            "matching_outcome": outcome, "import_filename": batch.original_filename if batch else None,
            "original_values": txn.source_data_json,
            "candidates": [{"id": row.id, "candidate_record_id": row.candidate_record_id,
                            "candidate_type": row.candidate_type, "category": row.category, "score": row.score,
                            "candidate_number": entries[row.candidate_record_id].entry_number if row.candidate_record_id in entries else None,
                            "candidate_date": entries[row.candidate_record_id].posting_date.isoformat() if row.candidate_record_id in entries else None,
                            "candidate_signed_amount_paise": entry_amounts.get(row.candidate_record_id),
                            "candidate_signed_amount": _money_from_paise(entry_amounts.get(row.candidate_record_id)),
                            "candidate_description": entries[row.candidate_record_id].narration if row.candidate_record_id in entries else None,
                            "voucher_number": vouchers[entries[row.candidate_record_id].voucher_id].voucher_number
                                if row.candidate_record_id in entries and entries[row.candidate_record_id].voucher_id in vouchers else None,
                            "match_signals": row.match_signals_json, "amount_difference_paise": row.amount_difference_paise,
                            "score_breakdown": row.score_breakdown_json,
                            "date_difference_days": row.date_difference_days, "explanation": row.explanation,
                            "status": row.status} for row in candidates],
            "reconciliation": ({"id": result.id, "candidate_id": result.candidate_id,
                                "candidate_record_id": result.candidate_record_id, "status": result.status,
                                "explanation": result.explanation, "updated_at": result.updated_at.isoformat()} if result else None)}


def list_transactions(db: Session, company_id: str, *, bank_account_id: str | None = None,
                      batch_id: str | None = None, transaction_status: str | None = None,
                      direction: str | None = None,
                      start_date: date | None = None, end_date: date | None = None,
                      offset: int = 0, limit: int = 100) -> dict[str, Any]:
    query = select(BankTransaction).where(BankTransaction.company_id == company_id)
    if bank_account_id:
        query = query.where(BankTransaction.bank_account_id == bank_account_id)
    if batch_id:
        query = query.where(BankTransaction.batch_id == batch_id)
    if transaction_status:
        query = query.where(BankTransaction.status == transaction_status)
    if direction == "DEBIT":
        query = query.where(BankTransaction.debit_paise > 0)
    elif direction == "CREDIT":
        query = query.where(BankTransaction.credit_paise > 0)
    if start_date:
        query = query.where(BankTransaction.transaction_date >= start_date)
    if end_date:
        query = query.where(BankTransaction.transaction_date <= end_date)
    total = db.execute(select(func.count()).select_from(query.subquery())).scalar_one()
    rows = db.execute(query.order_by(BankTransaction.transaction_date.desc(), BankTransaction.source_row_number)
                      .offset(offset).limit(limit)).scalars().all()
    return {"items": [transaction_out(db, company_id, row) for row in rows], "total": total, "limit": limit, "offset": offset}


def bank_intelligence_summary(db: Session, company_id: str, *, bank_account_id: str | None = None,
                              batch_id: str | None = None, start_date: date | None = None,
                              end_date: date | None = None, direction: str | None = None,
                              transaction_status: str | None = None) -> dict[str, Any]:
    query = select(BankTransaction).where(BankTransaction.company_id == company_id)
    if bank_account_id:
        query = query.where(BankTransaction.bank_account_id == bank_account_id)
    if batch_id:
        query = query.where(BankTransaction.batch_id == batch_id)
    if start_date:
        query = query.where(BankTransaction.transaction_date >= start_date)
    if end_date:
        query = query.where(BankTransaction.transaction_date <= end_date)
    if direction == "DEBIT":
        query = query.where(BankTransaction.debit_paise > 0)
    elif direction == "CREDIT":
        query = query.where(BankTransaction.credit_paise > 0)
    if transaction_status:
        query = query.where(BankTransaction.status == transaction_status)
    debit_unmatched = BankTransaction.status.in_(("UNMATCHED", "NEEDS_INVESTIGATION", "DUPLICATE_CANDIDATE"))
    filtered = query.with_only_columns(BankTransaction.id).subquery()
    aggregates = db.execute(select(
        func.count(BankTransaction.id),
        func.sum(case((BankTransaction.status == "RECONCILED", 1), else_=0)),
        func.sum(case((debit_unmatched & (BankTransaction.debit_paise > 0), 1), else_=0)),
        func.sum(case((debit_unmatched & (BankTransaction.credit_paise > 0), 1), else_=0)),
        func.sum(case((BankTransaction.status.in_(("NEEDS_INVESTIGATION", "DUPLICATE_CANDIDATE")), 1), else_=0)),
        func.sum(case((BankTransaction.status == "DUPLICATE_CANDIDATE", 1), else_=0)),
        func.sum(case((BankTransaction.status == "RECONCILED", BankTransaction.debit_paise), else_=0)),
        func.sum(case((BankTransaction.status == "RECONCILED", BankTransaction.credit_paise), else_=0)),
        func.sum(case((debit_unmatched, BankTransaction.debit_paise), else_=0)),
        func.sum(case((debit_unmatched, BankTransaction.credit_paise), else_=0)),
    ).select_from(BankTransaction).where(BankTransaction.id.in_(select(filtered.c.id))))
    values = aggregates.one()
    counts = [int(value or 0) for value in values]
    review_ids = set(db.execute(select(BankTransaction.id).where(
        BankTransaction.company_id == company_id, BankTransaction.id.in_(select(filtered.c.id)),
        BankTransaction.status.in_(("NEEDS_INVESTIGATION", "DUPLICATE_CANDIDATE")))).scalars().all())
    multiple_candidate_ids = select(BankReconciliationCandidate.transaction_id).where(
        BankReconciliationCandidate.company_id == company_id, BankReconciliationCandidate.status == "PROPOSED",
        BankReconciliationCandidate.transaction_id.in_(select(filtered.c.id))).group_by(
            BankReconciliationCandidate.transaction_id).having(func.count(BankReconciliationCandidate.id) > 1)
    review_ids.update(db.execute(multiple_candidate_ids).scalars().all())
    counts[4] = len(review_ids)
    # Summary uses imported statement transaction values only. It does not infer equal bank/book balances.
    filtered_ids = select(filtered.c.id)
    recent_query = select(BankReconciliation, BankTransaction).join(
        BankTransaction, (BankTransaction.company_id == BankReconciliation.company_id) &
        (BankTransaction.id == BankReconciliation.transaction_id)).where(
            BankReconciliation.company_id == company_id, BankTransaction.id.in_(filtered_ids))
    recent = db.execute(recent_query.order_by(BankReconciliation.updated_at.desc()).limit(10)).all()
    accounts_query = select(BankAccount).where(BankAccount.company_id == company_id)
    if bank_account_id:
        accounts_query = accounts_query.where(BankAccount.id == bank_account_id)
    account_rows = db.execute(accounts_query.order_by(BankAccount.display_name)).scalars().all()
    as_of = end_date or date.today()
    balance_comparisons = []
    for account in account_rows:
        latest_statement = db.execute(select(BankTransaction).where(
            BankTransaction.company_id == company_id, BankTransaction.bank_account_id == account.id,
            BankTransaction.transaction_date <= as_of, BankTransaction.running_balance_paise.is_not(None),
        ).order_by(BankTransaction.transaction_date.desc(), BankTransaction.source_row_number.desc()).limit(1)).scalar_one_or_none()
        book_balance_paise = None
        if account.ledger_account_id:
            ledger_rows = db.execute(select(JournalLine.debit_amount, JournalLine.credit_amount).join(
                JournalEntry, (JournalEntry.company_id == JournalLine.company_id) &
                (JournalEntry.id == JournalLine.journal_entry_id)).where(
                    JournalLine.company_id == company_id, JournalLine.account_id == account.ledger_account_id,
                    JournalEntry.company_id == company_id, JournalEntry.status == JournalStatus.POSTED.value,
                    JournalEntry.posting_date <= as_of)).all()
            book_balance_paise = sum(int((Decimal(debit) - Decimal(credit)) * 100) for debit, credit in ledger_rows)
        balance_comparisons.append({
            "bank_account_id": account.id, "bank_account_name": account.display_name,
            "statement_closing_balance_paise": latest_statement.running_balance_paise if latest_statement else None,
            "statement_balance_date": latest_statement.transaction_date.isoformat() if latest_statement else None,
            "statement_batch_id": latest_statement.batch_id if latest_statement else None,
            "book_balance_paise": book_balance_paise, "book_balance_as_of": as_of.isoformat(),
            "difference_paise": (latest_statement.running_balance_paise - book_balance_paise)
                if latest_statement and book_balance_paise is not None else None,
            "note": "Statement balance is the latest imported running-balance snapshot; book balance is from posted lines. A difference requires review and is not auto-corrected.",
        })
    fields = ["total_imported_transactions", "matched_transactions", "unmatched_debits", "unmatched_credits",
              "transactions_requiring_review", "possible_duplicates", "matched_debit_paise", "matched_credit_paise",
              "unmatched_debit_paise", "unmatched_credit_paise"]
    response = dict(zip(fields, counts, strict=True))
    for key in fields[-4:]:
        response[key.removesuffix("_paise")] = _money_from_paise(response[key])
    response["matched_amount_paise"] = response["matched_debit_paise"] + response["matched_credit_paise"]
    response["unmatched_amount_paise"] = response["unmatched_debit_paise"] + response["unmatched_credit_paise"]
    response["balance_comparisons"] = balance_comparisons
    response["recent_activity"] = [{"transaction_id": txn.id, "transaction_date": txn.transaction_date.isoformat(),
        "description": txn.description[:180], "status": reconciliation.status,
        "updated_at": reconciliation.updated_at.isoformat(), "actor_user_id": reconciliation.decided_by_user_id,
        "explanation": reconciliation.explanation[:300]} for reconciliation, txn in recent]
    response["filters"] = {"bank_account_id": bank_account_id, "batch_id": batch_id,
        "start_date": start_date.isoformat() if start_date else None,
        "end_date": end_date.isoformat() if end_date else None, "direction": direction, "status": transaction_status}
    return response


def transaction_detail(db: Session, company_id: str, transaction_id: str) -> dict[str, Any]:
    txn = db.execute(select(BankTransaction).where(BankTransaction.company_id == company_id,
                                                   BankTransaction.id == transaction_id)).scalar_one_or_none()
    if txn is None:
        raise NotFoundError("Bank transaction not found.")
    return transaction_out(db, company_id, txn)


def decide_reconciliation(db: Session, *, company_id: str, transaction_id: str, user_id: str,
                          action: str, candidate_id: str | None, explanation: str | None) -> dict[str, Any]:
    txn = db.execute(select(BankTransaction).where(BankTransaction.company_id == company_id,
                                                   BankTransaction.id == transaction_id).with_for_update()).scalar_one_or_none()
    if txn is None:
        raise NotFoundError("Bank transaction not found.")
    action = action.upper()
    if action in {"REJECT", "IGNORE", "INVESTIGATE", "REOPEN"} and not explanation:
        raise ValidationError("Provide a human explanation for this reconciliation action.")
    reconciliation = db.execute(select(BankReconciliation).where(
        BankReconciliation.company_id == company_id, BankReconciliation.transaction_id == txn.id,
    ).with_for_update()).scalar_one_or_none()
    candidate = None
    if action in {"CONFIRM", "REJECT"}:
        if not candidate_id:
            raise ValidationError("Choose a suggested candidate for this action.")
        candidate = db.execute(select(BankReconciliationCandidate).where(
            BankReconciliationCandidate.company_id == company_id,
            BankReconciliationCandidate.transaction_id == txn.id,
            BankReconciliationCandidate.id == candidate_id,
        ).with_for_update()).scalar_one_or_none()
        if candidate is None:
            raise NotFoundError("Reconciliation candidate not found.")
    if (action == "CONFIRM" and reconciliation is not None and reconciliation.status == "CONFIRMED"
            and txn.status == "RECONCILED" and reconciliation.candidate_id == candidate_id):
        return transaction_detail(db, company_id, txn.id)
    previous = {"transaction_status": txn.status,
                "reconciliation_status": reconciliation.status if reconciliation else None,
                "candidate_id": reconciliation.candidate_id if reconciliation else None}
    if action == "CONFIRM":
        if txn.status in {"IGNORED", "NEEDS_INVESTIGATION", "RECONCILED"}:
            raise ConflictError("Reopen or resolve this transaction before confirming a match.")
        if candidate.status != "PROPOSED":
            raise ConflictError("Only a current proposed candidate can be confirmed.")
        bank_account = _bank_account(db, company_id, txn.bank_account_id)
        entry = db.execute(select(JournalEntry).where(
            JournalEntry.company_id == company_id, JournalEntry.id == candidate.candidate_record_id,
            JournalEntry.status == JournalStatus.POSTED.value,
        ).with_for_update()).scalar_one_or_none()
        if entry is None or bank_account.ledger_account_id is None:
            raise ConflictError("The posted accounting candidate or linked bank ledger is no longer available.")
        linked_lines = db.execute(select(JournalLine.debit_amount, JournalLine.credit_amount).where(
            JournalLine.company_id == company_id, JournalLine.journal_entry_id == entry.id,
            JournalLine.account_id == bank_account.ledger_account_id)).all()
        entry_signed_paise = sum(int((Decimal(debit) - Decimal(credit)) * 100) for debit, credit in linked_lines)
        if (abs(entry_signed_paise) != abs(txn.signed_amount_paise) or
                (entry_signed_paise > 0) != (txn.signed_amount_paise > 0) or candidate.amount_difference_paise != 0):
            raise ConflictError("The bank transaction and posted journal amount or direction do not match exactly.")
        already_used = db.execute(select(BankReconciliation.id).where(
            BankReconciliation.company_id == company_id,
            BankReconciliation.candidate_record_id == candidate.candidate_record_id,
            BankReconciliation.status == "CONFIRMED",
        )).scalar_one_or_none()
        if already_used:
            raise ConflictError("This accounting record is already reconciled to another bank transaction.")
        if reconciliation is None:
            reconciliation = BankReconciliation(company_id=company_id, transaction_id=txn.id,
                                                 decided_by_user_id=user_id, status="CONFIRMED",
                                                 candidate_id=candidate.id, candidate_record_id=candidate.candidate_record_id,
                                                 explanation=explanation or "Human confirmed the suggested posted journal match.")
            db.add(reconciliation)
        else:
            if reconciliation.status not in {"REOPENED", "REVIEW_REQUIRED"}:
                raise ConflictError("This transaction already has a confirmed reconciliation.")
            reconciliation.status = "CONFIRMED"; reconciliation.candidate_id = candidate.id
            reconciliation.candidate_record_id = candidate.candidate_record_id
            reconciliation.explanation = explanation or "Human confirmed the suggested posted journal match."
            reconciliation.decided_by_user_id = user_id
        candidate.status = "CONFIRMED"
        txn.status = "RECONCILED"
        audit_action = "BANK_MATCH_CONFIRMED"
    elif action == "REJECT":
        if candidate.status != "PROPOSED":
            raise ConflictError("Only a proposed candidate can be rejected.")
        candidate.status = "REJECTED"
        audit_action = "BANK_MATCH_REJECTED"
    elif action == "IGNORE":
        if txn.status == "RECONCILED":
            raise ConflictError("Reopen the confirmed reconciliation before ignoring the transaction.")
        txn.status = "IGNORED"
        audit_action = "BANK_TRANSACTION_IGNORED"
    elif action == "INVESTIGATE":
        if txn.status == "RECONCILED":
            raise ConflictError("Reopen the confirmed reconciliation before investigation.")
        txn.status = "NEEDS_INVESTIGATION"
        audit_action = "BANK_TRANSACTION_INVESTIGATION_REQUESTED"
    elif action == "REOPEN":
        if reconciliation is None or reconciliation.status not in {"CONFIRMED", "REVIEW_REQUIRED"}:
            raise ConflictError("Only a confirmed or review-required reconciliation can be reopened.")
        if reconciliation.candidate_id:
            prior = db.get(BankReconciliationCandidate, reconciliation.candidate_id)
            if prior and prior.company_id == company_id:
                prior.status = "PROPOSED"
        reconciliation.status = "REOPENED"
        reconciliation.candidate_id = None
        reconciliation.candidate_record_id = None
        reconciliation.explanation = explanation or "Human reopened reconciliation for review."
        reconciliation.decided_by_user_id = user_id
        txn.status = "UNMATCHED"
        audit_action = "BANK_RECONCILIATION_REOPENED"
    else:
        raise ValidationError("Unsupported reconciliation action.")
    if reconciliation:
        reconciliation.updated_at = datetime.now(timezone.utc)
    record_audit_event(db, company_id=company_id, actor_user_id=user_id, actor_type="USER",
                       action=audit_action, entity_type="BankTransaction", entity_id=txn.id,
                       summary=f"Human {action.casefold()} decision recorded for bank reconciliation.",
                       details_json={"action": action, "candidate_id": candidate.id if candidate else candidate_id,
                                     "matching_engine_version": MATCHING_ENGINE_VERSION if candidate else None,
                                     "explanation": explanation, "previous": previous,
                                     "new_transaction_status": txn.status,
                                     "new_reconciliation_status": reconciliation.status if reconciliation else None})
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ConflictError("Another reconciliation request already allocated this transaction or journal entry.") from exc
    return transaction_detail(db, company_id, txn.id)


def reconciliation_history(db: Session, company_id: str, transaction_id: str) -> list[dict[str, Any]]:
    txn = db.execute(select(BankTransaction).where(BankTransaction.company_id == company_id,
                                                   BankTransaction.id == transaction_id)).scalar_one_or_none()
    if txn is None:
        raise NotFoundError("Bank transaction not found.")
    entity_ids = {txn.id}
    reconciliation = db.execute(select(BankReconciliation).where(
        BankReconciliation.company_id == company_id, BankReconciliation.transaction_id == txn.id,
    )).scalar_one_or_none()
    if reconciliation:
        entity_ids.add(reconciliation.id)
    entity_ids.update(db.execute(select(BankReconciliationCandidate.id).where(
        BankReconciliationCandidate.company_id == company_id,
        BankReconciliationCandidate.transaction_id == txn.id,
    )).scalars().all())
    rows = db.execute(select(AuditLog).where(AuditLog.company_id == company_id,
                                             AuditLog.entity_id.in_(entity_ids))
                      .order_by(AuditLog.created_at.desc()).limit(200)).scalars().all()
    return [{"id": row.id, "action": row.action, "summary": row.summary,
             "details": row.details_json, "actor_type": row.actor_type,
             "actor_user_id": row.actor_user_id, "created_at": row.created_at.isoformat()} for row in rows]
