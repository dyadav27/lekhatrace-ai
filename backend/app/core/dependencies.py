"""FastAPI authentication, tenant isolation, and RBAC dependencies."""

from collections.abc import Callable
from dataclasses import dataclass

from fastapi import Depends, Header, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.core.database import get_db
from app.core.exceptions import ForbiddenError
from app.core.security import decode_access_token
from app.models.company import Company
from app.models.membership import CompanyMembership, UserRole
from app.models.user import User

bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class TenantContext:
    """Resolved authenticated user and verified company tenant membership."""

    user: User
    company: Company
    company_id: str
    membership: CompanyMembership
    role: str


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    """Resolve and return the authenticated active user from Bearer JWT."""
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication credentials were not provided.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    payload = decode_access_token(credentials.credentials)
    user_id = str(payload["sub"])
    user = db.execute(select(User).where(User.id == user_id)).scalar_one_or_none()
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authenticated user account not found or inactive.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def get_tenant_context(
    x_company_id: str | None = Header(default=None, alias="X-Company-ID"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> TenantContext:
    """Resolve tenant context from X-Company-ID header or user's first active membership."""
    stmt = (
        select(CompanyMembership)
        .options(joinedload(CompanyMembership.company))
        .join(Company, CompanyMembership.company_id == Company.id)
        .where(
            CompanyMembership.user_id == current_user.id,
            Company.is_active.is_(True),
        )
    )

    if x_company_id is not None and x_company_id.strip():
        requested_id = x_company_id.strip()
        membership = db.execute(
            stmt.where(CompanyMembership.company_id == requested_id)
        ).scalar_one_or_none()
        if membership is None:
            raise ForbiddenError("You do not have access to the requested company.")
    else:
        membership = (
            db.execute(stmt.order_by(CompanyMembership.created_at.asc(), CompanyMembership.id.asc()))
            .scalars()
            .first()
        )
        if membership is None:
            raise ForbiddenError("User does not belong to any active company.")

    return TenantContext(
        user=current_user,
        company=membership.company,
        company_id=membership.company_id,
        membership=membership,
        role=membership.role,
    )


def require_roles(*roles: str | UserRole) -> Callable[..., TenantContext]:
    """Build a FastAPI dependency enforcing RBAC role membership on the active tenant."""
    allowed = {role.value if isinstance(role, UserRole) else str(role) for role in roles}

    def _role_guard(ctx: TenantContext = Depends(get_tenant_context)) -> TenantContext:
        if ctx.role not in allowed:
            raise ForbiddenError(
                f"Role '{ctx.role}' is not authorized to perform this action.",
                details={"required_roles": sorted(allowed), "current_role": ctx.role},
            )
        return ctx

    return _role_guard
