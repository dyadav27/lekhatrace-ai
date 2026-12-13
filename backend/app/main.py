"""FastAPI application factory, lifespan seeding, root health, CORS, and exception handlers."""

from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

import app.models  # noqa: F401 - ensure all ORM models and event listeners are registered
from app.api.v1.router import api_router
from app.core.config import settings
from app.core.database import SessionLocal, engine, get_db
from app.core.exceptions import register_exception_handlers
from app.core.upload_limit import DocumentUploadLimitMiddleware
from app.schemas.common import HealthResponse
from app.services.seed_service import seed_demo_data
from app.services.storage_configuration import private_storage_root

FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Initialize upload directory and run optional idempotent demo seed when schema exists."""
    upload_root = private_storage_root(settings.upload_dir, public_roots=(FRONTEND_DIST,))
    upload_root.mkdir(parents=True, exist_ok=True)
    inspector = inspect(engine)
    if inspector.has_table("companies") and (
        inspector.has_table("invoice_processing_jobs")
        or (settings.enable_demo_seed and settings.app_env.strip().lower() != "production")
    ):
        db = SessionLocal()
        try:
            if settings.enable_demo_seed and settings.app_env.strip().lower() != "production":
                seed_demo_data(db)
            if inspector.has_table("invoice_processing_jobs"):
                from app.services.invoice_job_service import recover_interrupted_jobs
                recover_interrupted_jobs(db)
        finally:
            db.close()
    yield


def create_app() -> FastAPI:
    """Construct and configure the FastAPI application."""
    application = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        description="LEKHATRACE AI — Forensic Accounting & GST Audit Copilot",
        lifespan=lifespan,
    )

    application.add_middleware(DocumentUploadLimitMiddleware)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    register_exception_handlers(application)

    @application.get("/health", response_model=HealthResponse, tags=["Health"])
    def root_health_check(db: Session = Depends(get_db)) -> HealthResponse:
        """Root health endpoint verifying service and database connectivity."""
        db.execute(text("SELECT 1"))
        return HealthResponse(
            status="ok",
            database="connected",
            environment=settings.app_env,
            ai_mode=settings.effective_ai_mode,
        )

    application.include_router(api_router, prefix="/api/v1")

    if FRONTEND_DIST.is_dir():
        application.mount("/", StaticFiles(directory=str(FRONTEND_DIST), html=True), name="frontend")

    return application


app = create_app()
