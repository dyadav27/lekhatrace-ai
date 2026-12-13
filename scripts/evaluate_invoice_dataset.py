#!/usr/bin/env python3
"""Read-only baseline evaluator for the local Batch 1 invoice dataset.

No provider calls are made. PDFs and source CSV are only read; reports contain
aggregate metrics and inventory metadata, never invoice field values.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import statistics
import sys
import time
import unicodedata
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

FIELD_MAP = {
    "invoice_number": ("invoice_no",),
    "invoice_date": ("date_of_issue",),
    "supplier_name": ("seller", "name"),
    "buyer_name": ("client", "name"),
    "supplier_tax_identifier": ("seller", "gstin"),
    "taxable_amount": ("summary", "total_net_worth"),
    "gross_total": ("summary", "total_gross_worth"),
}
PREDICTED_FIELD_MAP = {
    "invoice_number": "invoice_number", "invoice_date": "invoice_date",
    "supplier_name": "supplier_name", "buyer_name": "buyer_name",
    "supplier_tax_identifier": "supplier_gstin", "taxable_amount": "taxable_value",
    "gross_total": "grand_total",
}
NOT_EVALUATED_FIELDS = {
    "buyer_tax_identifier": "client.tax_id has no declared GSTIN semantics and is not evaluated as an Indian GSTIN.",
    "vat_tax_amount": "VAT annotation exists, but the deterministic application schema has no generic header VAT amount; it is not mapped to CGST/SGST/IGST.",
    "individual_tax_components": "The annotations do not distinguish CGST, SGST, IGST, or cess.",
    "line_vat_rate_and_category": "items.vat_pct is a VAT rate, not an Indian GST rate/category. The deterministic parser does not emit a matching generic line VAT value.",
    "line_vat_amount": "No independent VAT amount is annotated per line; deriving one from gross minus net would manufacture a target.",
    "discounts_and_charges": "The annotation schema has no distinct invoice discount or additional-charge properties.",
    "other_header_amounts": "No annotation properties identify round-off, freight, or additional charges separately.",
}


class EvaluationStageError(Exception):
    def __init__(self, stage: str):
        super().__init__(stage)
        self.stage = stage


def normalize_text(value: Any) -> str | None:
    if value is None:
        return None
    normalized = unicodedata.normalize("NFKC", str(value)).casefold()
    return " ".join(normalized.split())


def normalize_date(value: Any) -> str | None:
    if value is None or not str(value).strip():
        return None
    raw = str(value).strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%d-%m-%y"):
        try:
            return datetime.strptime(raw, fmt).date().isoformat()
        except ValueError:
            pass
    return None


def parse_decimal(value: Any) -> Decimal | None:
    """Parse ordinary decimal/currency strings without float conversion."""
    if value is None:
        return None
    raw = unicodedata.normalize("NFKC", str(value)).strip()
    raw = re.sub(r"(?i)\b(?:INR|USD|EUR|GBP|Rs\.?)\b|₹", "", raw).strip()
    raw = re.sub(r"[^0-9,.()+\-]", "", raw)
    if not raw or raw in {"-", "+"}:
        return None
    negative = raw.startswith("(") and raw.endswith(")")
    raw = raw.strip("()")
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
        if negative:
            amount = -amount
        return amount if amount.is_finite() else None
    except InvalidOperation:
        return None


def _dig(obj: dict[str, Any], path: tuple[str, ...]) -> Any:
    value: Any = obj
    for key in path:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def annotation_consistency(rows: list[dict[str, str]]) -> dict[str, Any]:
    """Validate documented summary aliases using Decimal without retaining values."""
    checks = {"line_net_sum_matches_summary_net": 0,
              "line_gross_sum_matches_summary_gross": 0,
              "gross_equals_net_plus_total_vat": 0,
              "gross_equals_net_plus_vat_amount": 0,
              "valid_annotation_json": 0}
    for row in rows:
        try:
            annotation = json.loads(row["json_data"])
            checks["valid_annotation_json"] += 1
            summary = annotation.get("summary", {})
            items = annotation.get("items", [])
            line_net = sum((parse_decimal(item.get("net_worth")) or Decimal("0") for item in items), Decimal("0"))
            line_gross = sum((parse_decimal(item.get("gross_worth")) or Decimal("0") for item in items), Decimal("0"))
            net = parse_decimal(summary.get("total_net_worth"))
            gross = parse_decimal(summary.get("total_gross_worth"))
            vat_total = parse_decimal(summary.get("total_vat"))
            vat_amount = parse_decimal(summary.get("vat_amount"))
            if net is not None and abs(line_net - net) <= Decimal("0.01"):
                checks["line_net_sum_matches_summary_net"] += 1
            if gross is not None and abs(line_gross - gross) <= Decimal("0.01"):
                checks["line_gross_sum_matches_summary_gross"] += 1
            if net is not None and gross is not None and vat_total is not None and abs(gross - net - vat_total) <= Decimal("0.02"):
                checks["gross_equals_net_plus_total_vat"] += 1
            if net is not None and gross is not None and vat_amount is not None and abs(gross - net - vat_amount) <= Decimal("0.02"):
                checks["gross_equals_net_plus_vat_amount"] += 1
        except (json.JSONDecodeError, TypeError, AttributeError):
            continue
    return checks


def inventory(dataset: Path, rows: list[dict[str, str]]) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    annotations: dict[str, dict[str, Any]] = {}
    for row in rows:
        try:
            annotations[Path(row["filename"]).name] = json.loads(row["json_data"])
        except (KeyError, json.JSONDecodeError, TypeError):
            continue
    inventory_rows = []
    pdfs = sorted(dataset.rglob("*.pdf"))
    for path in pdfs:
        relative = path.relative_to(dataset).as_posix()
        paired = path.name in annotations
        usable = False
        try:
            import fitz
            with fitz.open(path) as pdf:
                usable = len(pdf) > 0 and all(bool(page.get_text("text").strip()) for page in pdf)
        except Exception:
            usable = False
        inventory_rows.append({"relative_filename": relative, "file_type": "PDF", "size_bytes": path.stat().st_size,
                               "sha256": _sha256(path), "matching_annotation": "batch_1.csv#" + path.name if paired else "",
                               "usable_for_evaluation": usable and paired})
    csv_path = dataset / "batch_1.csv"
    if csv_path.exists():
        inventory_rows.append({"relative_filename": csv_path.name, "file_type": "CSV", "size_bytes": csv_path.stat().st_size,
                               "sha256": _sha256(csv_path), "matching_annotation": "contains JSON/OCR columns",
                               "usable_for_evaluation": True})
    return inventory_rows, annotations


def _prediction_value(fields: dict[str, Any], name: str) -> Any:
    value = fields.get(name)
    return value.get("value") if isinstance(value, dict) else None


def _normalize(field: str, value: Any) -> Any:
    if field == "currency":
        return _currency_code(value)
    if field.endswith("amount") or field in {"gross_total"}:
        return parse_decimal(value)
    if field == "invoice_date":
        return normalize_date(value)
    return normalize_text(value)


def _currency_code(value: Any) -> str | None:
    if value is None:
        return None
    raw = unicodedata.normalize("NFKC", str(value)).strip().upper()
    if raw in {"RS", "RS.", "₹"}:
        return "INR"
    match = re.fullmatch(r"(INR|USD|EUR|GBP|AUD|CAD|JPY)", raw)
    return match.group(1) if match else None


def evaluate_document(pdf_path: Path, annotation: dict[str, Any]) -> tuple[dict[str, Any], str, float, int]:
    from app.services.invoice_processing import deterministic_extract, extract_pages

    started = time.perf_counter()
    try:
        pages, engine = extract_pages(pdf_path, "application/pdf", 100)
    except Exception as exc:
        raise EvaluationStageError("ocr_or_pdf_text") from exc
    try:
        fields, _ = deterministic_extract(pages)
    except Exception as exc:
        raise EvaluationStageError("structured_extraction") from exc
    elapsed = time.perf_counter() - started
    outcomes: dict[str, Any] = {}
    for field, path in FIELD_MAP.items():
        truth = _dig(annotation, path)
        pred = _prediction_value(fields, PREDICTED_FIELD_MAP[field])
        outcomes[field] = {"ground_truth_present": truth is not None,
                           "prediction_present": pred is not None,
                           "exact": str(pred).strip() == str(truth).strip() if pred is not None and truth is not None else False,
                           "normalized": _normalize(field, pred) == _normalize(field, truth)
                           if pred is not None and truth is not None and _normalize(field, truth) is not None else False,
                           "absolute_error": str(abs(parse_decimal(pred) - parse_decimal(truth)))
                           if field in {"taxable_amount", "gross_total"}
                           and parse_decimal(pred) is not None and parse_decimal(truth) is not None else None}
    truth_items = annotation.get("items") if isinstance(annotation.get("items"), list) else []
    extracted_items = fields.get("line_items", [])
    item_fields = {"description": ("description", "description", normalize_text),
                   "quantity": ("quantity", "quantity", parse_decimal),
                   "unit": ("unit_measure", "unit", normalize_text),
                   "unit_price": ("net_price", "unit_price", parse_decimal),
                   "taxable_line_amount": ("net_worth", "taxable_value", parse_decimal),
                   "gross_line_amount": ("gross_worth", "line_total", parse_decimal)}
    item_comparisons = []
    for index, truth_item in enumerate(truth_items):
        pred_item = extracted_items[index] if index < len(extracted_items) else {}
        comparisons = {}
        for gt_key, (annotation_key, pred_key, normalizer) in item_fields.items():
            truth_value = truth_item.get(annotation_key)
            pred_value = _prediction_value(pred_item, pred_key)
            expected = normalizer(truth_value)
            actual = normalizer(pred_value)
            comparisons[gt_key] = {"ground_truth_present": truth_value is not None,
                                   "prediction_present": pred_value is not None,
                                   "normalized": expected == actual if expected is not None else False,
                                   "exact": str(truth_value).strip() == str(pred_value).strip()
                                   if truth_value is not None and pred_value is not None else False}
        item_comparisons.append(comparisons)
    outcomes["line_items"] = {"ground_truth_count": len(truth_items), "predicted_count": len(extracted_items),
                              "count_exact": len(truth_items) == len(extracted_items), "items": item_comparisons}
    # Currency is a derived annotation, not a separate schema property. Extract only
    # an explicit ISO code prefix from the annotated gross total (never its amount).
    total_raw = str(_dig(annotation, ("summary", "total_gross_worth")) or "")
    currency_match = re.match(r"\s*(INR|USD|EUR|GBP|AUD|CAD|JPY)\b", total_raw, re.I)
    currency_truth = _currency_code(currency_match.group(1)) if currency_match else None
    currency_pred = _prediction_value(fields, "currency")
    outcomes["currency"] = {"ground_truth_present": currency_truth is not None,
                             "prediction_present": currency_pred is not None,
                             "exact": _currency_code(currency_pred) == currency_truth if currency_pred is not None and currency_truth else False,
                             "normalized": _currency_code(currency_pred) == currency_truth
                             if currency_pred is not None and currency_truth else False,
                             "absolute_error": None}
    return {"fields": outcomes}, engine, elapsed, len(pages)


def aggregate(results: list[dict[str, Any]], durations: list[float]) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    field_names = sorted({name for result in results for name in result.get("fields", {}) if name != "line_items"})
    for name in field_names:
        cases = [r["fields"][name] for r in results if r.get("fields", {}).get(name, {}).get("ground_truth_present")]
        exact = sum(c["exact"] for c in cases)
        normalized = sum(c["normalized"] for c in cases)
        errors = [Decimal(c["absolute_error"]) for c in cases if c["absolute_error"] is not None]
        fields[name] = {"ground_truth_count": len(cases), "exact_matches": exact,
                        "exact_accuracy": exact / len(cases) if cases else None,
                        "prediction_missing": sum(not c["prediction_present"] for c in cases),
                        "normalized_matches": normalized,
                        "normalized_accuracy": normalized / len(cases) if cases else None,
                        "mean_absolute_error": str(sum(errors, Decimal(0)) / len(errors)) if errors else None,
                        "within_0_01_count": sum(e <= Decimal("0.01") for e in errors) if errors else None}
    evaluated = [r for r in results if r.get("fields")]
    line_values = [r["fields"].get("line_items", {"items": [], "count_exact": False}) for r in evaluated]
    item_cases = [item[field] for doc in line_values for item in doc["items"] for field in item
                  if item[field]["ground_truth_present"]]
    line_field_metrics = {}
    for name in sorted({key for doc in line_values for item in doc["items"] for key in item}):
        cases = [item[name] for doc in line_values for item in doc["items"] if item[name]["ground_truth_present"]]
        line_field_metrics[name] = {"ground_truth_count": len(cases),
                                   "prediction_missing": sum(not c.get("prediction_present", False) for c in cases),
                                   "exact_matches": sum(c["exact"] for c in cases),
                                   "exact_accuracy": sum(c["exact"] for c in cases) / len(cases) if cases else None,
                                   "normalized_matches": sum(c["normalized"] for c in cases),
                                   "normalized_accuracy": sum(c["normalized"] for c in cases) / len(cases) if cases else None}
    line_metrics = {"ground_truth_invoice_count": len(line_values),
                    "line_count_exact_invoices": sum(v["count_exact"] for v in line_values),
                    "line_count_exact_accuracy": sum(v["count_exact"] for v in line_values) / len(line_values) if line_values else None,
                    "field_comparisons": len(item_cases),
                    "normalized_field_accuracy": sum(v["normalized"] for v in item_cases) / len(item_cases) if item_cases else None,
                    "exact_field_accuracy": sum(v["exact"] for v in item_cases) / len(item_cases) if item_cases else None,
                    "field_metrics": line_field_metrics}
    complete_exact_count = 0
    complete_normalized_count = 0
    for result in evaluated:
        cases = [v for key, v in result["fields"].items() if key != "line_items" and v["ground_truth_present"]]
        if cases and all(v["exact"] for v in cases):
            complete_exact_count += 1
        if cases and all(v["normalized"] for v in cases):
            complete_normalized_count += 1
    return {"documents_evaluated": len(evaluated), "failed_document_count": len(results) - len(evaluated),
            "field_metrics": fields, "complete_field_exact_documents": complete_exact_count,
            "complete_field_normalized_documents": complete_normalized_count,
            "complete_field_exact_accuracy": complete_exact_count / len(evaluated) if evaluated else None,
            "complete_field_normalized_accuracy": complete_normalized_count / len(evaluated) if evaluated else None,
            "line_item_metrics": line_metrics,
            "processing_seconds_mean": statistics.mean(durations) if durations else None,
            "processing_seconds_median": statistics.median(durations) if durations else None}


def run(dataset: Path, output_dir: Path, split: str = "all") -> dict[str, Any]:
    csv_path = dataset / "batch_1.csv"
    with csv_path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    _inv_rows, annotations = inventory(dataset, rows)
    output_dir.mkdir(parents=True, exist_ok=True)
    items = []
    pdf_names = {path.name for path in dataset.rglob("*.pdf")}
    paired_names = {name for name, annotation in annotations.items() if name in pdf_names and isinstance(annotation, dict)}
    missing_annotation_count = len(pdf_names - paired_names)
    invalid_annotation_count = max(0, len(rows) - len(annotations))
    for row in rows:
        filename = Path(row["filename"]).name
        annotation = annotations.get(filename)
        pdf = dataset / "invoices" / filename
        if not annotation or not pdf.is_file():
            continue
        numeric_id = int(re.search(r"(\d+)", filename).group(1)) if re.search(r"(\d+)", filename) else 0
        partition = "dev" if numeric_id % 5 == 0 else "heldout"
        if split != "all" and split != partition:
            continue
        items.append((pdf, annotation, partition))
    outcomes, durations, engines, ocr_failures, extraction_failures = [], [], [], 0, 0
    for pdf, annotation, partition in items:
        try:
            outcome, engine, elapsed, _pages = evaluate_document(pdf, annotation)
            outcome["partition"] = partition
            outcomes.append(outcome); durations.append(elapsed); engines.append(engine)
        except Exception as exc:
            # Error class is sufficient for aggregate diagnostics; omit local paths and text.
            stage = exc.stage if isinstance(exc, EvaluationStageError) else "evaluation"
            outcomes.append({"error_stage": stage, "error_type": type(exc).__name__, "partition": partition})
            if stage == "ocr_or_pdf_text":
                ocr_failures += 1
            elif stage == "structured_extraction":
                extraction_failures += 1
    report = {"evaluation_label": "corrected mapping baseline; not a Milestone 8 improvement",
              "dataset_root": str(dataset), "split": split,
              "split_policy": "numeric filename suffix modulo 5: remainder 0 is dev; remainder 1-4 is heldout",
              "discovered_pdf_count": len(list(dataset.rglob("*.pdf"))),
              "annotation_row_count": len(rows), "valid_paired_annotation_count": len(paired_names),
              "invalid_annotation_count": invalid_annotation_count,
              "missing_annotation_count": missing_annotation_count,
              "evaluation_document_count": len(items),
              "ocr_text_engine_counts": {engine: engines.count(engine) for engine in sorted(set(engines))},
              "ocr_or_pdf_text_failures": ocr_failures,
              "structured_extraction_failures": extraction_failures,
              "annotation_consistency_checks": annotation_consistency(rows),
              "mapping_notes": {
                  "taxable_amount": "summary.total_net_worth; Decimal-normalized prefixed amount.",
                  "gross_total": "summary.total_gross_worth; Decimal-normalized prefixed amount.",
                  "currency": "Derived only from an explicit ISO code prefix in summary.total_gross_worth. Extracted Rs/Rs. is normalized to INR; amount strings are never compared to currency codes.",
                  "line_amounts": "items.net_price => unit_price; items.net_worth => taxable line amount; items.gross_worth => gross line amount.",
                  "tax": "summary.total_vat is retained as VAT ground truth, but not scored against GST-specific fields.",
              },
              "not_evaluated_fields": NOT_EVALUATED_FIELDS,
              "metrics": aggregate(outcomes, durations),
              "note": "Corrected annotation mapping. Deterministic extraction only; no Gemini/provider calls. Outcomes contain aggregate fields only; no invoice content is written."}
    (output_dir / "INVOICE_DATASET_EVALUATION_CORRECTED_RESULTS.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=ROOT / "Batch 1")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "docs")
    parser.add_argument("--split", choices=("all", "dev", "heldout"), default="all")
    args = parser.parse_args()
    report = run(args.dataset, args.output_dir, args.split)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
