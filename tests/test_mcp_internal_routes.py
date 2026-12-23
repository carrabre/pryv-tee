from __future__ import annotations

import hashlib
import hmac
import json
import time
from types import SimpleNamespace

import httpx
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
    user_id: str,
    method: str = "POST",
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
            user_id,
        ]
    )
    signature = hmac.new(secret.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256).hexdigest()
    return {
        "Content-Type": "application/json",
        "X-Request-Id": "req_mcp_test_123",
        "X-Pryv-Mcp-Ts": ts_ms,
        "X-Pryv-Mcp-Nonce": nonce,
        "X-Pryv-Mcp-Body-Sha256": body_sha256,
        "X-Pryv-Mcp-User-Id": user_id,
        "X-Pryv-Mcp-Signature": signature,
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
    monkeypatch.setitem(app_module.plans["pro"], "max_usd_spent", 100)  # `plans` read the environment at import
    monkeypatch.setenv("WALLET_HASH_SALT", "wallet-salt")
    monkeypatch.setenv("PII_APPROVAL_HMAC_SECRET", "pii-secret")
    monkeypatch.setenv("API_KEY_INDEX_PEPPER", "pepper")
    monkeypatch.setenv("MCP_INTERNAL_SHARED_SECRET", "mcp-internal-secret")
    monkeypatch.setenv("MCP_INTERNAL_MAX_SKEW_MS", "999999999999")
    monkeypatch.setenv("MCP_DEFAULT_RPM", "60")
    monkeypatch.setenv("MCP_DEFAULT_TPM", "100000")

    monkeypatch.setattr(app_module, "check_picture_models", lambda: None)
    monkeypatch.setattr(app_module, "setup_pinata", lambda: None)
    monkeypatch.setattr(app_module, "detect_spacy_model_name", lambda: "en_core_web_sm")
    monkeypatch.setattr(app_module, "build_rate_limiter", lambda: _FakeRateLimiter())
    monkeypatch.setattr(
        app_module,
        "anonymize_prompt",
        lambda prompt, entities=None: {"clean_prompt": prompt, "pii_parameters": {}},
    )
    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        lambda user_id, allow_live_refresh=False: {
            "has_subscription": True,
            "status": "active",
            "subscription_id": "sub_123",
            "tier": "pro",
            "ui_state": "subscribed_pro",
            "provider": "stripe",
        },
    )
    monkeypatch.setenv("PRYV_WALLET_AUTH_STATE_DIR", str(tmp_path))

    app = app_module.create_app()
    app.config["TESTING"] = True
    return app


@pytest.fixture
def client(flask_app):
    return flask_app.test_client()


def test_internal_mcp_preview_rejects_missing_hmac(client):
    response = client.post("/internal/mcp/preview", json={})
    assert response.status_code == 401
    assert response.get_json()["error"] == "Missing MCP auth headers"


def test_internal_mcp_models_requires_active_subscription(client, monkeypatch):
    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        lambda user_id, allow_live_refresh=False: {
            "has_subscription": False,
            "status": None,
            "subscription_id": None,
            "tier": "free",
            "ui_state": "free",
            "provider": None,
        },
    )
    body = b""
    headers = _sign_headers(
        path="/internal/mcp/models",
        body=body,
        secret="mcp-internal-secret",
        user_id="a" * 64,
        method="GET",
    )

    response = client.get("/internal/mcp/models", headers=headers)
    assert response.status_code == 403
    assert response.get_json()["error"]["code"] == "subscription_required"


def test_internal_mcp_preview_applies_text_redaction(client, monkeypatch):
    calls = []

    def fake_anonymize_prompt(prompt, entities=None):
        calls.append((prompt, entities))
        return {
            "clean_prompt": "Email me at <EMAIL_ADDRESS_1>",
            "pii_parameters": {"<EMAIL_ADDRESS_1>": "test@example.com"},
        }

    monkeypatch.setattr(app_module, "anonymize_prompt", fake_anonymize_prompt)

    model_id = next(iter(app_module.models.keys()))
    payload = {
        "model": model_id,
        "messages": [{"role": "user", "content": "Email me at test@example.com"}],
        "piiEntities": ["EMAIL_ADDRESS"],
        "skipPiiRedaction": False,
    }
    body = json.dumps(payload).encode("utf-8")
    headers = _sign_headers(
        path="/internal/mcp/preview",
        body=body,
        secret="mcp-internal-secret",
        user_id="b" * 64,
    )

    response = client.post("/internal/mcp/preview", data=body, headers=headers)
    assert response.status_code == 200
    data = response.get_json()
    assert data["preview"]["cleanPrompt"] == "Email me at <EMAIL_ADDRESS_1>"
    assert data["piiParameters"] == {"<EMAIL_ADDRESS_1>": "test@example.com"}
    assert calls == [("Email me at test@example.com", ["EMAIL_ADDRESS"])]


def test_internal_mcp_agent_command_redacts_before_model_call(client, monkeypatch):
    calls = []
    captured = {}

    def fake_anonymize_prompt(prompt, entities=None):
        calls.append((prompt, entities))
        return {
            "clean_prompt": prompt.replace("test@example.com", "<EMAIL_ADDRESS_1>"),
            "pii_parameters": {"<EMAIL_ADDRESS_1>": "test@example.com"},
        }

    def fake_stream_ai_response(content_for_model, *_args, **_kwargs):
        captured["content_for_model"] = content_for_model
        return iter([
            ['{"summary":"added code","files":[{"path":"agent.ts","content":"email=<EMAIL_ADDRESS_1>"}]}']
        ])

    monkeypatch.setattr(app_module, "anonymize_prompt", fake_anonymize_prompt)
    monkeypatch.setattr(app_module, "stream_ai_response", fake_stream_ai_response)

    model_id = next(iter(app_module.models.keys()))
    payload = {
        "model": model_id,
        "command": "write_code",
        "instruction": "Write code that sends status email to test@example.com",
        "files": [
            {
                "path": "agent.ts",
                "content": "const owner = 'test@example.com';",
            }
        ],
        "piiEntities": ["EMAIL_ADDRESS"],
    }
    body = json.dumps(payload).encode("utf-8")
    headers = _sign_headers(
        path="/internal/mcp/agent-command",
        body=body,
        secret="mcp-internal-secret",
        user_id="e" * 64,
    )

    response = client.post("/internal/mcp/agent-command", data=body, headers=headers)

    assert response.status_code == 200
    data = response.get_json()
    assert data["kind"] == "agent_command"
    assert data["command"] == "write_code"
    assert data["piiParameters"] == {"<EMAIL_ADDRESS_1>": "test@example.com"}
    assert data["structured"]["files"][0]["content"] == "email=<EMAIL_ADDRESS_1>"
    assert "<EMAIL_ADDRESS_1>" in captured["content_for_model"]
    assert "test@example.com" not in captured["content_for_model"]
    assert calls == [
        (
            "You are running a private Pryv server-side coding-agent command.\n\n"
            "Command: write_code\n\n"
            "Repository: unspecified\n\n"
            "Branch: unspecified\n\n"
            "Instruction:\nWrite code that sends status email to test@example.com\n\n"
            "Files:\n### agent.ts\n```\nconst owner = 'test@example.com';\n```\n\n"
            "Return JSON with these keys when possible: summary, commands, files, patches, tests, risks. "
            "For code-writing requests, put complete file contents in files[] or unified diffs in patches[]. "
            "Keep PII placeholders exactly as provided; never invent replacement values.",
            ["EMAIL_ADDRESS"],
        )
    ]


def test_internal_mcp_agent_command_cannot_bypass_redaction_by_default(client, monkeypatch):
    calls = []
    captured = {}

    def fake_anonymize_prompt(prompt, entities=None):
        calls.append((prompt, entities))
        return {
            "clean_prompt": prompt.replace("secret@example.com", "<EMAIL_ADDRESS_1>"),
            "pii_parameters": {"<EMAIL_ADDRESS_1>": "secret@example.com"},
        }

    def fake_stream_ai_response(content_for_model, *_args, **_kwargs):
        captured["content_for_model"] = content_for_model
        return iter([['{"summary":"ok"}']])

    monkeypatch.setattr(app_module, "anonymize_prompt", fake_anonymize_prompt)
    monkeypatch.setattr(app_module, "stream_ai_response", fake_stream_ai_response)
    model_id = next(iter(app_module.models.keys()))
    payload = {
        "model": model_id,
        "command": "write_code",
        "instruction": "Use secret@example.com as the owner email",
        "skipPiiRedaction": True,
        "piiEntities": ["EMAIL_ADDRESS"],
    }
    body = json.dumps(payload).encode("utf-8")
    headers = _sign_headers(
        path="/internal/mcp/agent-command",
        body=body,
        secret="mcp-internal-secret",
        user_id="f" * 64,
    )

    response = client.post("/internal/mcp/agent-command", data=body, headers=headers)

    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "pii_redaction_bypass_unsupported"
    assert captured == {}
    assert calls == []


def test_internal_mcp_agent_command_requires_configured_proxy_when_policy_requires_it(client, monkeypatch):
    called = False

    def fake_stream_ai_response(*_args, **_kwargs):
        nonlocal called
        called = True
        return iter([["should not run"]])

    monkeypatch.setattr(app_module, "stream_ai_response", fake_stream_ai_response)
    monkeypatch.setenv("MODEL_PROXY_REQUIRED", "1")
    monkeypatch.setenv("NITRO_ENCLAVE_MODE", "0")
    monkeypatch.setenv("HTTP_PROXY", "")
    monkeypatch.setenv("HTTPS_PROXY", "")
    monkeypatch.setenv("http_proxy", "")
    monkeypatch.setenv("https_proxy", "")

    model_id = next(iter(app_module.models.keys()))
    payload = {
        "model": model_id,
        "command": "write_code",
        "instruction": "Add a health check",
    }
    body = json.dumps(payload).encode("utf-8")
    headers = _sign_headers(
        path="/internal/mcp/agent-command",
        body=body,
        secret="mcp-internal-secret",
        user_id="g" * 64,
    )

    response = client.post("/internal/mcp/agent-command", data=body, headers=headers)

    assert response.status_code == 503
    data = response.get_json()
    assert data["error"]["code"] == "model_proxy_required"
    assert data["proxy"]["required"] is True
    assert data["proxy"]["configured"] is False
    assert called is False


def test_internal_mcp_chat_requires_configured_proxy_when_policy_requires_it(client, monkeypatch):
    called = False

    def fake_stream_ai_response(*_args, **_kwargs):
        nonlocal called
        called = True
        return iter([["should not run"]])

    monkeypatch.setattr(app_module, "stream_ai_response", fake_stream_ai_response)
    monkeypatch.setenv("MODEL_PROXY_REQUIRED", "1")
    monkeypatch.setenv("NITRO_ENCLAVE_MODE", "0")
    monkeypatch.setenv("HTTP_PROXY", "")
    monkeypatch.setenv("HTTPS_PROXY", "")
    monkeypatch.setenv("http_proxy", "")
    monkeypatch.setenv("https_proxy", "")

    model_id = next(iter(app_module.models.keys()))
    payload = {
        "model": model_id,
        "stream": False,
        "messages": [{"role": "user", "content": "hello there"}],
    }
    body = json.dumps(payload).encode("utf-8")
    headers = _sign_headers(
        path="/internal/mcp/chat",
        body=body,
        secret="mcp-internal-secret",
        user_id="h" * 64,
    )

    response = client.post("/internal/mcp/chat", data=body, headers=headers)

    assert response.status_code == 503
    data = response.get_json()
    assert data["error"]["code"] == "model_proxy_required"
    assert data["proxy"]["required"] is True
    assert data["proxy"]["configured"] is False
    assert called is False


def test_internal_mcp_chat_returns_final_structured_payload(client, monkeypatch):
    monkeypatch.setattr(
        app_module,
        "stream_ai_response",
        lambda *args, **kwargs: iter([["hello"], ["world"]]),
    )

    model_id = next(iter(app_module.models.keys()))
    payload = {
        "model": model_id,
        "stream": False,
        "messages": [{"role": "user", "content": "hello there"}],
    }
    body = json.dumps(payload).encode("utf-8")
    headers = _sign_headers(
        path="/internal/mcp/chat",
        body=body,
        secret="mcp-internal-secret",
        user_id="c" * 64,
    )

    response = client.post("/internal/mcp/chat", data=body, headers=headers)
    assert response.status_code == 200
    data = response.get_json()
    assert data["modelId"] == model_id
    assert data["message"]["role"] == "assistant"
    assert data["assistantText"] == "hello world"
    assert data["finishReason"] == "stop"


def test_internal_mcp_account_status_supports_live_refresh(client, monkeypatch):
    seen = {}

    def fake_check_user_has_active_subscription(user_id, allow_live_refresh=False):
        seen["user_id"] = user_id
        seen["allow_live_refresh"] = allow_live_refresh
        return {
            "has_subscription": True,
            "status": "active",
            "subscription_id": "sub_live_123",
            "tier": "basic",
            "ui_state": "subscribed_basic",
            "provider": "apple",
        }

    monkeypatch.setattr(app_module, "check_user_has_active_subscription", fake_check_user_has_active_subscription)

    body = b""
    headers = _sign_headers(
        path="/internal/mcp/account-status?refresh=live",
        body=body,
        secret="mcp-internal-secret",
        user_id="d" * 64,
        method="GET",
    )
    response = client.get("/internal/mcp/account-status?refresh=live", headers=headers)

    assert response.status_code == 200
    assert response.get_json()["tier"] == "basic"
    assert seen == {
        "user_id": "d" * 64,
        "allow_live_refresh": True,
    }


def test_the_sidecar_signs_what_it_asks_for(client, monkeypatch):
    """The real client of pryv_mcp against the real check, with and without a query."""
    pytest.importorskip("mcp", reason="the MCP sidecar's dependency")
    from pryv_mcp.internal_client import InternalAPIClient

    asked = []
    monkeypatch.setattr(app_module, "check_user_has_active_subscription",
                        lambda _user_id, allow_live_refresh=False: asked.append(allow_live_refresh) or {"has_subscription": True})
    sidecar = InternalAPIClient(SimpleNamespace(parent_proxy_port=1, internal_shared_secret="mcp-internal-secret"))
    user_id = "a" * 64

    def signed(query):
        url = httpx.URL(f"{sidecar.base_url}/internal/mcp/account-status", params=query)
        return url.raw_path.decode(), sidecar._headers(method="GET", url=url, body=b"", user_id=user_id)

    for query in (None, {"refresh": "live"}):
        path, headers = signed(query)
        assert client.get(path, headers=headers).status_code == 200
    assert asked == [False, True]
    path, headers = signed(None)
    assert client.get(f"{path}?refresh=live", headers=headers).status_code == 401  # added by somebody else
