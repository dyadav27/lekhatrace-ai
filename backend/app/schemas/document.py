"""Tenant-scoped invoice document response schemas."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class DocumentOut(BaseModel):
    """Safe document metadata; deliberately omits internal storage paths."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    company_id: str
    uploaded_by_user_id: str | None
    original_filename: str
    mime_type: str
    file_size_bytes: int
    page_count: int
    sha256_hash: str
    ingestion_status: str
    created_at: datetime
    updated_at: datetime
