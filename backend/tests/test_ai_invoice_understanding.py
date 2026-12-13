from decimal import Decimal
from pathlib import Path
import sys
import types

import pytest

from app.core.config import settings
from app.services import invoice_processing as processor


def _pages():
    text = "Invoice No: INV-42\nInvoice date: 14/02/2026\nBuyer: Sample Buyer Ltd\nGrand Total 1180.00"
    return [{"page_number": 1, "text": text, "engine": "pymupdf-text", "words": []}]


def test_valid_ai_proposal_is_merged_with_quote_verified_field_evidence(monkeypatch):
    monkeypatch.setattr(settings, "ai_mode", "gemini")
    monkeypatch.setattr(settings, "gemini_api_key", "mock-key")
    monkeypatch.setattr(processor, "deterministic_extract", lambda _pages: ({
        "invoice_number": processor._field(None, None, _pages),
        "invoice_date": processor._field(None, None, _pages),
        "supplier_name": processor._field("Existing Supplier", "Supplier: Existing Supplier", _pages),
        "grand_total": processor._field(None, None, _pages),
        "line_items": [], "overall_confidence": "0", "extraction_method": "deterministic-rules",
    }, []))
    proposals = {
        "invoice_number": "INV-42", "invoice_date": "14/02/2026", "grand_total": "1180.00",
        "field_evidence": {
            "invoice_number": {"page_number": 1, "quote": "Invoice No: INV-42"},
            "invoice_date": {"page_number": 1, "quote": "Invoice date: 14/02/2026"},
            "grand_total": {"page_number": 1, "quote": "Grand Total 1180.00"},
        },
        "line_items": [],
    }
    monkeypatch.setattr(processor, "_gemini_proposals", lambda *_args, **_kwargs: proposals)

    fields, validations, mode = processor.extract_invoice_fields(_pages())

    assert mode == "gemini-text-assisted"
    assert fields["invoice_number"]["value"] == "INV-42"
    assert fields["invoice_number"]["evidence"][0]["page_number"] == 1
    assert fields["invoice_number"]["evidence"][0]["extraction_method"] == "gemini-text"
    assert fields["invoice_number"]["human_verification_required"] is True
    assert fields["supplier_name"]["evidence"][0]["extraction_method"] == "deterministic-rules"
    assert not any(v["code"] == "AI_EVIDENCE_REJECTED" for v in validations)


def test_missing_fields_and_unverifiable_or_invalid_page_quotes_are_rejected(monkeypatch):
    pages = _pages()
    fields = {"invoice_number": processor._field(None, None, pages), "line_items": []}
    proposals = {
        "invoice_number": "HALLUCINATED", "field_evidence": {"invoice_number": {"page_number": 1, "quote": "not present"}},
        "line_items": [],
    }
    validations = []
    accepted = processor._merge_ai_proposals(fields, proposals, pages, "gemini-text", validations)
    assert accepted == 0
    assert fields["invoice_number"]["value"] is None
    assert any(v["code"] == "AI_EVIDENCE_REJECTED" for v in validations)

    proposals["field_evidence"]["invoice_number"] = {"page_number": 2, "quote": "Invoice No: INV-42"}
    validations.clear()
    processor._merge_ai_proposals(fields, proposals, pages, "gemini-text", validations)
    assert fields["invoice_number"]["value"] is None
    assert any(v["code"] == "AI_EVIDENCE_REJECTED" for v in validations)


def test_line_items_keep_field_specific_evidence_and_do_not_map_foreign_tax_to_igst():
    pages = _pages()
    fields = {"line_items": []}
    proposals = {"field_evidence": {}, "line_items": [{
        "description": "Consulting hours", "tax_rate": "7.5", "tax_amount": "15.00",
        "field_evidence": {
            "description": {"page_number": 1, "quote": "Consulting hours"},
            "tax_rate": {"page_number": 1, "quote": "VAT rate 7.5%"},
            "tax_amount": {"page_number": 1, "quote": "Tax 15.00"},
        },
    }]}
    pages[0]["text"] += "\nConsulting hours\nVAT rate 7.5%\nTax 15.00"
    validations = []
    accepted = processor._merge_ai_proposals(fields, proposals, pages, "gemini-vision", validations)
    line = fields["line_items"][0]
    assert accepted == 3
    assert line["description"]["value"] == "Consulting hours"
    assert line["tax_rate"]["value"] == "7.5"
    assert line["tax_amount"]["value"] == "15.00"
    assert line["igst"]["value"] is None
    assert all(line[key]["human_verification_required"] for key in ("description", "tax_rate", "tax_amount"))


def test_wrong_field_types_are_rejected_by_structured_schema():
    with pytest.raises(Exception):
        processor.GeminiInvoiceProposal.model_validate({"invoice_number": 42})
    with pytest.raises(Exception):
        processor.GeminiInvoiceProposal.model_validate({
            "invoice_number": "INV-42", "field_evidence": {"invoice_number": {"page_number": "one", "quote": "INV-42"}},
        })


def test_provider_failure_falls_back_to_deterministic_and_is_visible(monkeypatch):
    monkeypatch.setattr(settings, "ai_mode", "gemini")
    monkeypatch.setattr(settings, "gemini_api_key", "mock-key")
    monkeypatch.setattr(processor, "deterministic_extract", lambda _pages: ({
        "invoice_number": {"value": "INV-42", "confidence": "0.7", "evidence": [],
                           "human_verification_required": True},
        "line_items": [], "overall_confidence": "0.7", "extraction_method": "deterministic-rules",
    }, []))
    def timeout(*_args, **_kwargs):
        raise TimeoutError("mock timeout")
    monkeypatch.setattr(processor, "_gemini_proposals", timeout)

    fields, validations, mode = processor.extract_invoice_fields(_pages())

    assert mode == "deterministic-fallback"
    assert fields["invoice_number"]["value"] == "INV-42"
    assert fields["extraction_method"] == "deterministic-fallback"
    assert any(v["code"] == "AI_PROVIDER_FALLBACK" for v in validations)


def test_money_verification_uses_decimal_and_does_not_accept_other_amounts():
    assert processor._value_supported_by_quote("grand_total", "1,180.00", "Grand Total INR 1,180.00")
    assert not processor._value_supported_by_quote("grand_total", "1,180.00", "Invoice No 42; Total INR 1,190.00")
    assert Decimal("0.10") + Decimal("0.20") == Decimal("0.30")


def test_vision_provider_receives_image_parts_without_external_request(monkeypatch):
    captured = {}
    fake_types = types.SimpleNamespace(
        HttpOptions=lambda **_kwargs: object(),
        GenerateContentConfig=lambda **_kwargs: object(),
        Part=types.SimpleNamespace(from_bytes=lambda **kwargs: {"mock_image_part": kwargs}),
    )
    class FakeModels:
        def generate_content(self, **kwargs):
            captured.update(kwargs)
            return types.SimpleNamespace(text="{}")
    fake_genai = types.ModuleType("google.genai")
    fake_genai.Client = lambda **_kwargs: types.SimpleNamespace(models=FakeModels())
    fake_genai.types = fake_types
    fake_google = types.ModuleType("google")
    fake_google.genai = fake_genai
    monkeypatch.setitem(sys.modules, "google", fake_google)
    monkeypatch.setitem(sys.modules, "google.genai", fake_genai)
    monkeypatch.setattr(settings, "ai_mode", "gemini")
    monkeypatch.setattr(settings, "gemini_api_key", "mock-key")

    response = processor._gemini_proposals("visible extracted text", [(1, b"synthetic image bytes", "image/png")])

    assert response["line_items"] == []
    assert isinstance(captured["contents"], list)
    assert captured["contents"][0].startswith("Propose only invoice values")
    assert captured["contents"][2]["mock_image_part"]["data"] == b"synthetic image bytes"
    assert captured["contents"][2]["mock_image_part"]["mime_type"] == "image/png"


def test_pdf_vision_rendering_is_bounded_and_in_memory(tmp_path, monkeypatch):
    import pymupdf
    document_path = Path(tmp_path) / "synthetic.pdf"
    doc = pymupdf.open()
    for _ in range(3):
        page = doc.new_page(width=300, height=400)
        page.insert_text((25, 35), "Synthetic invoice page")
    doc.save(document_path)
    doc.close()
    monkeypatch.setattr(settings, "gemini_max_vision_pages", 2)

    rendered = processor.render_ai_vision_pages(document_path, "application/pdf")

    assert len(rendered) == 2
    assert [entry[0] for entry in rendered] == [1, 2]
    assert all(entry[2] == "image/png" and entry[1].startswith(b"\x89PNG") for entry in rendered)
