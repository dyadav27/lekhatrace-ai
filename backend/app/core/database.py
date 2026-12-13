"""SQLAlchemy 2.x engine, session management, base class, and portable column types."""

from collections.abc import Generator
from typing import Any

from sqlalchemy import BigInteger, JSON, Numeric, create_engine, event
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.types import TypeDecorator

from app.core.config import settings
from app.core.decimal_utils import DecimalInput, paise, rupees_from_paise

JSONType = JSON().with_variant(JSONB, "postgresql")


class MoneyInPaise(TypeDecorator):
    """Expose INR as Decimal while storing finalized values as signed integer paise."""

    impl = BigInteger
    cache_ok = True

    def process_bind_param(self, value: DecimalInput | None, _dialect: Any) -> int | None:
        if value is None:
            return None
        return paise(value)

    def process_result_value(self, value: int | Decimal | None, _dialect: Any) -> Decimal | None:
        if value is None:
            return None
        return rupees_from_paise(value)


MoneyType = MoneyInPaise()
QtyType = Numeric(14, 4)
RateType = Numeric(7, 4)
ConfidenceType = Numeric(5, 4)

_connect_args: dict[str, Any] = {"check_same_thread": False} if settings.is_sqlite else {}

engine = create_engine(
    settings.database_url,
    connect_args=_connect_args,
    pool_pre_ping=True,
    future=True,
)


@event.listens_for(engine, "connect")
def _set_sqlite_pragma(dbapi_connection: Any, _connection_record: Any) -> None:
    """Enable foreign key enforcement on every SQLite connection."""
    if settings.is_sqlite:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


SessionLocal = sessionmaker(
    bind=engine,
    autocommit=False,
    autoflush=False,
    expire_on_commit=False,
)


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


def get_db() -> Generator[Session, None, None]:
    """Yield a SQLAlchemy session per request and close it deterministically."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
