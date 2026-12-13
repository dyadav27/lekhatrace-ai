from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, event, text, update, delete
from sqlalchemy.exc import IntegrityError, StatementError
from sqlalchemy.orm import Session, sessionmaker
from pydantic import TypeAdapter

from app.core.decimal_utils import (
    D,
    calculate_invoice_total,
    calculate_tax,
    round_money,
    validate_balanced_lines,
    validate_invoice_total,
)
from app.models.document import Document
from app.models.account import Account
from app.models.audit import AuditLog
from app.models.company import Company
from app.models.invoice import Invoice, InvoiceExtraction
from app.models.gstr2b import Gstr2bRecord
from app.models.invoice_evidence import InvoiceFieldEvidence
from app.models.journal import JournalEntry, JournalLine, JournalStatus
from app.models.voucher import Voucher
from app.core.exceptions import ImmutabilityError
from app.schemas.common import MoneyDecimal
from app.services.migration_preflight import run_integrity_preflight
from app.services.invoice_identity import build_invoice_identity_key
from conftest import make_company, make_user


@pytest.fixture
def migrated_factory(tmp_path: Path):
    """Use an isolated, Alembic-migrated SQLite DB with FK enforcement enabled."""
    from app.core.config import settings

    path = tmp_path / "migrated-integrity.sqlite3"
    url = f"sqlite:///{path.as_posix()}"
    previous_url = settings.database_url
    settings.database_url = url
    backend_dir = Path(__file__).resolve().parents[1]
    config = Config(str(backend_dir / "alembic.ini"))
    engine = None
    try:
        command.upgrade(config, "head")
        engine = create_engine(url, connect_args={"check_same_thread": False})

        @event.listens_for(engine, "connect")
        def enable_foreign_keys(connection, _record):
            connection.execute("PRAGMA foreign_keys=ON")

        factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
        sessions: list[Session] = []

        def new_session() -> Session:
            session = factory()
            sessions.append(session)
            return session

        yield new_session
    finally:
        for session in locals().get("sessions", []):
            session.close()
        if engine is not None:
            engine.dispose()
        settings.database_url = previous_url
        path.unlink(missing_ok=True)


def _make_migrated_company(db: Session, number: int = 1) -> Company:
    company = Company(
        name=f"Migrated Test Company {number}",
        gstin=f"27AABCS{number:04d}F1Z5",
        state_code="27",
        fiscal_year_start=4,
        is_demo=False,
        is_active=True,
    )
    db.add(company)
    db.flush()
    return company


def _make_account(db: Session, company_id: str) -> Account:
    account = Account(
        company_id=company_id,
        code="EXP-1",
        name="Test expense",
        account_type="EXPENSE",
        normal_balance="DEBIT",
    )
    db.add(account)
    db.flush()
    return account


def _make_posted_journal(db: Session, company: Company, account: Account) -> JournalEntry:
    entry = JournalEntry(
        company_id=company.id,
        entry_number=f"JE-{uuid4().hex[:10]}",
        posting_date=date(2026, 4, 1),
        narration="Synthetic posted entry",
        total_debit=Decimal("0.10"),
        total_credit=Decimal("0.10"),
        status=JournalStatus.DRAFT.value,
    )
    db.add(entry)
    db.flush()
    db.add_all(
        [
            JournalLine(
                company_id=company.id,
                journal_entry_id=entry.id,
                account_id=account.id,
                debit_amount=Decimal("0.10"),
                credit_amount=Decimal("0.00"),
            ),
            JournalLine(
                company_id=company.id,
                journal_entry_id=entry.id,
                account_id=account.id,
                debit_amount=Decimal("0.00"),
                credit_amount=Decimal("0.10"),
            ),
        ]
    )
    db.flush()
    entry.status = JournalStatus.POSTED.value
    db.commit()
    return entry


def _document(company_id: str, label: str) -> Document:
    return Document(
        company_id=company_id,
        original_filename=f"{label}.pdf",
        mime_type="application/pdf",
        file_size_bytes=100,
        sha256_hash=(label.encode().hex() * 64)[:64],
        storage_path=f"{label}.pdf",
        page_count=1,
    )


def test_database_rejects_cross_tenant_invoice_extraction(db):
    user = make_user(db, "integrity@example.test")
    company_a = make_company(db, user, number=51)
    company_b = make_company(db, user, number=52)
    document = _document(company_b.id, "company-b")
    db.add(document)
    db.commit()

    db.add(
        InvoiceExtraction(
            company_id=company_a.id,
            document_id=document.id,
            provider_name="test",
        )
    )
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_invoice_identity_key_is_unique_within_company(db):
    user = make_user(db, "identity-unique@example.test")
    company = make_company(db, user, number=54)
    identity_key = "a" * 64
    common = dict(
        company_id=company.id,
        invoice_number="INV-001",
        invoice_identity_key=identity_key,
        invoice_date=date(2026, 7, 1),
        vendor_name_extracted="Supplier Ltd",
    )
    db.add(Invoice(**common))
    db.commit()
    db.add(Invoice(**common))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_journal_orm_immutability_guard_blocks_update(db):
    user = make_user(db, "journal-integrity@example.test")
    company = make_company(db, user, number=53)
    entry = JournalEntry(
        company_id=company.id,
        entry_number="JE-1",
        posting_date=date(2026, 4, 1),
        narration="Synthetic test entry",
        total_debit=Decimal("10.00"),
        total_credit=Decimal("10.00"),
        status="POSTED",
    )
    db.add(entry)
    db.commit()

    entry.narration = "Attempted mutation"
    with pytest.raises(Exception, match="immutable"):
        db.commit()
    db.rollback()


def test_decimal_money_and_tax_boundaries():
    assert round_money("1.005") == Decimal("1.01")
    assert round_money("9999999999999999.99") == Decimal("9999999999999999.99")
    with pytest.raises(ValueError):
        round_money("10000000000000000.00")
    with pytest.raises(TypeError):
        D(0.1)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        D("NaN")
    assert calculate_tax("0.05", "18") == Decimal("0.01")
    with pytest.raises(ValueError):
        calculate_tax("-1", "18")
    with pytest.raises(ValueError):
        calculate_tax("1", "101")


def test_invoice_total_and_balanced_line_validation():
    total = calculate_invoice_total("100.00", "9.00", "9.00", "0", "0", "0.01")
    assert total == Decimal("118.01")
    assert validate_invoice_total(
        taxable_amount="100", cgst_amount="9", sgst_amount="9", igst_amount="0",
        cess_amount="0", round_off="0.01", total_amount="118.01",
    )
    assert not validate_invoice_total(
        taxable_amount="100", cgst_amount="9", sgst_amount="9", igst_amount="0",
        cess_amount="0", round_off="0.01", total_amount="118.02",
    )
    assert validate_balanced_lines([
        {"debit_amount": "100", "credit_amount": "0"},
        {"debit_amount": "0", "credit_amount": "100"},
    ])
    assert not validate_balanced_lines([
        {"debit_amount": "100", "credit_amount": "0"},
        {"debit_amount": "0", "credit_amount": "99.99"},
    ])
    assert not validate_balanced_lines([
        {"debit_amount": "100", "credit_amount": "1"},
        {"debit_amount": "0", "credit_amount": "99"},
    ])


def test_invoice_identity_is_exact_and_normalizes_invoice_number():
    shared = dict(
        vendor_gstin="27AABCS1234F1Z5",
        vendor_id=None,
        vendor_name="Supplier Ltd",
        invoice_date=date(2026, 7, 1),
        total_amount="118.00",
    )
    first = build_invoice_identity_key(invoice_number=" INV 001 ", **shared)
    same = build_invoice_identity_key(invoice_number="inv   001", **shared)
    different_zero = build_invoice_identity_key(invoice_number="INV 01", **shared)
    different_total = build_invoice_identity_key(invoice_number="INV 001", **{**shared, "total_amount": "118.01"})
    assert first == same
    assert first != different_zero
    assert first != different_total


def test_integer_paise_persistence_tax_evidence_and_serialization(migrated_factory):
    db = migrated_factory()
    company = _make_migrated_company(db)
    account = _make_account(db, company.id)
    tax_record = Gstr2bRecord(
        company_id=company.id,
        return_period="202604",
        supplier_gstin="29ABCDE1234F1Z5",
        supplier_name="Synthetic Supplier",
        invoice_number="GST-10-20",
        invoice_date=date(2026, 4, 2),
        taxable_value=Decimal("0.10"),
        cgst_amount=Decimal("0.10"),
        sgst_amount=Decimal("0.20"),
        igst_amount=Decimal("0.00"),
        total_tax=Decimal("0.30"),
    )
    document = _document(company.id, "source-money")
    invoice = Invoice(
        company_id=company.id,
        document_id=document.id,
        invoice_number="SRC-1005",
        invoice_date=date(2026, 4, 2),
        vendor_name_extracted="Synthetic Supplier",
        taxable_amount=Decimal("1.005"),
        total_amount=Decimal("1.005"),
    )
    evidence = InvoiceFieldEvidence(
        company_id=company.id,
        invoice_id=invoice.id,
        document_id=document.id,
        field_name="total_amount",
        extracted_value="1.005",
        source_text="Total: 1.005",
    )
    voucher = Voucher(
        company_id=company.id,
        voucher_number="PV-PAISE-1",
        voucher_date=date(2026, 4, 2),
        narration="Synthetic total",
        total_debit=Decimal("0.30"),
        total_credit=Decimal("0.30"),
    )
    from app.core.decimal_utils import MAX_MONEY

    max_amount_invoice = Invoice(
        company_id=company.id,
        invoice_number="MAX-PAISE",
        invoice_date=date(2026, 4, 2),
        vendor_name_extracted="Synthetic Supplier",
        taxable_amount=MAX_MONEY,
        total_amount=MAX_MONEY,
    )
    db.add(document)
    db.flush()
    invoice.document_id = document.id
    db.add(invoice)
    db.flush()
    evidence.invoice_id = invoice.id
    evidence.document_id = document.id
    db.add_all([evidence, tax_record, voucher, max_amount_invoice])
    db.commit()

    db.refresh(invoice)
    db.refresh(max_amount_invoice)
    assert invoice.taxable_amount == Decimal("1.01")
    assert invoice.total_amount == Decimal("1.01")
    assert evidence.extracted_value == "1.005"
    assert tax_record.total_tax == Decimal("0.30")
    assert voucher.total_debit == Decimal("0.30")
    assert max_amount_invoice.total_amount == MAX_MONEY
    max_raw = db.execute(
        text("SELECT typeof(total_amount), total_amount FROM invoices WHERE id=:id"),
        {"id": max_amount_invoice.id},
    ).one()
    assert max_raw == ("integer", 999999999999999999)
    raw = db.execute(
        text("SELECT typeof(cgst_amount), cgst_amount, sgst_amount, total_tax "
             "FROM gstr2b_records WHERE id=:id"),
        {"id": tax_record.id},
    ).one()
    assert raw == ("integer", 10, 20, 30)

    # Repeated ORM reads and writes continue to round-trip exactly as signed paise.
    observed = []
    for _ in range(10):
        invoice.taxable_amount = invoice.taxable_amount
        db.commit()
        db.refresh(invoice)
        observed.append(invoice.taxable_amount)
    assert observed == [Decimal("1.01")] * 10

    invalid_amount = Invoice(
        company_id=company.id,
        invoice_number="OVER-MAX-PAISE",
        invoice_date=date(2026, 4, 2),
        vendor_name_extracted="Synthetic Supplier",
        taxable_amount=MAX_MONEY + Decimal("0.01"),
        total_amount=MAX_MONEY + Decimal("0.01"),
    )
    db.add(invalid_amount)
    with pytest.raises(StatementError) as error:
        db.commit()
    assert isinstance(error.value.orig, ValueError)
    assert "supported INR range" in str(error.value.orig)
    db.rollback()

    journal = _make_posted_journal(db, company, account)
    assert journal.total_debit == Decimal("0.10")
    assert db.execute(
        text("SELECT typeof(total_debit), total_debit FROM journal_entries WHERE id=:id"),
        {"id": journal.id},
    ).one() == ("integer", 10)

    assert TypeAdapter(MoneyDecimal).validate_python("1.005") == Decimal("1.01")
    assert TypeAdapter(MoneyDecimal).dump_json(Decimal("123.45")) == b'"123.45"'
    assert TypeAdapter(MoneyDecimal).dump_json(Decimal("0.10")) == b'"0.10"'


def test_money_conversion_boundaries_and_tax_rounding():
    from app.core.decimal_utils import MAX_MONEY, calculate_invoice_total, paise, rupees_from_paise
    from sqlalchemy.dialects import postgresql
    from sqlalchemy import BigInteger

    assert round_money("0.10") + round_money("0.20") == Decimal("0.30")
    assert round_money("0.005") == Decimal("0.01")
    assert round_money("1.005") == Decimal("1.01")
    assert round_money("999999999.99") == Decimal("999999999.99")
    assert rupees_from_paise(paise("999999999.99")) == Decimal("999999999.99")
    with pytest.raises(ValueError):
        paise(MAX_MONEY + Decimal("0.01"))
    with pytest.raises(TypeError):
        paise(0.1)  # type: ignore[arg-type]
    assert calculate_tax("0.05", "18") == Decimal("0.01")
    assert calculate_invoice_total("0.10", "0.10", "0.20", "0", "0", "0") == Decimal("0.40")
    assert isinstance(Invoice.__table__.c.total_amount.type.impl, BigInteger)
    assert Invoice.__table__.c.total_amount.type.compile(dialect=postgresql.dialect()) == "BIGINT"
    assert validate_balanced_lines([
        {"debit_amount": "0.10", "credit_amount": "0"},
        {"debit_amount": "0", "credit_amount": "0.10"},
    ])


def test_sqlite_tax_total_check_uses_exact_paise_storage(migrated_factory):
    db = migrated_factory()
    company = _make_migrated_company(db, number=2)
    valid = Gstr2bRecord(
        company_id=company.id,
        return_period="202604",
        supplier_gstin="29ABCDE1234F1Z5",
        supplier_name="Synthetic Supplier",
        invoice_number="GST-VALID",
        invoice_date=date(2026, 4, 2),
        taxable_value=Decimal("1.00"),
        cgst_amount=Decimal("0.10"),
        sgst_amount=Decimal("0.20"),
        total_tax=Decimal("0.30"),
    )
    db.add(valid)
    db.commit()
    invalid = Gstr2bRecord(
        company_id=company.id,
        return_period="202604",
        supplier_gstin="29ABCDE1234F1Z5",
        supplier_name="Synthetic Supplier",
        invoice_number="GST-INVALID",
        invoice_date=date(2026, 4, 3),
        taxable_value=Decimal("1.00"),
        cgst_amount=Decimal("0.10"),
        sgst_amount=Decimal("0.20"),
        total_tax=Decimal("0.31"),
    )
    db.add(invalid)
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_posted_journal_blocks_orm_bulk_and_direct_mutations(migrated_factory):
    db = migrated_factory()
    company = _make_migrated_company(db, number=3)
    account = _make_account(db, company.id)
    entry = _make_posted_journal(db, company, account)
    line = db.query(JournalLine).filter_by(journal_entry_id=entry.id).first()

    entry.narration = "ORM instance update"
    with pytest.raises(ImmutabilityError):
        db.commit()
    db.rollback()
    db.delete(db.get(JournalEntry, entry.id))
    with pytest.raises(ImmutabilityError):
        db.commit()
    db.rollback()
    line.description = "ORM line update"
    with pytest.raises(ImmutabilityError):
        db.commit()
    db.rollback()
    db.delete(db.get(JournalLine, line.id))
    with pytest.raises(ImmutabilityError):
        db.commit()
    db.rollback()

    operations = [
        lambda: db.execute(update(JournalEntry).where(JournalEntry.id == entry.id).values(narration="bulk")),
        lambda: db.execute(text("UPDATE journal_entries SET status='DRAFT' WHERE id=:id"), {"id": entry.id}),
        lambda: db.execute(delete(JournalEntry).where(JournalEntry.id == entry.id)),
        lambda: db.execute(text("UPDATE journal_entries SET narration='sql' WHERE id=:id"), {"id": entry.id}),
        lambda: db.execute(text("DELETE FROM journal_entries WHERE id=:id"), {"id": entry.id}),
        lambda: db.execute(delete(JournalLine).where(JournalLine.id == line.id)),
        lambda: db.execute(text("UPDATE journal_lines SET description='sql' WHERE id=:id"), {"id": line.id}),
        lambda: db.execute(text("DELETE FROM journal_lines WHERE id=:id"), {"id": line.id}),
        lambda: db.execute(
            text("INSERT INTO journal_lines (id, company_id, journal_entry_id, account_id, debit_amount, credit_amount) "
                 "VALUES (:id, :company, :entry, :account, 1, 0)"),
            {"id": str(uuid4()), "company": company.id, "entry": entry.id, "account": account.id},
        ),
    ]
    for operation in operations:
        with pytest.raises(IntegrityError):
            operation()
            db.commit()
        db.rollback()

    with pytest.raises(IntegrityError):
        db.execute(text("DELETE FROM companies WHERE id=:id"), {"id": company.id})
        db.commit()
    db.rollback()
    db.delete(db.get(Company, company.id))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_drafts_remain_editable_and_cannot_post_unbalanced_lines(migrated_factory):
    db = migrated_factory()
    company = _make_migrated_company(db, number=4)
    account = _make_account(db, company.id)
    draft = JournalEntry(
        company_id=company.id,
        entry_number="JE-DRAFT",
        posting_date=date(2026, 4, 1),
        narration="Editable draft",
        total_debit=Decimal("0.10"),
        total_credit=Decimal("0.10"),
        status=JournalStatus.DRAFT.value,
    )
    db.add(draft)
    db.flush()
    lines = [
        JournalLine(company_id=company.id, journal_entry_id=draft.id, account_id=account.id,
                    debit_amount=Decimal("0.10"), credit_amount=Decimal("0")),
        JournalLine(company_id=company.id, journal_entry_id=draft.id, account_id=account.id,
                    debit_amount=Decimal("0"), credit_amount=Decimal("0.10")),
    ]
    db.add_all(lines)
    db.flush()
    draft.narration = "Still editable"
    lines[0].description = "Draft line editable"
    db.commit()
    draft.status = JournalStatus.POSTED.value
    db.commit()
    assert draft.status == JournalStatus.POSTED.value

    bad_draft = JournalEntry(
        company_id=company.id,
        entry_number="JE-BAD-DRAFT",
        posting_date=date(2026, 4, 1),
        narration="Unbalanced draft",
        total_debit=Decimal("0.10"),
        total_credit=Decimal("0.10"),
        status=JournalStatus.DRAFT.value,
    )
    db.add(bad_draft)
    db.flush()
    db.add_all([
        JournalLine(company_id=company.id, journal_entry_id=bad_draft.id, account_id=account.id,
                    debit_amount=Decimal("0.10"), credit_amount=Decimal("0")),
        JournalLine(company_id=company.id, journal_entry_id=bad_draft.id, account_id=account.id,
                    debit_amount=Decimal("0"), credit_amount=Decimal("0.10")),
        JournalLine(company_id=company.id, journal_entry_id=bad_draft.id, account_id=account.id,
                    debit_amount=Decimal("0"), credit_amount=Decimal("0.10")),
    ])
    db.flush()
    bad_draft.status = JournalStatus.POSTED.value
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_reversal_is_a_new_balanced_posted_entry_and_only_one_is_allowed(migrated_factory):
    db = migrated_factory()
    company = _make_migrated_company(db, number=14)
    account = _make_account(db, company.id)
    original = _make_posted_journal(db, company, account)
    reversal = JournalEntry(
        company_id=company.id,
        entry_number="JE-REVERSAL",
        posting_date=date(2026, 4, 2),
        narration="Reversal of synthetic entry",
        total_debit=Decimal("0.10"),
        total_credit=Decimal("0.10"),
        status=JournalStatus.DRAFT.value,
        is_reversal=True,
        reverses_entry_id=original.id,
        reversal_reason="Synthetic verification",
    )
    db.add(reversal)
    db.flush()
    db.add_all([
        JournalLine(company_id=company.id, journal_entry_id=reversal.id, account_id=account.id,
                    debit_amount=Decimal("0"), credit_amount=Decimal("0.10")),
        JournalLine(company_id=company.id, journal_entry_id=reversal.id, account_id=account.id,
                    debit_amount=Decimal("0.10"), credit_amount=Decimal("0")),
    ])
    db.flush()
    reversal.status = JournalStatus.POSTED.value
    db.commit()

    assert db.get(JournalEntry, original.id).status == JournalStatus.POSTED.value
    assert db.get(JournalEntry, reversal.id).status == JournalStatus.POSTED.value
    assert db.get(JournalEntry, reversal.id).reverses_entry_id == original.id

    duplicate = JournalEntry(
        company_id=company.id,
        entry_number="JE-REVERSAL-DUPLICATE",
        posting_date=date(2026, 4, 3),
        narration="Duplicate reversal",
        total_debit=Decimal("0.10"),
        total_credit=Decimal("0.10"),
        status=JournalStatus.DRAFT.value,
        is_reversal=True,
        reverses_entry_id=original.id,
    )
    db.add(duplicate)
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_audit_logs_are_append_only_and_block_company_deletion(migrated_factory):
    db = migrated_factory()
    company = _make_migrated_company(db, number=5)
    log = AuditLog(
        company_id=company.id,
        actor_type="SYSTEM",
        action="REVIEW_TEST",
        entity_type="Test",
        entity_id="synthetic-id",
        summary="Synthetic audit event",
    )
    db.add(log)
    db.commit()

    log.summary = "ORM mutation"
    with pytest.raises(ImmutabilityError):
        db.commit()
    db.rollback()
    db.delete(db.get(AuditLog, log.id))
    with pytest.raises(ImmutabilityError):
        db.commit()
    db.rollback()

    for operation in (
        lambda: db.execute(update(AuditLog).where(AuditLog.id == log.id).values(summary="bulk")),
        lambda: db.execute(delete(AuditLog).where(AuditLog.id == log.id)),
        lambda: db.execute(text("UPDATE audit_logs SET summary='sql' WHERE id=:id"), {"id": log.id}),
        lambda: db.execute(text("DELETE FROM audit_logs WHERE id=:id"), {"id": log.id}),
        lambda: db.execute(text("DELETE FROM companies WHERE id=:id"), {"id": company.id}),
    ):
        with pytest.raises(IntegrityError):
            operation()
            db.commit()
        db.rollback()


def test_migrated_database_enables_foreign_keys_and_preflight_passes(migrated_factory):
    from app.core.config import settings

    db = migrated_factory()
    assert db.execute(text("PRAGMA foreign_keys")).scalar_one() == 1
    changes_before = db.connection().connection.driver_connection.total_changes
    report = run_integrity_preflight(db.connection())
    changes_after = db.connection().connection.driver_connection.total_changes
    assert report.safe, report.render()
    assert changes_after == changes_before
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    assert settings.database_url.endswith("migrated-integrity.sqlite3")
    command.check(config)


def test_migration_converts_legacy_numeric_rows_and_round_trips(tmp_path: Path):
    from app.core.config import settings

    path = tmp_path / "legacy-numeric.sqlite3"
    url = f"sqlite:///{path.as_posix()}"
    previous_url = settings.database_url
    settings.database_url = url
    backend_dir = Path(__file__).resolve().parents[1]
    config = Config(str(backend_dir / "alembic.ini"))
    engine = None
    company_id = str(uuid4())
    record_id = str(uuid4())
    try:
        command.upgrade(config, "0001_initial_schema")
        engine = create_engine(url)
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "INSERT INTO companies (id,name,gstin,state_code,fiscal_year_start,is_demo,is_active,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (company_id, "Synthetic Migration Company", "27AABCS1234F1Z5", "27", 4, 0, 1,
                 "2026-04-01T00:00:00", "2026-04-01T00:00:00"),
            )
            connection.exec_driver_sql(
                "INSERT INTO gstr2b_records (id,return_period,supplier_gstin,supplier_name,invoice_number,invoice_date,"
                "taxable_value,cgst_amount,sgst_amount,igst_amount,total_tax,itc_availability,filing_status,is_demo,created_at,company_id) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (record_id, "202604", "29ABCDE1234F1Z5", "Synthetic Supplier", "MIG-1", "2026-04-02",
                 1.00, 0.10, 0.20, 0.00, 0.30, "AVAILABLE", "FILED", 0,
                 "2026-04-02T00:00:00", company_id),
            )
        engine.dispose()
        engine = None

        command.upgrade(config, "head")
        engine = create_engine(url)
        with engine.connect() as connection:
            row = connection.exec_driver_sql(
                "SELECT typeof(cgst_amount), cgst_amount, sgst_amount, total_tax "
                "FROM gstr2b_records WHERE id=?",
                (record_id,),
            ).one()
            assert row == ("integer", 10, 20, 30)
            assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []
        engine.dispose()
        engine = None

        command.downgrade(config, "0001_initial_schema")
        engine = create_engine(url)
        with engine.connect() as connection:
            row = connection.exec_driver_sql(
                "SELECT cgst_amount, sgst_amount, total_tax FROM gstr2b_records WHERE id=?",
                (record_id,),
            ).one()
            assert tuple(Decimal(str(value)).quantize(Decimal("0.01")) for value in row) == (
                Decimal("0.10"), Decimal("0.20"), Decimal("0.30")
            )
            assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []
    finally:
        if engine is not None:
            engine.dispose()
        settings.database_url = previous_url


def test_preflight_reports_missing_schema_without_writes():
    engine = create_engine("sqlite://")
    try:
        with engine.connect() as connection:
            report = run_integrity_preflight(connection)
            assert any(issue.code == "missing_table" for issue in report.issues)
            assert connection.connection.driver_connection.total_changes == 0
    finally:
        engine.dispose()


def test_preflight_reports_legacy_account_enum_without_mutation(tmp_path: Path):
    from app.core.config import settings

    path = tmp_path / "legacy-invalid-account.sqlite3"
    url = f"sqlite:///{path.as_posix()}"
    previous_url = settings.database_url
    settings.database_url = url
    backend_dir = Path(__file__).resolve().parents[1]
    config = Config(str(backend_dir / "alembic.ini"))
    engine = None
    try:
        command.upgrade(config, "0001_initial_schema")
        engine = create_engine(url)
        company_id = str(uuid4())
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "INSERT INTO companies (id,name,gstin,state_code,fiscal_year_start,is_demo,is_active,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (company_id, "Synthetic Legacy Company", "27AABCS2345F1Z5", "27", 4, 0, 1,
                 "2026-04-01T00:00:00", "2026-04-01T00:00:00"),
            )
            connection.exec_driver_sql(
                "INSERT INTO accounts (id,code,name,account_type,sub_type,normal_balance,is_system,is_active,company_id,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (str(uuid4()), "LEGACY", "Legacy type", "OTHER", None, "DEBIT", 0, 1, company_id,
                 "2026-04-01T00:00:00", "2026-04-01T00:00:00"),
            )
        with engine.connect() as connection:
            before = connection.connection.driver_connection.total_changes
            report = run_integrity_preflight(connection)
            after = connection.connection.driver_connection.total_changes
            assert any(
                issue.code == "check_constraint_violation"
                and issue.target == "accounts.ck_accounts_account_type"
                and issue.count == 1
                for issue in report.issues
            ), report.render()
            assert before == after
    finally:
        if engine is not None:
            engine.dispose()
        settings.database_url = previous_url
