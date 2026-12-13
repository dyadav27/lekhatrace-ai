"""Conservative, exact invoice identity helpers for duplicate prevention."""

import hashlib
import json
import unicodedata
from datetime import date

from app.core.decimal_utils import DecimalInput, money_str


def normalize_invoice_number(value: str) -> str:
    """Normalize whitespace and Unicode form while preserving punctuation and zeroes."""
    if not isinstance(value, str):
        raise TypeError("Invoice number must be text.")
    normalized = " ".join(unicodedata.normalize("NFKC", value).split()).casefold()
    if not normalized:
        raise ValueError("Invoice number cannot be blank.")
    return normalized


def normalize_vendor_identity(
    *, vendor_gstin: str | None, vendor_id: str | None, vendor_name: str | None
) -> str:
    """Choose the strongest stable supplier identity available, without fuzzy matching."""
    if vendor_gstin and vendor_gstin.strip():
        return "gstin:" + "".join(vendor_gstin.strip().upper().split())
    if vendor_id and vendor_id.strip():
        return "vendor_id:" + vendor_id.strip().casefold()
    if vendor_name and vendor_name.strip():
        name = " ".join(unicodedata.normalize("NFKC", vendor_name).split()).casefold()
        return "name:" + name
    raise ValueError("A vendor GSTIN, vendor ID, or vendor name is required for exact identity.")


def build_invoice_identity_key(
    *,
    vendor_gstin: str | None,
    vendor_id: str | None,
    vendor_name: str | None,
    invoice_number: str,
    invoice_date: date,
    total_amount: DecimalInput,
) -> str:
    """Return a stable exact-identity hash; document hashes remain a separate signal."""
    if not isinstance(invoice_date, date):
        raise TypeError("invoice_date must be a date.")
    identity = {
        "vendor": normalize_vendor_identity(
            vendor_gstin=vendor_gstin,
            vendor_id=vendor_id,
            vendor_name=vendor_name,
        ),
        "invoice_number": normalize_invoice_number(invoice_number),
        "invoice_date": invoice_date.isoformat(),
        "total_amount": money_str(total_amount),
    }
    canonical = json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
