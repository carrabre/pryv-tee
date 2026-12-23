from __future__ import annotations

import stat

import httpx
import pytest

import app as app_module
import pinata
from pryv_mcp.oauth_store import SQLiteOAuthStore


def _userinfo_url(scheme: str, username: str, host: str, path: str = "") -> str:
    return f"{scheme}://{username}@{host}{path}"


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8743/manage",
        "http://localhost:8743/",
        "pryvapp://complete",
        "pryv:/complete",
    ],
)
def test_redirect_validation_accepts_only_explicit_local_or_app_origins(url):
    assert app_module.validate_redirect_url(url) is True


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com",
        "http://localhost:8743.evil.example/manage",
        _userinfo_url("http", "localhost:8743", "evil.example", "/manage"),
        _userinfo_url("http", "user", "localhost:8743", "/manage"),
        "http://localhost:not-a-port/manage",
        "//evil.example/manage",
        "javascript:alert(1)",
        _userinfo_url("pryvapp", "user", "complete"),
    ],
)
def test_redirect_validation_rejects_unconfigured_or_ambiguous_targets(url):
    assert app_module.validate_redirect_url(url) is False


def test_redirect_validation_uses_exact_configured_origin(monkeypatch):
    monkeypatch.setenv("PRYV_ALLOWED_REDIRECT_ORIGINS", "https://app.example.com")

    assert app_module.validate_redirect_url("https://app.example.com/complete") is True
    assert app_module.validate_redirect_url("https://app.example.com.evil.example/complete") is False


def test_the_billing_portal_returns_to_the_configured_web_app(monkeypatch):
    monkeypatch.setenv("PUBLIC_WEB_APP_URL", "https://www.example.com")
    monkeypatch.setenv("PRYV_ALLOWED_REDIRECT_ORIGINS", "https://www.example.com")
    monkeypatch.setattr(app_module, "check_picture_models", lambda: None)
    monkeypatch.setattr(app_module, "_require_user_auth", lambda user_id, **_kwargs: (user_id, None))
    monkeypatch.setattr(app_module, "get_user_subscription", lambda _user_id: {"subscription_id": "s", "customer_id": "c"})
    monkeypatch.setattr(app_module, "get_subscription_from_stripe", lambda _subscription_id: None)
    sent = []

    class Stripe:
        def post(self, _url, data):
            sent.append(data["return_url"])
            return httpx.Response(200, json={"url": "https://billing.stripe.example"})

    monkeypatch.setattr(pinata, "get_active_stripe_httpx", Stripe)
    client = app_module.create_app().test_client()

    assert client.post("/stripe/create-portal-session", json={"userId": "u" * 64}).status_code == 200
    assert sent == ["https://www.example.com/account"]


def test_pii_draft_database_is_owner_only(monkeypatch, tmp_path):
    database_path = tmp_path / "runtime" / "pii-drafts.sqlite3"
    monkeypatch.setenv("PII_DRAFT_DB_PATH", str(database_path))

    connection = app_module._pii_draft_db_connect()
    connection.close()

    assert stat.S_IMODE(database_path.stat().st_mode) == 0o600


def test_oauth_database_is_owner_only(tmp_path):
    database_path = tmp_path / "runtime" / "oauth.sqlite3"

    SQLiteOAuthStore(str(database_path))

    assert stat.S_IMODE(database_path.stat().st_mode) == 0o600
