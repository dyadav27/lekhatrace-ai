"""Company tenant endpoints: GET /companies, POST /companies."""

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.models.user import User
from app.schemas.common import PaginatedResponse
from app.schemas.company import CompanyCreate, CompanyOut
from app.services.company_service import create_company_with_owner, get_user_companies_paginated

router = APIRouter()


@router.get("", response_model=PaginatedResponse[CompanyOut])
def list_companies(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PaginatedResponse[CompanyOut]:
    """List paginated companies for which the authenticated user holds an active membership."""
    items, total = get_user_companies_paginated(db, current_user.id, limit=limit, offset=offset)
    return PaginatedResponse[CompanyOut](items=items, total=total, limit=limit, offset=offset)


@router.post("", response_model=CompanyOut, status_code=status.HTTP_201_CREATED)
def create_company(
    payload: CompanyCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> CompanyOut:
    """Create a new tenant company, assign caller as OWNER, and seed default COA."""
    company_out = create_company_with_owner(
        db,
        owner_user_id=current_user.id,
        name=payload.name,
        gstin=payload.gstin,
        fiscal_year_start=payload.fiscal_year_start,
        pan=payload.pan,
        state_code=payload.state_code,
    )
    db.commit()
    return company_out
