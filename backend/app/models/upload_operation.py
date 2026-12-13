"""Durable state for recovering interrupted document uploads."""

from enum import StrEnum

from sqlalchemy import CheckConstraint, ForeignKey, ForeignKeyConstraint, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TenantMixin, TimestampMixin, new_uuid


class UploadOperationStatus(StrEnum):
    STAGING = "STAGING"
    PUBLISHING = "PUBLISHING"
    UPLOADED = "UPLOADED"
    FAILED = "FAILED"
    CLEANED = "CLEANED"


class UploadOperation(TenantMixin, TimestampMixin, Base):
    __tablename__ = "upload_operations"
    __table_args__ = TenantMixin.tenant_table_args(
        "upload_operations",
        CheckConstraint("status IN ('STAGING','PUBLISHING','UPLOADED','FAILED','CLEANED')", name="ck_upload_operations_status"),
        CheckConstraint("file_size_bytes > 0", name="ck_upload_operations_positive_size"),
        ForeignKeyConstraint(
            ["company_id", "uploaded_by_user_id"],
            ["company_memberships.company_id", "company_memberships.user_id"],
            name="fk_upload_operations_uploader_membership",
            ondelete="NO ACTION",
        ),
        UniqueConstraint("company_id", "storage_key", name="uq_upload_operations_company_storage_key"),
        UniqueConstraint("company_id", "staging_name", name="uq_upload_operations_company_staging_name"),
        Index("ix_upload_operations_company_hash_status", "company_id", "sha256_hash", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    uploaded_by_user_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("users.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    staging_name: Mapped[str] = mapped_column(String(100), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(500), nullable=False)
    sha256_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(100), nullable=False)
    page_count: Mapped[int] = mapped_column(Integer, nullable=False)
