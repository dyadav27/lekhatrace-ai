"""Tenant-scoped Chart of Accounts endpoints: GET /accounts, POST /accounts."""

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import TenantContext, get_tenant_context, require_roles
from app.core.exceptions import ConflictError
from app.models.account import Account
from app.models.membership import UserRole
from app.schemas.account import AccountCreate, AccountOut
from app.schemas.common import PaginatedResponse
from app.services.audit_service import record_audit_event

router = APIRouter()


@router.get("", response_model=PaginatedResponse[AccountOut])
def list_accounts(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> PaginatedResponse[AccountOut]:
    """List paginated Chart of Accounts entries for the active tenant company."""
    total = int(
        db.execute(
            select(func.count(Account.id)).where(Account.company_id == ctx.company_id)
        ).scalar_one()
    )
    rows = (
        db.execute(
            select(Account)
            .where(Account.company_id == ctx.company_id)
            .order_by(Account.code.asc(), Account.id.asc())
            .limit(limit)
            .offset(offset)
        )
        .scalars()
        .all()
    )
    return PaginatedResponse[AccountOut](
        items=[AccountOut.model_validate(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("", response_model=AccountOut, status_code=status.HTTP_201_CREATED)
def create_account(
    payload: AccountCreate,
    ctx: TenantContext = Depends(require_roles(UserRole.OWNER, UserRole.ACCOUNTANT)),
    db: Session = Depends(get_db),
) -> AccountOut:
    """Create a new Chart of Accounts entry in the active tenant company."""
    existing = db.execute(
        select(Account).where(
            Account.company_id == ctx.company_id,
            Account.code == payload.code,
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise ConflictError(
            f"Account code '{payload.code}' already exists for this company.",
            details={"code": payload.code},
        )

    assert payload.normal_balance is not None
    account = Account(
        company_id=ctx.company_id,
        code=payload.code,
        name=payload.name,
        account_type=payload.account_type.value,
        sub_type=payload.sub_type,
        normal_balance=payload.normal_balance.value,
        is_system=False,
        is_active=payload.is_active,
    )
    db.add(account)
    db.flush()

    record_audit_event(
        db,
        company_id=ctx.company_id,
        actor_user_id=ctx.user.id,
        actor_type="USER",
        action="ACCOUNT_CREATED",
        entity_type="Account",
        entity_id=account.id,
        summary=f"Created account {account.code} ({account.name}).",
        details_json={
            "code": account.code,
            "name": account.name,
            "account_type": account.account_type,
            "normal_balance": account.normal_balance,
        },
    )
    db.commit()
    db.refresh(account)
    return AccountOut.model_validate(account)
