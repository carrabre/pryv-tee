from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import api_auth as api_auth_module
import apple_iap
import app as app_module
import encrypted_chat
import pinata as pinata_module
import utils as utils_module
import wallet_auth
from pryv_mcp.oauth_store import SQLiteOAuthStore


class _AllowRateLimiter:
    def check_rate_limit(self, **_kwargs):
        return True, {
            "rpm": {"limit": 60, "remaining": 59, "reset": 1},
            "tpm": {"limit": 100000, "remaining": 99999, "reset": 1},
        }


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("PNT_GATEWAY_HOST", "http://pinata.local")
    monkeypatch.setenv("PNT_JWT", "pinata-jwt")
    monkeypatch.setenv("OPENAI_API_KEY", "openai-test")
    monkeypatch.setenv("XAI_API_KEY", "xai-test")
    monkeypatch.setenv("CLAUDE_API_KEY", "claude-test")
    monkeypatch.setenv("GOOGLE_API_KEY", "google-test")
    monkeypatch.setenv("WALLET_HASH_SALT", "wallet-salt")
    monkeypatch.setenv("PII_APPROVAL_HMAC_SECRET", "pii-secret")
    monkeypatch.setenv("PII_DRAFT_DB_PATH", str(tmp_path / "pii-drafts.sqlite3"))
    monkeypatch.setenv("API_KEY_INDEX_PEPPER", "pepper")
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_123")

    monkeypatch.setattr(app_module, "check_picture_models", lambda: None)
    monkeypatch.setattr(app_module, "setup_pinata", lambda: None)
    monkeypatch.setattr(app_module, "detect_spacy_model_name", lambda: "en_core_web_sm")
    monkeypatch.setattr(app_module, "build_rate_limiter", lambda: _AllowRateLimiter())
    app_module._pii_draft_reset_store_for_testing()

    flask_app = app_module.create_app()
    flask_app.config["TESTING"] = True
    return flask_app.test_client()


def test_private_job_and_metadata_routes_require_auth_and_enforce_ownership(client, monkeypatch):
    for method, path, kwargs in (
        ("GET", "/jobs/job-sec-1?userId=owner-user-123", {}),
        ("GET", "/prompt/jobs/job-sec-1?userId=owner-user-123", {}),
        ("GET", "/jobs?requestId=req-sec-1&userId=owner-user-123", {}),
        ("GET", "/prompt/requests/req-sec-1?userId=owner-user-123", {}),
        ("GET", "/prompt/metadata?requestId=req-sec-1&userId=owner-user-123", {}),
    ):
        resp = client.open(path, method=method, **kwargs)
        assert resp.status_code == 401, (method, path, resp.status_code)

    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None, parsed_body=None: ("other-user-999", None),
    )
    monkeypatch.setattr(
        app_module,
        "get_prompt_job",
        lambda job_id: ({"jobId": job_id, "userId": "owner-user-123", "status": "completed"}, "job-file"),
    )
    monkeypatch.setattr(
        app_module,
        "get_prompt_job_by_request_id",
        lambda req_id: ({"jobId": "job-sec-1234567890", "requestId": req_id, "userId": "owner-user-123", "status": "completed"}, "job-file"),
    )

    monkeypatch.setattr(
        app_module,
        "get_gemini_metadata",
        lambda _req_id, include_owner=False: (
            {"groundingMetadata": {}, "_owner_user_id": "owner-user-123"}
            if include_owner
            else {"groundingMetadata": {}}
        ),
    )

    assert client.get("/jobs/job-sec-1234567890?userId=owner-user-123").status_code == 404
    assert client.get("/prompt/jobs/job-sec-1234567890?userId=owner-user-123").status_code == 404
    assert client.get("/prompt/requests/req-sec-1?userId=owner-user-123").status_code == 404
    assert client.get("/prompt/metadata?requestId=req-sec-1&userId=owner-user-123").status_code == 404


def test_pii_approve_requires_auth_and_never_leaks_expected_digest(client, monkeypatch):
    resp = client.post(
        "/pii/approve",
        json={"userId": "usr_" + ("a" * 32), "draftId": "draft_1", "clientDigest": "wrong"},
    )
    assert resp.status_code == 401

    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None, parsed_body=None: (expected_user_id, None),
    )
    monkeypatch.setattr(
        app_module,
        "_pii_draft_load",
        lambda draft_id, now_ms=None: (
            {
                "draft_id": draft_id,
                "user_id": "usr_" + ("a" * 32),
                "chat_id": "chat_1",
                "message_id": "msg_1",
                "draft_digest": "expected-secret-digest",
                "expires_at": app_module.now() + 60_000,
            },
            {"lookup_result": "hit"},
        ),
    )

    mismatch = client.post(
        "/pii/approve",
        json={"userId": "usr_" + ("a" * 32), "draftId": "draft_1", "clientDigest": "wrong"},
    )
    assert mismatch.status_code == 409
    body = mismatch.get_json()
    assert "expected" not in json.dumps(body)


def test_stripe_and_mobile_billing_routes_require_wallet_auth(client):
    wallet = "0x1111111111111111111111111111111111111111"
    for method, path, kwargs in (
        ("POST", "/stripe/create-checkout-session", {"json": {"userId": "usr_" + ("a" * 32), "tier": "basic"}}),
        ("POST", "/stripe/create-portal-session", {"json": {"userId": "usr_" + ("a" * 32)}}),
        ("GET", f"/api/mobile/subscription-status?walletAddress={wallet}", {}),
    ):
        resp = client.open(path, method=method, **kwargs)
        assert resp.status_code == 401, (method, path, resp.status_code)


def test_apple_iap_rejects_sandbox_when_disabled_and_rejects_cross_user_tx(client, monkeypatch):
    monkeypatch.setattr(apple_iap, "APPLE_IAP_ENABLED", True)
    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None, parsed_body=None: (expected_user_id, None),
    )
    monkeypatch.setattr(pinata_module, "get_user_subscription", lambda _uid: None)
    monkeypatch.setattr(pinata_module, "get_user_apple_app_account_token", lambda _uid: None)
    entitlement = SimpleNamespace(
        original_transaction_id="orig_tx_999",
        environment="Sandbox",
        status="active",
        tier="basic",
        current_period_end_ms=app_module.now() + 86_400_000,
        product_id="com.pryv.basic",
        bundle_id="com.pryv.app",
    )
    monkeypatch.setattr(
        apple_iap,
        "normalize_from_signed_transaction_with_diagnostics",
        lambda *_args, **_kwargs: (entitlement, {}),
    )
    monkeypatch.setattr(apple_iap, "fetch_latest_apple_entitlement", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(apple_iap, "select_best_entitlement", lambda e, _l: e)
    monkeypatch.setenv("APPLE_ALLOW_SANDBOX_VERIFY", "0")

    sandbox_resp = client.post(
        "/apple-iap/verify",
        json={"userId": "usr_" + ("a" * 32), "signedTransaction": "fake-jws"},
    )
    assert sandbox_resp.status_code == 409
    assert sandbox_resp.get_json()["code"] == "APPLE_SANDBOX_TRANSACTION_ON_PRODUCTION_BACKEND"

    monkeypatch.setenv("APPLE_ALLOW_SANDBOX_VERIFY", "1")
    monkeypatch.setattr(pinata_module, "find_user_id_by_original_transaction_id", lambda _tx: "usr_" + ("b" * 32))

    conflict_resp = client.post(
        "/apple-iap/verify",
        json={"userId": "usr_" + ("a" * 32), "signedTransaction": "fake-jws"},
    )
    assert conflict_resp.status_code == 409
    assert conflict_resp.get_json()["code"] == "APPLE_TRANSACTION_OWNED_BY_OTHER_USER"


def test_wallet_auth_rejects_duplicate_fields_and_does_not_burn_nonce_on_bad_sig(monkeypatch):
    ts = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
    dup_msg = f"Pryv TEE | action=prompt | action=admin | nonce=nonce-dup-1 | ts={ts}"
    dup_res = wallet_auth.verify_wallet_auth_message(
        wallet_address="0x1111111111111111111111111111111111111111",
        message=dup_msg,
        signature="0xsig",
        expected_action="prompt",
    )
    assert dup_res.ok is False

    nonce = f"nonce-retry-{int(time.time() * 1000)}"
    msg = f"Pryv TEE | action=prompt | nonce={nonce} | ts={ts}"
    monkeypatch.setattr(wallet_auth, "verify_signature", lambda *_args, **_kwargs: False)
    bad = wallet_auth.verify_wallet_auth_message(
        wallet_address="0x1111111111111111111111111111111111111111",
        message=msg,
        signature="0xbad",
        expected_action="prompt",
    )
    assert bad.ok is False

    monkeypatch.setattr(wallet_auth, "verify_signature", lambda *_args, **_kwargs: True)
    good = wallet_auth.verify_wallet_auth_message(
        wallet_address="0x1111111111111111111111111111111111111111",
        message=msg,
        signature="0xgood",
        expected_action="prompt",
    )
    assert good.ok is True
    replay = wallet_auth.verify_wallet_auth_message(
        wallet_address="0x1111111111111111111111111111111111111111",
        message=msg,
        signature="0xgood",
        expected_action="prompt",
    )
    assert replay.ok is False and replay.code == "NONCE_REPLAY"


def test_encrypted_chat_requires_explicit_aad():
    key = encrypted_chat.generate_chat_key()
    env = encrypted_chat.encrypt_message_text("hello", key, aad=encrypted_chat.DEFAULT_MESSAGE_AAD)
    with pytest.raises(ValueError, match="Explicit AAD"):
        encrypted_chat.decrypt_message_text(env, key, aad=b"")


def test_utils_multireplace_longest_first_and_fail_closed_presidio(monkeypatch):
    replaced = utils_module.multireplace(
        "hi <EMAIL_10> and <EMAIL_1>",
        {"<EMAIL_1>": "short@example.com", "<EMAIL_10>": "longest@example.com"},
    )
    assert replaced == "hi longest@example.com and short@example.com"

    def _boom():
        raise RuntimeError("presidio down")

    monkeypatch.setattr(utils_module, "_get_presidio_analyzer", _boom)
    with pytest.raises(RuntimeError, match="^Presidio text anonymization failed$"):
        utils_module.anonymize_text_with_presidio("my ssn 123-45-6789")


def test_api_key_bounds_allowlist_daily_limit_context_billing_and_proper_casings(client, monkeypatch):
    wallet = "0x1111111111111111111111111111111111111111"
    monkeypatch.setattr(
        app_module,
        "verify_wallet_auth_message",
        lambda **_kwargs: wallet_auth.WalletAuthResult(True, "OK", "usr_" + ("a" * 32)),
    )
    saved_records = []
    monkeypatch.setattr(app_module, "save_api_key", lambda rec, old_file_id=None: saved_records.append(rec))

    wallet_body = {
        "walletAddress": wallet,
        "message": "Pryv TEE | action=create | nonce=n1 | ts=2026-12-15T00:00:00.000Z",
        "signature": "0xsig",
    }
    bad_rpm = client.post("/api/v1/keys", json={**wallet_body, "name": "k1", "rateLimitRpm": -5})
    assert bad_rpm.status_code == 400

    clamped = client.post(
        "/api/v1/keys",
        json={**wallet_body, "name": "k2", "rateLimitRpm": 999999, "rateLimitTpm": 999999999},
    )
    assert clamped.status_code == 200
    assert saved_records[-1]["rate_limit_rpm"] <= 300
    assert saved_records[-1]["rate_limit_tpm"] <= 1_000_000

    monkeypatch.setattr(
        api_auth_module,
        "get_api_key_by_index_hash",
        lambda _idx: (
            {
                "key_id": "key_allow",
                "account_user_id": "usr_" + ("a" * 32),
                "is_active": True,
                "rate_limit_rpm": 60,
                "rate_limit_tpm": 100_000,
                "daily_spend_limit_usd": 1.0,
                "metadata": {"allowed_models": ["gpt-6.2-sol"]},
            },
            "file_1",
        ),
    )
    monkeypatch.setattr(api_auth_module, "touch_api_key_last_used", lambda *_a, **_kw: None)
    monkeypatch.setattr(app_module, "get_api_ledger", lambda _uid, _ym: ([], None))

    forbidden = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer pryv_test_key"},
        json={"model": "claude-sonnet-5-5", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert forbidden.status_code == 403
    assert forbidden.get_json()["error"]["code"] == "model_not_allowed"

    assert (
        client.get(
            "/v1/models/claude-sonnet-5-5",
            headers={"Authorization": "Bearer pryv_test_key"},
        ).status_code
        == 403
    )

    monkeypatch.setattr(
        app_module,
        "get_api_ledger",
        lambda _uid, _ym: (
            [{"type": "debit", "key_id": "key_allow", "timestamp_ms": app_module.now(), "amount_microusd": -1_500_000}],
            None,
        ),
    )
    limited = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer pryv_test_key"},
        json={"model": "gpt-6.2-sol", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert limited.status_code == 429
    assert limited.get_json()["error"]["code"] == "daily_spend_limit_exceeded"

    monkeypatch.setattr(app_module, "get_api_ledger", lambda _uid, _ym: ([], None))
    billed_texts = []
    monkeypatch.setattr(
        app_module,
        "anonymize_prompt",
        lambda prompt, entities=None: {
            "clean_prompt": prompt.replace("123-45-6789", "<US_SSN_1>"),
            "pii_parameters": {"<US_SSN_1>": "123-45-6789"},
        },
    )
    monkeypatch.setattr(
        app_module,
        "calculate_price_for_text",
        lambda text, kind, mid, **kw: billed_texts.append((kind, text)) or 0.0,
    )
    monkeypatch.setattr(app_module, "stream_ai_response", lambda *args, **kwargs: iter([["ok"]]))

    ok = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer pryv_test_key", "Content-Type": "application/json; charset=utf-8"},
        json={
            "model": "gpt-6.2-sol",
            "messages": [
                {"role": "user", "content": "My SSN is 123-45-6789"},
                {"role": "user", "content": "latest question"},
            ],
        },
    )
    assert ok.status_code == 200
    input_billed = [t for k, t in billed_texts if k == "input"]
    assert input_billed and "123-45-6789" not in input_billed[0] and "<US_SSN_1>" in input_billed[0]


def test_mcp_oauth_store_atomic_code_and_refresh_rotation(tmp_path):
    store = SQLiteOAuthStore(str(tmp_path / "oauth.db"))
    now_s = int(time.time())
    store.save_auth_code(
        {
            "code": "code_once",
            "client_id": "cid",
            "user_id": "uid",
            "redirect_uri": "http://127.0.0.1/cb",
            "redirect_uri_provided_explicitly": True,
            "scopes": ["pryv:mcp"],
            "code_challenge": "ch",
            "resource": "http://127.0.0.1:3002/mcp",
            "created_at": now_s,
            "expires_at": now_s + 300,
        }
    )
    assert store.consume_auth_code("code_once") is True
    assert store.consume_auth_code("code_once") is False

    store.save_grant(
        grant_id="g1",
        user_id="uid",
        client_id="cid",
        scopes=["pryv:mcp", "offline_access"],
        resource="http://127.0.0.1:3002/mcp",
    )
    store.save_refresh_token(
        token="rt1",
        grant_id="g1",
        client_id="cid",
        user_id="uid",
        scopes=["pryv:mcp", "offline_access"],
        resource="http://127.0.0.1:3002/mcp",
        expires_at=now_s + 3600,
    )
    assert store.rotate_refresh_token("rt1", "rt2") is True
    assert store.rotate_refresh_token("rt1", "rt3") is False


def test_anthropic_base_aliases_and_gemini_nonstream_web_search(monkeypatch):
    import ai_functions
    import models

    assert models.normalize_model_id("claude-opus-5") == "claude-opus-5-5"
    assert models.normalize_model_id("claude-sonnet-5") == "claude-sonnet-5-5"
    assert models.normalize_model_id("claude-fable-5") == "claude-fable-5-2"

    captured = {}

    class _FakeResp:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": "search ok"}]}}]}

    def _fake_post(url, json=None, headers=None, timeout=None):
        captured["url"] = url
        captured["json"] = json
        return _FakeResp()

    monkeypatch.setattr(ai_functions.ai_httpx, "post", _fake_post)
    out = ai_functions.get_ai_response(
        "gemini-4-neon",
        [{"role": "user", "content": "latest rust release"}],
        tools=[{"type": "web_search"}],
    )
    assert out == "search ok"
    assert captured["json"].get("tools") == [{"google_search": {}}]


def test_stripe_routes_sanitize_exceptions_when_debug_disabled(client, monkeypatch):
    monkeypatch.setattr(app_module, "DEBUG", False)
    monkeypatch.setattr(
        app_module,
        "get_available_price_ids",
        lambda: (_ for _ in ()).throw(RuntimeError("sk_live_secret_leak")),
    )
    price_resp = client.get("/stripe/price-details")
    assert price_resp.status_code == 400
    assert "sk_live_secret_leak" not in price_resp.get_json()["error"]

    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None, parsed_body=None: (expected_user_id, None),
    )
    monkeypatch.setattr(
        app_module,
        "get_user_subscription",
        lambda _uid: (_ for _ in ()).throw(RuntimeError("internal_ipfs_stacktrace")),
    )
    uid = "usr_" + ("a" * 32)
    user_resp = client.get(f"/stripe/user-data/{uid}")
    assert user_resp.status_code == 400
    assert "internal_ipfs_stacktrace" not in user_resp.get_json()["error"]


def test_a_browser_may_use_every_method_that_a_route_has(client):
    """The web build of the mobile app calls the backend directly and saves encrypted chats with PUT."""
    origin = "http://localhost:8743"
    for rule in client.application.url_map.iter_rules():
        path = re.sub(r"<[^>]*>", "x", rule.rule)
        for method in rule.methods - {"HEAD", "OPTIONS"}:
            preflight = client.options(path, headers={"Origin": origin, "Access-Control-Request-Method": method})
            assert preflight.headers["Access-Control-Allow-Origin"] == origin
            assert method in preflight.headers["Access-Control-Allow-Methods"].split(", "), (method, path)


@pytest.mark.parametrize("configured, printed", [("DEBUG", "WARNING"), ("INFO", "WARNING"), (None, "WARNING"), ("ERROR", "ERROR")])
def test_libraries_print_no_addresses_prompts_or_detected_values(configured, printed):
    """At INFO, httpx prints every request with user ids and signed download links; at DEBUG, SDKs print
    whole prompts and Presidio the values it found."""
    script = (
        "import logging, app\n"
        "app.check_picture_models = lambda: None\n"
        "app.anonymize_prompt = lambda *args, **kwargs: {}\n"
        "app.create_app()\n"
        "names = ('httpx', 'httpcore', 'openai', 'anthropic', 'presidio-analyzer', 'werkzeug', 'any-other-library')\n"
        "print({logging.getLevelName(logging.getLogger(name).getEffectiveLevel()) for name in names})\n"
        "logging.getLogger('httpx').info('GET https://gateway/files/x?signature=secret')\n"
    )
    environ = {name: os.environ[name] for name in ("PATH", "HOME", "LANG", "TMPDIR") if name in os.environ}
    environ.update({"PYTHON_DOTENV_DISABLED": "1", "HF_HUB_OFFLINE": "1", **({"LOG_LEVEL": configured} if configured else {})})
    run = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120, env=environ,
                         cwd=Path(app_module.__file__).parent)
    assert run.stdout.strip() == str({printed}), run.stderr
    assert "signature=secret" not in run.stderr
