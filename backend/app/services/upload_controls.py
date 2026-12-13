"""Process-local upload admission and per-company critical sections."""

from contextlib import contextmanager
from threading import BoundedSemaphore, Lock

from app.core.config import settings

_semaphore = BoundedSemaphore(settings.max_concurrent_uploads)
_parser_semaphore = BoundedSemaphore(settings.max_concurrent_parsers)
_company_locks = tuple(Lock() for _ in range(256))


@contextmanager
def upload_slot():
    if not _semaphore.acquire(blocking=False):
        from app.core.exceptions import UploadCapacityError
        raise UploadCapacityError()
    try:
        yield
    finally:
        _semaphore.release()


@contextmanager
def company_quota_lock(company_id: str):
    lock = _company_locks[hash(company_id) % len(_company_locks)]
    with lock:
        yield


@contextmanager
def parser_slot():
    if not _parser_semaphore.acquire(blocking=False):
        from app.core.exceptions import UploadCapacityError
        raise UploadCapacityError()
    try:
        yield
    finally:
        _parser_semaphore.release()
