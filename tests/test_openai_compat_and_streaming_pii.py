from __future__ import annotations

from functools import wraps
import hashlib
import hmac
import json
import time

import pytest
from flask import request

import app as app_module
from utils import StreamingPiiRestorer


class _FakeRateLimiter:
    def check_rate_limit(self, **_kwargs):
        return True, {
            "rpm": {"limit": 60, "remaining": 59, "reset": 1},
            "tpm": {"limit": 100000, "remaining": 99999, "reset": 1},
        }


def _sign_mpp_headers(*, path: str, body: bytes, secret: str, challenge_id: str = "challenge_stream_pii"):
    ts_ms = str(int(time.time() * 1000))
    nonce = "nonce_stream_pii"
    payer_source = "did:pkh:eip155:1:0xabc123"
    payment_method = "tempo"
    body_sha256 = hashlib.sha256(body).hexdigest()
    canonical = "\n".join(
        [
            "POST",
            path,
            ts_ms,
            nonce,
            body_sha256,
            payer_source,
            payment_method,
            challenge_id,
        ]
    )
    signature = hmac.new(secret.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256).hexdigest()
    return {
        "Content-Type": "application/json",
        "X-Pryv-Mpp-Ts": ts_ms,
        "X-Pryv-Mpp-Nonce": nonce,
        "X-Pryv-Mpp-Body-Sha256": body_sha256,
        "X-Pryv-Mpp-Payer-Source": payer_source,
        "X-Pryv-Mpp-Payment-Method": payment_method,
        "X-Pryv-Mpp-Challenge-Id": challenge_id,
        "X-Pryv-Mpp-Signature": signature,
        "X-Request-Id": "req_stream_pii_123",
    }


def _fake_anonymize_prompt(prompt, entities=None):
    text = str(prompt)
    pii_parameters = {}
    clean = text
    if "ada@example.com" in clean:
        clean = clean.replace("ada@example.com", "<EMAIL_ADDRESS_1>")
        pii_parameters["<EMAIL_ADDRESS_1>"] = "ada@example.com"
    if "415-555-0199" in clean:
        clean = clean.replace("415-555-0199", "<PHONE_NUMBER_1>")
        pii_parameters["<PHONE_NUMBER_1>"] = "415-555-0199"
    return {"clean_prompt": clean, "pii_parameters": pii_parameters}


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("PRYV_WALLET_AUTH_STATE_DIR", str(tmp_path))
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
    monkeypatch.setenv("API_KEY_INDEX_PEPPER", "pepper")
    monkeypatch.setenv("MPP_INTERNAL_SHARED_SECRET", "mpp-internal-secret")
    monkeypatch.setenv("MPP_INTERNAL_MAX_SKEW_MS", "999999999999")
    monkeypatch.setenv("MPP_DEFAULT_RPM", "60")
    monkeypatch.setenv("MPP_DEFAULT_TPM", "100000")

    monkeypatch.setattr(app_module, "check_picture_models", lambda: None)
    monkeypatch.setattr(app_module, "setup_pinata", lambda: None)
    monkeypatch.setattr(app_module, "detect_spacy_model_name", lambda: "en_core_web_sm")
    monkeypatch.setattr(app_module, "build_rate_limiter", lambda: _FakeRateLimiter())
    monkeypatch.setattr(app_module, "anonymize_prompt", _fake_anonymize_prompt)
    monkeypatch.setattr(
        app_module,
        "apply_api_balance_delta",
        lambda **kwargs: ({"balance_microusd": 1_000_000}, {"id": "ledger_1", "amount_microusd": kwargs["delta_microusd"]}),
    )

    def fake_require_api_key(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            request.api_key_ctx = {
                "user_id": "api_user_1234567890",
                "key_id": "key_123",
                "rate_limit_rpm": 60,
                "rate_limit_tpm": 100_000,
            }
            return fn(*args, **kwargs)

        return wrapper

    monkeypatch.setattr(app_module, "require_api_key", fake_require_api_key)
    monkeypatch.setattr(app_module, "count_tokens", lambda text, _model_id: max(1, len(str(text).split())))
    monkeypatch.setattr(
        app_module,
        "calculate_price_for_text",
        lambda _text, _io_type, _model_id, **_: 0.000002,
    )

    app = app_module.create_app()
    app.config["TESTING"] = True
    return app.test_client()


def test_streaming_pii_restorer_handles_split_placeholders_and_html():
    restorer = StreamingPiiRestorer(
        {
            "<EMAIL_ADDRESS_1>": "ada@example.com",
            "<PHONE_NUMBER_1>": "415-555-0199",
        }
    )
    chunks = [
        "Note <div>ok</div> <",
        "EMAIL_ADD",
        "RESS_1> and <PHONE",
        "_NUMBER_1",
        "> end <non_pii",
    ]
    out = "".join(restorer.feed(chunk) for chunk in chunks) + restorer.flush()
    assert out == "Note <div>ok</div> ada@example.com and 415-555-0199 end <non_pii"

    passthrough = StreamingPiiRestorer({})
    assert passthrough.feed("raw <EMAIL_ADDRESS_1>") == "raw <EMAIL_ADDRESS_1>"
    assert passthrough.flush() == ""


def test_v1_chat_completions_supports_top_level_reasoning_effort_and_usage(client, monkeypatch):
    captured = {}

    def fake_stream(
        content_for_model,
        model_id,
        context2,
        normalized_tools,
        attachment_ids,
        urls,
        request_id,
        reasoning=None,
        **_kwargs,
    ):
        captured["reasoning"] = reasoning
        return iter([["Reach", "<EMAIL_ADDRESS_1>"], ["today"]])

    monkeypatch.setattr(app_module, "stream_ai_response", fake_stream)

    resp = client.post(
        "/v1/chat/completions",
        headers={"X-Request-Id": "req_nonstream_1"},
        json={
            "model": "gpt-6.2-sol",
            "reasoning_effort": "high",
            "messages": [{"role": "user", "content": "Email ada@example.com"}],
        },
    )
    assert resp.status_code == 200
    assert resp.headers.get("Cache-Control") == "no-store"
    assert resp.headers.get("X-Request-Id") == "req_nonstream_1"
    data = resp.get_json()
    assert captured["reasoning"] == {"effort": "high"}
    assert data["choices"][0]["message"]["content"] == "Reach ada@example.com today"
    assert isinstance(data["usage"]["prompt_tokens"], int) and data["usage"]["prompt_tokens"] >= 1
    assert isinstance(data["usage"]["completion_tokens"], int) and data["usage"]["completion_tokens"] >= 1
    assert data["usage"]["total_tokens"] == data["usage"]["prompt_tokens"] + data["usage"]["completion_tokens"]

    bad_resp = client.post(
        "/v1/chat/completions",
        json={
            "model": "gpt-6.2-sol",
            "reasoning_effort": "invalid-tier",
            "messages": [{"role": "user", "content": "Hi"}],
        },
    )
    assert bad_resp.status_code == 400


def test_v1_chat_completions_stream_restores_split_pii_and_emits_usage_chunk(client, monkeypatch):
    monkeypatch.setattr(
        app_module,
        "stream_ai_response",
        lambda *_args, **_kwargs: iter([["Contact", "<EMAIL_"], ["ADDRESS_1>"], ["now"]]),
    )

    resp = client.post(
        "/v1/chat/completions",
        headers={"X-Request-Id": "req_stream_usage_1"},
        json={
            "model": "gpt-6.2-sol",
            "stream": True,
            "stream_options": {"include_usage": True},
            "messages": [{"role": "user", "content": "Write back to ada@example.com"}],
        },
        buffered=True,
    )
    assert resp.status_code == 200
    assert resp.headers.get("X-Request-Id") == "req_stream_usage_1"
    assert "no-store" in (resp.headers.get("Cache-Control") or "")

    raw_events = [
        line.removeprefix("data: ").strip()
        for line in resp.get_data(as_text=True).splitlines()
        if line.startswith("data: ")
    ]
    assert raw_events[-1] == "[DONE]"
    payloads = [json.loads(ev) for ev in raw_events[:-1]]
    content_text = "".join(
        chunk["choices"][0]["delta"].get("content", "")
        for chunk in payloads
        if chunk.get("choices")
    )
    assert "<EMAIL_" not in content_text
    assert "<EMAIL_ADDRESS_1>" not in content_text
    assert "ada@example.com" in content_text
    usage_chunks = [c for c in payloads if c.get("choices") == [] and isinstance(c.get("usage"), dict)]
    assert len(usage_chunks) == 1
    assert usage_chunks[0]["usage"]["total_tokens"] == (
        usage_chunks[0]["usage"]["prompt_tokens"] + usage_chunks[0]["usage"]["completion_tokens"]
    )


def test_internal_mpp_chat_restores_split_pii_placeholders(client, monkeypatch):
    monkeypatch.setattr(
        app_module,
        "_submit_direct_paid_usage_event_async",
        lambda _app_ref, **_kwargs: None,
    )
    monkeypatch.setattr(
        app_module,
        "stream_ai_response",
        lambda *_args, **_kwargs: iter([["Call", "<PHONE_"], ["NUMBER_1>"], ["soon"]]),
    )

    body = json.dumps(
        {
            "model": "gpt-6.2-sol",
            "stream": True,
            "messages": [{"role": "user", "content": "Call 415-555-0199"}],
        }
    ).encode("utf-8")
    headers = _sign_mpp_headers(
        path="/internal/mpp/chat",
        body=body,
        secret="mpp-internal-secret",
    )
    resp = client.post("/internal/mpp/chat", data=body, headers=headers, buffered=True)
    assert resp.status_code == 200
    events = [json.loads(line) for line in resp.get_data(as_text=True).splitlines() if line.strip()]
    delta_text = "".join(ev["text"] for ev in events if ev.get("type") == "delta")
    assert "<PHONE_" not in delta_text
    assert "<PHONE_NUMBER_1>" not in delta_text
    assert "Call 415-555-0199 soon" in delta_text
    assert events[-1]["type"] == "done"
