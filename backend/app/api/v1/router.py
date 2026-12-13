"""API v1 router assembling /health, /auth, /companies, /accounts, and /vendors."""

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.v1 import accounting, accounts, auth, banking, companies, documents, financial_intelligence, invoice_intelligence, vendors
from app.core.config import settings
from app.core.database import get_db
from app.schemas.common import HealthResponse

api_router = APIRouter()


@api_router.get("/health", response_model=HealthResponse, tags=["Health"])
def health_check(db: Session = Depends(get_db)) -> HealthResponse:
    """Verify service and database connectivity."""
    db.execute(text("SELECT 1"))
    return HealthResponse(
        status="ok",
        database="connected",
        environment=settings.app_env,
        ai_mode=settings.effective_ai_mode,
    )


api_router.include_router(auth.router, prefix="/auth", tags=["Auth"])
api_router.include_router(companies.router, prefix="/companies", tags=["Companies"])
api_router.include_router(accounts.router, prefix="/accounts", tags=["Accounts"])
api_router.include_router(vendors.router, prefix="/vendors", tags=["Vendors"])
api_router.include_router(accounting.router, prefix="/accounting", tags=["Accounting intelligence"])
api_router.include_router(banking.router, prefix="/banking", tags=["Banking and reconciliation"])
api_router.include_router(financial_intelligence.router, prefix="/financial-intelligence", tags=["Financial intelligence"])
api_router.include_router(documents.router, prefix="/documents", tags=["Documents"])
api_router.include_router(invoice_intelligence.router, tags=["Invoice intelligence"])
