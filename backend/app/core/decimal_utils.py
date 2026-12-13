"""Exact decimal arithmetic helpers, INR formatting, GST math, and Indian GSTIN validator."""

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from collections.abc import Iterable, Mapping
from typing import Union

DecimalInput = Union[Decimal, int, str]

TWO_PLACES = Decimal("0.01")
FOUR_PLACES = Decimal("0.0001")
HUNDRED = Decimal("100")
MAX_MONEY = Decimal("9999999999999999.99")
MAX_PAISE = int(MAX_MONEY * 100)

GSTIN_CHARSET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
GSTIN_REGEX = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")

INDIAN_STATE_CODES: dict[str, str] = {
    "01": "Jammu and Kashmir",
    "02": "Himachal Pradesh",
    "03": "Punjab",
    "04": "Chandigarh",
    "05": "Uttarakhand",
    "06": "Haryana",
    "07": "Delhi",
    "08": "Rajasthan",
    "09": "Uttar Pradesh",
    "10": "Bihar",
    "11": "Sikkim",
    "12": "Arunachal Pradesh",
    "13": "Nagaland",
    "14": "Manipur",
    "15": "Mizoram",
    "16": "Tripura",
    "17": "Meghalaya",
    "18": "Assam",
    "19": "West Bengal",
    "20": "Jharkhand",
    "21": "Odisha",
    "22": "Chhattisgarh",
    "23": "Madhya Pradesh",
    "24": "Gujarat",
    "25": "Daman and Diu",
    "26": "Dadra and Nagar Haveli",
    "27": "Maharashtra",
    "28": "Andhra Pradesh (Old)",
    "29": "Karnataka",
    "30": "Goa",
    "31": "Lakshadweep",
    "32": "Kerala",
    "33": "Tamil Nadu",
    "34": "Puducherry",
    "35": "Andaman and Nicobar Islands",
    "36": "Telangana",
    "37": "Andhra Pradesh",
    "38": "Ladakh",
}


def D(value: DecimalInput) -> Decimal:
    """Convert decimal-safe input to finite Decimal; float inputs are rejected."""
    if isinstance(value, bool) or value is None:
        raise ValueError(f"Cannot convert {value!r} to Decimal.")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, str):
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Cannot convert empty string to Decimal.")
        try:
            result = Decimal(cleaned)
        except InvalidOperation as exc:
            raise ValueError(f"Invalid decimal value: {value!r}") from exc
    else:
        raise TypeError(f"Unsupported type for Decimal conversion: {type(value).__name__}")

    if not result.is_finite():
        raise ValueError(f"Non-finite decimal value is not allowed: {value!r}")
    return result


def round_money(value: DecimalInput) -> Decimal:
    """Round a financial value to 2 decimal places using ROUND_HALF_UP."""
    try:
        amount = D(value).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    except InvalidOperation as exc:
        raise ValueError("Amount cannot be represented at paise precision.") from exc
    if abs(amount) > MAX_MONEY:
        raise ValueError("Amount exceeds the supported INR range.")
    return amount


def round_rate(value: DecimalInput) -> Decimal:
    """Round a rate/percentage/confidence value to 4 decimal places."""
    return D(value).quantize(FOUR_PLACES, rounding=ROUND_HALF_UP)


def money_str(value: DecimalInput) -> str:
    """Format a monetary amount as a fixed-scale 2-decimal string."""
    return f"{round_money(value):.2f}"


def paise(value: DecimalInput) -> int:
    """Convert an INR monetary amount to integer paise."""
    return int((round_money(value) * 100).to_integral_value(rounding=ROUND_HALF_UP))


def rupees_from_paise(value: int | Decimal) -> Decimal:
    """Convert an integral stored paise amount to rupees without float conversion."""
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        raise TypeError("Stored paise must be an integer or integral Decimal.")
    amount = D(value)
    if amount != amount.to_integral_value():
        raise ValueError("Stored paise must be an integer value.")
    paise_value = int(amount)
    if abs(paise_value) > MAX_PAISE:
        raise ValueError("Stored amount exceeds the supported paise range.")
    return (Decimal(paise_value) / Decimal(100)).quantize(TWO_PLACES)


def calculate_tax(taxable_amount: DecimalInput, gst_rate: DecimalInput) -> Decimal:
    """Calculate rounded GST tax amount from taxable amount and percentage rate (e.g. 18)."""
    taxable = D(taxable_amount)
    rate = D(gst_rate)
    if taxable < 0:
        raise ValueError("Taxable amount cannot be negative for a purchase invoice.")
    if rate < 0 or rate > HUNDRED:
        raise ValueError("GST rate must be between 0 and 100 percent.")
    return round_money((taxable * rate) / HUNDRED)


def split_gst(
    taxable_amount: DecimalInput,
    gst_rate: DecimalInput,
    is_interstate: bool,
) -> tuple[Decimal, Decimal, Decimal]:
    """Split GST into (cgst, sgst, igst) ensuring cgst + sgst + igst equals total tax."""
    total_tax = calculate_tax(taxable_amount, gst_rate)
    zero = Decimal("0.00")
    if is_interstate:
        return zero, zero, total_tax
    cgst = round_money(total_tax / Decimal("2"))
    sgst = round_money(total_tax - cgst)
    return cgst, sgst, zero


def is_balanced(total_debit: DecimalInput, total_credit: DecimalInput) -> bool:
    """Return True when rounded total debits equal rounded total credits exactly."""
    return round_money(total_debit) == round_money(total_credit)


def calculate_invoice_total(
    taxable_amount: DecimalInput,
    cgst_amount: DecimalInput,
    sgst_amount: DecimalInput,
    igst_amount: DecimalInput,
    cess_amount: DecimalInput = "0",
    round_off: DecimalInput = "0",
) -> Decimal:
    """Calculate the invoice header total using exact Decimal arithmetic."""
    parts = [D(value) for value in (taxable_amount, cgst_amount, sgst_amount, igst_amount, cess_amount)]
    if any(value < 0 for value in parts):
        raise ValueError("Invoice taxable and tax amounts cannot be negative.")
    return round_money(sum(parts, D("0")) + D(round_off))


def validate_invoice_total(
    *,
    taxable_amount: DecimalInput,
    cgst_amount: DecimalInput,
    sgst_amount: DecimalInput,
    igst_amount: DecimalInput,
    cess_amount: DecimalInput,
    round_off: DecimalInput,
    total_amount: DecimalInput,
) -> bool:
    """Return whether a supplied invoice header total matches its components to a paise."""
    return calculate_invoice_total(
        taxable_amount, cgst_amount, sgst_amount, igst_amount, cess_amount, round_off
    ) == round_money(total_amount)


def validate_balanced_lines(lines: Iterable[Mapping[str, DecimalInput]]) -> bool:
    """Validate at least two one-sided, nonnegative voucher/journal lines and exact balance."""
    debits: list[Decimal] = []
    credits: list[Decimal] = []
    for line in lines:
        debit = round_money(line["debit_amount"])
        credit = round_money(line["credit_amount"])
        if debit < 0 or credit < 0 or (debit > 0 and credit > 0):
            return False
        debits.append(debit)
        credits.append(credit)
    return len(debits) >= 2 and sum(debits, D("0")) > 0 and sum(debits, D("0")) == sum(credits, D("0"))


def format_inr(value: DecimalInput) -> str:
    """Format an amount in Indian Rupee grouping (e.g., ₹59,000.00 or ₹1,23,456.78)."""
    amount = round_money(value)
    sign = "-" if amount < 0 else ""
    abs_str = f"{abs(amount):.2f}"
    int_part, dec_part = abs_str.split(".")

    if len(int_part) <= 3:
        grouped = int_part
    else:
        last_three = int_part[-3:]
        rest = int_part[:-3]
        groups: list[str] = []
        while len(rest) > 2:
            groups.append(rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.append(rest)
        grouped = ",".join(reversed(groups)) + "," + last_three

    return f"{sign}₹{grouped}.{dec_part}"


def compute_gstin_check_digit(gstin_14: str) -> str:
    """Compute the official GSTIN mod-36 check character from the first 14 chars."""
    prefix = gstin_14.strip().upper()
    if len(prefix) != 14:
        raise ValueError("GSTIN prefix must be exactly 14 characters.")

    total = 0
    for idx, ch in enumerate(prefix):
        if ch not in GSTIN_CHARSET:
            raise ValueError(f"Invalid GSTIN character {ch!r} at position {idx + 1}.")
        factor = 1 if idx % 2 == 0 else 2
        product = GSTIN_CHARSET.index(ch) * factor
        total += (product // 36) + (product % 36)

    check_code = (36 - (total % 36)) % 36
    return GSTIN_CHARSET[check_code]


def validate_gstin(gstin: str) -> bool:
    """Validate Indian GSTIN: length 15, regex, state code 01-38, and mod-36 check digit."""
    if not isinstance(gstin, str):
        return False
    normalized = gstin.strip().upper()
    if len(normalized) != 15:
        return False
    if not GSTIN_REGEX.match(normalized):
        return False
    state_code = int(normalized[:2])
    if state_code < 1 or state_code > 38:
        return False
    try:
        expected_check = compute_gstin_check_digit(normalized[:14])
    except ValueError:
        return False
    return normalized[14] == expected_check
