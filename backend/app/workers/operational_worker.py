"""Polling worker for persisted financial operations events and monitoring cycles."""
import logging
import os
import signal
import socket
import threading
import time
import uuid

from sqlalchemy import select

from app.core.database import SessionLocal
from app.models.company import Company
from app.services.financial_operations import run_company_cycle

logger = logging.getLogger("lekhatrace.operations.worker")
_STOP = threading.Event()


def _stop(_signum, _frame) -> None:
    _STOP.set()


def run() -> None:
    """Run with bounded batches and graceful SIGINT/SIGTERM shutdown."""
    signal.signal(signal.SIGINT, _stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _stop)
    worker_id = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
    interval = max(5, min(int(os.getenv("OPERATIONS_POLL_SECONDS", "30")), 3600))
    batch_size = max(1, min(int(os.getenv("OPERATIONS_BATCH_SIZE", "25")), 100))
    logger.info("Operations worker started (id=%s, interval=%s, batch=%s)", worker_id, interval, batch_size)
    while not _STOP.is_set():
        cycle_started = time.monotonic()
        db = SessionLocal()
        try:
            company_ids = db.execute(select(Company.id).where(Company.is_active.is_(True))
                .order_by(Company.id).limit(500)).scalars().all()
            for company_id in company_ids:
                if _STOP.is_set():
                    break
                try:
                    run_company_cycle(db, company_id=company_id, worker_id=worker_id, batch_size=batch_size)
                except Exception:
                    db.rollback()
                    logger.exception("Operations cycle failed safely for company scope")
        finally:
            db.close()
        delay = max(0, interval - (time.monotonic() - cycle_started))
        _STOP.wait(delay)
    logger.info("Operations worker stopped (id=%s)", worker_id)


if __name__ == "__main__":
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    run()
