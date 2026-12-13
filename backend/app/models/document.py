"""Document source upload model."""

from enum import StrEnum

from sqlalchemy import CheckConstraint, ForeignKey, ForeignKeyConstraint, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TenantMixin, TimestampMixin, new_uuid


class DocumentStatus(StrEnum):
    """Ingestion lifecycle status of an uploaded invoice source document."""

    UPLOADED = "UPLOADED"
    PARSED = "PARSED"
    EXTRACTED = "EXTRACTED"
    FAILED = "FAILED"


class Document(TenantMixin, TimestampMixin, Base):
    """Uploaded invoice PDF or image file stored for forensic audit."""

    __tablename__ = "documents"
    __table_args__ = TenantMixin.tenant_table_args(
        "documents",
        UniqueConstraint("company_id", "sha256_hash", name="uq_document_company_sha256"),
        CheckConstraint("file_size_bytes > 0", name="ck_documents_positive_file_size"),
        CheckConstraint("page_count > 0", name="ck_documents_positive_page_count"),
        CheckConstraint(
            "ingestion_status IN ('UPLOADED','PARSED','EXTRACTED','FAILED')",
            name="ck_documents_ingestion_status",
        ),
        ForeignKeyConstraint(["company_id", "uploaded_by_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_documents_uploader_membership", ondelete="NO ACTION"),
        ForeignKeyConstraint(
            ["company_id", "upload_operation_id"],
            ["upload_operations.company_id", "upload_operations.id"],
            name="fk_documents_upload_operation_tenant",
            ondelete="RESTRICT",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    upload_operation_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True, unique=True
    )
    uploaded_by_user_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(100), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    storage_path: Mapped[str] = mapped_column(String(500), nullable=False)
    raw_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    page_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    ingestion_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=DocumentStatus.UPLOADED.value,
    )
