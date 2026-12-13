"""Shared Pydantic v2 schemas: pagination, fixed-scale money serialization, and health."""

from decimal import Decimal
from typing import Annotated, Any, Generic, TypeVar

from pydantic import BaseModel, BeforeValidator, PlainSerializer

from app.core.decimal_utils import money_str, round_money

T = TypeVar("T")


def _validate_money_decimal(value: Any) -> Decimal:
    """Parse monetary input into a 2-decimal-place Decimal without float arithmetic."""
    return round_money(value)


def _serialize_money_decimal(value: Decimal) -> str:
    """Serialize monetary Decimal as a fixed 2-decimal string (e.g. '59000.00')."""
    return money_str(value)


MoneyDecimal = Annotated[
    Decimal,
    BeforeValidator(_validate_money_decimal),
    PlainSerializer(_serialize_money_decimal, return_type=str, when_used="json"),
]


class PaginatedResponse(BaseModel, Generic[T]):
    """Standard paginated list response."""

    items: list[T]
    total: int
    limit: int
    offset: int


class HealthResponse(BaseModel):
    """Service and database health status payload."""

    status: str
    database: str
    environment: str
    ai_mode: str
