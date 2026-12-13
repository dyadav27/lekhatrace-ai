from decimal import Decimal

from scripts.evaluate_invoice_dataset import aggregate, annotation_consistency, normalize_date, normalize_text, parse_decimal


def test_normalize_text_ignores_only_case_and_whitespace():
    assert normalize_text(" ACME,  Tools Ltd. ") == normalize_text("acme, tools ltd.")
    assert normalize_text("ACME, Tools") != normalize_text("ACME Tools")


def test_normalize_date_supports_common_invoice_formats():
    assert normalize_date("31/12/2025") == "2025-12-31"
    assert normalize_date("2025-12-31") == "2025-12-31"


def test_parse_decimal_uses_decimal_and_currency_grouping():
    assert parse_decimal("INR 1,234.50") == Decimal("1234.50")
    assert parse_decimal("1.234,50") == Decimal("1234.50")
    assert parse_decimal("not an amount") is None


def test_currency_is_derived_from_explicit_total_prefix_and_rs_is_inr():
    from scripts.evaluate_invoice_dataset import _currency_code
    assert _currency_code("INR") == "INR"
    assert _currency_code("Rs") == "INR"
    assert _currency_code("USD") == "USD"
    assert _currency_code("INR 1,234.50") is None


def test_evaluate_document_maps_currency_net_and_gross_separately(monkeypatch, tmp_path):
    import sys
    from scripts import evaluate_invoice_dataset as evaluator
    from decimal import Decimal
    from app.services import invoice_processing

    monkeypatch.setattr(invoice_processing, "extract_pages", lambda *_args: ([{"page_number": 1, "text": "synthetic", "engine": "pymupdf-text", "words": []}], "pymupdf-text"))
    monkeypatch.setattr(invoice_processing, "deterministic_extract", lambda _pages: ({
        "invoice_number": {"value": "INV-1"}, "invoice_date": {"value": None},
        "supplier_name": {"value": "Seller"}, "buyer_name": {"value": "Buyer"},
        "supplier_gstin": {"value": "TAX-1"}, "buyer_gstin": {"value": "BUYER-TAX"},
        "currency": {"value": "RS"}, "taxable_value": {"value": "100"},
        "grand_total": {"value": "110"}, "line_items": [],
    }, []))
    annotation = {
        "invoice_no": "INV-1", "date_of_issue": None,
        "seller": {"name": "Seller", "gstin": "TAX-1"},
        "client": {"name": "Buyer", "tax_id": "BUYER-TAX"},
        "summary": {"total_net_worth": "INR 100.00", "total_gross_worth": "INR 110.00", "vat_amount": "10.00"},
        "items": [],
    }
    outcome, _, _, _ = evaluator.evaluate_document(tmp_path / "synthetic.pdf", annotation)
    assert outcome["fields"]["currency"]["normalized"] is True
    assert outcome["fields"]["taxable_amount"]["absolute_error"] == "0.00"
    assert outcome["fields"]["gross_total"]["absolute_error"] == "0.00"
    assert "vat_amount" not in outcome["fields"]


def test_annotation_consistency_uses_decimal_and_checks_distinct_vat_totals():
    import json
    row = {"json_data": json.dumps({
        "summary": {"total_net_worth": "INR 100.00", "total_gross_worth": "INR 110.00",
                    "total_vat": "INR 10.00", "vat_amount": "10.00"},
        "items": [{"net_worth": "100.00", "gross_worth": "110.00"}],
    })}
    checks = annotation_consistency([row])
    assert checks["valid_annotation_json"] == 1
    assert checks["line_net_sum_matches_summary_net"] == 1
    assert checks["line_gross_sum_matches_summary_gross"] == 1
    assert checks["gross_equals_net_plus_total_vat"] == 1
    assert checks["gross_equals_net_plus_vat_amount"] == 1


def test_aggregate_reports_accuracy_and_decimal_error():
    sample = [{"fields": {"amount": {"ground_truth_present": True, "exact": False,
                                     "prediction_present": True, "normalized": True,
                                     "absolute_error": "0.01"}}}]
    result = aggregate(sample, [0.2])
    assert result["field_metrics"]["amount"]["normalized_accuracy"] == 1
    assert result["field_metrics"]["amount"]["mean_absolute_error"] == "0.01"
