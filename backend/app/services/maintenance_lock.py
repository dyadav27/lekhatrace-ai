"""Cross-worker maintenance locks with documented SQLite fallback."""

from contextlib import contextmanager
from uuid import uuid5, NAMESPACE_URL

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.services.upload_controls import company_quota_lock


@contextmanager
def reconciliation_lock(db: Session, company_id: str, object_key: str):
    """Serialize one tenant storage repair across PostgreSQL workers when available."""
    if db.get_bind().dialect.name != "postgresql":
        with company_quota_lock(company_id):
            yield
        return

    lock_key = uuid5(NAMESPACE_URL, f"lekhatrace-reconcile:{company_id}:{object_key}").int & 0x7FFF_FFFF_FFFF_FFFF
    connection = db.connection()
    connection.execute(text("SELECT pg_advisory_lock(:lock_key)"), {"lock_key": lock_key})
    try:
        yield
    finally:
        connection.execute(text("SELECT pg_advisory_unlock(:lock_key)"), {"lock_key": lock_key})
