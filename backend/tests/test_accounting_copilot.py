from app.models.copilot import CopilotMessage, CopilotToolExecution
from app.models.voucher import Voucher
from app.schemas.copilot import CopilotIntent, CopilotIntentRequest
from app.services import accounting_copilot as copilot
from conftest import make_company, make_user


def test_deterministic_intent_parses_supported_requests_and_invalid_dates():
    pending = copilot._deterministic_intent("Which invoices are awaiting review?", 4)
    assert pending.intent == CopilotIntent.LIST_PENDING_REVIEWS
    assert pending.status_filter is None

    invalid_date = copilot._deterministic_intent("Show profit and loss for 2026-02-31", 4)
    assert invalid_date.requires_clarification
    assert invalid_date.date_from is None

    action = copilot._deterministic_intent("Approve voucher 14", 4)
    assert action.intent == CopilotIntent.ACTION_REQUEST
    assert action.requested_action == "APPROVE_VOUCHER"


def test_intent_schema_rejects_unlisted_fields_and_invalid_action():
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        CopilotIntentRequest.model_validate({"intent": "LIST_INVOICES", "sql": "select *"})
    with pytest.raises(ValidationError):
        CopilotIntentRequest.model_validate({"intent": "ACTION_REQUEST"})


def test_conversation_messages_are_user_scoped_and_action_does_not_mutate_accounting(db):
    owner = make_user(db, "copilot-owner@example.test")
    company = make_company(db, owner)
    db.commit()
    created = copilot.create_conversation(db, company_id=company.id, user_id=owner.id, title="Test")
    conversation_id = created["id"]
    payload = copilot.submit_message(db, company_id=company.id, user_id=owner.id,
        conversation_id=conversation_id, content="Approve voucher 14", client_message_id="message-key-0001")
    assert "cannot perform" in payload["assistant_message"]["content"]
    assert payload["tool_execution"]["execution_status"] == "UNSUPPORTED"
    assert db.query(Voucher).filter(Voucher.company_id == company.id).count() == 0
    assert db.query(CopilotToolExecution).filter(CopilotToolExecution.company_id == company.id).count() == 1

    replay = copilot.submit_message(db, company_id=company.id, user_id=owner.id,
        conversation_id=conversation_id, content="Approve voucher 14", client_message_id="message-key-0001")
    assert replay["idempotent_replay"] is True
    assert db.query(CopilotMessage).filter(CopilotMessage.company_id == company.id, CopilotMessage.role == "USER").count() == 1

    stranger = make_user(db, "copilot-stranger@example.test")
    other_company = make_company(db, stranger, number=2)
    db.commit()
    from app.core.exceptions import NotFoundError
    import pytest
    with pytest.raises(NotFoundError):
        copilot.conversation_history(db, company_id=other_company.id, user_id=stranger.id, conversation_id=conversation_id)


def test_gemini_interpreter_strict_failure_falls_back(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "ai_mode", "gemini")
    monkeypatch.setattr(settings, "gemini_api_key", "test-key-not-a-secret")
    monkeypatch.setattr(copilot, "_gemini_generate_structured", lambda *_args, **_kwargs: {"intent": "DROP_TABLE"})
    intent, mode = copilot._interpret("show invoices", 4, [])
    assert intent.intent == CopilotIntent.LIST_INVOICES
    assert mode == "DETERMINISTIC_FALLBACK"


def test_gemini_interpreter_accepts_only_a_valid_finite_intent(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "ai_mode", "gemini")
    monkeypatch.setattr(settings, "gemini_api_key", "test-key-not-a-secret")
    monkeypatch.setattr(copilot, "_gemini_generate_structured", lambda *_args, **_kwargs: {
        "intent": "LIST_INVOICES", "vendor_filter": "Northwind Supplies"})
    intent, mode = copilot._interpret("show invoices from Northwind Supplies", 4, [])
    assert intent.intent == CopilotIntent.LIST_INVOICES
    assert intent.vendor_filter == "Northwind Supplies"
    assert mode == "GEMINI_INTERPRETED"


