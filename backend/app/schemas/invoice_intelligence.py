"""Strict invoice extraction, evidence, processing, and review API schemas."""

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class FieldEvidenceOut(BaseModel):
    page_number: int | None = None
    source_text: str | None = None
    bounding_box: list[float] | None = None
    coordinate_system: Literal["normalized_page_0_1"] = "normalized_page_0_1"
    extraction_method: str
    confidence: Decimal = Field(default=Decimal("0"), ge=0, le=1)
    status: Literal["SUPPORTED", "PARTIALLY_SUPPORTED", "NOT_FOUND", "CONFLICTING", "MANUALLY_CORRECTED"]


class ExtractedField(BaseModel):
    value: Any = None
    normalized_value: Any = None
    raw_source_text: str | None = None
    confidence: Decimal = Field(default=Decimal("0"), ge=0, le=1)
    evidence: list[FieldEvidenceOut] = Field(default_factory=list)
    validation_status: Literal["VALID", "INVALID", "UNCHECKED", "MISSING"] = "UNCHECKED"
    manually_corrected: bool = False
    human_verification_required: bool = True


class InvoiceLineOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: ExtractedField = Field(default_factory=ExtractedField)
    hsn_sac_code: ExtractedField = Field(default_factory=ExtractedField)
    quantity: ExtractedField = Field(default_factory=ExtractedField)
    unit: ExtractedField = Field(default_factory=ExtractedField)
    unit_price: ExtractedField = Field(default_factory=ExtractedField)
    discount: ExtractedField = Field(default_factory=ExtractedField)
    taxable_value: ExtractedField = Field(default_factory=ExtractedField)
    gst_rate: ExtractedField = Field(default_factory=ExtractedField)
    cgst: ExtractedField = Field(default_factory=ExtractedField)
    sgst: ExtractedField = Field(default_factory=ExtractedField)
    igst: ExtractedField = Field(default_factory=ExtractedField)
    tax_category: ExtractedField = Field(default_factory=ExtractedField)
    tax_rate: ExtractedField = Field(default_factory=ExtractedField)
    tax_amount: ExtractedField = Field(default_factory=ExtractedField)
    line_total: ExtractedField = Field(default_factory=ExtractedField)


class InvoiceExtractionOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    invoice_number: ExtractedField = Field(default_factory=ExtractedField)
    invoice_date: ExtractedField = Field(default_factory=ExtractedField)
    due_date: ExtractedField = Field(default_factory=ExtractedField)
    document_type: ExtractedField = Field(default_factory=ExtractedField)
    currency: ExtractedField = Field(default_factory=ExtractedField)
    tax_category: ExtractedField = Field(default_factory=ExtractedField)
    purchase_order_number: ExtractedField = Field(default_factory=ExtractedField)
    reverse_charge: ExtractedField = Field(default_factory=ExtractedField)
    place_of_supply: ExtractedField = Field(default_factory=ExtractedField)
    payment_terms: ExtractedField = Field(default_factory=ExtractedField)
    supplier_name: ExtractedField = Field(default_factory=ExtractedField)
    supplier_gstin: ExtractedField = Field(default_factory=ExtractedField)
    supplier_address: ExtractedField = Field(default_factory=ExtractedField)
    supplier_state: ExtractedField = Field(default_factory=ExtractedField)
    supplier_contact: ExtractedField = Field(default_factory=ExtractedField)
    buyer_name: ExtractedField = Field(default_factory=ExtractedField)
    buyer_gstin: ExtractedField = Field(default_factory=ExtractedField)
    buyer_address: ExtractedField = Field(default_factory=ExtractedField)
    buyer_state: ExtractedField = Field(default_factory=ExtractedField)
    subtotal: ExtractedField = Field(default_factory=ExtractedField)
    taxable_value: ExtractedField = Field(default_factory=ExtractedField)
    cgst: ExtractedField = Field(default_factory=ExtractedField)
    sgst: ExtractedField = Field(default_factory=ExtractedField)
    igst: ExtractedField = Field(default_factory=ExtractedField)
    cess: ExtractedField = Field(default_factory=ExtractedField)
    other_charges: ExtractedField = Field(default_factory=ExtractedField)
    discount: ExtractedField = Field(default_factory=ExtractedField)
    round_off: ExtractedField = Field(default_factory=ExtractedField)
    grand_total: ExtractedField = Field(default_factory=ExtractedField)
    amount_payable: ExtractedField = Field(default_factory=ExtractedField)
    line_items: list[InvoiceLineOut] = Field(default_factory=list)
    overall_confidence: Decimal = Field(default=Decimal("0"), ge=0, le=1)
    extraction_method: str = "deterministic-rules"


class ProcessingJobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    document_id: str
    status: str
    engine_name: str | None
    error_code: str | None = None
    error_message: str | None = None
    created_at: datetime
    updated_at: datetime


class ProcessingResultOut(ProcessingJobOut):
    extraction: InvoiceExtractionOut
    pages: list[dict[str, Any]]
    validation: list[dict[str, Any]]
    review_history: list[dict[str, Any]] = Field(default_factory=list)


class ReviewUpdate(BaseModel):
    fields: dict[str, Any] = Field(default_factory=dict)
    line_items: list[dict[str, Any]] | None = None
    mark_reviewed: bool = False

    @field_validator("fields")
    @classmethod
    def restrict_fields(cls, values: dict[str, Any]) -> dict[str, Any]:
        allowed = set(InvoiceExtractionOut.model_fields) - {"line_items"}
        unknown = set(values) - allowed
        if unknown:
            raise ValueError(f"Unsupported invoice fields: {', '.join(sorted(unknown))}")
        return values
