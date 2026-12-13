"""Store finalized money in paise and enforce posted ledger immutability.

Revision ID: 0003_integer_paise
Revises: fc21f4f8734e
"""

from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa

from app.core.decimal_utils import D, paise
from app.services.migration_preflight import run_integrity_preflight

revision: str = "0003_integer_paise"
down_revision: Union[str, Sequence[str], None] = "fc21f4f8734e"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


MONEY_COLUMNS: dict[str, tuple[str, ...]] = {
    "gstr2b_records": ("taxable_value", "cgst_amount", "sgst_amount", "igst_amount", "total_tax"),
    "gst_reconciliations": ("tax_variance", "taxable_variance"),
    "invoices": (
        "taxable_amount", "cgst_amount", "sgst_amount", "igst_amount", "cess_amount", "round_off", "total_amount"
    ),
    "invoice_line_items": (
        "unit_price", "taxable_amount", "cgst_amount", "sgst_amount", "igst_amount", "line_total"
    ),
    "vouchers": ("total_debit", "total_credit"),
    "voucher_lines": ("debit_amount", "credit_amount"),
    "journal_entries": ("total_debit", "total_credit"),
    "journal_lines": ("debit_amount", "credit_amount"),
}


SQLITE_TRIGGERS = (
    """CREATE TRIGGER trg_journal_entry_insert_draft
    BEFORE INSERT ON journal_entries
    WHEN NEW.status <> 'DRAFT'
    BEGIN SELECT RAISE(ABORT, 'journal entries must begin as drafts'); END""",
    """CREATE TRIGGER trg_journal_entry_immutable_update
    BEFORE UPDATE ON journal_entries
    WHEN OLD.status IN ('POSTED','REVERSED')
    BEGIN SELECT RAISE(ABORT, 'posted journal entries are immutable'); END""",
    """CREATE TRIGGER trg_journal_entry_immutable_delete
    BEFORE DELETE ON journal_entries
    WHEN OLD.status IN ('POSTED','REVERSED')
    BEGIN SELECT RAISE(ABORT, 'posted journal entries cannot be deleted'); END""",
    """CREATE TRIGGER trg_journal_entry_validate_post
    BEFORE UPDATE OF status ON journal_entries
    WHEN OLD.status = 'DRAFT' AND NEW.status IN ('POSTED','REVERSED')
    BEGIN
      SELECT CASE WHEN (SELECT COUNT(*) FROM journal_lines
        WHERE company_id=NEW.company_id AND journal_entry_id=NEW.id) < 2
        THEN RAISE(ABORT, 'posted journal entries require at least two lines') END;
      SELECT CASE WHEN COALESCE((SELECT SUM(debit_amount) FROM journal_lines
        WHERE company_id=NEW.company_id AND journal_entry_id=NEW.id),0) <> NEW.total_debit
        THEN RAISE(ABORT, 'journal debit total does not match lines') END;
      SELECT CASE WHEN COALESCE((SELECT SUM(credit_amount) FROM journal_lines
        WHERE company_id=NEW.company_id AND journal_entry_id=NEW.id),0) <> NEW.total_credit
        THEN RAISE(ABORT, 'journal credit total does not match lines') END;
    END""",
    """CREATE TRIGGER trg_journal_line_insert_guard
    BEFORE INSERT ON journal_lines
    WHEN COALESCE((SELECT status FROM journal_entries
      WHERE company_id=NEW.company_id AND id=NEW.journal_entry_id), 'MISSING') <> 'DRAFT'
    BEGIN SELECT RAISE(ABORT, 'journal lines can only be added to drafts'); END""",
    """CREATE TRIGGER trg_journal_line_update_guard
    BEFORE UPDATE ON journal_lines
    WHEN COALESCE((SELECT status FROM journal_entries
      WHERE company_id=OLD.company_id AND id=OLD.journal_entry_id), 'MISSING') <> 'DRAFT'
      OR COALESCE((SELECT status FROM journal_entries
      WHERE company_id=NEW.company_id AND id=NEW.journal_entry_id), 'MISSING') <> 'DRAFT'
    BEGIN SELECT RAISE(ABORT, 'posted journal lines are immutable'); END""",
    """CREATE TRIGGER trg_journal_line_delete_guard
    BEFORE DELETE ON journal_lines
    WHEN COALESCE((SELECT status FROM journal_entries
      WHERE company_id=OLD.company_id AND id=OLD.journal_entry_id), 'MISSING') <> 'DRAFT'
    BEGIN SELECT RAISE(ABORT, 'posted journal lines cannot be deleted'); END""",
    """CREATE TRIGGER trg_audit_log_immutable_update
    BEFORE UPDATE ON audit_logs
    BEGIN SELECT RAISE(ABORT, 'audit logs are append-only'); END""",
    """CREATE TRIGGER trg_audit_log_immutable_delete
    BEFORE DELETE ON audit_logs
    BEGIN SELECT RAISE(ABORT, 'audit logs are append-only'); END""",
    """CREATE TRIGGER trg_company_preserve_history
    BEFORE DELETE ON companies
    WHEN EXISTS (SELECT 1 FROM journal_entries WHERE company_id=OLD.id AND status IN ('POSTED','REVERSED'))
      OR EXISTS (SELECT 1 FROM audit_logs WHERE company_id=OLD.id)
    BEGIN SELECT RAISE(ABORT, 'companies with posted journals or audit history cannot be deleted'); END""",
)


POSTGRES_FUNCTIONS = (
    """CREATE OR REPLACE FUNCTION lekhatrace_guard_journal_entry() RETURNS trigger AS $$
    DECLARE line_count bigint; debit_sum numeric; credit_sum numeric;
    BEGIN
      IF TG_OP = 'INSERT' THEN
        IF NEW.status <> 'DRAFT' THEN RAISE EXCEPTION 'journal entries must begin as drafts'; END IF;
        RETURN NEW;
      ELSIF TG_OP = 'DELETE' THEN
        IF OLD.status IN ('POSTED','REVERSED') THEN RAISE EXCEPTION 'posted journal entries cannot be deleted'; END IF;
        RETURN OLD;
      END IF;
      IF OLD.status IN ('POSTED','REVERSED') THEN RAISE EXCEPTION 'posted journal entries are immutable'; END IF;
      IF OLD.status = 'DRAFT' AND NEW.status IN ('POSTED','REVERSED') THEN
        SELECT COUNT(*), COALESCE(SUM(debit_amount),0), COALESCE(SUM(credit_amount),0)
          INTO line_count, debit_sum, credit_sum FROM journal_lines
          WHERE company_id=NEW.company_id AND journal_entry_id=NEW.id;
        IF line_count < 2 OR debit_sum <> NEW.total_debit OR credit_sum <> NEW.total_credit THEN
          RAISE EXCEPTION 'journal totals do not match at least two posting lines';
        END IF;
      END IF;
      RETURN NEW;
    END; $$ LANGUAGE plpgsql""",
    """CREATE OR REPLACE FUNCTION lekhatrace_guard_journal_line() RETURNS trigger AS $$
    DECLARE parent_status text;
    BEGIN
      IF TG_OP = 'DELETE' THEN
        SELECT status INTO parent_status FROM journal_entries
          WHERE company_id=OLD.company_id AND id=OLD.journal_entry_id;
        IF parent_status IS DISTINCT FROM 'DRAFT' THEN RAISE EXCEPTION 'posted journal lines cannot be deleted'; END IF;
        RETURN OLD;
      ELSIF TG_OP = 'UPDATE' THEN
        SELECT status INTO parent_status FROM journal_entries
          WHERE company_id=OLD.company_id AND id=OLD.journal_entry_id;
        IF parent_status IS DISTINCT FROM 'DRAFT' THEN RAISE EXCEPTION 'posted journal lines are immutable'; END IF;
        SELECT status INTO parent_status FROM journal_entries
          WHERE company_id=NEW.company_id AND id=NEW.journal_entry_id;
        IF parent_status IS DISTINCT FROM 'DRAFT' THEN RAISE EXCEPTION 'journal lines can only belong to drafts'; END IF;
        RETURN NEW;
      END IF;
      SELECT status INTO parent_status FROM journal_entries
        WHERE company_id=NEW.company_id AND id=NEW.journal_entry_id;
      IF parent_status IS DISTINCT FROM 'DRAFT' THEN RAISE EXCEPTION 'journal lines can only be added to drafts'; END IF;
      RETURN NEW;
    END; $$ LANGUAGE plpgsql""",
    """CREATE OR REPLACE FUNCTION lekhatrace_guard_audit_log() RETURNS trigger AS $$
    BEGIN RAISE EXCEPTION 'audit logs are append-only'; END; $$ LANGUAGE plpgsql""",
    """CREATE OR REPLACE FUNCTION lekhatrace_preserve_company_history() RETURNS trigger AS $$
    BEGIN
      IF EXISTS (SELECT 1 FROM journal_entries WHERE company_id=OLD.id AND status IN ('POSTED','REVERSED'))
        OR EXISTS (SELECT 1 FROM audit_logs WHERE company_id=OLD.id) THEN
        RAISE EXCEPTION 'companies with posted journals or audit history cannot be deleted';
      END IF;
      RETURN OLD;
    END; $$ LANGUAGE plpgsql""",
)


def _quote(identifier: str) -> str:
    return op.get_context().dialect.identifier_preparer.quote(identifier)


def _sqlite_scale_rows_to_paise(table: str, columns: tuple[str, ...]) -> None:
    connection = op.get_bind()
    quoted_table = _quote(table)
    quoted_columns = ", ".join(_quote(column) for column in columns)
    rows = connection.execute(sa.text(f"SELECT id, {quoted_columns} FROM {quoted_table}")).mappings().all()
    update = sa.text(
        f"UPDATE {quoted_table} SET "
        + ", ".join(f"{_quote(column)} = :{column}" for column in columns)
        + " WHERE id = :row_id"
    )
    for row in rows:
        parameters = {column: paise(D(str(row[column]))) for column in columns}
        parameters["row_id"] = row["id"]
        connection.execute(update, parameters)


def _convert_table_to_paise(table: str, columns: tuple[str, ...], *, upgrade: bool) -> None:
    if op.get_context().dialect.name == "sqlite":
        source_type = sa.Numeric(18, 2) if upgrade else sa.BigInteger()
        target_type = sa.BigInteger() if upgrade else sa.Numeric(18, 2)
        with op.batch_alter_table(table, recreate="always") as batch_op:
            for column in columns:
                batch_op.alter_column(
                    column,
                    existing_type=source_type,
                    type_=target_type,
                    existing_nullable=False,
                )
        return

    source_type = sa.Numeric(18, 2) if upgrade else sa.BigInteger()
    target_type = sa.BigInteger() if upgrade else sa.Numeric(18, 2)
    for column in columns:
        op.alter_column(
            table,
            column,
            existing_type=source_type,
            type_=target_type,
            existing_nullable=False,
            postgresql_using=f"{_quote(column)}::{'BIGINT' if upgrade else 'NUMERIC(18,2)'}",
        )


def _scale_postgres_to_paise(table: str, columns: tuple[str, ...]) -> None:
    assignments = ", ".join(f"{_quote(column)} = ROUND({_quote(column)} * 100)" for column in columns)
    op.execute(f"UPDATE {_quote(table)} SET {assignments}")


def _scale_sqlite_to_rupees(table: str, columns: tuple[str, ...]) -> None:
    assignments = ", ".join(f"{_quote(column)} = {_quote(column)} / 100.0" for column in columns)
    op.execute(f"UPDATE {_quote(table)} SET {assignments}")


def _scale_postgres_to_rupees(table: str, columns: tuple[str, ...]) -> None:
    assignments = ", ".join(f"{_quote(column)} = {_quote(column)} / 100" for column in columns)
    op.execute(f"UPDATE {_quote(table)} SET {assignments}")


def _create_sqlite_guards() -> None:
    for statement in SQLITE_TRIGGERS:
        op.execute(statement)


def _drop_sqlite_guards() -> None:
    names = (
        "trg_journal_entry_insert_draft", "trg_journal_entry_immutable_update",
        "trg_journal_entry_immutable_delete", "trg_journal_entry_validate_post",
        "trg_journal_line_insert_guard", "trg_journal_line_update_guard",
        "trg_journal_line_delete_guard", "trg_audit_log_immutable_update",
        "trg_audit_log_immutable_delete", "trg_company_preserve_history",
    )
    for name in names:
        op.execute(f"DROP TRIGGER IF EXISTS {_quote(name)}")


def _create_postgres_guards() -> None:
    for statement in POSTGRES_FUNCTIONS:
        op.execute(statement)
    op.execute("CREATE TRIGGER trg_journal_entry_guard BEFORE INSERT OR UPDATE OR DELETE ON journal_entries FOR EACH ROW EXECUTE FUNCTION lekhatrace_guard_journal_entry()")
    op.execute("CREATE TRIGGER trg_journal_line_guard BEFORE INSERT OR UPDATE OR DELETE ON journal_lines FOR EACH ROW EXECUTE FUNCTION lekhatrace_guard_journal_line()")
    op.execute("CREATE TRIGGER trg_audit_log_guard BEFORE UPDATE OR DELETE ON audit_logs FOR EACH ROW EXECUTE FUNCTION lekhatrace_guard_audit_log()")
    op.execute("CREATE TRIGGER trg_company_history_guard BEFORE DELETE ON companies FOR EACH ROW EXECUTE FUNCTION lekhatrace_preserve_company_history()")


def _drop_postgres_guards() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_company_history_guard ON companies")
    op.execute("DROP TRIGGER IF EXISTS trg_audit_log_guard ON audit_logs")
    op.execute("DROP TRIGGER IF EXISTS trg_journal_line_guard ON journal_lines")
    op.execute("DROP TRIGGER IF EXISTS trg_journal_entry_guard ON journal_entries")
    for name in (
        "lekhatrace_preserve_company_history", "lekhatrace_guard_audit_log",
        "lekhatrace_guard_journal_line", "lekhatrace_guard_journal_entry",
    ):
        op.execute(f"DROP FUNCTION IF EXISTS {name}()")


def _preflight() -> None:
    if context.is_offline_mode():
        return
    report = run_integrity_preflight(op.get_bind())
    if not report.safe:
        raise RuntimeError(report.render())


def upgrade() -> None:
    _preflight()
    for table, columns in MONEY_COLUMNS.items():
        if op.get_context().dialect.name == "sqlite":
            _sqlite_scale_rows_to_paise(table, columns)
        else:
            _scale_postgres_to_paise(table, columns)
        if table == "gstr2b_records" and op.get_context().dialect.name == "sqlite":
            # Rebuild once so the rounded legacy check becomes exact after conversion.
            with op.batch_alter_table(table, recreate="always") as batch_op:
                batch_op.drop_constraint("ck_gstr2b_tax_total", type_="check")
                for column in columns:
                    batch_op.alter_column(
                        column,
                        existing_type=sa.Numeric(18, 2),
                        type_=sa.BigInteger(),
                        existing_nullable=False,
                    )
                batch_op.create_check_constraint(
                    "ck_gstr2b_tax_total",
                    "total_tax = cgst_amount + sgst_amount + igst_amount",
                )
        else:
            _convert_table_to_paise(table, columns, upgrade=True)

    if op.get_context().dialect.name == "sqlite":
        _create_sqlite_guards()
    else:
        op.drop_constraint("ck_gstr2b_tax_total", "gstr2b_records", type_="check")
        op.create_check_constraint(
            "ck_gstr2b_tax_total",
            "total_tax = cgst_amount + sgst_amount + igst_amount",
            "gstr2b_records",
        )
        _create_postgres_guards()


def downgrade() -> None:
    _drop_sqlite_guards() if op.get_context().dialect.name == "sqlite" else _drop_postgres_guards()
    if op.get_context().dialect.name == "sqlite":
        with op.batch_alter_table("gstr2b_records", recreate="always") as batch_op:
            batch_op.drop_constraint("ck_gstr2b_tax_total", type_="check")
            batch_op.create_check_constraint(
                "ck_gstr2b_tax_total",
                "ROUND(total_tax * 100) = ROUND(cgst_amount * 100) "
                "+ ROUND(sgst_amount * 100) + ROUND(igst_amount * 100)",
            )
    else:
        op.drop_constraint("ck_gstr2b_tax_total", "gstr2b_records", type_="check")

    for table, columns in reversed(list(MONEY_COLUMNS.items())):
        if op.get_context().dialect.name == "sqlite":
            _scale_sqlite_to_rupees(table, columns)
        else:
            _scale_postgres_to_rupees(table, columns)
        _convert_table_to_paise(table, columns, upgrade=False)

    if op.get_context().dialect.name != "sqlite":
        op.create_check_constraint(
            "ck_gstr2b_tax_total",
            "ROUND(total_tax * 100) = ROUND(cgst_amount * 100) "
            "+ ROUND(sgst_amount * 100) + ROUND(igst_amount * 100)",
            "gstr2b_records",
        )
