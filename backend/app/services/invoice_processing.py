"""Local PDF/OCR processing, conservative field extraction, and validation."""

import csv
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import io
import json
import logging
import re
import shutil
import subprocess
from typing import Any

import pymupdf
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr

from app.core.config import settings
from app.core.decimal_utils import validate_gstin
from app.core.exceptions import ValidationError

logger = logging.getLogger(__name__)
_GSTIN_RE = re.compile(r"\b[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b", re.I)
_DATE_RE = re.compile(r"\b(?:[0-3]?\d[/-][01]?\d[/-](?:\d{4}|\d{2})|(?:\d{4})-[01]?\d-[0-3]?\d)\b")
_NUMBER_RE = re.compile(r"(?<![\w.])(?:-?\s*)?(?:\d{1,3}(?:,\d{2,3})+|\d+)(?:\.\d{1,4})?(?!\w)")
_FIELD_PATTERNS: dict[str, re.Pattern[str]] = {
    "invoice_number": re.compile(r"(?:invoice\s*(?:no|number|#)|bill\s*(?:no|number)|tax\s*invoice\s*(?:no|number))\s*[:#.-]?\s*([A-Z0-9][A-Z0-9/_-]{1,49})", re.I),
    "invoice_date": re.compile(r"(?:invoice\s*date|date\s*of\s*invoice|dated)\s*[:#.-]?\s*(" + _DATE_RE.pattern.strip("\\b") + r")", re.I),
    "due_date": re.compile(r"(?:due\s*date|payment\s*due)\s*[:#.-]?\s*(" + _DATE_RE.pattern.strip("\\b") + r")", re.I),
    "purchase_order_number": re.compile(r"(?:purchase\s*order|\bP\.?O\.?)\s*(?:no|number|#)?\s*[:#.-]?\s*([A-Z0-9/_-]{2,50})", re.I),
    "supplier_gstin": re.compile(r"(?:GSTIN|GST\s*IN|GST\s*No)\s*[:#.-]?\s*(" + _GSTIN_RE.pattern.strip("\\b") + r")", re.I),
    "buyer_gstin": re.compile(r"(?:buyer|bill\s*to|customer)[^\n]{0,50}(?:GSTIN|GST\s*IN|GST\s*No)\s*[:#.-]?\s*(" + _GSTIN_RE.pattern.strip("\\b") + r")", re.I),
    "supplier_name": re.compile(r"(?:supplier|seller|vendor|from)\s*[:#.-]?\s*([A-Z][A-Z0-9 &.,'()-]{2,100})", re.I),
    "buyer_name": re.compile(r"(?:buyer|bill\s*to|customer)\s*[:#.-]?\s*([A-Z][A-Z0-9 &.,'()-]{2,100})", re.I),
    "place_of_supply": re.compile(r"(?:place\s*of\s*supply|supply\s*state)\s*[:#.-]?\s*([A-Z][A-Z .()-]{2,50})", re.I),
    "payment_terms": re.compile(r"(?:payment\s*terms?|terms\s*of\s*payment)\s*[:#.-]?\s*([^\n]{2,100})", re.I),
    "reverse_charge": re.compile(r"(?:reverse\s*charge|RCM)\s*[:#.-]?\s*(yes|no|applicable|not\s*applicable)", re.I),
    "supplier_address": re.compile(r"(?:supplier|seller|vendor)\s*address\s*[:#.-]?\s*([^\n]{3,160})", re.I),
    "buyer_address": re.compile(r"(?:buyer|bill\s*to|customer)\s*address\s*[:#.-]?\s*([^\n]{3,160})", re.I),
    "supplier_state": re.compile(r"(?:supplier|seller|vendor)\s*state\s*[:#.-]?\s*([A-Z][A-Z .()-]{2,50})", re.I),
    "buyer_state": re.compile(r"(?:buyer|bill\s*to|customer)\s*state\s*[:#.-]?\s*([A-Z][A-Z .()-]{2,50})", re.I),
}
_AMOUNT_LABELS = {
    "subtotal": r"(?:sub\s*total|subtotal)", "taxable_value": r"(?:taxable\s*(?:value|amount)|assessable\s*value)",
    "cgst": r"CGST", "sgst": r"SGST", "igst": r"IGST", "cess": r"Cess",
    "other_charges": r"(?:other\s*charges|freight|handling\s*charges)", "discount": r"Discount",
    "round_off": r"(?:round\s*off|rounding)", "grand_total": r"(?:grand\s*total|invoice\s*total|total\s*amount)",
    "amount_payable": r"(?:amount\s*payable|net\s*payable|balance\s*due)",
}


class GeminiEvidenceProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    page_number: StrictInt | None = None
    quote: StrictStr | None = None


class GeminiLineItemProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    description: StrictStr | None = None
    quantity: StrictStr | None = None
    unit: StrictStr | None = None
    unit_price: StrictStr | None = None
    discount: StrictStr | None = None
    taxable_value: StrictStr | None = None
    tax_category: StrictStr | None = None
    tax_rate: StrictStr | None = None
    tax_amount: StrictStr | None = None
    line_total: StrictStr | None = None
    field_evidence: dict[str, GeminiEvidenceProposal] = Field(default_factory=dict)


class GeminiInvoiceProposal(BaseModel):
    """Strict provider proposal; source matching remains a second gate."""
    model_config = ConfigDict(extra="forbid", strict=True)
    invoice_number: StrictStr | None = None
    invoice_date: StrictStr | None = None
    due_date: StrictStr | None = None
    purchase_order_number: StrictStr | None = None
    supplier_name: StrictStr | None = None
    supplier_gstin: StrictStr | None = None
    buyer_name: StrictStr | None = None
    buyer_gstin: StrictStr | None = None
    subtotal: StrictStr | None = None
    taxable_value: StrictStr | None = None
    cgst: StrictStr | None = None
    sgst: StrictStr | None = None
    igst: StrictStr | None = None
    cess: StrictStr | None = None
    other_charges: StrictStr | None = None
    discount: StrictStr | None = None
    round_off: StrictStr | None = None
    grand_total: StrictStr | None = None
    amount_payable: StrictStr | None = None
    currency: StrictStr | None = None
    tax_category: StrictStr | None = None
    field_evidence: dict[str, GeminiEvidenceProposal] = Field(default_factory=dict)
    line_items: list[GeminiLineItemProposal] = Field(default_factory=list)


def _normalized_box(rect: tuple[float, float, float, float], width: float, height: float) -> list[float]:
    if not width or not height:
        return [0.0, 0.0, 0.0, 0.0]
    x0, y0, x1, y1 = rect
    return [max(0.0, min(1.0, x0 / width)), max(0.0, min(1.0, y0 / height)),
            max(0.0, min(1.0, x1 / width)), max(0.0, min(1.0, y1 / height))]


def _tesseract_words(image_bytes: bytes) -> tuple[str, list[dict[str, Any]]]:
    if settings.ocr_engine == "disabled":
        raise ValidationError("OCR is disabled. Configure OCR_ENGINE=tesseract and install Tesseract to process scanned documents.")
    command = settings.tesseract_cmd.strip() or "tesseract"
    resolved = shutil.which(command)
    if not resolved:
        raise ValidationError("OCR engine is unavailable. Install Tesseract or configure TESSERACT_CMD.")
    try:
        with Image.open(io.BytesIO(image_bytes)) as image:
            width, height = image.size
            image.verify()
    except Exception as exc:
        raise ValidationError("An invoice page could not be read for OCR.") from exc
    try:
        result = subprocess.run(
            [resolved, "stdin", "stdout", "tsv"], input=image_bytes,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=settings.invoice_processing_timeout_seconds,
            check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as exc:
        raise ValidationError("Invoice OCR exceeded the processing time limit.") from exc
    except OSError as exc:
        raise ValidationError("OCR engine could not be started. Verify TESSERACT_CMD.") from exc
    if result.returncode != 0:
        logger.warning("Tesseract OCR failed with exit code %s", result.returncode)
        raise ValidationError("OCR could not read this invoice. Try a clearer scan.")
    lines: dict[tuple[str, str, str], list[str]] = {}
    words: list[dict[str, Any]] = []
    reader = csv.DictReader(io.StringIO(result.stdout.decode("utf-8", errors="replace")), delimiter="\t")
    for row in reader:
        token = (row.get("text") or "").strip()
        if not token:
            continue
        try:
            confidence = max(0.0, min(1.0, float(row.get("conf", "0")) / 100))
            left, top, box_width, box_height = (float(row.get(key, "0")) for key in ("left", "top", "width", "height"))
        except (ValueError, TypeError):
            continue
        line_key = (row.get("block_num", ""), row.get("par_num", ""), row.get("line_num", ""))
        lines.setdefault(line_key, []).append(token)
        words.append({"text": token, "bbox": _normalized_box((left, top, left + box_width, top + box_height), width, height), "confidence": round(confidence, 4)})
    return "\n".join(" ".join(tokens) for tokens in lines.values()), words


def extract_pages(path, mime_type: str, page_limit: int) -> tuple[list[dict[str, Any]], str]:
    """Extract searchable PDF text or OCR scanned PDF/image pages."""
    pages: list[dict[str, Any]] = []
    if mime_type == "application/pdf":
        try:
            document = pymupdf.open(path)
            if document.needs_pass:
                raise ValidationError("Encrypted PDFs cannot be processed.")
            if document.page_count > page_limit:
                raise ValidationError(f"PDF exceeds the {page_limit}-page processing limit.")
            try:
                for index, page in enumerate(document):
                    page_words = page.get_text("words")
                    text = page.get_text("text").strip()
                    if len(text) >= 20:
                        words = [{"text": str(word[4]), "bbox": _normalized_box(tuple(map(float, word[:4])), page.rect.width, page.rect.height), "confidence": 1.0} for word in page_words if str(word[4]).strip()]
                        engine = "pymupdf-text"
                    else:
                        pixmap = page.get_pixmap(matrix=pymupdf.Matrix(2, 2), alpha=False)
                        text, words = _tesseract_words(pixmap.tobytes("png"))
                        engine = "tesseract-ocr"
                    pages.append({"page_number": index + 1, "text": text, "words": words, "engine": engine, "processed_at": datetime.now(timezone.utc).isoformat(), "coordinate_system": "normalized_page_0_1"})
            finally:
                document.close()
        except ValidationError:
            raise
        except Exception as exc:
            raise ValidationError("PDF text could not be extracted.") from exc
    else:
        try:
            image_bytes = path.read_bytes()
        except OSError as exc:
            raise ValidationError("Invoice image could not be read.") from exc
        text, words = _tesseract_words(image_bytes)
        pages.append({"page_number": 1, "text": text, "words": words, "engine": "tesseract-ocr", "processed_at": datetime.now(timezone.utc).isoformat(), "coordinate_system": "normalized_page_0_1"})
    if not pages or not any(page["text"].strip() for page in pages):
        raise ValidationError("No readable invoice text was found. Try a clearer or text-searchable document.")
    engines = sorted({str(page["engine"]) for page in pages})
    return pages, "+".join(engines)


def _find_line(text: str, pattern: re.Pattern[str]) -> tuple[str | None, str | None]:
    for line in text.splitlines():
        match = pattern.search(line)
        if match:
            return match.group(1).strip(" :#.-"), line.strip()
    match = pattern.search(text)
    return (match.group(1).strip(" :#.-"), match.group(0).strip()) if match else (None, None)


def _evidence(value: str | None, line: str | None, pages: list[dict[str, Any]], method: str, confidence: Decimal) -> list[dict[str, Any]]:
    if not value or not line:
        return [{"page_number": None, "source_text": None, "bounding_box": None, "extraction_method": method, "confidence": "0", "status": "NOT_FOUND"}]
    for page in pages:
        if line.casefold() in str(page["text"]).casefold():
            boxes = [word["bbox"] for word in page["words"] if any(token.casefold() in str(word["text"]).casefold() for token in value.split() if token)]
            bbox = None
            if boxes:
                bbox = [min(box[0] for box in boxes), min(box[1] for box in boxes), max(box[2] for box in boxes), max(box[3] for box in boxes)]
            ocr_conf = [Decimal(str(word["confidence"])) for word in page["words"] if any(token.casefold() in str(word["text"]).casefold() for token in value.split() if token)]
            score = min([confidence, *ocr_conf]) if ocr_conf else confidence
            return [{"page_number": page["page_number"], "source_text": line, "bounding_box": bbox, "extraction_method": method, "status": "SUPPORTED" if bbox is not None else "PARTIALLY_SUPPORTED", "confidence": str(score)}]
    return [{"page_number": None, "source_text": line, "bounding_box": None, "extraction_method": method, "status": "PARTIALLY_SUPPORTED", "confidence": str(confidence)}]


def _field(value: Any, raw: str | None, pages: list[dict[str, Any]], method: str = "deterministic-rules", validation: str = "UNCHECKED", confidence: str = "0.50") -> dict[str, Any]:
    dec = Decimal(confidence)
    return {
        "value": value, "normalized_value": value, "raw_source_text": raw,
        "confidence": str(dec), "evidence": _evidence(str(value) if value is not None else None, raw, pages, method, dec),
        "validation_status": validation if value is not None else "MISSING", "manually_corrected": False,
        "human_verification_required": True,
    }


def _parse_date(raw: str | None) -> str | None:
    if not raw:
        return None
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%d-%m-%y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(raw, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _amount_match(text: str, label: str) -> tuple[str | None, str | None]:
    pattern = re.compile(r"(?:" + label + r")\s*[:=]?\s*(?:INR|Rs\.?|₹)?\s*([-]?[\d,]+(?:\.\d{1,4})?)", re.I)
    for line in text.splitlines():
        match = pattern.search(line)
        if match:
            raw = match.group(1).replace(",", "")
            try:
                amount = Decimal(raw)
            except InvalidOperation:
                return None, line.strip()
            if amount.is_finite():
                return str(amount), line.strip()
    return None, None


def deterministic_extract(pages: list[dict[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    text = "\n".join(str(page["text"]) for page in pages)
    method = "deterministic-rules"
    result: dict[str, Any] = {}
    validations: list[dict[str, Any]] = []
    for name, pattern in _FIELD_PATTERNS.items():
        raw_value, raw_line = _find_line(text, pattern)
        value: Any = raw_value
        validation = "UNCHECKED"
        confidence = "0.72" if raw_value else "0"
        if name in {"invoice_date", "due_date"}:
            value = _parse_date(raw_value)
            validation = "VALID" if value else ("INVALID" if raw_value else "MISSING")
            if raw_value and not value:
                validations.append({"code": "INVALID_DATE", "field": name, "severity": "review", "message": "Date text was found but could not be normalized."})
        if name in {"supplier_gstin", "buyer_gstin"} and value:
            value = value.upper()
            validation = "VALID" if validate_gstin(value) else "INVALID"
            if validation == "INVALID":
                validations.append({"code": "INVALID_GSTIN", "field": name, "severity": "review", "message": "GSTIN format or check digit is invalid."})
        if name in {"supplier_name", "buyer_name"} and value:
            value = value.strip(" .,:;-|")
            validation = "VALID" if value else "MISSING"
        if name == "reverse_charge" and value:
            value = value.casefold() in {"yes", "applicable"}
        result[name] = _field(value, raw_line, pages, method, validation, confidence)
    for name, label in _AMOUNT_LABELS.items():
        raw_value, raw_line = _amount_match(text, label)
        value = raw_value
        result[name] = _field(value, raw_line, pages, method, "VALID" if value is not None else "MISSING", "0.70" if value else "0")
        if value is not None and Decimal(value) < 0 and name != "round_off":
            validations.append({"code": "NEGATIVE_AMOUNT", "field": name, "severity": "review", "message": "Negative invoice amounts require human review."})
    currency_match = re.search(r"\b(INR|USD|EUR|GBP)\b|₹|Rs\.?", text, re.I)
    currency = "INR" if currency_match and ("INR" in currency_match.group(0).upper() or currency_match.group(0) in {"₹", "Rs", "Rs."}) else (currency_match.group(0).upper() if currency_match else None)
    result["currency"] = _field(currency, currency_match.group(0) if currency_match else None, pages, method, "VALID" if currency else "MISSING", "0.65" if currency else "0")
    result["tax_category"] = _field(None, None, pages, method)
    document_match = re.search(r"\b(Tax\s+Invoice|Credit\s+Note|Debit\s+Note|Invoice)\b", text, re.I)
    result["document_type"] = _field(document_match.group(1) if document_match else None, document_match.group(0) if document_match else None, pages, method, "VALID" if document_match else "MISSING", "0.65" if document_match else "0")
    contact_match = re.search(r"(?:email|e-mail|phone|mobile|contact)\s*[:#.-]?\s*([A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}|\+?[0-9][0-9 ()-]{7,18})", text, re.I)
    result["supplier_contact"] = _field(contact_match.group(1) if contact_match else None, contact_match.group(0) if contact_match else None, pages, method, "UNCHECKED", "0.55" if contact_match else "0")
    for name in ("supplier_address", "supplier_state", "buyer_address", "buyer_state"):
        if name not in result:
            result[name] = _field(None, None, pages, method)
    lines: list[dict[str, Any]] = []
    # Conservative line-table recognition: only rows with a clear numeric total are proposed.
    for line in text.splitlines():
        amounts = list(_NUMBER_RE.finditer(line))
        description = line[:amounts[0].start()].strip(" |\t") if amounts else ""
        if description and len(amounts) >= 2 and not re.search(r"invoice|gstin|total|taxable|cgst|sgst|igst|date", description, re.I):
            numeric = [match.group(0).replace(",", "").replace(" ", "") for match in amounts]
            try:
                values = [Decimal(value) for value in numeric]
            except InvalidOperation:
                continue
            if values and all(value.is_finite() for value in values):
                row: dict[str, Any] = {}
                for key in ("description", "hsn_sac_code", "quantity", "unit", "unit_price", "discount", "taxable_value", "gst_rate", "cgst", "sgst", "igst", "tax_category", "line_total"):
                    row[key] = _field(None, None, pages, method)
                row["description"] = _field(description, line, pages, method, "UNCHECKED", "0.55")
                row["line_total"] = _field(str(values[-1]), line, pages, method, "UNCHECKED", "0.55")
                if len(values) == 3 and values[0] > 0 and (values[0] * values[1]).quantize(Decimal("0.01")) == values[2].quantize(Decimal("0.01")):
                    row["quantity"] = _field(str(values[0]), line, pages, method, "UNCHECKED", "0.55")
                    row["unit_price"] = _field(str(values[1]), line, pages, method, "UNCHECKED", "0.55")
                    row["taxable_value"] = _field(str(values[2]), line, pages, method, "UNCHECKED", "0.55")
                lines.append(row)
    result["line_items"] = lines

    if not result["invoice_number"]["value"]:
        validations.append({"code": "INVOICE_NUMBER_MISSING", "field": "invoice_number", "severity": "review", "message": "Invoice number was not found in source text."})
    taxable = _decimal_field(result, "taxable_value") or _decimal_field(result, "subtotal")
    tax_fields = [_decimal_field(result, key) or Decimal("0") for key in ("cgst", "sgst", "igst", "cess")]
    total = _decimal_field(result, "grand_total") or _decimal_field(result, "amount_payable")
    round_off = _decimal_field(result, "round_off") or Decimal("0")
    other = _decimal_field(result, "other_charges") or Decimal("0")
    discount = _decimal_field(result, "discount") or Decimal("0")
    if total is not None and taxable is not None and abs(total - (taxable + sum(tax_fields, Decimal("0")) + other - discount + round_off)) > Decimal("0.02"):
        validations.append({"code": "TOTAL_MISMATCH", "field": "grand_total", "severity": "review", "message": "Grand total does not match extracted taxable value, taxes and round-off; no values were changed."})
    descriptions = [str(line["description"]["value"]).casefold() for line in lines if line["description"]["value"]]
    if len(descriptions) != len(set(descriptions)):
        validations.append({"code": "POSSIBLE_DUPLICATE_LINE", "field": "line_items", "severity": "review", "message": "Repeated line descriptions were detected; confirm whether these are separate invoice lines."})
    confidences = [Decimal(value["confidence"]) for key, value in result.items() if key != "line_items" and value.get("value") is not None]
    result["overall_confidence"] = str(sum(confidences, Decimal("0")) / len(confidences)) if confidences else "0"
    result["extraction_method"] = method
    return result, validations


def _decimal_field(fields: dict[str, Any], key: str) -> Decimal | None:
    value = fields.get(key, {}).get("value")
    try:
        return Decimal(str(value)) if value is not None else None
    except InvalidOperation:
        return None


_AI_FIELD_NAMES = (
    "invoice_number", "invoice_date", "due_date", "purchase_order_number", "supplier_name",
    "supplier_gstin", "buyer_name", "buyer_gstin", "subtotal", "taxable_value", "cgst", "sgst",
    "igst", "cess", "other_charges", "discount", "round_off", "grand_total", "amount_payable",
    "currency", "tax_category",
)
_AI_LINE_FIELDS = (
    "description", "quantity", "unit", "unit_price", "discount", "taxable_value",
    "tax_category", "tax_rate", "tax_amount", "line_total",
)


def _provider_schema() -> dict[str, Any]:
    evidence = {"type": "OBJECT", "properties": {
        "page_number": {"type": "INTEGER", "nullable": True},
        "quote": {"type": "STRING", "nullable": True},
    }}
    return {"type": "OBJECT", "properties": {
        **{name: {"type": "STRING", "nullable": True} for name in _AI_FIELD_NAMES},
        "field_evidence": {"type": "OBJECT", "properties": {name: evidence for name in _AI_FIELD_NAMES}},
        "line_items": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
            **{name: {"type": "STRING", "nullable": True} for name in _AI_LINE_FIELDS},
            "field_evidence": {"type": "OBJECT", "properties": {name: evidence for name in _AI_LINE_FIELDS}},
        }}},
    }}


def render_ai_vision_pages(path, mime_type: str) -> list[tuple[int, bytes, str]]:
    """Render a bounded page subset in memory for explicitly enabled Gemini vision."""
    if mime_type in {"image/jpeg", "image/png"}:
        content = path.read_bytes()
        with Image.open(io.BytesIO(content)) as image:
            if image.width > settings.max_image_width or image.height > settings.max_image_height or image.width * image.height > 25_000_000:
                raise ValidationError("Invoice image exceeds configured dimensions for AI vision processing.")
            image.verify()
        return [(1, content, mime_type)]
    if mime_type != "application/pdf":
        raise ValidationError("Vision input supports PDF, JPEG, and PNG documents only.")
    images: list[tuple[int, bytes, str]] = []
    try:
        document = pymupdf.open(path)
        if document.needs_pass or document.page_count > settings.max_pdf_pages:
            raise ValidationError("PDF cannot be rendered for AI vision processing.")
        try:
            for index, page in enumerate(document):
                if index >= settings.gemini_max_vision_pages:
                    break
                scale = min(1.5, settings.max_image_width / page.rect.width, settings.max_image_height / page.rect.height,
                            (25_000_000 / (page.rect.width * page.rect.height)) ** 0.5)
                pixmap = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
                if pixmap.width > settings.max_image_width or pixmap.height > settings.max_image_height or pixmap.width * pixmap.height > 25_000_000:
                    raise ValidationError("Rendered invoice page exceeds configured image dimensions.")
                images.append((index + 1, pixmap.tobytes("png"), "image/png"))
        finally:
            document.close()
    except ValidationError:
        raise
    except Exception as exc:
        raise ValidationError("PDF pages could not be rendered for AI vision processing.") from exc
    if not images:
        raise ValidationError("No PDF pages are available for AI vision processing.")
    return images


def _gemini_generate_structured(contents: Any, schema: dict[str, Any]) -> dict[str, Any]:
    """Shared Gemini structured-output boundary for invoice and accounting proposals."""
    if not settings.gemini_api_key.strip():
        raise ValidationError("AI provider is enabled but its credential is not configured.")
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=settings.gemini_api_key, http_options=types.HttpOptions(timeout=settings.invoice_processing_timeout_seconds * 1000))
    response = client.models.generate_content(
        model=settings.gemini_model, contents=contents,
        config=types.GenerateContentConfig(response_mime_type="application/json", response_schema=schema, temperature=0),
    )
    return json.loads(response.text or "{}")


def _gemini_proposals(text: str, page_images: list[tuple[int, bytes, str]] | None = None) -> dict[str, Any]:
    """Optional text or multimodal Gemini proposals; later evidence matching gates acceptance."""
    if settings.ai_mode == "demo":
        return {}
    prompt = (
        "Propose only invoice values explicitly visible in the supplied source. Do not infer, calculate,"
        " classify tax treatment, or decide accounting. For each non-null header value and every line-item"
        " field, return a verbatim supporting quote and the original 1-based page number in field_evidence."
        " If no direct quote exists, return null for that value. Preserve currency and tax labels as printed."
        " Line-item amounts must follow the source row. Do not state confidence. Return schema-conforming JSON.\n"
        + text[:100_000]
    )
    try:
        contents: Any = prompt
        if page_images:
            from google.genai import types

            parts = [prompt]
            for page_number, image_bytes, mime_type in page_images:
                parts.append(f"Source page {page_number} follows.")
                parts.append(types.Part.from_bytes(data=image_bytes, mime_type=mime_type))
            contents = parts
        raw = _gemini_generate_structured(contents, _provider_schema())
        return GeminiInvoiceProposal.model_validate(raw).model_dump()
    except Exception as exc:
        logger.warning("Gemini invoice extraction failed (%s)", type(exc).__name__)
        raise ValidationError("AI extraction is temporarily unavailable. Retry or use deterministic extraction.") from exc


def _normalized_evidence_text(value: str) -> str:
    return " ".join(value.casefold().split())


def _parse_proposed_decimal(value: str) -> Decimal | None:
    raw = re.sub(r"[^\d,.+\-]", "", value.strip())
    if not raw:
        return None
    if "," in raw and "." in raw:
        if raw.rfind(",") > raw.rfind("."):
            raw = raw.replace(".", "").replace(",", ".")
        else:
            raw = raw.replace(",", "")
    elif "," in raw:
        tail = raw.rsplit(",", 1)[-1]
        raw = raw.replace(",", ".") if len(tail) in (1, 2) else raw.replace(",", "")
    try:
        amount = Decimal(raw)
        return amount if amount.is_finite() else None
    except InvalidOperation:
        return None


def _value_supported_by_quote(name: str, value: str, quote: str) -> bool:
    if not value.strip() or not quote.strip():
        return False
    normalized_value = _normalized_evidence_text(value)
    normalized_quote = _normalized_evidence_text(quote)
    if normalized_value in normalized_quote:
        return True
    compact_value = re.sub(r"[^\w]", "", normalized_value)
    compact_quote = re.sub(r"[^\w]", "", normalized_quote)
    if compact_value and compact_value in compact_quote:
        return True
    if name in {"invoice_date", "due_date"}:
        return _parse_date(value) is not None and _parse_date(value) == _parse_date(quote)
    if name in {"subtotal", "taxable_value", "cgst", "sgst", "igst", "cess", "other_charges", "discount", "round_off", "grand_total", "amount_payable", "quantity", "unit_price", "tax_rate", "tax_amount", "line_total"}:
        expected = _parse_proposed_decimal(value)
        if expected is None:
            return False
        for token in re.findall(r"-?(?:\d{1,3}(?:,\d{2,3})+|\d+)(?:\.\d{1,4})?", quote):
            try:
                if Decimal(token.replace(",", "")) == expected:
                    return True
            except InvalidOperation:
                continue
        return False
    return False


def _verified_ai_field(value: str, evidence: GeminiEvidenceProposal | dict[str, Any] | None,
                       pages: list[dict[str, Any]], field_name: str, method: str) -> dict[str, Any] | None:
    if evidence is None:
        return None
    try:
        reference = GeminiEvidenceProposal.model_validate(evidence)
    except Exception:
        return None
    if reference.page_number is None or reference.quote is None or reference.page_number < 1 or reference.page_number > len(pages):
        return None
    page = next((p for p in pages if p.get("page_number") == reference.page_number), None)
    if page is None:
        return None
    quote = reference.quote.strip()
    page_text = _normalized_evidence_text(str(page.get("text", "")))
    if not quote or _normalized_evidence_text(quote) not in page_text:
        return None
    if not _value_supported_by_quote(field_name, value, quote):
        return None
    if field_name in {"invoice_date", "due_date"}:
        normalized: Any = _parse_date(value)
        if normalized is None:
            return None
    elif field_name in {"subtotal", "taxable_value", "cgst", "sgst", "igst", "cess", "other_charges", "discount", "round_off", "grand_total", "amount_payable"}:
        amount = _parse_proposed_decimal(value)
        if amount is None:
            return None
        normalized = str(amount)
    elif field_name in {"supplier_gstin", "buyer_gstin"}:
        normalized = value.strip().upper()
    else:
        normalized = value.strip()
    return {"value": normalized, "normalized_value": normalized, "raw_source_text": quote,
            "confidence": "0", "evidence": [{"page_number": reference.page_number,
            "source_text": quote, "bounding_box": None, "extraction_method": method,
            "confidence": "0", "status": "SUPPORTED"}],
            "validation_status": "UNCHECKED", "manually_corrected": False,
            "human_verification_required": True}


def _merge_ai_proposals(fields: dict[str, Any], proposals: dict[str, Any], pages: list[dict[str, Any]], method: str,
                        validations: list[dict[str, Any]]) -> int:
    accepted = 0
    evidence_map = proposals.get("field_evidence", {})
    for name in _AI_FIELD_NAMES:
        value = proposals.get(name)
        if value is None or name not in fields or not isinstance(value, str):
            continue
        candidate = _verified_ai_field(value, evidence_map.get(name), pages, name, method)
        if candidate is None:
            validations.append({"code": "AI_EVIDENCE_REJECTED", "field": name, "severity": "review",
                               "message": "An AI-proposed value was omitted because its source evidence could not be verified."})
            continue
        if name in {"supplier_gstin", "buyer_gstin"}:
            status = "VALID" if validate_gstin(candidate["value"]) else "INVALID"
            candidate["validation_status"] = status
            if status == "INVALID":
                validations.append({"code": "INVALID_GSTIN", "field": name, "severity": "review",
                                    "message": "AI-proposed GSTIN format or check digit is invalid."})
        fields[name] = candidate
        accepted += 1

    proposed_lines = proposals.get("line_items", [])
    accepted_lines = []
    field_map = {"description": "description", "quantity": "quantity", "unit": "unit",
                 "unit_price": "unit_price", "discount": "discount", "taxable_value": "taxable_value",
                 "tax_category": "tax_category", "tax_rate": "tax_rate", "tax_amount": "tax_amount", "line_total": "line_total"}
    numeric_names = {"quantity", "unit_price", "discount", "taxable_value", "tax_rate", "tax_amount", "line_total"}
    for index, line in enumerate(proposed_lines):
        row = {name: _field(None, None, pages, method) for name in (
            "description", "hsn_sac_code", "quantity", "unit", "unit_price", "discount",
            "taxable_value", "gst_rate", "cgst", "sgst", "igst", "tax_category", "tax_rate", "tax_amount", "line_total")}
        line_evidence = line.get("field_evidence", {})
        line_accepted = 0
        for source_name, target_name in field_map.items():
            value = line.get(source_name)
            if value is None:
                continue
            candidate = _verified_ai_field(value, line_evidence.get(source_name), pages, source_name, method)
            if candidate is None:
                validations.append({"code": "AI_LINE_EVIDENCE_REJECTED", "field": f"line_items.{index + 1}.{source_name}",
                                    "severity": "review", "message": "An AI line-item value was omitted because its source evidence could not be verified."})
                continue
            if source_name in numeric_names:
                try:
                    decimal_value = Decimal(candidate["value"])
                except InvalidOperation:
                    continue
                if not decimal_value.is_finite():
                    continue
                candidate["value"] = candidate["normalized_value"] = str(decimal_value)
            row[target_name] = candidate
            line_accepted += 1
        if line_accepted:
            accepted_lines.append(row)
            accepted += line_accepted
    if accepted_lines:
        fields["line_items"] = accepted_lines
    if accepted == 0:
        validations.append({"code": "AI_NO_VERIFIED_VALUES", "field": "extraction", "severity": "review",
                            "message": "AI assistance returned no values with verifiable source evidence; deterministic values were retained."})
    return accepted


def _validate_ai_totals(fields: dict[str, Any], validations: list[dict[str, Any]]) -> None:
    taxable = _decimal_field(fields, "taxable_value") or _decimal_field(fields, "subtotal")
    total = _decimal_field(fields, "grand_total") or _decimal_field(fields, "amount_payable")
    taxes = [_decimal_field(fields, key) or Decimal("0") for key in ("cgst", "sgst", "igst", "cess")]
    charges = _decimal_field(fields, "other_charges") or Decimal("0")
    discount = _decimal_field(fields, "discount") or Decimal("0")
    rounding = _decimal_field(fields, "round_off") or Decimal("0")
    if taxable is not None and total is not None and abs(total - (taxable + sum(taxes, Decimal("0")) + charges - discount + rounding)) > Decimal("0.02"):
        validations.append({"code": "AI_PROPOSAL_TOTAL_MISMATCH", "field": "grand_total", "severity": "review",
                            "message": "Proposed invoice values do not reconcile; verify amounts against the source. No values were changed."})
    line_taxable_values: list[Decimal] = []
    descriptions: list[str] = []
    for index, line in enumerate(fields.get("line_items", []), start=1):
        def line_decimal(key: str) -> Decimal | None:
            try:
                value = line.get(key, {}).get("value")
                result = Decimal(str(value)) if value not in (None, "") else None
                return result if result is None or result.is_finite() else None
            except (InvalidOperation, AttributeError):
                return None
        quantity, unit_price, line_discount = (line_decimal(key) for key in ("quantity", "unit_price", "discount"))
        line_taxable, tax_amount, line_total = (line_decimal(key) for key in ("taxable_value", "tax_amount", "line_total"))
        if line_taxable is not None:
            line_taxable_values.append(line_taxable)
        description = line.get("description", {}).get("value")
        if description:
            descriptions.append(str(description).strip().casefold())
        if quantity is not None and unit_price is not None and line_taxable is not None:
            discount_value = line_discount or Decimal("0")
            if abs(quantity * unit_price - discount_value - line_taxable) > Decimal("0.02"):
                validations.append({"code": "AI_LINE_ARITHMETIC_MISMATCH", "field": f"line_items.{index}.taxable_value", "severity": "review",
                                    "message": "Proposed quantity, rate, discount and taxable value do not reconcile. No values were changed."})
        if line_taxable is not None and tax_amount is not None and line_total is not None:
            if abs(line_taxable + tax_amount - line_total) > Decimal("0.02"):
                validations.append({"code": "AI_LINE_TAX_MISMATCH", "field": f"line_items.{index}.line_total", "severity": "review",
                                    "message": "Proposed line taxable value, tax amount and total do not reconcile. No values were changed."})
    if taxable is not None and line_taxable_values and abs(sum(line_taxable_values, Decimal("0")) - taxable) > Decimal("0.02"):
        validations.append({"code": "AI_LINE_HEADER_TAXABLE_MISMATCH", "field": "taxable_value", "severity": "review",
                            "message": "Proposed line taxable values do not reconcile to the header. No values were changed."})
    if len(descriptions) != len(set(descriptions)):
        validations.append({"code": "POSSIBLE_DUPLICATE_LINE", "field": "line_items", "severity": "review",
                            "message": "Repeated proposed line descriptions require human confirmation."})


def _validate_required_ai_fields(fields: dict[str, Any], validations: list[dict[str, Any]]) -> None:
    current = {item.get("code") for item in validations}
    for name, code in (("invoice_number", "INVOICE_NUMBER_MISSING"), ("invoice_date", "INVOICE_DATE_MISSING"),
                       ("supplier_name", "SUPPLIER_NAME_MISSING")):
        if fields.get(name, {}).get("value") in (None, "") and code not in current:
            validations.append({"code": code, "field": name, "severity": "review",
                                "message": "Complete this required field before marking the invoice reviewed."})


def _validate_ai_currency(fields: dict[str, Any], pages: list[dict[str, Any]], validations: list[dict[str, Any]]) -> None:
    text = "\n".join(str(page.get("text", "")) for page in pages)
    markers = {value.upper() for value in re.findall(r"\b(INR|USD|EUR|GBP|AUD|CAD|JPY)\b", text, re.I)}
    if "€" in text:
        markers.add("EUR")
    if "£" in text:
        markers.add("GBP")
    currency = fields.get("currency", {}).get("value")
    if currency and markers and str(currency).upper() not in markers:
        validations.append({"code": "AI_CURRENCY_CONFLICT", "field": "currency", "severity": "review",
                            "message": "Proposed currency conflicts with explicit currency markers in the source."})
    if len(markers) > 1:
        validations.append({"code": "MULTIPLE_CURRENCY_MARKERS", "field": "currency", "severity": "review",
                            "message": "Multiple currency markers were found. Confirm the invoice currency and any conversion amounts."})


def extract_invoice_fields(pages: list[dict[str, Any]], page_images: list[tuple[int, bytes, str]] | None = None) -> tuple[dict[str, Any], list[dict[str, Any]], str]:
    fields, validations = deterministic_extract(pages)
    mode = "deterministic-rules"
    if settings.effective_ai_mode == "gemini":
        provider_method = "gemini-vision" if page_images else "gemini-text"
        try:
            proposals = _gemini_proposals("\n".join(page["text"] for page in pages), page_images=page_images)
            accepted = _merge_ai_proposals(fields, proposals, pages, provider_method, validations)
            _validate_ai_totals(fields, validations)
            _validate_required_ai_fields(fields, validations)
            _validate_ai_currency(fields, pages, validations)
            mode = f"{provider_method}-assisted" if accepted else f"{provider_method}-no-verified-values"
        except Exception as exc:
            logger.warning("AI extraction failed; deterministic values retained (%s)", type(exc).__name__)
            validations.append({"code": "AI_PROVIDER_FALLBACK", "field": "extraction", "severity": "review",
                                "message": "AI assistance failed; deterministic extraction was retained for human review."})
            mode = "deterministic-fallback"
        fields["extraction_method"] = mode
        populated = [item for key, item in fields.items() if key != "line_items" and isinstance(item, dict) and item.get("value") is not None]
        fields["overall_confidence"] = str(sum((Decimal(item["confidence"]) for item in populated), Decimal("0")) / max(1, len(populated)))
    return fields, validations, mode
