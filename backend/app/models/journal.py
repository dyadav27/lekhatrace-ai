"""Append-only JournalEntry and JournalLine models with strict immutability guards."""

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    event,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base, MoneyType
from app.core.exceptions import ImmutabilityError
from app.models.base import TenantMixin, new_uuid, utcnow


class JournalStatus(StrEnum):
    """Drafts can be edited until posted; posted entries are corrected by reversal."""

    DRAFT = "DRAFT"
    POSTED = "POSTED"
    REVERSED = "REVERSED"


class JournalEntry(TenantMixin, Base):
    """Immutable, append-only posted double-entry journal header."""

    __tablename__ = "journal_entries"
    __table_args__ = TenantMixin.tenant_table_args(
        "journal_entries",
        UniqueConstraint("company_id", "entry_number", name="uq_journal_entry_company_number"),
        UniqueConstraint("company_id", "voucher_id", name="uq_journal_entry_company_voucher"),
        UniqueConstraint("company_id", "reverses_entry_id", name="uq_journal_entry_one_reversal"),
        ForeignKeyConstraint(["company_id", "voucher_id"], ["vouchers.company_id", "vouchers.id"], name="fk_journal_voucher_company", ondelete="NO ACTION"),
        ForeignKeyConstraint(["company_id", "invoice_id"], ["invoices.company_id", "invoices.id"], name="fk_journal_invoice_company", ondelete="NO ACTION"),
        ForeignKeyConstraint(["company_id", "approval_decision_id"], ["approval_decisions.company_id", "approval_decisions.id"], name="fk_journal_approval_company", ondelete="NO ACTION"),
        ForeignKeyConstraint(["company_id", "reverses_entry_id"], ["journal_entries.company_id", "journal_entries.id"], name="fk_journal_reversal_company", ondelete="RESTRICT"),
        ForeignKeyConstraint(["company_id", "posted_by_user_id"], ["company_memberships.company_id", "company_memberships.user_id"], name="fk_journal_poster_membership", ondelete="NO ACTION"),
        CheckConstraint("total_debit = total_credit", name="ck_journal_entry_balanced"),
        CheckConstraint("total_debit >= 0 AND total_credit >= 0", name="ck_journal_totals_nonnegative"),
        CheckConstraint("status IN ('DRAFT','POSTED','REVERSED')", name="ck_journal_status"),
        CheckConstraint("(is_reversal = 0 AND reverses_entry_id IS NULL) OR (is_reversal = 1 AND reverses_entry_id IS NOT NULL)", name="ck_journal_reversal_reference"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    voucher_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("vouchers.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    invoice_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("invoices.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    approval_decision_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("approval_decisions.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    entry_number: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    posting_date: Mapped[date] = mapped_column(Date, nullable=False)
    narration: Mapped[str] = mapped_column(Text, nullable=False)
    total_debit: Mapped[Decimal] = mapped_column(MoneyType, nullable=False)
    total_credit: Mapped[Decimal] = mapped_column(MoneyType, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=JournalStatus.DRAFT.value)
    is_reversal: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    reverses_entry_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("journal_entries.id", ondelete="RESTRICT"),
        nullable=True,
    )
    reversal_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    posted_by_user_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    )
    posted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)

    lines: Mapped[list["JournalLine"]] = relationship(back_populates="journal_entry", foreign_keys="JournalLine.journal_entry_id")


class JournalLine(TenantMixin, Base):
    """Immutable, append-only double-entry journal line."""

    __tablename__ = "journal_lines"
    __table_args__ = TenantMixin.tenant_table_args(
        "journal_lines",
        TenantMixin.tenant_fk("journal_entry_id", "journal_entries", ondelete="RESTRICT", name="fk_journal_lines_entry_company"),
        ForeignKeyConstraint(["company_id", "account_id"], ["accounts.company_id", "accounts.id"], name="fk_journal_lines_account_company", ondelete="RESTRICT"),
        CheckConstraint("debit_amount >= 0 AND credit_amount >= 0", name="ck_journal_lines_nonnegative"),
        CheckConstraint("NOT (debit_amount > 0 AND credit_amount > 0)", name="ck_journal_lines_one_sided"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    journal_entry_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("journal_entries.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    account_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("accounts.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    debit_amount: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))
    credit_amount: Mapped[Decimal] = mapped_column(MoneyType, nullable=False, default=Decimal("0.00"))
    description: Mapped[str | None] = mapped_column(String(500), nullable=True)

    journal_entry: Mapped["JournalEntry"] = relationship(back_populates="lines", foreign_keys=[journal_entry_id])


def _entry_status(connection: Any, entry_id: str | None) -> str | None:
    if entry_id is None:
        return None
    return connection.execute(
        JournalEntry.__table__.select()
        .with_only_columns(JournalEntry.__table__.c.status)
        .where(JournalEntry.__table__.c.id == entry_id)
    ).scalar_one_or_none()


def _block_posted_entry_update(_mapper: Any, connection: Any, target: JournalEntry) -> None:
    """Allow draft edits, but reject ORM mutations after the persisted entry is posted."""
    if _entry_status(connection, target.id) in {JournalStatus.POSTED.value, JournalStatus.REVERSED.value}:
        raise ImmutabilityError("Posted journal entries are immutable; use a reversal entry.")


def _block_posted_entry_delete(_mapper: Any, connection: Any, target: JournalEntry) -> None:
    """Allow draft cleanup but never delete posted ledger history."""
    if _entry_status(connection, target.id) in {JournalStatus.POSTED.value, JournalStatus.REVERSED.value}:
        raise ImmutabilityError("Posted journal entries are immutable; use a reversal entry.")


def _line_entry_ids(connection: Any, target: JournalLine) -> set[str]:
    ids = {target.journal_entry_id} if target.journal_entry_id else set()
    if target.id is not None:
        old_id = connection.execute(
            JournalLine.__table__.select()
            .with_only_columns(JournalLine.__table__.c.journal_entry_id)
            .where(JournalLine.__table__.c.id == target.id)
        ).scalar_one_or_none()
        if old_id:
            ids.add(old_id)
    return ids


def _block_posted_line_mutation(_mapper: Any, connection: Any, target: JournalLine) -> None:
    """Reject ORM line writes against a posted parent, while keeping drafts editable."""
    if any(
        _entry_status(connection, entry_id) in {JournalStatus.POSTED.value, JournalStatus.REVERSED.value}
        for entry_id in _line_entry_ids(connection, target)
    ):
        raise ImmutabilityError("Posted journal lines are immutable; use a reversal entry.")


event.listen(JournalEntry, "before_update", _block_posted_entry_update)
event.listen(JournalEntry, "before_delete", _block_posted_entry_delete)
event.listen(JournalLine, "before_insert", _block_posted_line_mutation)
event.listen(JournalLine, "before_update", _block_posted_line_mutation)
event.listen(JournalLine, "before_delete", _block_posted_line_mutation)
