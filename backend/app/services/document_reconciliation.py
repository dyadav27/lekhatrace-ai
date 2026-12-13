"""Dry-run-first, tenant-audited upload storage recovery and cleanup."""

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
import re
from uuid import UUID, uuid5, NAMESPACE_URL

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import DomainError
from app.models.audit import AuditLog
from app.models.company import Company
from app.models.document import Document
from app.models.membership import CompanyMembership
from app.models.upload_operation import UploadOperation, UploadOperationStatus
from app.services.audit_service import record_audit_event
from app.services.document_storage import (
    CONTENT_TYPES, LocalDocumentStorage, StagedDocument, _sha256_file,
)
from app.services.maintenance_lock import reconciliation_lock

logger = logging.getLogger(__name__)
_STAGING_NAME = re.compile(r"^\.staging-[0-9a-f]{32}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_OBJECT_NAME = re.compile(r"^[0-9a-f]{32}\.(?:pdf|png|jpe?g)$")
_ACTIVE = {UploadOperationStatus.STAGING.value, UploadOperationStatus.PUBLISHING.value}
_CLEANABLE = _ACTIVE | {UploadOperationStatus.FAILED.value}


@dataclass(frozen=True)
class ReconciliationFinding:
    category: str
    company_id: str
    path_or_operation: str
    action: str = "none"


def _operation_paths(storage: LocalDocumentStorage, operation: UploadOperation) -> tuple[Path, Path]:
    try:
        if str(UUID(operation.id)) != operation.id.lower():
            raise ValueError("Invalid upload operation ID")
        if str(UUID(operation.company_id)) != operation.company_id.lower():
            raise ValueError("Invalid company ID")
    except (ValueError, AttributeError) as exc:
        raise ValueError("Invalid company path segment") from exc
    if not _STAGING_NAME.fullmatch(operation.staging_name):
        raise ValueError("Invalid staging object reference")
    if not _SHA256.fullmatch(operation.sha256_hash) or operation.file_size_bytes < 1 or operation.page_count < 1:
        raise ValueError("Invalid upload operation metadata")
    extension = Path(operation.storage_key).suffix.lower()
    if CONTENT_TYPES.get(extension) != operation.mime_type:
        raise ValueError("Operation MIME type does not match its object suffix")
    staging = storage.root / operation.company_id / operation.staging_name
    if _is_link(staging.parent) or _is_link(staging):
        raise ValueError("Unexpected symlink in staging path")
    published = storage.resolve_key(operation.storage_key, company_id=operation.company_id, must_exist=False)
    if _is_link(published):
        raise ValueError("Unexpected symlink in published path")
    return staging, published


def _is_link(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def _is_stale(value: datetime, cutoff: datetime) -> bool:
    aware = value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    return aware < cutoff


def _file_matches(path: Path, operation: UploadOperation) -> bool:
    try:
        return (
            not _is_link(path)
            and path.is_file()
            and path.stat().st_size == operation.file_size_bytes
            and _sha256_file(path) == operation.sha256_hash
        )
    except OSError:
        return False


def _record_maintenance_event(
    db: Session,
    *,
    company_id: str,
    entity_id: str,
    entity_type: str,
    action: str,
    outcome: str,
    operator_user_id: str | None,
    details: dict[str, object] | None = None,
) -> None:
    """Append a durable tenant audit event without document content or absolute paths."""
    if operator_user_id is not None:
        membership = db.execute(select(CompanyMembership.id).where(
            CompanyMembership.company_id == company_id,
            CompanyMembership.user_id == operator_user_id,
        )).scalar_one_or_none()
        if membership is None:
            raise ValueError("The supplied operator must be a member of the affected company.")
    values: dict[str, object] = {"outcome": outcome}
    if details:
        values.update(details)
    record_audit_event(
        db,
        company_id=company_id,
        actor_user_id=operator_user_id,
        actor_type="USER" if operator_user_id else "SYSTEM",
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        summary=f"Document storage maintenance: {action.lower().replace('_', ' ')} ({outcome}).",
        details_json=values,
    )
    db.commit()


def _referenced_document(db: Session, company_id: str, storage_key: str) -> bool:
    # Storage keys include a tenant UUID, but check globally so a malformed
    # cross-tenant metadata row still protects the referenced object from deletion.
    return db.execute(select(Document.id).where(Document.storage_path == storage_key)).scalar_one_or_none() is not None


def _committed_document_for_operation(db: Session, operation: UploadOperation) -> bool:
    """Confirm that an operation's published object has its matching durable row."""
    return db.execute(select(Document.id).where(
        Document.company_id == operation.company_id,
        Document.upload_operation_id == operation.id,
        Document.storage_path == operation.storage_key,
        Document.sha256_hash == operation.sha256_hash,
        Document.file_size_bytes == operation.file_size_bytes,
    )).scalar_one_or_none() is not None


def _finalize_operation(
    db: Session, operation: UploadOperation, *, operator_user_id: str | None
) -> Document:
    document = Document(
        company_id=operation.company_id,
        uploaded_by_user_id=operation.uploaded_by_user_id,
        upload_operation_id=operation.id,
        original_filename=operation.original_filename,
        mime_type=operation.mime_type,
        file_size_bytes=operation.file_size_bytes,
        sha256_hash=operation.sha256_hash,
        storage_path=operation.storage_key,
        page_count=operation.page_count,
        ingestion_status="UPLOADED",
    )
    db.add(document)
    operation.status = UploadOperationStatus.UPLOADED.value
    db.flush()
    _record_maintenance_event(
        db,
        company_id=operation.company_id,
        entity_id=operation.id,
        entity_type="UploadOperation",
        action="DOCUMENT_UPLOAD_RECOVERED",
        outcome="success",
        operator_user_id=operator_user_id,
        details={"upload_operation_id": operation.id, "sha256_hash": operation.sha256_hash},
    )
    return document


def _cleanup_operation_files(
    db: Session,
    storage: LocalDocumentStorage,
    operation: UploadOperation,
    *,
    operator_user_id: str | None,
) -> tuple[bool, str]:
    """Delete only hash/size-verified files belonging solely to this operation."""
    if _referenced_document(db, operation.company_id, operation.storage_key):
        return False, "referenced_document"
    other_owner = db.execute(select(UploadOperation.id).where(
        UploadOperation.company_id == operation.company_id,
        UploadOperation.id != operation.id,
        (UploadOperation.storage_key == operation.storage_key)
        | (UploadOperation.staging_name == operation.staging_name),
    )).scalar_one_or_none()
    if other_owner is not None:
        return False, "shared_operation_reference"

    staging, published = _operation_paths(storage, operation)
    for path, label in ((staging, "staging"), (published, "published")):
        if not path.exists():
            continue
        if not _file_matches(path, operation):
            return False, f"{label}_identity_mismatch"
        _record_maintenance_event(
            db,
            company_id=operation.company_id,
            entity_id=operation.id,
            entity_type="UploadOperation",
            action="UPLOAD_FILE_DELETE_STARTED",
            outcome="approved",
            operator_user_id=operator_user_id,
            details={"upload_operation_id": operation.id, "object_kind": label},
        )
        try:
            if label == "staging":
                storage.remove_verified_staging(
                    operation.company_id,
                    operation.staging_name,
                    expected_sha256=operation.sha256_hash,
                    expected_size=operation.file_size_bytes,
                )
            else:
                storage.remove_verified_object(
                    operation.storage_key,
                    company_id=operation.company_id,
                    expected_sha256=operation.sha256_hash,
                    expected_size=operation.file_size_bytes,
                )
        except (OSError, DomainError) as exc:
            _record_maintenance_event(
                db,
                company_id=operation.company_id,
                entity_id=operation.id,
                entity_type="UploadOperation",
                action="UPLOAD_FILE_DELETE_FINISHED",
                outcome="failed",
                operator_user_id=operator_user_id,
                details={"upload_operation_id": operation.id, "object_kind": label, "error_type": type(exc).__name__},
            )
            return False, f"{label}_delete_failed"
        _record_maintenance_event(
            db,
            company_id=operation.company_id,
            entity_id=operation.id,
            entity_type="UploadOperation",
            action="UPLOAD_FILE_DELETE_FINISHED",
            outcome="success",
            operator_user_id=operator_user_id,
            details={"upload_operation_id": operation.id, "object_kind": label},
        )

    if staging.exists() or published.exists() or _referenced_document(db, operation.company_id, operation.storage_key):
        return False, "cleanup_incomplete"
    operation.status = UploadOperationStatus.CLEANED.value
    _record_maintenance_event(
        db,
        company_id=operation.company_id,
        entity_id=operation.id,
        entity_type="UploadOperation",
        action="UPLOAD_OPERATION_CLEANED",
        outcome="success",
        operator_user_id=operator_user_id,
        details={"upload_operation_id": operation.id},
    )
    logger.info("Persisted completed cleanup for upload operation %s", operation.id)
    return True, "cleaned"


def _cleanup_untracked_file(
    db: Session,
    storage: LocalDocumentStorage,
    *,
    company_id: str,
    path: Path,
    storage_key: str,
    staging: bool,
    operator_user_id: str | None,
) -> tuple[bool, str]:
    """Remove a stale generated file only after fresh DB and content checks."""
    if db.get(Company, company_id) is None:
        return False, "unknown_company"
    if staging:
        operation = db.execute(select(UploadOperation.id).where(
            UploadOperation.company_id == company_id,
            UploadOperation.staging_name == path.name,
        )).scalar_one_or_none()
        if operation is not None:
            return False, "operation_reference"
    else:
        if _referenced_document(db, company_id, storage_key):
            return False, "document_reference"
        operation = db.execute(select(UploadOperation.id).where(
            UploadOperation.company_id == company_id,
            UploadOperation.storage_key == storage_key,
        )).scalar_one_or_none()
        if operation is not None:
            return False, "operation_reference"

    if _is_link(path) or not path.is_file():
        return False, "unexpected_path_type"
    expected_size = path.stat().st_size
    expected_hash = _sha256_file(path)
    object_id = str(uuid5(NAMESPACE_URL, f"lekhatrace:{company_id}:{path.name}"))
    _record_maintenance_event(
        db,
        company_id=company_id,
        entity_id=object_id,
        entity_type="StorageObject",
        action="ORPHAN_DELETE_STARTED",
        outcome="approved",
        operator_user_id=operator_user_id,
        details={"storage_key": f"{company_id}/{path.name}", "object_kind": "staging" if staging else "published"},
    )
    try:
        if staging:
            storage.remove_verified_staging(
                company_id, path.name, expected_sha256=expected_hash, expected_size=expected_size
            )
        else:
            storage.remove_verified_object(
                storage_key, company_id=company_id,
                expected_sha256=expected_hash, expected_size=expected_size,
            )
    except (OSError, DomainError) as exc:
        _record_maintenance_event(
            db,
            company_id=company_id,
            entity_id=object_id,
            entity_type="StorageObject",
            action="ORPHAN_DELETE_FINISHED",
            outcome="failed",
            operator_user_id=operator_user_id,
            details={"storage_key": f"{company_id}/{path.name}", "error_type": type(exc).__name__},
        )
        return False, "delete_failed"
    _record_maintenance_event(
        db,
        company_id=company_id,
        entity_id=object_id,
        entity_type="StorageObject",
        action="ORPHAN_DELETE_FINISHED",
        outcome="success",
        operator_user_id=operator_user_id,
        details={"storage_key": f"{company_id}/{path.name}"},
    )
    return True, "deleted"


def reconcile_storage(
    db: Session,
    storage: LocalDocumentStorage,
    *,
    dry_run: bool = True,
    approve_repairs: bool = False,
    approve_destructive_cleanup: bool = False,
    cleanup_orphans: bool = False,
    cleanup_stale_operations: bool = False,
    resume_published: bool = False,
    resume_staging: bool = False,
    operator_user_id: str | None = None,
    stale_after: timedelta = timedelta(hours=1),
    now: datetime | None = None,
) -> dict[str, object]:
    """Report storage gaps; mutations are explicit, tenant-locked, and audited."""
    if not dry_run and not approve_repairs:
        raise ValueError("Explicit repair approval is required.")
    if (cleanup_orphans or cleanup_stale_operations) and not approve_destructive_cleanup:
        raise ValueError("Separate explicit destructive-cleanup approval is required.")
    if (resume_published or resume_staging) and not approve_repairs:
        raise ValueError("Explicit repair approval is required to resume uploads.")

    current = now or datetime.now(timezone.utc)
    cutoff = current - stale_after
    operations = db.execute(select(UploadOperation)).scalars().all()
    documents = db.execute(select(Document)).scalars().all()
    op_by_stage = {(op.company_id, op.staging_name): op for op in operations}
    op_by_key = {(op.company_id, op.storage_key): op for op in operations}
    document_keys = {(doc.company_id, doc.storage_path) for doc in documents}
    findings: list[ReconciliationFinding] = []

    # Detect untracked generated files. Only generated names under known tenant UUIDs
    # are candidates for approved cleanup; unknown entries are report-only.
    if storage.root.exists():
        for company_dir in storage.root.iterdir():
            if _is_link(company_dir) or not company_dir.is_dir():
                findings.append(ReconciliationFinding("UNEXPECTED_STORAGE_ENTRY", "", company_dir.name))
                continue
            company_id = company_dir.name
            try:
                if str(UUID(company_id)) != company_id.lower():
                    raise ValueError
            except ValueError:
                findings.append(ReconciliationFinding("INVALID_COMPANY_DIRECTORY", company_id, company_id))
                continue

            for path in company_dir.iterdir():
                if _is_link(path) or not path.is_file():
                    findings.append(ReconciliationFinding("UNEXPECTED_STORAGE_ENTRY", company_id, path.name))
                    continue
                is_staging = bool(_STAGING_NAME.fullmatch(path.name))
                if not is_staging and not _OBJECT_NAME.fullmatch(path.name):
                    findings.append(ReconciliationFinding("INVALID_STORAGE_OBJECT_NAME", company_id, path.name))
                    continue
                key = f"{company_id}/{path.name}"
                if is_staging:
                    linked_operation = op_by_stage.get((company_id, path.name))
                    if linked_operation is not None:
                        continue
                else:
                    if (company_id, key) in document_keys or (company_id, key) in op_by_key:
                        continue
                category = "ORPHAN_STAGING" if is_staging else "ORPHAN_PUBLISHED"
                action = "none"
                stale = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc) < cutoff
                if cleanup_orphans and stale and not dry_run:
                    with reconciliation_lock(db, company_id, path.name):
                        db.execute(select(Company).where(Company.id == company_id).with_for_update()).scalar_one_or_none()
                        removed, outcome = _cleanup_untracked_file(
                            db, storage, company_id=company_id, path=path, storage_key=key,
                            staging=is_staging, operator_user_id=operator_user_id,
                        )
                    action = outcome
                    if not removed:
                        category = "ORPHAN_CLEANUP_SKIPPED"
                elif cleanup_orphans and stale:
                    action = "would_delete"
                findings.append(ReconciliationFinding(category, company_id, path.name, action))

    for original_operation in operations:
        operation = original_operation
        try:
            staging, published = _operation_paths(storage, operation)
        except (ValueError, DomainError):
            findings.append(ReconciliationFinding("INVALID_OPERATION_PATH", operation.company_id, operation.id))
            continue
        if operation.status == UploadOperationStatus.CLEANED.value:
            if staging.exists() or published.exists():
                findings.append(ReconciliationFinding("FILE_REAPPEARED_AFTER_CLEANUP", operation.company_id, operation.id))
            continue

        stale = _is_stale(operation.created_at, cutoff)
        if operation.status in _ACTIVE:
            has_stage = staging.exists()
            has_published = published.exists()
            if not has_stage and not has_published:
                findings.append(ReconciliationFinding("PENDING_MISSING_FILES", operation.company_id, operation.id))
            if has_stage and not _file_matches(staging, operation):
                findings.append(ReconciliationFinding("STAGING_IDENTITY_MISMATCH", operation.company_id, operation.id))
            if has_published and not _file_matches(published, operation):
                findings.append(ReconciliationFinding("PUBLISHED_HASH_MISMATCH", operation.company_id, operation.id))

            can_resume = stale and (
                (has_published and _file_matches(published, operation) and resume_published)
                or (has_stage and not has_published and _file_matches(staging, operation) and resume_staging)
            )
            if has_published and _file_matches(published, operation):
                findings.append(ReconciliationFinding("PUBLISHED_PENDING_FINALIZATION", operation.company_id, operation.id, "would_resume" if can_resume and dry_run else "none"))
            elif has_stage and not has_published and _file_matches(staging, operation):
                findings.append(ReconciliationFinding("STAGING_PENDING_PUBLICATION", operation.company_id, operation.id, "would_resume" if can_resume and dry_run else "none"))

            if can_resume and not dry_run:
                with reconciliation_lock(db, operation.company_id, operation.id):
                    db.execute(select(Company).where(Company.id == operation.company_id).with_for_update()).scalar_one()
                    locked = db.execute(select(UploadOperation).where(
                        UploadOperation.id == operation.id,
                    ).with_for_update().execution_options(populate_existing=True)).scalar_one()
                    if locked.status not in _ACTIVE:
                        findings.append(ReconciliationFinding("RECOVERY_SKIPPED_STATE_CHANGED", locked.company_id, locked.id))
                        continue
                    try:
                        staged_for_cleanup: StagedDocument | None = None
                        locked_stage, locked_published = _operation_paths(storage, locked)
                        if not locked_published.exists() and resume_staging and locked_stage.exists() and _file_matches(locked_stage, locked):
                            staged_for_cleanup = StagedDocument(
                                staging_path=locked_stage,
                                storage_key=locked.storage_key,
                                sha256_hash=locked.sha256_hash,
                                file_size_bytes=locked.file_size_bytes,
                                mime_type=locked.mime_type,
                                original_filename=locked.original_filename,
                                page_count=locked.page_count,
                            )
                            storage.promote(staged_for_cleanup)
                        if not _file_matches(locked_published, locked):
                            raise ValueError("Published object failed identity verification")
                        duplicate = db.execute(select(Document).where(
                            Document.company_id == locked.company_id,
                            Document.sha256_hash == locked.sha256_hash,
                        )).scalar_one_or_none()
                        existing_for_operation = db.execute(select(Document).where(
                            Document.company_id == locked.company_id,
                            Document.upload_operation_id == locked.id,
                        )).scalar_one_or_none()
                        if existing_for_operation is None and duplicate is not None:
                            locked.status = UploadOperationStatus.FAILED.value
                            _record_maintenance_event(
                                db, company_id=locked.company_id, entity_id=locked.id,
                                entity_type="UploadOperation", action="UPLOAD_RECOVERY_FINISHED",
                                outcome="duplicate_document_exists", operator_user_id=operator_user_id,
                                details={"upload_operation_id": locked.id},
                            )
                            findings.append(ReconciliationFinding("RECOVERY_DUPLICATE", locked.company_id, locked.id, "failed"))
                        elif existing_for_operation is not None:
                            locked.status = UploadOperationStatus.UPLOADED.value
                            _record_maintenance_event(
                                db, company_id=locked.company_id, entity_id=locked.id,
                                entity_type="UploadOperation", action="UPLOAD_RECOVERY_FINISHED",
                                outcome="already_finalized", operator_user_id=operator_user_id,
                                details={"upload_operation_id": locked.id},
                            )
                            findings.append(ReconciliationFinding("RECOVERY_ALREADY_FINALIZED", locked.company_id, locked.id, "verified"))
                        else:
                            _finalize_operation(db, locked, operator_user_id=operator_user_id)
                            findings.append(ReconciliationFinding("UPLOAD_RECOVERED", locked.company_id, locked.id, "recovered"))
                        if existing_for_operation is None and duplicate is None:
                            staged_for_cleanup = staged_for_cleanup or StagedDocument(
                                staging_path=locked_stage,
                                storage_key=locked.storage_key,
                                sha256_hash=locked.sha256_hash,
                                file_size_bytes=locked.file_size_bytes,
                                mime_type=locked.mime_type,
                                original_filename=locked.original_filename,
                                page_count=locked.page_count,
                            )
                            if locked_stage.exists() and _file_matches(locked_stage, locked):
                                storage.discard(staged_for_cleanup)
                                outcome = "success" if not locked_stage.exists() else "failed"
                                _record_maintenance_event(
                                    db, company_id=locked.company_id, entity_id=locked.id,
                                    entity_type="UploadOperation", action="UPLOAD_STAGING_CLEANUP_FINISHED",
                                    outcome=outcome, operator_user_id=operator_user_id,
                                    details={"upload_operation_id": locked.id},
                                )
                    except Exception as exc:
                        db.rollback()
                        _record_maintenance_event(
                            db, company_id=operation.company_id, entity_id=operation.id,
                            entity_type="UploadOperation", action="UPLOAD_RECOVERY_FINISHED",
                            outcome="failed", operator_user_id=operator_user_id,
                            details={"upload_operation_id": operation.id, "error_type": type(exc).__name__},
                        )
                        findings.append(ReconciliationFinding("RECOVERY_FAILED", operation.company_id, operation.id))

        current_operation = db.get(UploadOperation, operation.id) if not dry_run else operation
        if current_operation is None:
            continue
        if current_operation.status in _CLEANABLE and _is_stale(current_operation.created_at, cutoff):
            if cleanup_stale_operations and not dry_run:
                with reconciliation_lock(db, current_operation.company_id, current_operation.id):
                    db.execute(select(Company).where(Company.id == current_operation.company_id).with_for_update()).scalar_one()
                    locked = db.execute(select(UploadOperation).where(
                        UploadOperation.id == current_operation.id,
                    ).with_for_update().execution_options(populate_existing=True)).scalar_one()
                    if locked.status not in _CLEANABLE or _referenced_document(db, locked.company_id, locked.storage_key):
                        findings.append(ReconciliationFinding("STALE_OPERATION_CLEANUP_SKIPPED", locked.company_id, locked.id))
                    else:
                        try:
                            cleaned, outcome = _cleanup_operation_files(
                                db, storage, locked, operator_user_id=operator_user_id
                            )
                        except Exception as exc:
                            db.rollback()
                            _record_maintenance_event(
                                db, company_id=locked.company_id, entity_id=locked.id,
                                entity_type="UploadOperation", action="UPLOAD_OPERATION_CLEANUP_FINISHED",
                                outcome="failed", operator_user_id=operator_user_id,
                                details={"upload_operation_id": locked.id, "error_type": type(exc).__name__},
                            )
                            cleaned, outcome = False, "cleanup_failed"
                        findings.append(ReconciliationFinding("STALE_OPERATION", locked.company_id, locked.id, outcome if cleaned else f"{outcome}"))
            else:
                findings.append(ReconciliationFinding("STALE_OPERATION", current_operation.company_id, current_operation.id, "would_cleanup" if cleanup_stale_operations else "none"))

        if current_operation.status == UploadOperationStatus.UPLOADED.value and staging.exists():
            if cleanup_stale_operations and stale and not dry_run and _file_matches(staging, current_operation):
                with reconciliation_lock(db, current_operation.company_id, f"{current_operation.id}:staging"):
                    locked = db.execute(select(UploadOperation).where(
                        UploadOperation.id == current_operation.id,
                    ).with_for_update().execution_options(populate_existing=True)).scalar_one_or_none()
                    if (
                        locked is not None
                        and locked.status == UploadOperationStatus.UPLOADED.value
                        and _committed_document_for_operation(db, locked)
                    ):
                        try:
                            _record_maintenance_event(
                                db, company_id=locked.company_id, entity_id=locked.id,
                                entity_type="UploadOperation", action="UPLOAD_STAGING_DELETE_STARTED",
                                outcome="approved", operator_user_id=operator_user_id,
                                details={"upload_operation_id": locked.id},
                            )
                            storage.remove_verified_staging(
                                locked.company_id, locked.staging_name,
                                expected_sha256=locked.sha256_hash,
                                expected_size=locked.file_size_bytes,
                            )
                            _record_maintenance_event(
                                db, company_id=locked.company_id, entity_id=locked.id,
                                entity_type="UploadOperation", action="UPLOAD_STAGING_DELETE_FINISHED",
                                outcome="success", operator_user_id=operator_user_id,
                                details={"upload_operation_id": locked.id},
                            )
                            findings.append(ReconciliationFinding("STALE_STAGING_FOR_COMPLETED", locked.company_id, locked.id, "deleted"))
                        except Exception as exc:
                            db.rollback()
                            findings.append(ReconciliationFinding("STALE_STAGING_FOR_COMPLETED", current_operation.company_id, current_operation.id, f"cleanup_failed:{type(exc).__name__}"))
                    else:
                        findings.append(ReconciliationFinding(
                            "STALE_STAGING_FOR_COMPLETED", current_operation.company_id,
                            current_operation.id, "committed_document_not_verified",
                        ))
            else:
                findings.append(ReconciliationFinding("STALE_STAGING_FOR_COMPLETED", current_operation.company_id, current_operation.id, "would_delete" if cleanup_stale_operations and stale else "none"))

    for document in documents:
        try:
            storage.resolve_key(document.storage_path, company_id=document.company_id)
        except (FileNotFoundError, OSError, ValueError, DomainError):
            findings.append(ReconciliationFinding("MISSING_PUBLISHED_FILE", document.company_id, document.id))

    return {
        "dry_run": dry_run,
        "repairs_approved": approve_repairs,
        "destructive_cleanup_approved": approve_destructive_cleanup,
        "orphan_cleanup_enabled": cleanup_orphans,
        "stale_operation_cleanup_enabled": cleanup_stale_operations,
        "resume_published_enabled": resume_published,
        "resume_staging_enabled": resume_staging,
        "findings": [asdict(item) for item in findings],
        "count": len(findings),
    }


if __name__ == "__main__":
    import argparse
    import json
    from app.core.database import SessionLocal

    parser = argparse.ArgumentParser(description="Reconcile invoice document storage safely.")
    parser.add_argument("--apply-repairs", action="store_true")
    parser.add_argument("--resume-published", action="store_true")
    parser.add_argument("--resume-staging", action="store_true")
    parser.add_argument("--cleanup-orphans", action="store_true")
    parser.add_argument("--cleanup-stale-operations", action="store_true")
    parser.add_argument("--approve-destructive-cleanup", action="store_true")
    parser.add_argument("--operator-user-id")
    args = parser.parse_args()
    session = SessionLocal()
    try:
        result = reconcile_storage(
            session, LocalDocumentStorage(),
            dry_run=not args.apply_repairs,
            approve_repairs=args.apply_repairs,
            approve_destructive_cleanup=args.approve_destructive_cleanup,
            cleanup_orphans=args.cleanup_orphans,
            cleanup_stale_operations=args.cleanup_stale_operations,
            resume_published=args.resume_published,
            resume_staging=args.resume_staging,
            operator_user_id=args.operator_user_id,
        )
        print(json.dumps(result, indent=2))
    finally:
        session.close()
