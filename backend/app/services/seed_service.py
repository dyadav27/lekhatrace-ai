"""Idempotent demo data seeding and standard Indian MSME Chart of Accounts."""

import os
import sys
from datetime import date
from decimal import Decimal

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import SessionLocal, engine
from app.core.decimal_utils import D, compute_gstin_check_digit, round_money, validate_gstin
from app.core.security import hash_password
from app.models.account import Account, AccountType, NormalBalance
from app.models.company import Company
from app.models.gstr2b import Gstr2bRecord
from app.models.membership import CompanyMembership, UserRole
from app.models.user import User
from app.models.vendor import Vendor, VendorStatus
from app.services.audit_service import record_audit_event

STANDARD_MSME_COA: list[tuple[str, str, str, str, str, bool]] = [
    ("1010", "Cash", AccountType.ASSET.value, "CURRENT_ASSET", NormalBalance.DEBIT.value, True),
    ("1100", "Bank", AccountType.ASSET.value, "CURRENT_ASSET", NormalBalance.DEBIT.value, True),
    ("1200", "Accounts Receivable", AccountType.ASSET.value, "CURRENT_ASSET", NormalBalance.DEBIT.value, True),
    ("1410", "Input CGST", AccountType.ASSET.value, "INPUT_TAX_CREDIT", NormalBalance.DEBIT.value, True),
    ("1420", "Input SGST", AccountType.ASSET.value, "INPUT_TAX_CREDIT", NormalBalance.DEBIT.value, True),
    ("1430", "Input IGST", AccountType.ASSET.value, "INPUT_TAX_CREDIT", NormalBalance.DEBIT.value, True),
    ("1500", "Inventory", AccountType.ASSET.value, "CURRENT_ASSET", NormalBalance.DEBIT.value, True),
    ("2100", "Accounts Payable", AccountType.LIABILITY.value, "CURRENT_LIABILITY", NormalBalance.CREDIT.value, True),
    ("2210", "Output CGST", AccountType.LIABILITY.value, "TAX_PAYABLE", NormalBalance.CREDIT.value, True),
    ("2220", "Output SGST", AccountType.LIABILITY.value, "TAX_PAYABLE", NormalBalance.CREDIT.value, True),
    ("2230", "Output IGST", AccountType.LIABILITY.value, "TAX_PAYABLE", NormalBalance.CREDIT.value, True),
    ("2300", "TDS Payable", AccountType.LIABILITY.value, "TAX_PAYABLE", NormalBalance.CREDIT.value, False),
    ("3100", "Owner's Capital & Reserves", AccountType.EQUITY.value, "EQUITY", NormalBalance.CREDIT.value, False),
    ("4100", "Sales Revenue", AccountType.INCOME.value, "OPERATING_INCOME", NormalBalance.CREDIT.value, False),
    ("5100", "Purchases", AccountType.EXPENSE.value, "DIRECT_EXPENSE", NormalBalance.DEBIT.value, False),
    ("5200", "Electricity Expenses", AccountType.EXPENSE.value, "OPERATING_EXPENSE", NormalBalance.DEBIT.value, False),
    ("5300", "Office Expenses", AccountType.EXPENSE.value, "OPERATING_EXPENSE", NormalBalance.DEBIT.value, False),
    ("5400", "Rent Expenses", AccountType.EXPENSE.value, "OPERATING_EXPENSE", NormalBalance.DEBIT.value, False),
]


def _make_valid_gstin(prefix_14: str) -> str:
    """Build and assert a valid 15-char Indian GSTIN from a 14-char prefix."""
    gstin = f"{prefix_14.upper()}{compute_gstin_check_digit(prefix_14)}"
    if not validate_gstin(gstin):
        raise ValueError(f"Generated invalid GSTIN: {gstin}")
    return gstin


SAHYADRI_GSTIN = _make_valid_gstin("27AABCS1234F1Z")
KAVERI_GSTIN = _make_valid_gstin("29AAACK5678M1Z")

VENDOR_MAHARASHTRA_INDUSTRIAL_GSTIN = _make_valid_gstin("27AABCM4411D1Z")
VENDOR_NIMBUS_TECH_GSTIN = _make_valid_gstin("29AAACN7788K1Z")
VENDOR_DECCAN_PRECISION_GSTIN = _make_valid_gstin("29AABCD3322E1Z")


def create_default_coa(db: Session, company_id: str) -> dict[str, Account]:
    """Idempotently create standard Indian MSME Chart of Accounts for a company."""
    existing_accounts = (
        db.execute(select(Account).where(Account.company_id == company_id)).scalars().all()
    )
    accounts_by_code: dict[str, Account] = {acc.code: acc for acc in existing_accounts}

    for code, name, acc_type, sub_type, normal_bal, is_system in STANDARD_MSME_COA:
        if code in accounts_by_code:
            continue
        account = Account(
            company_id=company_id,
            code=code,
            name=name,
            account_type=acc_type,
            sub_type=sub_type,
            normal_balance=normal_bal,
            is_system=is_system,
            is_active=True,
        )
        db.add(account)
        accounts_by_code[code] = account

    db.flush()
    return accounts_by_code


def _get_or_create_company(
    db: Session,
    *,
    name: str,
    gstin: str,
    state_code: str,
) -> tuple[Company, bool]:
    existing = db.execute(select(Company).where(Company.gstin == gstin)).scalar_one_or_none()
    if existing is not None:
        return existing, False
    company = Company(
        name=name,
        gstin=gstin,
        pan=gstin[2:12],
        state_code=state_code,
        fiscal_year_start=4,
        is_demo=True,
        is_active=True,
    )
    db.add(company)
    db.flush()
    return company, True


def _get_or_create_user(
    db: Session,
    *,
    email: str,
    full_name: str,
    password_hash: str,
) -> tuple[User, bool]:
    existing = db.execute(select(User).where(User.email == email)).scalar_one_or_none()
    if existing is not None:
        return existing, False
    user = User(
        full_name=full_name,
        email=email,
        password_hash=password_hash,
        is_active=True,
    )
    db.add(user)
    db.flush()
    return user, True


def _ensure_membership(
    db: Session,
    *,
    company_id: str,
    user_id: str,
    role: str,
) -> tuple[CompanyMembership, bool]:
    existing = db.execute(
        select(CompanyMembership).where(
            CompanyMembership.company_id == company_id,
            CompanyMembership.user_id == user_id,
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing, False
    membership = CompanyMembership(
        company_id=company_id,
        user_id=user_id,
        role=role,
    )
    db.add(membership)
    db.flush()
    return membership, True


def _ensure_vendor(
    db: Session,
    *,
    company_id: str,
    legal_name: str,
    trade_name: str | None,
    gstin: str,
    default_expense_account_id: str,
    msme_udyam_no: str | None,
) -> tuple[Vendor, bool]:
    existing = db.execute(
        select(Vendor).where(Vendor.company_id == company_id, Vendor.gstin == gstin)
    ).scalar_one_or_none()
    if existing is not None:
        return existing, False
    vendor = Vendor(
        company_id=company_id,
        legal_name=legal_name,
        trade_name=trade_name,
        gstin=gstin,
        pan=gstin[2:12],
        state_code=gstin[:2],
        default_expense_account_id=default_expense_account_id,
        msme_udyam_no=msme_udyam_no,
        status=VendorStatus.ACTIVE.value,
    )
    db.add(vendor)
    db.flush()
    return vendor, True


def _ensure_gstr2b(
    db: Session,
    *,
    company_id: str,
    return_period: str,
    supplier_gstin: str,
    supplier_name: str,
    invoice_number: str,
    invoice_date: date,
    taxable_value: Decimal,
    cgst_amount: Decimal,
    sgst_amount: Decimal,
    igst_amount: Decimal,
    total_tax: Decimal,
    itc_availability: str = "AVAILABLE",
    filing_status: str = "FILED",
) -> bool:
    existing = db.execute(
        select(Gstr2bRecord).where(
            Gstr2bRecord.company_id == company_id,
            Gstr2bRecord.supplier_gstin == supplier_gstin,
            Gstr2bRecord.invoice_number == invoice_number,
        )
    ).scalar_one_or_none()
    if existing is not None:
        return False
    db.add(
        Gstr2bRecord(
            company_id=company_id,
            return_period=return_period,
            source_batch="DEMO_SAMPLE_GSTR2B",
            supplier_gstin=supplier_gstin,
            supplier_name=supplier_name,
            invoice_number=invoice_number,
            invoice_date=invoice_date,
            taxable_value=round_money(taxable_value),
            cgst_amount=round_money(cgst_amount),
            sgst_amount=round_money(sgst_amount),
            igst_amount=round_money(igst_amount),
            total_tax=round_money(total_tax),
            itc_availability=itc_availability,
            filing_status=filing_status,
            is_demo=True,
        )
    )
    db.flush()
    return True


def seed_demo_data(db: Session) -> bool:
    """Idempotently seed demo companies, users, memberships, COA, vendors, and GSTR-2B records.

    Returns True if any new demo records were inserted, False if already seeded.
    """
    created_any = False

    # 1. Two synthetic Indian MSME demo companies
    company_a, a_created = _get_or_create_company(
        db,
        name="[DEMO] Sahyadri Industrial Traders Pvt Ltd",
        gstin=SAHYADRI_GSTIN,
        state_code="27",
    )
    company_b, b_created = _get_or_create_company(
        db,
        name="[DEMO] Kaveri Precision Manufacturing LLP",
        gstin=KAVERI_GSTIN,
        state_code="29",
    )
    created_any = created_any or a_created or b_created

    # 2. Users (password Demo@1234)
    demo_pw_hash = hash_password("Demo@1234")
    owner_a, u1 = _get_or_create_user(
        db,
        email="owner.sahyadri@demo.lekhatrace.in",
        full_name="Rajesh Deshmukh",
        password_hash=demo_pw_hash,
    )
    accountant_a, u2 = _get_or_create_user(
        db,
        email="accountant.sahyadri@demo.lekhatrace.in",
        full_name="Priya Kulkarni",
        password_hash=demo_pw_hash,
    )
    ca_a, u3 = _get_or_create_user(
        db,
        email="ca.reviewer@demo.lekhatrace.in",
        full_name="CA Arjun Mehta",
        password_hash=demo_pw_hash,
    )
    owner_b, u4 = _get_or_create_user(
        db,
        email="owner.kaveri@demo.lekhatrace.in",
        full_name="Suresh Hegde",
        password_hash=demo_pw_hash,
    )
    created_any = created_any or u1 or u2 or u3 or u4

    # 3. Strict tenant-isolated memberships
    m_specs = [
        (company_a.id, owner_a.id, UserRole.OWNER.value),
        (company_a.id, accountant_a.id, UserRole.ACCOUNTANT.value),
        (company_a.id, ca_a.id, UserRole.CA_REVIEWER.value),
        (company_b.id, owner_b.id, UserRole.OWNER.value),
    ]
    for cid, uid, role in m_specs:
        _, m_created = _ensure_membership(db, company_id=cid, user_id=uid, role=role)
        created_any = created_any or m_created

    # 4. Chart of Accounts per company
    coa_a = create_default_coa(db, company_a.id)
    coa_b = create_default_coa(db, company_b.id)

    if a_created:
        record_audit_event(
            db,
            company_id=company_a.id,
            actor_user_id=owner_a.id,
            actor_type="SYSTEM",
            action="COMPANY_CREATED",
            entity_type="Company",
            entity_id=company_a.id,
            summary=f"Seeded demo company '{company_a.name}' ({company_a.gstin}).",
            details_json={"gstin": company_a.gstin, "is_demo": True},
        )
    if b_created:
        record_audit_event(
            db,
            company_id=company_b.id,
            actor_user_id=owner_b.id,
            actor_type="SYSTEM",
            action="COMPANY_CREATED",
            entity_type="Company",
            entity_id=company_b.id,
            summary=f"Seeded demo company '{company_b.name}' ({company_b.gstin}).",
            details_json={"gstin": company_b.gstin, "is_demo": True},
        )

    # 5. Sample Vendors
    v1, v1_created = _ensure_vendor(
        db,
        company_id=company_a.id,
        legal_name="Maharashtra Industrial Fasteners Pvt Ltd",
        trade_name="MIF Fasteners",
        gstin=VENDOR_MAHARASHTRA_INDUSTRIAL_GSTIN,
        default_expense_account_id=coa_a["5100"].id,
        msme_udyam_no="UDYAM-MH-26-0014521",
    )
    v2, v2_created = _ensure_vendor(
        db,
        company_id=company_a.id,
        legal_name="Nimbus Office & IT Supplies Pvt Ltd",
        trade_name="Nimbus Supplies",
        gstin=VENDOR_NIMBUS_TECH_GSTIN,
        default_expense_account_id=coa_a["5300"].id,
        msme_udyam_no=None,
    )
    v3, v3_created = _ensure_vendor(
        db,
        company_id=company_b.id,
        legal_name="Deccan Precision Toolings LLP",
        trade_name="Deccan Toolings",
        gstin=VENDOR_DECCAN_PRECISION_GSTIN,
        default_expense_account_id=coa_b["5100"].id,
        msme_udyam_no="UDYAM-KA-03-0088124",
    )
    created_any = created_any or v1_created or v2_created or v3_created

    # 6. Sample GSTR-2B records
    g1 = _ensure_gstr2b(
        db,
        company_id=company_a.id,
        return_period="032026",
        supplier_gstin=v1.gstin or VENDOR_MAHARASHTRA_INDUSTRIAL_GSTIN,
        supplier_name=v1.legal_name,
        invoice_number="MIF/25-26/0412",
        invoice_date=date(2026, 3, 10),
        taxable_value=D("100000.00"),
        cgst_amount=D("9000.00"),
        sgst_amount=D("9000.00"),
        igst_amount=D("0.00"),
        total_tax=D("18000.00"),
    )
    g2 = _ensure_gstr2b(
        db,
        company_id=company_a.id,
        return_period="032026",
        supplier_gstin=v2.gstin or VENDOR_NIMBUS_TECH_GSTIN,
        supplier_name=v2.legal_name,
        invoice_number="NIM-2026-0158",
        invoice_date=date(2026, 3, 18),
        taxable_value=D("50000.00"),
        cgst_amount=D("0.00"),
        sgst_amount=D("0.00"),
        igst_amount=D("9000.00"),
        total_tax=D("9000.00"),
    )
    g3 = _ensure_gstr2b(
        db,
        company_id=company_b.id,
        return_period="032026",
        supplier_gstin=v3.gstin or VENDOR_DECCAN_PRECISION_GSTIN,
        supplier_name=v3.legal_name,
        invoice_number="DPT-2026-0091",
        invoice_date=date(2026, 3, 14),
        taxable_value=D("40000.00"),
        cgst_amount=D("3600.00"),
        sgst_amount=D("3600.00"),
        igst_amount=D("0.00"),
        total_tax=D("7200.00"),
    )
    created_any = created_any or g1 or g2 or g3

    db.commit()
    return created_any


def _should_seed_in_current_env() -> bool:
    if settings.app_env.strip().lower() == "production":
        return os.getenv("ENABLE_DEMO_SEED", "").strip().lower() == "true"
    return settings.enable_demo_seed


if __name__ == "__main__":
    if not _should_seed_in_current_env():
        print("Demo seed skipped: disabled for current environment.")
        sys.exit(0)

    inspector = inspect(engine)
    required_tables = {"companies", "users", "company_memberships", "accounts", "vendors", "gstr2b_records"}
    existing_tables = set(inspector.get_table_names())
    missing_tables = sorted(required_tables - existing_tables)
    if missing_tables:
        print(
            f"Database schema not initialized (missing tables: {', '.join(missing_tables)}). "
            "Run 'alembic upgrade head' first.",
            file=sys.stderr,
        )
        sys.exit(1)

    with SessionLocal() as session:
        inserted = seed_demo_data(session)
        status_msg = "Seeded demo data." if inserted else "Demo data already present (no changes)."
        print(status_msg)
