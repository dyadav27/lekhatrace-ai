"""Company-scoped upload and retrieval of invoice source documents."""

from fastapi import APIRouter, Depends, File, Query, Response, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.dependencies import TenantContext, get_tenant_context
from app.core.exceptions import ConflictError, NotFoundError, StorageQuotaError
from app.models.company import Company
from app.models.document import Document, DocumentStatus
from app.models.upload_operation import UploadOperation, UploadOperationStatus
from app.schemas.common import PaginatedResponse
from app.schemas.document import DocumentOut
from app.services.audit_service import record_audit_event
from app.services.document_storage import LocalDocumentStorage, StagedDocument
from app.services.upload_controls import company_quota_lock, upload_slot

router = APIRouter()


@router.get("/config")
def upload_configuration(response: Response) -> dict[str, object]:
    """Expose only non-secret validation limits needed by the upload interface."""
    response.headers["Cache-Control"] = "no-store"
    return {
        "max_file_size_bytes": settings.max_upload_file_size_bytes,
        "supported_formats": [".pdf", ".png", ".jpg", ".jpeg"],
        "max_pdf_pages": settings.max_pdf_pages,
        "max_image_width": settings.max_image_width,
        "max_image_height": settings.max_image_height,
        "max_image_pixels": 25_000_000,
        "ocr_engine": settings.ocr_engine,
        "ai_mode": settings.effective_ai_mode,
        "ai_input_mode": settings.gemini_input_mode if settings.effective_ai_mode == "gemini" and settings.gemini_api_key.strip() else "disabled",
        "external_ai_processing": settings.effective_ai_mode == "gemini" and bool(settings.gemini_api_key.strip()),
    }


def _record_duplicate(db: Session, ctx: TenantContext, staged: StagedDocument, existing: Document) -> None:
    record_audit_event(
        db,
        company_id=ctx.company_id,
        actor_user_id=ctx.user.id,
        actor_type="USER",
        action="DOCUMENT_DUPLICATE_REJECTED",
        entity_type="Document",
        entity_id=existing.id,
        summary="Rejected an exact duplicate document upload.",
        details_json={"sha256_hash": staged.sha256_hash, "existing_document_id": existing.id},
    )
    db.commit()


@router.post("", response_model=DocumentOut, status_code=status.HTTP_201_CREATED)
def upload_document(
    file: UploadFile = File(...),
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> DocumentOut:
    """Validate, hash, persist, and audit one company-scoped invoice document."""
    storage = LocalDocumentStorage()
    operation: UploadOperation | None = None
    staged: StagedDocument | None = None
    try:
        with upload_slot():
            staged = storage.stage(
                company_id=ctx.company_id,
                source=file.file,
                filename=file.filename,
                declared_content_type=file.content_type,
                max_bytes=settings.max_upload_file_size_bytes,
            )
            with company_quota_lock(ctx.company_id):
                db.execute(select(Company).where(Company.id == ctx.company_id).with_for_update()).scalar_one()
                existing = db.execute(
                    select(Document).where(
                        Document.company_id == ctx.company_id,
                        Document.sha256_hash == staged.sha256_hash,
                    )
                ).scalar_one_or_none()
                if existing is not None:
                    storage.discard(staged)
                    _record_duplicate(db, ctx, staged, existing)
                    raise ConflictError("This exact document has already been uploaded to this company.", details={"existing_document_id": existing.id})
                pending_operation = db.execute(
                    select(UploadOperation)
                    .where(
                        UploadOperation.company_id == ctx.company_id,
                        UploadOperation.sha256_hash == staged.sha256_hash,
                        UploadOperation.status.in_([
                            UploadOperationStatus.STAGING.value,
                            UploadOperationStatus.PUBLISHING.value,
                            UploadOperationStatus.FAILED.value,
                        ]),
                    )
                    .order_by(UploadOperation.created_at.asc())
                ).scalars().first()
                if pending_operation is not None:
                    storage.discard(staged)
                    raise ConflictError(
                        "An identical upload is already pending recovery or cleanup.",
                        details={"upload_operation_id": pending_operation.id, "status": pending_operation.status},
                    )
                stored_bytes = int(db.execute(select(func.coalesce(func.sum(Document.file_size_bytes), 0)).where(Document.company_id == ctx.company_id)).scalar_one())
                reserved_bytes = int(db.execute(
                    select(func.coalesce(func.sum(UploadOperation.file_size_bytes), 0)).where(
                        UploadOperation.company_id == ctx.company_id,
                        UploadOperation.status.in_([
                            UploadOperationStatus.STAGING.value,
                            UploadOperationStatus.PUBLISHING.value,
                            UploadOperationStatus.FAILED.value,
                        ]),
                    )
                ).scalar_one())
                if stored_bytes + reserved_bytes + staged.file_size_bytes > settings.company_storage_quota_bytes:
                    storage.discard(staged)
                    raise StorageQuotaError(settings.company_storage_quota_bytes)

                operation = UploadOperation(
                    company_id=ctx.company_id,
                    uploaded_by_user_id=ctx.user.id,
                    status=UploadOperationStatus.STAGING.value,
                    staging_name=staged.staging_path.name,
                    storage_key=staged.storage_key,
                    sha256_hash=staged.sha256_hash,
                    file_size_bytes=staged.file_size_bytes,
                    original_filename=staged.original_filename,
                    mime_type=staged.mime_type,
                    page_count=staged.page_count,
                )
                db.add(operation)
                db.commit()
                operation.status = UploadOperationStatus.PUBLISHING.value
                db.commit()

            storage.promote(staged)
            document = Document(
                company_id=ctx.company_id,
                uploaded_by_user_id=ctx.user.id,
                upload_operation_id=operation.id,
                original_filename=staged.original_filename,
                mime_type=staged.mime_type,
                file_size_bytes=staged.file_size_bytes,
                sha256_hash=staged.sha256_hash,
                storage_path=staged.storage_key,
                page_count=staged.page_count,
                ingestion_status=DocumentStatus.UPLOADED.value,
            )
            db.add(document)
            operation.status = UploadOperationStatus.UPLOADED.value
            db.flush()
            from app.services.accounting_workflows import create_for_document
            workflow = create_for_document(db, company_id=ctx.company_id, document_id=document.id, user_id=ctx.user.id)
            from app.services.financial_operations import enqueue_event
            enqueue_event(db, company_id=ctx.company_id, event_type="INVOICE_UPLOADED",
                source_module="Document", source_record_id=document.id,
                metadata={"workflow_id": workflow.id, "mime_type": document.mime_type},
                idempotency_key=f"INVOICE_UPLOADED:{document.id}")
            record_audit_event(
                db, company_id=ctx.company_id, actor_user_id=ctx.user.id, actor_type="USER",
                action="DOCUMENT_UPLOADED", entity_type="Document", entity_id=document.id,
                summary="Uploaded an invoice source document.",
                details_json={"original_filename": document.original_filename, "mime_type": document.mime_type,
                              "file_size_bytes": document.file_size_bytes, "sha256_hash": document.sha256_hash,
                              "upload_operation_id": operation.id},
            )
            db.commit()
            db.refresh(document)
            storage.discard(staged)
            return DocumentOut.model_validate(document)
    except IntegrityError as exc:
        db.rollback()
        if staged is not None and operation is not None:
            duplicate = db.execute(select(Document).where(Document.company_id == ctx.company_id, Document.sha256_hash == staged.sha256_hash)).scalar_one_or_none()
            if duplicate is not None:
                operation = db.get(UploadOperation, operation.id)
                if operation is not None:
                    operation.status = UploadOperationStatus.FAILED.value
                    record_audit_event(
                        db,
                        company_id=ctx.company_id,
                        actor_user_id=ctx.user.id,
                        actor_type="USER",
                        action="UPLOAD_OPERATION_FAILED_DUPLICATE",
                        entity_type="UploadOperation",
                        entity_id=operation.id,
                        summary="Marked a concurrent duplicate upload operation failed.",
                        details_json={"upload_operation_id": operation.id, "sha256_hash": staged.sha256_hash},
                    )
                    db.commit()
                _record_duplicate(db, ctx, staged, duplicate)
                storage.discard(staged)
                raise ConflictError("This exact document has already been uploaded to this company.", details={"existing_document_id": duplicate.id}) from exc
        raise
    except Exception:
        db.rollback()
        # Once an operation is persisted, preserve both names for reconciliation.
        if operation is None and staged is not None:
            storage.discard(staged)
        raise
    finally:
        file.file.close()


@router.get("", response_model=PaginatedResponse[DocumentOut])
def list_documents(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> PaginatedResponse[DocumentOut]:
    """List documents belonging only to the active company."""
    total = int(
        db.execute(select(func.count(Document.id)).where(Document.company_id == ctx.company_id)).scalar_one()
    )
    rows = db.execute(
        select(Document)
        .where(Document.company_id == ctx.company_id)
        .order_by(Document.created_at.desc(), Document.id.desc())
        .limit(limit)
        .offset(offset)
    ).scalars().all()
    return PaginatedResponse[DocumentOut](
        items=[DocumentOut.model_validate(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


def _get_document(document_id: str, company_id: str, db: Session) -> Document:
    document = db.execute(
        select(Document).where(Document.id == document_id, Document.company_id == company_id)
    ).scalar_one_or_none()
    if document is None:
        raise NotFoundError("Document not found.")
    return document


@router.get("/{document_id}", response_model=DocumentOut)
def get_document(
    document_id: str,
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> DocumentOut:
    """Return metadata only when the document belongs to the active company."""
    return DocumentOut.model_validate(_get_document(document_id, ctx.company_id, db))


@router.get("/{document_id}/download")
def download_document(
    document_id: str,
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> FileResponse:
    """Audit and stream the original document using a tenant-checked storage key."""
    document = _get_document(document_id, ctx.company_id, db)
    storage = LocalDocumentStorage()
    path = storage.resolve_key(document.storage_path, company_id=ctx.company_id)
    record_audit_event(
        db,
        company_id=ctx.company_id,
        actor_user_id=ctx.user.id,
        actor_type="USER",
        action="DOCUMENT_ACCESSED",
        entity_type="Document",
        entity_id=document.id,
        summary="Accessed an uploaded invoice source document.",
        details_json={"access": "download"},
    )
    db.commit()
    return FileResponse(
        path,
        media_type=document.mime_type,
        filename=document.original_filename,
        content_disposition_type="attachment",
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"},
    )
