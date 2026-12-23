from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

import app as app_module


class _FakeRateLimiter:
    def check_rate_limit(self, **_kwargs):
        return True, {
            "rpm": {"limit": 60, "remaining": 59, "reset": 1},
            "tpm": {"limit": 100000, "remaining": 99999, "reset": 1},
        }


def _sign_headers(
    *,
    path: str,
    body: bytes,
    secret: str,
    method: str = "POST",
    payer_source: str = "did:pkh:eip155:1:0xabc123",
    payment_method: str = "tempo",
    challenge_id: str = "challenge_123",
    nonce: str = "nonce_123",
    ts_ms: str | None = None,
):
    if ts_ms is None:
        ts_ms = str(int(time.time() * 1000))
    body_sha256 = hashlib.sha256(body).hexdigest()
    canonical = "\n".join(
        [
            method.upper(),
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
        "X-Request-Id": "req_test_123",
    }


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
    monkeypatch.setenv("API_KEY_INDEX_PEPPER", "pepper")
    monkeypatch.setenv("MPP_INTERNAL_SHARED_SECRET", "mpp-internal-secret")
    monkeypatch.setenv("MPP_INTERNAL_MAX_SKEW_MS", "999999999999")
    monkeypatch.setenv("MPP_DEFAULT_RPM", "60")
    monkeypatch.setenv("MPP_DEFAULT_TPM", "100000")

    monkeypatch.setattr(app_module, "check_picture_models", lambda: None)
    monkeypatch.setattr(app_module, "setup_pinata", lambda: None)
    monkeypatch.setattr(app_module, "detect_spacy_model_name", lambda: "en_core_web_sm")
    monkeypatch.setattr(app_module, "build_rate_limiter", lambda: _FakeRateLimiter())
    monkeypatch.setattr(
        app_module,
        "anonymize_prompt",
        lambda prompt, entities=None: {"clean_prompt": prompt, "pii_parameters": {}},
    )
    monkeypatch.setenv("PRYV_WALLET_AUTH_STATE_DIR", str(tmp_path))

    app = app_module.create_app()
    app.config["TESTING"] = True
    return app


@pytest.fixture
def client(flask_app):
    return flask_app.test_client()


def test_internal_mpp_preview_rejects_missing_hmac(client):
    response = client.post("/internal/mpp/preview", json={})
    assert response.status_code == 401
    assert response.get_json()["error"] == "Missing MPP auth headers"


def test_internal_mpp_issue_key_seeds_balance_and_returns_key(client, monkeypatch):
    saved_records = []

    def fake_apply_api_balance_delta(**kwargs):
        assert kwargs["reason"] == "purchase"
        assert kwargs["payment_method"] == "tempo"
        assert "0xabc123" not in str(kwargs)  # the account id stands for the wallet
        return (
            {
                "user_id": kwargs["user_id"],
                "balance_microusd": kwargs["delta_microusd"],
                "created_at": 1760000000000,
                "updated_at": 1760000000000,
            },
            {"id": "ledger_1"},
        )

    monkeypatch.setattr(app_module, "apply_api_balance_delta", fake_apply_api_balance_delta)
    monkeypatch.setattr(app_module, "save_api_key", lambda record, old_file_id=None: saved_records.append(record))

    payload = {
        "usdAmount": 3.25,
        "name": "MPP Key",
        "rate_limit_rpm": 77,
        "rate_limit_tpm": 12345,
        "daily_spend_limit_usd": 9.5,
    }
    body = json.dumps(payload).encode("utf-8")
    headers = _sign_headers(
        path="/internal/mpp/issue-key",
        body=body,
        secret="mpp-internal-secret",
    )

    response = client.post("/internal/mpp/issue-key", data=body, headers=headers)
    assert response.status_code == 200
    data = response.get_json()
    assert data["api_key"].startswith("pryv_")
    assert data["balanceMicrousd"] == 3_250_000
    assert saved_records[0]["name"] == "MPP Key"
    assert saved_records[0]["rate_limit_rpm"] == 77
    assert saved_records[0]["rate_limit_tpm"] == 12345
    assert "0xabc123" not in json.dumps(saved_records)


def test_internal_mpp_preview_logs_direct_paid_usage_without_prepaid_debit(client, monkeypatch):
    usage_calls = []

    def fake_append_direct_paid_usage_event(**kwargs):
        usage_calls.append(kwargs)
        return {"id": "usage_1"}

    monkeypatch.setattr(app_module, "append_direct_paid_usage_event", fake_append_direct_paid_usage_event)
    monkeypatch.setattr(
        app_module,
        "apply_api_balance_delta",
        lambda **kwargs: pytest.fail("preview should not use prepaid balance"),
    )

    model_id = next(iter(app_module.models.keys()))
    payload = {
        "model": model_id,
        "messages": [{"role": "user", "content": "hello world"}],
    }
    body = json.dumps(payload).encode("utf-8")
    headers = _sign_headers(
        path="/internal/mpp/preview",
        body=body,
        secret="mpp-internal-secret",
    )

    response = client.post("/internal/mpp/preview", data=body, headers=headers)
    assert response.status_code == 200
    data = response.get_json()
    assert data["preview"]["modelId"] == model_id
    assert usage_calls[0]["amount_microusd"] == 50_000
    assert usage_calls[0]["payment_method"] == "tempo"
    assert usage_calls[0]["kind"] == "preview"


def test_internal_mpp_preview_applies_text_redaction_when_enabled(client, monkeypatch):
    calls = []

    def fake_anonymize_prompt(prompt, entities=None):
        calls.append((prompt, entities))
        return {
            "clean_prompt": "Email me at <EMAIL_ADDRESS_1>",
            "pii_parameters": {"<EMAIL_ADDRESS_1>": "test@example.com"},
        }

    monkeypatch.setattr(app_module, "anonymize_prompt", fake_anonymize_prompt)
    monkeypatch.setattr(
        app_module,
        "append_direct_paid_usage_event",
        lambda **kwargs: {"id": "usage_preview_redacted"},
    )

    model_id = next(iter(app_module.models.keys()))
    payload = {
        "model": model_id,
        "messages": [{"role": "user", "content": "Email me at test@example.com"}],
        "piiEntities": ["EMAIL_ADDRESS"],
        "skipPiiRedaction": False,
    }
    body = json.dumps(payload).encode("utf-8")
    headers = _sign_headers(
        path="/internal/mpp/preview",
        body=body,
        secret="mpp-internal-secret",
        challenge_id="challenge_preview_redacted",
    )

    response = client.post("/internal/mpp/preview", data=body, headers=headers)
    assert response.status_code == 200
    data = response.get_json()
    assert data["preview"]["cleanPrompt"] == "Email me at <EMAIL_ADDRESS_1>"
    assert data["piiParameters"] == {"<EMAIL_ADDRESS_1>": "test@example.com"}
    assert calls == [("Email me at test@example.com", ["EMAIL_ADDRESS"])]


def test_v1_chat_capabilities_expose_all_supported_fields_and_entities(client):
    response = client.get("/v1/chat/completions/capabilities")
    assert response.status_code == 200
    data = response.get_json()

    assert data["route"] == "/v1/chat/completions"
    assert "tools" in data["requestFieldNames"]
    assert "urls" in data["requestFieldNames"]
    assert "pdfs" in data["requestFieldNames"]
    assert "skipPiiRedaction" not in data["requestFieldNames"]
    assert "noPiiRedaction" not in data["requestFieldNames"]
    assert "piiEntities" in data["requestFieldNames"]
    assert "piiConfig" in data["requestFieldNames"]
    assert "skipPiiRedaction" not in data["aliases"]
    assert "EMAIL_ADDRESS" in data["pii"]["defaultEntityTypes"]
    assert "US_SSN" in data["pii"]["defaultEntityTypes"]
    assert "AU_ABN" in data["pii"]["additionalSupportedEntityTypes"]
    assert "FI_PERSONAL_IDENTITY_CODE" in data["pii"]["allSupportedEntityTypes"]


def test_internal_mpp_chat_streams_ndjson_events(client, monkeypatch):
    usage_calls = []
    monkeypatch.setattr(app_module, "count_tokens", lambda text, model_id: max(1, len(text.split())))
    monkeypatch.setattr(
        app_module,
        "calculate_price_for_text",
        lambda text, io_type, model_id, **_: 0.000002 if io_type == "output" else 0.000001,
    )
    monkeypatch.setattr(
        app_module,
        "stream_ai_response",
        lambda *args, **kwargs: iter([["hello"], ["world"]]),
    )
    monkeypatch.setattr(
        app_module,
        "append_direct_paid_usage_event",
        lambda **kwargs: usage_calls.append(kwargs) or {"id": "usage_2"},
    )

    model_id = next(iter(app_module.models.keys()))
    payload = {
        "model": model_id,
        "stream": True,
        "messages": [{"role": "user", "content": "chat request"}],
    }
    body = json.dumps(payload).encode("utf-8")
    headers = _sign_headers(
        path="/internal/mpp/chat",
        body=body,
        secret="mpp-internal-secret",
        challenge_id="challenge_chat",
    )

    response = client.post("/internal/mpp/chat", data=body, headers=headers, buffered=True)
    assert response.status_code == 200
    assert response.mimetype == "application/x-ndjson"
    lines = [json.loads(line) for line in response.get_data(as_text=True).splitlines() if line.strip()]
    assert lines[0]["type"] == "input_charge"
    assert lines[0]["prompt_tokens"] >= 1
    assert lines[1]["type"] == "delta"
    assert lines[1]["text"].strip() == "hello"
    assert lines[2]["type"] == "delta"
    assert lines[2]["text"].strip() == "world"
    assert lines[-1]["type"] == "done"
    assert usage_calls[0]["amount_microusd"] == 5
    assert usage_calls[0]["completion_tokens"] >= 2


def test_internal_mpp_chat_accepts_regular_v1_option_surface(client, monkeypatch):
    captured = {}

    monkeypatch.setattr(app_module, "count_tokens", lambda text, model_id: max(1, len(text.split())))
    monkeypatch.setattr(
        app_module,
        "calculate_price_for_text",
        lambda text, io_type, model_id, **_: 0.000002 if io_type == "output" else 0.000001,
    )

    def fake_stream_ai_response(
        content_for_model,
        model_id,
        context2,
        normalized_tools,
        attachment_ids,
        urls,
        request_id,
        reasoning=None,
    ):
        captured["content_for_model"] = content_for_model
        captured["model_id"] = model_id
        captured["context"] = context2
        captured["normalized_tools"] = normalized_tools
        captured["attachment_ids"] = attachment_ids
        captured["urls"] = urls
        captured["request_id"] = request_id
        captured["reasoning"] = reasoning
        return iter([["done"]])

    monkeypatch.setattr(
        app_module,
        "stream_ai_response",
        fake_stream_ai_response,
    )
    monkeypatch.setattr(
        app_module,
        "append_direct_paid_usage_event",
        lambda **kwargs: {"id": "usage_full_surface"},
    )

    model_id = next(iter(app_module.models.keys()))
    payload = {
        "model": model_id,
        "stream": True,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Please review this."},
                ],
            }
        ],
        "tools": ["web_search"],
        "urls": ["https://example.com/menu"],
        "piiEntities": ["EMAIL_ADDRESS", "US_SSN", "AU_ABN"],
        "piiConfig": {"image": {"scoreThreshold": 0.4}, "pdf": {"maxPages": 2}},
    }
    body = json.dumps(payload).encode("utf-8")
    headers = _sign_headers(
        path="/internal/mpp/chat",
        body=body,
        secret="mpp-internal-secret",
        challenge_id="challenge_chat_surface",
    )

    response = client.post("/internal/mpp/chat", data=body, headers=headers, buffered=True)
    assert response.status_code == 200
    assert captured["model_id"] == model_id
    assert captured["content_for_model"] == "Please review this."
    assert captured["normalized_tools"] == [{"type": "web_search"}]
    assert captured["urls"] == ["https://example.com/menu"]
    lines = [json.loads(line) for line in response.get_data(as_text=True).splitlines() if line.strip()]
    assert lines[0]["type"] == "input_charge"
    assert lines[1]["type"] == "delta"
    assert lines[-1]["type"] == "done"


def test_internal_mpp_chat_applies_text_redaction_when_enabled(client, monkeypatch):
    captured = {}
    calls = []

    monkeypatch.setattr(app_module, "count_tokens", lambda text, model_id: max(1, len(text.split())))
    monkeypatch.setattr(
        app_module,
        "calculate_price_for_text",
        lambda text, io_type, model_id, **_: 0.000002 if io_type == "output" else 0.000001,
    )

    def fake_anonymize_prompt(prompt, entities=None):
        calls.append((prompt, entities))
        return {
            "clean_prompt": "Email me at <EMAIL_ADDRESS_1>",
            "pii_parameters": {"<EMAIL_ADDRESS_1>": "test@example.com"},
        }

    def fake_stream_ai_response(
        content_for_model,
        model_id,
        context2,
        normalized_tools,
        attachment_ids,
        urls,
        request_id,
        reasoning=None,
    ):
        captured["content_for_model"] = content_for_model
        captured["reasoning"] = reasoning
        return iter([["done"]])

    monkeypatch.setattr(app_module, "anonymize_prompt", fake_anonymize_prompt)
    monkeypatch.setattr(app_module, "stream_ai_response", fake_stream_ai_response)
    monkeypatch.setattr(
        app_module,
        "append_direct_paid_usage_event",
        lambda **kwargs: {"id": "usage_redacted_chat"},
    )

    model_id = next(iter(app_module.models.keys()))
    payload = {
        "model": model_id,
        "stream": True,
        "messages": [{"role": "user", "content": "Email me at test@example.com"}],
        "piiEntities": ["EMAIL_ADDRESS"],
        "skipPiiRedaction": False,
    }
    body = json.dumps(payload).encode("utf-8")
    headers = _sign_headers(
        path="/internal/mpp/chat",
        body=body,
        secret="mpp-internal-secret",
        challenge_id="challenge_chat_redacted",
    )

    response = client.post("/internal/mpp/chat", data=body, headers=headers, buffered=True)
    assert response.status_code == 200
    assert captured["content_for_model"] == "Email me at <EMAIL_ADDRESS_1>"
    assert calls == [("Email me at test@example.com", ["EMAIL_ADDRESS"])]
    lines = [json.loads(line) for line in response.get_data(as_text=True).splitlines() if line.strip()]
    assert lines[0]["type"] == "input_charge"
    assert lines[-1]["type"] == "done"


def test_internal_mpp_chat_rejects_text_redaction_bypass(client, monkeypatch):
    captured = {}
    calls = []

    monkeypatch.setattr(app_module, "count_tokens", lambda text, model_id: max(1, len(text.split())))
    monkeypatch.setattr(
        app_module,
        "calculate_price_for_text",
        lambda text, io_type, model_id, **_: 0.000002 if io_type == "output" else 0.000001,
    )

    def fake_anonymize_prompt(prompt, entities=None):
        calls.append((prompt, entities))
        raise AssertionError("text redaction should be skipped")

    def fake_stream_ai_response(
        content_for_model,
        model_id,
        context2,
        normalized_tools,
        attachment_ids,
        urls,
        request_id,
        reasoning=None,
    ):
        captured["content_for_model"] = content_for_model
        captured["reasoning"] = reasoning
        return iter([["done"]])

    monkeypatch.setattr(app_module, "anonymize_prompt", fake_anonymize_prompt)
    monkeypatch.setattr(app_module, "stream_ai_response", fake_stream_ai_response)
    monkeypatch.setattr(
        app_module,
        "append_direct_paid_usage_event",
        lambda **kwargs: {"id": "usage_unredacted_chat"},
    )

    model_id = next(iter(app_module.models.keys()))
    payload = {
        "model": model_id,
        "stream": True,
        "messages": [{"role": "user", "content": "Email me at test@example.com"}],
        "skipPiiRedaction": True,
    }
    body = json.dumps(payload).encode("utf-8")
    headers = _sign_headers(
        path="/internal/mpp/chat",
        body=body,
        secret="mpp-internal-secret",
        challenge_id="challenge_chat_unredacted",
    )

    response = client.post("/internal/mpp/chat", data=body, headers=headers, buffered=True)
    assert response.status_code == 400
    assert captured == {}
    assert calls == []
    assert response.get_json()["error"]["code"] == "pii_redaction_bypass_unsupported"


def test_internal_mpp_nonce_replay_is_rejected(client, monkeypatch):
    monkeypatch.setattr(
        app_module,
        "append_direct_paid_usage_event",
        lambda **kwargs: {"id": "usage_replay"},
    )
    payload = {
        "model": next(iter(app_module.models.keys())),
        "messages": [{"role": "user", "content": "replay preview"}],
    }
    body = json.dumps(payload).encode("utf-8")
    headers = _sign_headers(
        path="/internal/mpp/preview",
        body=body,
        secret="mpp-internal-secret",
        nonce="replay_nonce",
        ts_ms=str(int(time.time() * 1000)),
    )

    first = client.post("/internal/mpp/preview", data=body, headers=headers)
    second = client.post("/internal/mpp/preview", data=body, headers=headers)

    assert first.status_code != 401
    assert second.status_code == 401
    assert second.get_json()["error"] == "Replayed MPP nonce"


def test_strict_preview_receipt_before_mpp_inference(client, monkeypatch):
    monkeypatch.setenv("PRYV_REQUIRE_PREVIEW", "true")
    calls = []
    monkeypatch.setattr(app_module, "append_direct_paid_usage_event", lambda **kwargs: {"id": "test"})
    monkeypatch.setattr(app_module, "stream_ai_response", lambda *args, **kw: calls.append(args) or iter([["ok"]]))
    monkeypatch.setattr(app_module, "count_tokens", lambda *args: 1)
    monkeypatch.setattr(app_module, "calculate_price_for_text", lambda *args, **_: 0.00001)
    payload = {"model": next(iter(app_module.models)), "messages": [{"role": "user", "content": "hello world"}]}

    def post(route, **fields):
        body = json.dumps({**payload, **fields}).encode()
        path = "/internal/mpp/" + route
        headers = _sign_headers(path=path, body=body, secret="mpp-internal-secret", challenge_id=app_module.generate_uuid(), nonce=app_module.generate_uuid())
        return client.post(path, data=body, headers=headers, buffered=True)

    receipt = post("preview").get_json()["preview"]["previewReceipt"]
    assert post("chat", stream=True).status_code == 409
    assert post("chat", stream=True, previewReceipt=receipt + "x").status_code == 409
    assert post("chat", stream=True, previewReceipt=receipt, messages=[
        {"role": "user", "content": "changed request"}]).status_code == 409
    assert not calls
    assert post("chat", stream=True, previewReceipt=receipt).status_code == 200
    assert len(calls) == 1
    monkeypatch.setenv("PRYV_REQUIRE_PREVIEW", "false")
    assert post("chat", stream=True, previewReceipt="").status_code == 409
    assert len(calls) == 1


def test_receipt_expires_and_is_bound_to_principal_and_surface(monkeypatch):
    monkeypatch.setenv("PII_APPROVAL_HMAC_SECRET", "test-secret")
    monkeypatch.setattr(app_module, "now", lambda: 100)
    scope = ["mcp", "user-a"]
    receipt = app_module._preview_receipt(scope, "digest")
    assert app_module._receipt_valid(receipt, scope, "digest")
    for other in [["mpp", "user-a"], ["mcp", "user-b"]]:
        assert not app_module._receipt_valid(receipt, other, "digest")
    monkeypatch.setattr(app_module, "now", lambda: 100 + app_module._PII_DRAFT_TTL_MS)
    assert not app_module._receipt_valid(receipt, scope, "digest")


def test_the_payment_reference_is_signed(client):
    body = b"{}"
    headers = _sign_headers(path="/internal/mpp/preview", body=body, secret="mpp-internal-secret")
    refused = client.post("/internal/mpp/preview", data=body, headers={**headers, "X-Pryv-Mpp-Payment-Reference": "forged"})
    assert (refused.status_code, refused.get_json()["error"]) == (401, "Invalid MPP signature")
    assert client.post("/internal/mpp/preview", data=body, headers=headers).status_code == 400  # past the check


@pytest.mark.skipif(shutil.which("node") is None, reason="runs the gateway's own code")
def test_the_gateway_signs_what_flask_checks(client):
    source = (Path(app_module.__file__).parent / "mpp-gateway/src/server.mjs").read_text()
    signer = re.search(r"^function buildInternalAuthHeaders\(.*?^}$", source, re.S | re.M).group()
    script = signer + """
        const crypto = require('node:crypto'), nowMs = Date.now, config = {internalSharedSecret: 'mpp-internal-secret'}
        const base = {method: 'POST', path: '/internal/mpp/preview', body: Buffer.from('{}'), payerSource: 'did:pkh:eip155:1:0xabc',
                      paymentMethod: 'tempo', challengeId: 'challenge-1', requestId: 'req-1'}
        console.log(JSON.stringify([undefined, 'channel-1'].map(paymentReference => buildInternalAuthHeaders({...base, paymentReference}))))
    """
    signed = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30, check=True).stdout)
    assert [headers.get("X-Pryv-Mpp-Payment-Reference") for headers in signed] == [None, "channel-1"]
    for headers in signed:
        assert client.post("/internal/mpp/preview", data=b"{}", headers=headers).status_code == 400  # past the check


def test_a_nonce_used_in_one_worker_process_is_refused_in_the_others(client):
    headers = _sign_headers(path="/internal/mpp/preview", body=b"{}", secret="mpp-internal-secret", nonce="shared-nonce-1")
    assert client.post("/internal/mpp/preview", data=b"{}", headers=headers).status_code == 400  # past the check
    another_worker = "import app; print([app._refuse_used_internal_nonce(s, 'shared-nonce-1') for s in ('MPP', 'MCP')])"
    run = subprocess.run([sys.executable, "-c", another_worker], capture_output=True, text=True, timeout=60,
                         cwd=Path(app_module.__file__).parent, env=dict(os.environ))
    assert run.stdout.strip() == "[({'error': 'Replayed MPP nonce'}, 401), None]", run.stderr


def test_an_unusable_nonce_store_refuses_the_request(client, monkeypatch, tmp_path):
    (tmp_path / "file").write_text("")
    monkeypatch.setenv("PRYV_WALLET_AUTH_STATE_DIR", str(tmp_path / "file" / "state"))
    headers = _sign_headers(path="/internal/mpp/preview", body=b"{}", secret="mpp-internal-secret")
    assert client.post("/internal/mpp/preview", data=b"{}", headers=headers).status_code == 503
