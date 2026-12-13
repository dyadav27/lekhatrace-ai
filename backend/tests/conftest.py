"""Isolated API test fixtures; the application engine never targets local dev data."""

import os
import shutil
from pathlib import Path

# Set these before importing the application so its process-wide engine is in-memory
# and demo seeding cannot touch a developer database during lifespan startup.
os.environ["DATABASE_URL"] = "sqlite://"
os.environ["APP_ENV"] = "test"
os.environ["ENABLE_DEMO_SEED"] = "false"
os.environ["AI_MODE"] = "demo"
os.environ["GEMINI_API_KEY"] = ""
os.environ["JWT_SECRET_KEY"] = "test-only-jwt-secret-long-enough-for-sha256"

from collections.abc import Generator  # noqa: E402

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, event  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402

from app.core.database import Base, get_db  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.main import app  # noqa: E402
from app.models.company import Company  # noqa: E402
from app.models.membership import CompanyMembership, UserRole  # noqa: E402
from app.models.user import User  # noqa: E402
from app.models.vendor import Vendor  # noqa: E402
from app.services.seed_service import create_default_coa  # noqa: E402

TEST_PASSWORD = "Test-Only-Password-42!"


@pytest.fixture
def db_session_factory(tmp_path: Path) -> Generator[sessionmaker[Session], None, None]:
    """Create a fresh file-backed SQLite database for each test case."""
    database_path = tmp_path / "api-test.sqlite3"
    test_engine = create_engine(
        f"sqlite:///{database_path.as_posix()}",
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(test_engine, "connect")
    def enable_foreign_keys(connection, _record) -> None:
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(test_engine)
    factory = sessionmaker(bind=test_engine, autoflush=False, expire_on_commit=False)
    try:
        yield factory
    finally:
        test_engine.dispose()
        database_path.unlink(missing_ok=True)


@pytest.fixture
def db(db_session_factory: sessionmaker[Session]) -> Generator[Session, None, None]:
    """Provide a direct session for synthetic setup and assertions."""
    session = db_session_factory()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def client(
    db_session_factory: sessionmaker[Session], tmp_path
) -> Generator[TestClient, None, None]:
    """Serve the real FastAPI app while overriding DB access with test-only SQLite."""
    from app.core.config import settings

    previous_upload_dir = settings.upload_dir
    previous_seed_setting = settings.enable_demo_seed
    test_upload_dir = tmp_path / "uploads"
    settings.upload_dir = str(test_upload_dir)
    settings.enable_demo_seed = False

    def override_get_db() -> Generator[Session, None, None]:
        session = db_session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()
        settings.upload_dir = previous_upload_dir
        settings.enable_demo_seed = previous_seed_setting
        shutil.rmtree(test_upload_dir, ignore_errors=True)


def make_user(db: Session, email: str, *, name: str = "Test User") -> User:
    user = User(
        full_name=name,
        email=email,
        password_hash=hash_password(TEST_PASSWORD),
        is_active=True,
    )
    db.add(user)
    db.flush()
    return user


def make_company(
    db: Session,
    user: User,
    *,
    number: int = 1,
    role: UserRole = UserRole.OWNER,
) -> Company:
    from app.core.decimal_utils import compute_gstin_check_digit

    state = "27" if number % 2 else "29"
    prefix = f"{state}AABCS{number:04d}F1Z"
    company = Company(
        name=f"Synthetic Test Company {number}",
        gstin=f"{prefix}{compute_gstin_check_digit(prefix)}",
        pan=prefix[2:12],
        state_code=state,
        fiscal_year_start=4,
        is_demo=False,
        is_active=True,
    )
    db.add(company)
    db.flush()
    db.add(CompanyMembership(company_id=company.id, user_id=user.id, role=role.value))
    create_default_coa(db, company.id)
    db.flush()
    return company


def add_vendor(db: Session, company: Company, name: str) -> Vendor:
    vendor = Vendor(
        company_id=company.id,
        legal_name=name,
        status="ACTIVE",
    )
    db.add(vendor)
    db.flush()
    return vendor


def login_headers(client: TestClient, email: str) -> dict[str, str]:
    response = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": TEST_PASSWORD},
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}
