"""Authentication service for credential verification and JWT login responses."""

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import ForbiddenError
from app.core.security import create_access_token, verify_password
from app.models.user import User
from app.schemas.auth import TokenResponse, UserOut
from app.services.company_service import get_user_companies


def authenticate_user(db: Session, *, email: str, password: str) -> User:
    """Verify user email and password, ensuring the account is active."""
    normalized_email = email.strip().lower()
    user = db.execute(select(User).where(User.email == normalized_email)).scalar_one_or_none()
    if user is None or not verify_password(password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not user.is_active:
        raise ForbiddenError("User account is inactive.")
    return user


def build_login_response(db: Session, user: User) -> TokenResponse:
    """Issue a Bearer JWT and assemble authorized companies for an authenticated user."""
    companies = get_user_companies(db, user.id)
    token = create_access_token(user.id, extra_claims={"email": user.email})
    return TokenResponse(
        access_token=token,
        user=UserOut.model_validate(user),
        companies=companies,
    )
