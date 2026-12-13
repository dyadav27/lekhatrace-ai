"""Bounded deterministic CSV normalization for INR bank statements."""

import csv
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import hashlib
import io
import re
from typing import Any

from app.core.decimal_utils import MAX_MONEY, MAX_PAISE

_ALIASES: dict[str, tuple[str, ...]] = {
    "transaction_date": ("transaction date", "txn date", "date", "posting date", "transaction dt"),
    "value_date": ("value date", "val date", "settlement date"),
    "description": ("description", "narration", "particulars", "transaction details", "remarks"),
    "reference_number": ("reference", "reference no", "ref no", "utr", "utr number", "cheque no", "instrument id"),
    "debit": ("debit", "debit amount", "withdrawal", "withdrawal amount", "dr amount"),
    "credit": ("credit", "credit amount", "deposit", "deposit amount", "cr amount"),
    "amount": ("amount", "transaction amount", "txn amount"),
    "balance": ("balance", "running balance", "closing balance"),
    "transaction_type": ("type", "transaction type", "dr cr", "debit credit"),
}
_FORMULA_PREFIXES = ("=", "+", "-", "@")


class CSVStatementError(ValueError):
    pass


def _header_key(value: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", value.casefold()).split())


def detect_mapping(columns: list[str]) -> dict[str, str]:
    normalized = {_header_key(column): column for column in columns}
    result = {}
    for field, aliases in _ALIASES.items():
        for alias in aliases:
            if _header_key(alias) in normalized:
                result[field] = normalized[_header_key(alias)]
                break
    return result


def _parse_date(value: str | None, *, required: bool) -> date | None:
    raw = (value or "").strip()
    if not raw:
        if required:
            raise ValueError("transaction date is required")
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%d-%m-%y",
                "%d-%b-%Y", "%d %b %Y", "%d-%B-%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    raise ValueError("date is invalid or uses an unsupported format")


def _parse_decimal(value: str | None, *, allow_negative: bool) -> Decimal:
    raw = (value or "").strip()
    if not raw:
        return Decimal("0")
    negative = raw.startswith("(") and raw.endswith(")")
    suffix_debit = bool(re.search(r"(?i)\bDR\.?\s*$", raw))
    if negative:
        raw = raw[1:-1].strip()
    raw = re.sub(r"(?i)\b(?:INR|RS\.?|CR|DR)\b", "", raw).replace("₹", "").replace(",", "").strip()
    try:
        value_decimal = Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError("amount is invalid") from exc
    if not value_decimal.is_finite():
        raise ValueError("amount must be finite")
    if negative or (allow_negative and suffix_debit and value_decimal > 0):
        value_decimal = -value_decimal
    if value_decimal < 0 and not allow_negative:
        raise ValueError("debit and credit columns cannot contain negative amounts")
    if abs(value_decimal) > MAX_MONEY:
        raise ValueError("amount exceeds the supported INR range")
    if value_decimal.quantize(Decimal("0.01")) != value_decimal:
        raise ValueError("amount has precision smaller than one paisa")
    return value_decimal


def _paise(value: Decimal) -> int:
    amount = value * 100
    if amount != amount.to_integral_value():
        raise ValueError("amount cannot be represented in integer paise")
    result = int(amount)
    if abs(result) > MAX_PAISE:
        raise ValueError("amount exceeds the supported paise range")
    return result


def _cell(row: dict[str, str], mapping: dict[str, str], key: str) -> str:
    column = mapping.get(key)
    return (row.get(column) or "").strip() if column else ""


def _display_text(value: str, max_length: int) -> str:
    value = "".join(char for char in value if char >= " " or char in "\t")[:max_length]
    # The UI renders plain text; prefix formula initiators to also remain inert if exported later.
    return "'" + value if value.lstrip().startswith(_FORMULA_PREFIXES) else value


def parse_statement_csv(data: bytes, *, mapping: dict[str, str] | None = None,
                        max_rows: int = 10_000, max_field_bytes: int = 8_192) -> dict[str, Any]:
    if not data:
        raise CSVStatementError("The CSV file is empty.")
    try:
        text_data = data.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError as exc:
        raise CSVStatementError("The statement must be UTF-8 or UTF-8 with BOM.") from exc
    previous_limit = csv.field_size_limit()
    csv.field_size_limit(max_field_bytes)
    try:
        reader = csv.reader(io.StringIO(text_data, newline=""), delimiter=",", strict=True)
        try:
            raw_headers = next(reader)
        except StopIteration as exc:
            raise CSVStatementError("The CSV file has no header row.") from exc
        columns = [column.strip() for column in raw_headers]
        if not columns or any(not column for column in columns):
            raise CSVStatementError("Every CSV column must have a non-empty header.")
        if len({_header_key(column) for column in columns}) != len(columns):
            raise CSVStatementError("CSV headers must be unique.")
        selected = dict(mapping or detect_mapping(columns))
        unknown_fields = set(selected) - set(_ALIASES)
        if unknown_fields or any(column not in columns for column in selected.values()):
            raise CSVStatementError("Column mapping contains an unsupported field or unknown CSV column.")
        if len(set(selected.values())) != len(selected):
            raise CSVStatementError("Each transaction field must map to a different CSV column.")
        if "transaction_date" not in selected or not ({"amount"} <= selected.keys() or {"debit", "credit"} <= selected.keys()):
            raise CSVStatementError("Map a transaction date and either a signed amount or both debit and credit columns.")

        rows: list[dict[str, Any]] = []
        count = 0
        for row_number, values in enumerate(reader, start=2):
            if not values or (len(values) == 1 and not values[0].strip()):
                continue
            count += 1
            if count > max_rows:
                raise CSVStatementError(f"Statement exceeds the configured {max_rows}-row limit.")
            if len(values) != len(columns):
                rows.append({"source_row_number": row_number, "valid": False,
                             "errors": ["row has a different number of values than the header"]})
                continue
            raw = dict(zip(columns, values, strict=True))
            if any(len(value.encode("utf-8")) > max_field_bytes for value in values):
                rows.append({"source_row_number": row_number, "valid": False, "errors": ["a field exceeds the configured size limit"]})
                continue
            normalized: dict[str, Any] = {"source_row_number": row_number, "valid": True, "errors": [], "warnings": []}
            try:
                txn_date = _parse_date(_cell(raw, selected, "transaction_date"), required=True)
                value_date = _parse_date(_cell(raw, selected, "value_date"), required=False)
                debit = _parse_decimal(_cell(raw, selected, "debit"), allow_negative=False) if "debit" in selected else Decimal("0")
                credit = _parse_decimal(_cell(raw, selected, "credit"), allow_negative=False) if "credit" in selected else Decimal("0")
                if debit and credit:
                    raise ValueError("debit and credit cannot both be non-zero")
                if "amount" in selected:
                    signed = _parse_decimal(_cell(raw, selected, "amount"), allow_negative=True)
                    tx_type = _cell(raw, selected, "transaction_type").strip().casefold()
                    if tx_type in {"dr", "debit", "withdrawal", "payment"}:
                        if signed > 0:
                            signed = -signed
                    elif tx_type in {"cr", "credit", "deposit", "receipt"} and signed < 0:
                        raise ValueError("amount sign conflicts with the credit transaction type")
                    if (debit or credit) and signed != credit - debit:
                        raise ValueError("signed amount conflicts with debit and credit columns")
                    if not debit and not credit:
                        debit, credit = max(-signed, Decimal("0")), max(signed, Decimal("0"))
                else:
                    signed = credit - debit
                if signed == 0:
                    raise ValueError("transaction amount must be non-zero")
                balance = _parse_decimal(_cell(raw, selected, "balance"), allow_negative=True) if "balance" in selected else None
                description = _display_text(_cell(raw, selected, "description"), 2000) if "description" in selected else ""
                reference = _display_text(_cell(raw, selected, "reference_number"), 160) if "reference_number" in selected else ""
                normalized.update({
                    "transaction_date": txn_date.isoformat(), "value_date": value_date.isoformat() if value_date else None,
                    "description": description or "Unspecified transaction", "reference_number": reference or None,
                    "debit_paise": _paise(debit), "credit_paise": _paise(credit), "signed_amount_paise": _paise(signed),
                    "running_balance_paise": _paise(balance) if balance is not None else None,
                    "currency": "INR", "source_data": {key: _display_text(value, 2000) for key, value in raw.items()},
                })
            except (ValueError, OverflowError) as exc:
                normalized["valid"] = False
                normalized["errors"] = [str(exc)]
            rows.append(normalized)
        if not rows:
            raise CSVStatementError("The CSV contains no transaction rows.")

        ref_seen: dict[str, int] = {}
        no_ref_seen: dict[tuple[str, int], int] = {}
        for row in rows:
            if not row["valid"]:
                continue
            ref = row.get("reference_number")
            exact_key = (row["transaction_date"], row["signed_amount_paise"])
            if ref:
                fingerprint_key = hashlib.sha256((ref.casefold().strip() + "|" + exact_key[0] + "|" + str(exact_key[1])).encode()).hexdigest()
                if fingerprint_key in ref_seen:
                    row["warnings"].append(f"Possible duplicate of source row {ref_seen[fingerprint_key]} (same reference, date, and amount).")
                    row["duplicate_fingerprint"] = fingerprint_key
                else:
                    ref_seen[fingerprint_key] = row["source_row_number"]
                    row["duplicate_fingerprint"] = fingerprint_key
            else:
                key = (exact_key[0], exact_key[1])
                if key in no_ref_seen:
                    row["warnings"].append(f"Possible duplicate of source row {no_ref_seen[key]} (no reference; transaction retained for review).")
                else:
                    no_ref_seen[key] = row["source_row_number"]

        valid = [row for row in rows if row["valid"]]
        # Validate sequential running balances where the preceding statement balance is available.
        previous_balance: int | None = None
        for row in valid:
            balance = row["running_balance_paise"]
            if balance is not None and previous_balance is not None and balance != previous_balance + row["signed_amount_paise"]:
                row["warnings"].append("Running balance does not equal the previous row balance plus this transaction; verify statement ordering or source values.")
            if balance is not None:
                previous_balance = balance
        debits = sum(row["debit_paise"] for row in valid)
        credits = sum(row["credit_paise"] for row in valid)
        dates = [date.fromisoformat(row["transaction_date"]) for row in valid]
        return {"columns": columns, "mapping": selected, "rows": rows,
                "row_count": len(rows), "valid_row_count": len(valid), "invalid_row_count": len(rows) - len(valid),
                "debit_total_paise": debits, "credit_total_paise": credits,
                "statement_start_date": min(dates).isoformat() if dates else None,
                "statement_end_date": max(dates).isoformat() if dates else None}
    except csv.Error as exc:
        raise CSVStatementError("The CSV is malformed or contains an oversized field.") from exc
    finally:
        csv.field_size_limit(previous_limit)
