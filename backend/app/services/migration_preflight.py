"""Read-only compatibility and data-integrity checks for the 0002 baseline migration."""

import argparse
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from sqlalchemy import CheckConstraint, ForeignKeyConstraint, Table, UniqueConstraint, create_engine, text
from sqlalchemy.engine import Connection

import app.models  # noqa: F401 - register all expected migration tables
from app.core.database import Base, MoneyInPaise
from app.core.decimal_utils import D, paise

# Columns and tables introduced by later revisions must not be mistaken for missing
# legacy schema during the 0002/0003 preflight. 0007 accounting draft columns follow
# the same compatibility rule because the preflight compares against current metadata.
MIGRATION_ADDED_COLUMNS = {
    "invoices": {
        "invoice_identity_key", "buyer_name_extracted", "supplier_address_extracted",
        "supplier_state_extracted", "supplier_contact_extracted", "buyer_address_extracted",
        "buyer_state_extracted", "document_type", "purchase_order_number", "reverse_charge",
        "payment_terms", "place_of_supply_extracted", "other_charges", "discount_amount",
        "amount_payable",
    },
    "documents": {"upload_operation_id"},
    "invoice_line_items": {"unit", "discount_amount"},
    "gstr2b_records": {"import_batch_id", "cess_amount", "source_values"},
    "gst_reconciliations": {"return_period", "reconciliation_key", "match_method", "comparison_json",
        "decision_status", "decision_reason", "itc_decision_source", "eligible_itc_amount", "itc_decision_reason"},
    "vouchers": {"vendor_id", "vendor_match_confidence", "gst_treatment"},
    "voucher_lines": {"source_invoice_line_id", "source_evidence_json", "classification_reason"},
}
MIGRATION_ADDED_TABLES = {"upload_operations", "invoice_processing_jobs", "invoice_review_history", "invoice_line_classifications", "bank_accounts", "bank_statement_import_batches", "bank_transactions", "bank_reconciliation_candidates", "bank_reconciliations", "financial_intelligence_scans", "exception_findings", "exception_finding_evidence", "exception_finding_history", "gstr2b_import_batches", "accounting_workflows", "accounting_workflow_steps", "copilot_conversations", "copilot_messages", "copilot_tool_executions", "gst_registrations", "gst_return_preparations", "gst_return_review_decisions", "agent_tasks", "agent_task_attempts", "workflow_artifacts", "operational_events", "operational_work_items", "operational_work_item_history", "operational_notifications", "operational_worker_runs", "inventory_categories", "inventory_units", "inventory_warehouses", "inventory_items", "invoice_line_inventory_mappings", "inventory_adjustment_requests", "stock_movements", "inventory_accounting_proposals"}
MANAGED_SQLITE_TRIGGERS = {
    "trg_journal_entry_insert_draft",
    "trg_journal_entry_immutable_update",
    "trg_journal_entry_immutable_delete",
    "trg_journal_entry_validate_post",
    "trg_journal_line_insert_guard",
    "trg_journal_line_update_guard",
    "trg_journal_line_delete_guard",
    "trg_audit_log_immutable_update",
    "trg_audit_log_immutable_delete",
    "trg_company_preserve_history",
}


@dataclass(frozen=True)
class PreflightIssue:
    code: str
    target: str
    count: int
    remediation: str


@dataclass
class PreflightReport:
    issues: list[PreflightIssue] = field(default_factory=list)

    @property
    def safe(self) -> bool:
        return not self.issues

    def render(self) -> str:
        if self.safe:
            return "Migration preflight passed: expected schema and checked data constraints are present."
        lines = ["Migration preflight failed; no rows were changed:"]
        lines.extend(
            f"- {issue.code} [{issue.target}]: {issue.count}; {issue.remediation}"
            for issue in self.issues
        )
        return "\n".join(lines)


def _q(connection: Connection, identifier: str) -> str:
    return connection.dialect.identifier_preparer.quote(identifier)


def _columns(connection: Connection, table_name: str) -> set[str]:
    return {column["name"] for column in __import__("sqlalchemy").inspect(connection).get_columns(table_name)}


def _count(connection: Connection, query: str, params: dict | None = None) -> int:
    return int(connection.execute(text(query), params or {}).scalar_one())


def _check_constraint(
    connection: Connection, table: Table, constraint: CheckConstraint, columns: set[str]
) -> int:
    # SQLite's legacy Numeric columns are floating-point; compare this one tax identity
    # in integer paise in Python until 0003 converts the columns to integer storage.
    if constraint.name == "ck_gstr2b_tax_total":
        bad = 0
        has_cess = "cess_amount" in columns
        selected = text("SELECT cgst_amount, sgst_amount, igst_amount, "
            + ("cess_amount, " if has_cess else "") + "total_tax "
            + f"FROM {_q(connection, table.name)}")
        for row in connection.execute(selected):
            try:
                components = [paise(D(str(value))) for value in row]
                bad += sum(components[:-1]) != components[-1]
            except (TypeError, ValueError):
                bad += 1
        return bad

    sql = (
        f"SELECT COUNT(*) FROM {_q(connection, table.name)} "
        f"WHERE NOT ({constraint.sqltext})"
    )
    return _count(connection, sql)


def _check_unique(connection: Connection, table: Table, columns: Iterable[str]) -> int:
    names = list(columns)
    quoted = ", ".join(_q(connection, name) for name in names)
    non_null = " AND ".join(f"{_q(connection, name)} IS NOT NULL" for name in names)
    return _count(
        connection,
        f"SELECT COUNT(*) FROM (SELECT 1 FROM {_q(connection, table.name)} "
        f"WHERE {non_null} GROUP BY {quoted} HAVING COUNT(*) > 1)",
    )


def run_integrity_preflight(connection: Connection) -> PreflightReport:
    """Inspect schema and candidate violations using SELECT/PRAGMA only."""
    report = PreflightReport()
    from sqlalchemy import inspect

    inspector = inspect(connection)
    existing_tables = set(inspector.get_table_names())
    expected_tables = set(Base.metadata.tables) - MIGRATION_ADDED_TABLES
    for name in sorted(expected_tables - existing_tables):
        report.issues.append(
            PreflightIssue("missing_table", name, 1, "Reconcile the schema explicitly before upgrading.")
        )

    usable: dict[str, set[str]] = {}
    for table_name in sorted(expected_tables & existing_tables):
        table = Base.metadata.tables[table_name]
        actual = _columns(connection, table_name)
        usable[table_name] = actual
        required = {column.name for column in table.columns} - MIGRATION_ADDED_COLUMNS.get(table_name, set())
        for name in sorted(required - actual):
            report.issues.append(
                PreflightIssue(
                    "missing_column",
                    f"{table_name}.{name}",
                    1,
                    "Use a separately reviewed schema remediation; this migration will not invent legacy columns.",
                )
            )

    # The application migration must not discard custom SQLite triggers when batch
    # recreation rebuilds a table. Surface them for an explicit, reviewed preservation plan.
    if connection.dialect.name == "sqlite":
        trigger_names = connection.exec_driver_sql(
            "SELECT tbl_name, name FROM sqlite_master WHERE type='trigger' "
            "AND tbl_name NOT LIKE 'sqlite_%'"
        ).all()
        for table_name, name in trigger_names:
            if table_name in expected_tables and name not in MANAGED_SQLITE_TRIGGERS:
                report.issues.append(
                    PreflightIssue(
                        "existing_trigger_requires_review",
                        str(table_name),
                        1,
                        "Export and review trigger definitions before SQLite batch table recreation.",
                    )
                )
        fk_rows = connection.exec_driver_sql("PRAGMA foreign_key_check").all()
        if fk_rows:
            by_table: dict[str, int] = {}
            for row in fk_rows:
                by_table[str(row[0])] = by_table.get(str(row[0]), 0) + 1
            for table_name, count in sorted(by_table.items()):
                report.issues.append(
                    PreflightIssue(
                        "foreign_key_violation",
                        table_name,
                        count,
                        "Repair orphan references explicitly before upgrading.",
                    )
                )

    for table_name, table in Base.metadata.tables.items():
        if table_name in MIGRATION_ADDED_TABLES:
            continue
        if table_name not in usable:
            continue
        actual = usable[table_name]
        for constraint in table.constraints:
            if isinstance(constraint, CheckConstraint):
                tokens = set(re.findall(r"\b[A-Za-z_][A-Za-z0-9_]*\b", str(constraint.sqltext)))
                required = tokens & {column.name for column in table.columns}
                if required <= actual:
                    count = _check_constraint(connection, table, constraint, actual)
                    if count:
                        report.issues.append(
                            PreflightIssue(
                                "check_constraint_violation",
                                f"{table_name}.{constraint.name or 'unnamed'}",
                                count,
                                "Review and repair affected records explicitly before upgrading.",
                            )
                        )
            elif isinstance(constraint, ForeignKeyConstraint):
                local = [element.parent.name for element in constraint.elements]
                remote = [element.column.name for element in constraint.elements]
                parent_name = constraint.elements[0].column.table.name
                if parent_name not in usable or not set(local) <= actual or not set(remote) <= usable[parent_name]:
                    continue
                # Check missing targets by referenced key. Composite tenant references
                # also get a separate ownership mismatch count.
                id_pairs = [(l, r) for l, r in zip(local, remote) if r != "company_id"]
                if not id_pairs:
                    id_pairs = list(zip(local, remote))
                child_id, parent_id = id_pairs[-1]
                c = _q(connection, table_name)
                p = _q(connection, parent_name)
                missing = _count(
                    connection,
                    f"SELECT COUNT(*) FROM {c} c LEFT JOIN {p} p "
                    f"ON c.{_q(connection, child_id)}=p.{_q(connection, parent_id)} "
                    f"WHERE c.{_q(connection, child_id)} IS NOT NULL AND p.{_q(connection, parent_id)} IS NULL",
                )
                cross = 0
                if len(constraint.elements) > 1 and "company_id" in actual and "company_id" in usable[parent_name]:
                    cross = _count(
                        connection,
                        f"SELECT COUNT(*) FROM {c} c JOIN {p} p "
                        f"ON c.{_q(connection, child_id)}=p.{_q(connection, parent_id)} "
                        f"WHERE c.{_q(connection, child_id)} IS NOT NULL "
                        f"AND c.company_id <> p.company_id",
                    )
                results = [("orphan_reference", missing, "Repair missing references explicitly before upgrading.")]
                if len(constraint.elements) > 1:
                    results.append(("cross_company_reference", cross, "Reconcile tenant ownership explicitly before upgrading."))
                for code, count, remediation in results:
                    if count:
                        report.issues.append(
                            PreflightIssue(code, f"{table_name}.{child_id}", count, remediation)
                        )

            if isinstance(constraint, UniqueConstraint):
                names = [column.name for column in constraint.columns]
                if set(names) <= actual:
                    count = _check_unique(connection, table, names)
                    if count:
                        report.issues.append(
                            PreflightIssue(
                                "duplicate_unique_key",
                                f"{table_name}.{constraint.name or ','.join(names)}",
                                count,
                                "Resolve duplicate groups explicitly before upgrading.",
                            )
                        )

        for index in table.indexes:
            if index.unique:
                names = [column.name for column in index.columns]
                if set(names) <= actual:
                    count = _check_unique(connection, table, names)
                    if count:
                        report.issues.append(
                            PreflightIssue(
                                "duplicate_unique_key",
                                f"{table_name}.{index.name}",
                                count,
                                "Resolve duplicate groups explicitly before upgrading.",
                            )
                        )

        money_columns = [column for column in table.columns if isinstance(column.type, MoneyInPaise)]
        for column in money_columns:
            if column.name not in actual or "id" not in actual:
                continue
            bad = 0
            query = text(
                f"SELECT {_q(connection, 'id')}, {_q(connection, column.name)} "
                f"FROM {_q(connection, table_name)} "
                f"WHERE {_q(connection, column.name)} IS NOT NULL"
            )
            for _row_id, value in connection.execute(query):
                try:
                    paise(D(str(value)))
                except (TypeError, ValueError):
                    bad += 1
            if bad:
                report.issues.append(
                    PreflightIssue(
                        "invalid_financial_value",
                        f"{table_name}.{column.name}",
                        bad,
                        "Review range and numeric validity; no value will be clamped or rewritten automatically.",
                    )
                )

    return report


def _sqlite_read_only_engine(path: Path):
    uri = path.resolve().as_uri() + "?mode=ro"
    return create_engine(
        "sqlite+pysqlite://",
        creator=lambda: sqlite3.connect(uri, uri=True),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only SQLite migration preflight")
    parser.add_argument("sqlite_path", type=Path, help="SQLite database file; opened with mode=ro")
    args = parser.parse_args()
    engine = _sqlite_read_only_engine(args.sqlite_path)
    try:
        with engine.connect() as connection:
            report = run_integrity_preflight(connection)
            print(report.render())
            raise SystemExit(0 if report.safe else 1)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
