from __future__ import annotations

from functools import wraps

import pytest
from flask import request

import app as app_module


def _prompt_payload(model_id: str, *, reasoning: dict | None = None) -> dict:
    payload = {
        "userId": "usr_" + ("a" * 32),
        "chatId": "chat_" + ("b" * 32),
        "modelId": model_id,
        "message": {
            "id": "message_" + ("c" * 24),
            "content": "Summarize this request.",
            "role": "user",
            "createdAt": 1760000000000,
        },
        "noSave": True,
    }
    if reasoning is not None:
        payload["reasoning"] = reasoning
    return payload


def _chat_completion_payload(model_id: str, *, reasoning: dict | None = None) -> dict:
    payload = {
        "model": model_id,
        "stream": False,
        "messages": [
            {
                "role": "user",
                "content": "Summarize this request.",
            }
        ],
    }
    if reasoning is not None:
        payload["reasoning"] = reasoning
    return payload


@pytest.fixture
def flask_app(monkeypatch, tmp_path):
    monkeypatch.setenv("PNT_GATEWAY_HOST", "http://pinata.local")
    monkeypatch.setenv("PNT_JWT", "pinata-jwt")
    monkeypatch.setenv("OPENAI_API_KEY", "openai-test")
    monkeypatch.setenv("XAI_API_KEY", "xai-test")
    monkeypatch.setenv("CLAUDE_API_KEY", "claude-test")
    monkeypatch.setenv("GOOGLE_API_KEY", "google-test")
    monkeypatch.setenv("PLAN_MAX_USD_SPENT_FREE", "1")
    monkeypatch.setenv("PLAN_MAX_USD_SPENT_BASIC", "10")
    monkeypatch.setenv("PLAN_MAX_USD_SPENT_PRO", "100")
    monkeypatch.setenv("WALLET_HASH_SALT", "wallet-salt")
    monkeypatch.setenv("PII_APPROVAL_HMAC_SECRET", "pii-secret")
    monkeypatch.setenv("PII_DRAFT_DB_PATH", str(tmp_path / "pii-drafts.sqlite3"))
    monkeypatch.setenv("API_KEY_INDEX_PEPPER", "pepper")
    monkeypatch.setenv("PII_IMAGE_REDACTION", "0")

    monkeypatch.setattr(app_module, "check_picture_models", lambda: None)
    monkeypatch.setattr(app_module, "setup_pinata", lambda: None)
    monkeypatch.setattr(app_module, "detect_spacy_model_name", lambda: "en_core_web_sm")
    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda user_id, expected_action=None, parsed_body=None: (user_id, None),
    )
    monkeypatch.setattr(
        app_module,
        "get_chat",
        lambda user_id, chat_id: ({"messages": [], "pii_parameters": {}}, None),
    )
    monkeypatch.setattr(
        app_module,
        "get_user",
        lambda user_id: (
            {
                "tier": "basic",
                "usd_spent_in_period": 0.0,
                "period_begin_time": app_module.now(),
            },
            None,
        ),
    )
    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        lambda user_id: {"has_subscription": True},
    )
    monkeypatch.setattr(app_module, "save_chat", lambda *args, **kwargs: None)
    monkeypatch.setattr(app_module, "save_user", lambda *args, **kwargs: None)
    monkeypatch.setattr(app_module, "save_prompt_job", lambda *args, **kwargs: None)
    monkeypatch.setattr(app_module, "calculate_price_for_text", lambda *args, **kwargs: 0.0)
    monkeypatch.setattr(app_module, "count_tokens", lambda text, model_id: max(1, len(str(text).split())))
    monkeypatch.setattr(app_module, "apply_api_balance_delta", lambda **kwargs: {"id": "balance_evt"})
    monkeypatch.setitem(app_module.plans["free"], "max_usd_spent", 1)
    monkeypatch.setitem(app_module.plans["basic"], "max_usd_spent", 10)
    monkeypatch.setitem(app_module.plans["pro"], "max_usd_spent", 100)

    def fake_require_api_key(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            request.api_key_ctx = {"user_id": "api_user_123", "key_id": "key_123"}
            return fn(*args, **kwargs)

        return wrapper

    monkeypatch.setattr(app_module, "require_api_key", fake_require_api_key)
    app_module._pii_draft_reset_store_for_testing()

    app = app_module.create_app()
    app.config["TESTING"] = True
    return app


@pytest.fixture
def client(flask_app):
    return flask_app.test_client()


def test_private_pii_preview_normalizes_legacy_gpt54_pro(client):
    response = client.post("/pii/preview", json=_prompt_payload("gpt-5.4-pro"))

    assert response.status_code == 200
    data = response.get_json()
    assert data["preview"]["modelId"] == "gpt-6.2-sol"
    assert data["preview"]["reasoning"] == {"effort": "high"}

    draft = app_module._pii_draft_get_for_testing(data["draftId"])
    assert draft["model_id"] == "gpt-6.2-sol"
    assert draft["reasoning"] == {"effort": "high"}


def test_private_pii_preview_rejects_invalid_gpt_reasoning(client):
    response = client.post(
        "/pii/preview",
        json=_prompt_payload("gpt-6.2-sol", reasoning={"effort": "minimal"}),
    )

    assert response.status_code == 400
    data = response.get_json()
    assert data["code"] == "INVALID_REASONING"
    assert data["details"]["supportedEfforts"] == ["high", "low", "max", "medium", "none", "xhigh"]


def test_private_pii_preview_normalizes_legacy_opus46_and_rejects_unknown_model(client):
    legacy = client.post("/pii/preview", json=_prompt_payload("claude-opus-4-6"))
    assert legacy.status_code == 200
    assert legacy.get_json()["preview"]["modelId"] == "claude-opus-5-5"

    response = client.post("/pii/preview", json=_prompt_payload("removed-legacy-model"))

    assert response.status_code == 400
    data = response.get_json()
    assert data["code"] == "INVALID_PARAMETERS"
    assert data["details"]["modelId"] == "removed-legacy-model"


def test_private_prompt_accepts_web_search_for_anthropic_models(client, monkeypatch):
    captured = {}

    class _ImmediateFuture:
        def result(self):
            return None

    class _ImmediateExecutor:
        def submit(self, fn, *args, **kwargs):
            fn(*args, **kwargs)
            return _ImmediateFuture()

    def fake_stream_ai_response(
        content_for_model,
        model_id,
        context,
        tools,
        attachments,
        urls,
        request_id,
        reasoning=None,
        owner_user_id=None,
    ):
        captured["model_id"] = model_id
        captured["tools"] = tools
        return iter([["done"]])

    monkeypatch.setattr(app_module, "PROMPT_JOB_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "stream_ai_response", fake_stream_ai_response)

    payload = _prompt_payload("claude-opus-5-5")
    payload["tools"] = ["web_search"]

    response = client.post("/prompt", json=payload, buffered=True)

    assert response.status_code == 200
    response.get_data(as_text=True)
    assert captured["model_id"] == "claude-opus-5-5"
    assert captured["tools"] == [{"type": "web_search"}]


def test_private_prompt_logs_request_acceptance_and_invalid_reasoning(client, monkeypatch):
    logged_events = []

    class _ImmediateFuture:
        def result(self):
            return None

    class _ImmediateExecutor:
        def submit(self, fn, *args, **kwargs):
            fn(*args, **kwargs)
            return _ImmediateFuture()

    def fake_stream_ai_response(
        content_for_model,
        model_id,
        context,
        tools,
        attachments,
        urls,
        request_id,
        reasoning=None,
        owner_user_id=None,
    ):
        return iter([["done"]])

    monkeypatch.setattr(
        app_module,
        "runtime_log",
        lambda event, payload, level="INFO": logged_events.append(
            {"event": event, "payload": payload, "level": level}
        ),
    )
    monkeypatch.setattr(app_module, "PROMPT_JOB_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "stream_ai_response", fake_stream_ai_response)

    accepted = client.post(
        "/prompt",
        json=_prompt_payload("gpt-6.2-sol", reasoning={"effort": "medium"}),
        headers={"X-Request-Id": "req-accepted"},
        buffered=True,
    )

    assert accepted.status_code == 200
    acceptance_event = next(
        item for item in logged_events if item["event"] == "prompt.request.accepted"
    )
    assert acceptance_event["payload"]["request_id"] == "req-accepted"
    assert acceptance_event["payload"]["model_id"] == "gpt-6.2-sol"
    assert acceptance_event["payload"]["reasoning_effort"] == "medium"
    assert acceptance_event["payload"]["content_mode"] == "json"

    logged_events.clear()

    rejected = client.post(
        "/prompt",
        json=_prompt_payload("gpt-6.1-terra", reasoning={"effort": "minimal"}),
        headers={"X-Request-Id": "req-rejected"},
    )

    assert rejected.status_code == 400
    rejection_event = next(
        item for item in logged_events if item["event"] == "prompt.request.rejected"
    )
    assert rejection_event["level"] == "WARN"
    assert rejection_event["payload"]["request_id"] == "req-rejected"
    assert rejection_event["payload"]["model_id"] == "gpt-6.1-terra"
    assert rejection_event["payload"]["requested_reasoning_effort"] == "minimal"
    assert rejection_event["payload"]["supported_efforts"] == [
        "high",
        "low",
        "max",
        "medium",
        "none",
        "xhigh",
    ]


@pytest.mark.parametrize("model_id", ["gpt-6.3-astra", "gpt-6.2-sol", "claude-sonnet-5-6", "gemini-helium", "grok-4.7"])
@pytest.mark.parametrize("effort", ["low", "medium", "high"])
def test_private_prompt_forwards_reasoning_across_models(client, monkeypatch, model_id, effort):
    captured = {}

    class _ImmediateFuture:
        def result(self):
            return None

    class _ImmediateExecutor:
        def submit(self, fn, *args, **kwargs):
            fn(*args, **kwargs)
            return _ImmediateFuture()

    def fake_stream_ai_response(
        content_for_model,
        model_id,
        context,
        tools,
        attachments,
        urls,
        request_id,
        reasoning=None,
        owner_user_id=None,
    ):
        captured["model_id"] = model_id
        captured["reasoning"] = reasoning
        return iter([["done"]])

    monkeypatch.setattr(app_module, "PROMPT_JOB_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "stream_ai_response", fake_stream_ai_response)

    response = client.post(
        "/prompt",
        json=_prompt_payload(model_id, reasoning={"effort": effort}),
        buffered=True,
    )

    assert response.status_code == 200
    response.get_data(as_text=True)
    assert captured["model_id"] == model_id
    assert captured["reasoning"] == {"effort": effort}


@pytest.mark.parametrize("model_id", ["gpt-6.3-astra", "gpt-6.2-sol", "claude-sonnet-5-6", "gemini-helium", "grok-4.3"])
def test_private_prompt_treats_none_reasoning_as_no_reasoning(client, monkeypatch, model_id):
    captured = {}

    class _ImmediateFuture:
        def result(self):
            return None

    class _ImmediateExecutor:
        def submit(self, fn, *args, **kwargs):
            fn(*args, **kwargs)
            return _ImmediateFuture()

    def fake_stream_ai_response(
        content_for_model,
        model_id,
        context,
        tools,
        attachments,
        urls,
        request_id,
        reasoning=None,
        owner_user_id=None,
    ):
        captured["model_id"] = model_id
        captured["reasoning"] = reasoning
        return iter([["done"]])

    monkeypatch.setattr(app_module, "PROMPT_JOB_EXECUTOR", _ImmediateExecutor())
    monkeypatch.setattr(app_module, "stream_ai_response", fake_stream_ai_response)

    response = client.post(
        "/prompt",
        json=_prompt_payload(model_id, reasoning={"effort": "none"}),
        buffered=True,
    )

    assert response.status_code == 200
    response.get_data(as_text=True)
    assert captured["model_id"] == model_id
    assert captured["reasoning"] is None


def test_public_chat_completions_normalizes_legacy_gpt54_pro_and_validates_reasoning(
    client,
    monkeypatch,
):
    captured = {}

    def fake_stream_ai_response(
        content_for_model,
        model_id,
        context,
        tools,
        attachments,
        urls,
        request_id,
        reasoning=None,
        owner_user_id=None,
    ):
        captured["model_id"] = model_id
        captured["reasoning"] = reasoning
        return iter([["done"]])

    monkeypatch.setattr(app_module, "stream_ai_response", fake_stream_ai_response)

    response = client.post("/v1/chat/completions", json=_chat_completion_payload("gpt-5.4-pro"))

    assert response.status_code == 200
    data = response.get_json()
    assert data["model"] == "gpt-6.2-sol"
    assert captured["model_id"] == "gpt-6.2-sol"
    assert captured["reasoning"] == {"effort": "high"}

    response = client.post(
        "/v1/chat/completions",
        json=_chat_completion_payload("gpt-6.2-sol", reasoning={"effort": "medium"}),
    )

    assert response.status_code == 200
    data = response.get_json()
    assert data["model"] == "gpt-6.2-sol"
    assert captured["model_id"] == "gpt-6.2-sol"
    assert captured["reasoning"] == {"effort": "medium"}

    response = client.post(
        "/v1/chat/completions",
        json=_chat_completion_payload("gpt-6.2-sol", reasoning={"effort": "minimal"}),
    )

    assert response.status_code == 400
    data = response.get_json()
    assert data["error"]["code"] == "invalid_params"
