"""Shared model mixins and primary key / timestamp helpers."""

import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, ForeignKey, ForeignKeyConstraint, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column


def new_uuid() -> str:
    """Generate a new UUID4 string identifier."""
    return str(uuid.uuid4())


def utcnow() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


class TimestampMixin:
    """Standard created_at and updated_at audit columns."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
        nullable=False,
    )


class TenantMixin:
    """Enforces non-null indexed company_id foreign key on every business table."""

    @classmethod
    def tenant_table_args(cls, table_name: str, *constraints: object) -> tuple[object, ...]:
        """Return tenant key uniqueness plus model-specific table constraints.

        The (company_id, id) unique key is intentionally redundant with the global
        primary key: it is the portable target for tenant-scoped composite foreign keys.
        """
        return (
            UniqueConstraint(
                "company_id",
                "id",
                name=f"uq_{table_name}_company_id_id",
            ),
            *constraints,
        )

    @staticmethod
    def tenant_fk(
        local_column: str,
        target_table: str,
        *,
        ondelete: str = "RESTRICT",
        name: str,
    ) -> ForeignKeyConstraint:
        """Create a database-enforced relationship constrained to one company."""
        return ForeignKeyConstraint(
            ["company_id", local_column],
            [f"{target_table}.company_id", f"{target_table}.id"],
            name=name,
            ondelete=ondelete,
        )

    company_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("companies.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
