"""Company onboarding and tenant membership query services."""

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.core.exceptions import ConflictError
from app.models.company import Company
from app.models.membership import CompanyMembership, UserRole
from app.schemas.company import CompanyOut
from app.services.audit_service import record_audit_event
from app.services.seed_service import create_default_coa


def _to_company_out(company: Company, role: str | None) -> CompanyOut:
    return CompanyOut(
        id=company.id,
        name=company.name,
        gstin=company.gstin,
        pan=company.pan,
        state_code=company.state_code,
        fiscal_year_start=company.fiscal_year_start,
        is_demo=company.is_demo,
        is_active=company.is_active,
        role=role,
        created_at=company.created_at,
        updated_at=company.updated_at,
    )


def get_user_companies(db: Session, user_id: str) -> list[CompanyOut]:
    """Return all active companies a user belongs to, ordered deterministically."""
    memberships = (
        db.execute(
            select(CompanyMembership)
            .options(joinedload(CompanyMembership.company))
            .join(Company, CompanyMembership.company_id == Company.id)
            .where(
                CompanyMembership.user_id == user_id,
                Company.is_active.is_(True),
            )
            .order_by(CompanyMembership.created_at.asc(), CompanyMembership.id.asc())
        )
        .scalars()
        .all()
    )
    return [_to_company_out(m.company, m.role) for m in memberships]


def get_user_companies_paginated(
    db: Session,
    user_id: str,
    *,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[CompanyOut], int]:
    """Return paginated active companies for a user and total count."""
    base_filter = (
        CompanyMembership.user_id == user_id,
        Company.is_active.is_(True),
    )
    total = int(
        db.execute(
            select(func.count(CompanyMembership.id))
            .join(Company, CompanyMembership.company_id == Company.id)
            .where(*base_filter)
        ).scalar_one()
    )
    memberships = (
        db.execute(
            select(CompanyMembership)
            .options(joinedload(CompanyMembership.company))
            .join(Company, CompanyMembership.company_id == Company.id)
            .where(*base_filter)
            .order_by(CompanyMembership.created_at.asc(), CompanyMembership.id.asc())
            .limit(limit)
            .offset(offset)
        )
        .scalars()
        .all()
    )
    return [_to_company_out(m.company, m.role) for m in memberships], total


def create_company_with_owner(
    db: Session,
    *,
    owner_user_id: str,
    name: str,
    gstin: str,
    fiscal_year_start: int = 4,
    pan: str | None = None,
    state_code: str | None = None,
    is_demo: bool = False,
) -> CompanyOut:
    """Create a tenant company, assign OWNER membership, seed MSME COA, and log audit events."""
    normalized_gstin = gstin.strip().upper()
    existing = db.execute(
        select(Company).where(Company.gstin == normalized_gstin)
    ).scalar_one_or_none()
    if existing is not None:
        raise ConflictError(f"A company with GSTIN '{normalized_gstin}' already exists.")

    resolved_state_code = state_code.strip() if state_code else normalized_gstin[:2]
    resolved_pan = pan.strip().upper() if pan else normalized_gstin[2:12]

    company = Company(
        name=name.strip(),
        gstin=normalized_gstin,
        pan=resolved_pan,
        state_code=resolved_state_code,
        fiscal_year_start=fiscal_year_start,
        is_demo=is_demo,
        is_active=True,
    )
    db.add(company)
    db.flush()

    membership = CompanyMembership(
        company_id=company.id,
        user_id=owner_user_id,
        role=UserRole.OWNER.value,
    )
    db.add(membership)
    db.flush()

    create_default_coa(db, company.id)

    record_audit_event(
        db,
        company_id=company.id,
        actor_user_id=owner_user_id,
        actor_type="USER",
        action="COMPANY_CREATED",
        entity_type="Company",
        entity_id=company.id,
        summary=f"Created company '{company.name}' ({company.gstin}).",
        details_json={
            "name": company.name,
            "gstin": company.gstin,
            "state_code": company.state_code,
            "fiscal_year_start": company.fiscal_year_start,
        },
    )
    record_audit_event(
        db,
        company_id=company.id,
        actor_user_id=owner_user_id,
        actor_type="USER",
        action="MEMBERSHIP_CREATED",
        entity_type="CompanyMembership",
        entity_id=membership.id,
        summary=f"Assigned OWNER role to user '{owner_user_id}' for '{company.name}'.",
        details_json={
            "user_id": owner_user_id,
            "role": membership.role,
        },
    )
    db.flush()
    db.refresh(company)
    return _to_company_out(company, membership.role)
