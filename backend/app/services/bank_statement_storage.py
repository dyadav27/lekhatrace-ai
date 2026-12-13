"""Private, company-confined storage for uploaded CSV statement originals."""

import hashlib
import os
from pathlib import Path
from uuid import UUID

from app.core.config import settings
from app.core.exceptions import ValidationError
from app.services.storage_configuration import private_storage_root


def _root() -> Path:
    frontend_dist = Path(__file__).resolve().parents[3] / "frontend" / "dist"
    return private_storage_root(settings.upload_dir, public_roots=(frontend_dist,))


def _path(company_id: str, storage_key: str) -> Path:
    try:
        if str(UUID(company_id)) != company_id.lower():
            raise ValueError
    except (ValueError, AttributeError) as exc:
        raise ValidationError("Invalid bank statement storage scope.") from exc
    parts = Path(storage_key).parts
    if len(parts) != 3 or parts[0] != company_id or parts[1] != "bank-statements" or not parts[2].endswith(".csv"):
        raise ValidationError("Invalid bank statement storage reference.")
    try:
        if str(UUID(parts[2][:-4])) != parts[2][:-4].lower():
            raise ValueError
    except ValueError as exc:
        raise ValidationError("Invalid bank statement storage reference.") from exc
    root = _root()
    company_dir = root / company_id
    folder = company_dir / "bank-statements"
    if company_dir.is_symlink() or folder.is_symlink():
        raise ValidationError("Bank statement storage path is not private and confined.")
    resolved = (folder / parts[2]).resolve(strict=False)
    if not resolved.is_relative_to(root) or resolved.parent != folder.resolve(strict=False):
        raise ValidationError("Bank statement storage path is not private and confined.")
    return resolved


def store_statement(company_id: str, batch_id: str, data: bytes) -> tuple[str, str]:
    """Create a new private CSV object exclusively and return its key and digest."""
    try:
        if str(UUID(batch_id)) != batch_id.lower():
            raise ValueError
    except (ValueError, AttributeError) as exc:
        raise ValidationError("Invalid statement import identifier.") from exc
    storage_key = f"{company_id}/bank-statements/{batch_id}.csv"
    destination = _path(company_id, storage_key)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.parent.is_symlink():
        raise ValidationError("Bank statement storage path is not private and confined.")
    try:
        with destination.open("xb") as target:
            target.write(data)
            target.flush()
            os.fsync(target.fileno())
    except FileExistsError as exc:
        raise ValidationError("Statement object already exists; retry using its existing import batch.") from exc
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    return storage_key, hashlib.sha256(data).hexdigest()


def read_statement(company_id: str, storage_key: str, expected_hash: str) -> bytes:
    path = _path(company_id, storage_key)
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected_hash:
        raise ValidationError("Stored statement no longer matches its import identity.")
    return data


def remove_statement(company_id: str, storage_key: str) -> None:
    path = _path(company_id, storage_key)
    path.unlink(missing_ok=True)
