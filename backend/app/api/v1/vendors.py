"""Tenant-scoped Vendor master endpoints: GET /vendors, POST /vendors."""

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import TenantContext, get_tenant_context, require_roles
from app.core.exceptions import ConflictError, ValidationError
from app.models.account import Account
from app.models.membership import UserRole
from app.models.vendor import Vendor
from app.schemas.common import PaginatedResponse
from app.schemas.vendor import VendorCreate, VendorOut
from app.services.audit_service import record_audit_event

router = APIRouter()


@router.get("", response_model=PaginatedResponse[VendorOut])
def list_vendors(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> PaginatedResponse[VendorOut]:
    """List paginated vendors for the active tenant company."""
    total = int(
        db.execute(
            select(func.count(Vendor.id)).where(Vendor.company_id == ctx.company_id)
        ).scalar_one()
    )
    rows = (
        db.execute(
            select(Vendor)
            .where(Vendor.company_id == ctx.company_id)
            .order_by(Vendor.legal_name.asc(), Vendor.id.asc())
            .limit(limit)
            .offset(offset)
        )
        .scalars()
        .all()
    )
    return PaginatedResponse[VendorOut](
        items=[VendorOut.model_validate(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("", response_model=VendorOut, status_code=status.HTTP_201_CREATED)
def create_vendor(
    payload: VendorCreate,
    ctx: TenantContext = Depends(require_roles(UserRole.OWNER, UserRole.ACCOUNTANT)),
    db: Session = Depends(get_db),
) -> VendorOut:
    """Create a tenant-scoped vendor master record."""
    if payload.gstin:
        existing_gstin = db.execute(
            select(Vendor).where(
                Vendor.company_id == ctx.company_id,
                Vendor.gstin == payload.gstin,
            )
        ).scalar_one_or_none()
        if existing_gstin is not None:
            raise ConflictError(
                f"A vendor with GSTIN '{payload.gstin}' already exists in this company.",
                details={"gstin": payload.gstin},
            )

    if payload.default_expense_account_id is not None:
        expense_account = db.execute(
            select(Account).where(
                Account.id == payload.default_expense_account_id,
                Account.company_id == ctx.company_id,
            )
        ).scalar_one_or_none()
        if expense_account is None:
            raise ValidationError(
                "default_expense_account_id must belong to the active company.",
                details={"default_expense_account_id": payload.default_expense_account_id},
            )

    vendor = Vendor(
        company_id=ctx.company_id,
        legal_name=payload.legal_name,
        trade_name=payload.trade_name,
        gstin=payload.gstin,
        pan=payload.pan,
        state_code=payload.state_code,
        default_expense_account_id=payload.default_expense_account_id,
        msme_udyam_no=payload.msme_udyam_no,
        status=payload.status.value,
    )
    db.add(vendor)
    db.flush()

    record_audit_event(
        db,
        company_id=ctx.company_id,
        actor_user_id=ctx.user.id,
        actor_type="USER",
        action="VENDOR_CREATED",
        entity_type="Vendor",
        entity_id=vendor.id,
        summary=f"Created vendor '{vendor.legal_name}'.",
        details_json={
            "legal_name": vendor.legal_name,
            "gstin": vendor.gstin,
            "default_expense_account_id": vendor.default_expense_account_id,
        },
    )
    db.commit()
    db.refresh(vendor)
    return VendorOut.model_validate(vendor)
