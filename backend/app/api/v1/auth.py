"""Authentication endpoints: POST /auth/login and GET /auth/me."""

from fastapi import APIRouter, Depends, Header
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.core.exceptions import ForbiddenError
from app.models.user import User
from app.schemas.auth import LoginRequest, MeResponse, TokenResponse, UserOut
from app.services.auth_service import authenticate_user, build_login_response
from app.services.company_service import get_user_companies

router = APIRouter()


@router.post("/login", response_model=TokenResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)) -> TokenResponse:
    """Authenticate user with email and password and issue a Bearer JWT."""
    user = authenticate_user(db, email=payload.email, password=payload.password)
    return build_login_response(db, user)


@router.get("/me", response_model=MeResponse)
def me(
    x_company_id: str | None = Header(default=None, alias="X-Company-ID"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MeResponse:
    """Return authenticated user profile, authorized companies, and active tenant."""
    companies = get_user_companies(db, current_user.id)
    active_company = None
    if x_company_id is not None and x_company_id.strip():
        requested_id = x_company_id.strip()
        active_company = next((c for c in companies if c.id == requested_id), None)
        if active_company is None:
            raise ForbiddenError("You do not have access to the requested company.")
    elif companies:
        active_company = companies[0]

    return MeResponse(
        user=UserOut.model_validate(current_user),
        companies=companies,
        active_company=active_company,
    )
