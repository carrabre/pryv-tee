from __future__ import annotations

from flask import Flask

import pinata


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload
        self.text = str(payload)

    def json(self):
        return self._payload


def test_setup_pinata_creates_prefixed_sandbox_groups(monkeypatch):
    monkeypatch.setenv("PNT_SANDBOX_STORAGE_ENABLED", "true")
    monkeypatch.setenv("PNT_SANDBOX_GROUP_PREFIX", "sandbox_")

    created_group_names: list[str] = []

    class _FakeClient:
        def get(self, _url):
            return _FakeResponse(200, {"data": {"groups": []}})

        def post(self, _url, json=None):
            group_name = (json or {}).get("name")
            created_group_names.append(group_name)
            return _FakeResponse(201, {"data": {"id": f"grp_{group_name}"}})

    monkeypatch.setattr(pinata, "pinata_httpx", _FakeClient())

    app = Flask(__name__)
    with app.app_context():
        pinata.setup_pinata()

        assert app.config["PNT_USER_SUBSCRIPTIONS_GROUP_ID_NAME"] == "user_subscriptions"
        assert (
            app.config["PNT_SANDBOX_USER_SUBSCRIPTIONS_GROUP_ID_NAME"]
            == "sandbox_user_subscriptions"
        )
        assert app.config["PNT_APPLE_IAP_EVENTS_GROUP_ID_NAME"] == "apple_iap_events"
        assert (
            app.config["PNT_SANDBOX_APPLE_IAP_EVENTS_GROUP_ID_NAME"]
            == "sandbox_apple_iap_events"
        )

    assert "user_subscriptions" in created_group_names
    assert "sandbox_user_subscriptions" in created_group_names
    assert "apple_iap_events" in created_group_names
    assert "sandbox_apple_iap_events" in created_group_names


def test_sandbox_host_selects_sandbox_group_and_cache_scope(monkeypatch):
    monkeypatch.setenv("PNT_SANDBOX_STORAGE_ENABLED", "true")
    monkeypatch.setenv("PNT_SANDBOX_HOSTS", "test.example.com,dev.example.com")

    app = Flask(__name__)
    app.config["PNT_USER_SUBSCRIPTIONS_GROUP_ID"] = "grp_prod_subs"
    app.config["PNT_SANDBOX_USER_SUBSCRIPTIONS_GROUP_ID"] = "grp_sandbox_subs"

    with app.test_request_context("/", base_url="https://api.example.com"):
        assert pinata.active_pinata_storage_environment() == "production"
        assert pinata.get_pinata_group_id("PNT_USER_SUBSCRIPTIONS_GROUP_ID") == "grp_prod_subs"
        assert pinata._scoped_cache_key("subscription", "user_123") == (
            "subscription:production:user_123"
        )

    with app.test_request_context("/", base_url="https://test.example.com"):
        assert pinata.active_pinata_storage_environment() == "sandbox"
        assert (
            pinata.get_pinata_group_id("PNT_USER_SUBSCRIPTIONS_GROUP_ID")
            == "grp_sandbox_subs"
        )
        assert pinata._scoped_cache_key("subscription", "user_123") == (
            "subscription:sandbox:user_123"
        )


def test_sandbox_header_can_select_sandbox_storage(monkeypatch):
    monkeypatch.setenv("PNT_SANDBOX_STORAGE_ENABLED", "true")

    app = Flask(__name__)
    app.config["PNT_USER_SUBSCRIPTIONS_GROUP_ID"] = "grp_prod_subs"
    app.config["PNT_SANDBOX_USER_SUBSCRIPTIONS_GROUP_ID"] = "grp_sandbox_subs"

    # Disabled by default unless PNT_ALLOW_CLIENT_SANDBOX_HEADER=1 is explicitly set.
    with app.test_request_context(
        "/",
        base_url="https://api.example.com",
        headers={"X-Pryv-Storage-Environment": "sandbox"},
    ):
        assert pinata.active_pinata_storage_environment() == "production"
        assert (
            pinata.get_pinata_group_id("PNT_USER_SUBSCRIPTIONS_GROUP_ID")
            == "grp_prod_subs"
        )

    # Query parameter overrides are never trusted.
    monkeypatch.setenv("PNT_ALLOW_CLIENT_SANDBOX_HEADER", "true")
    with app.test_request_context(
        "/?storageEnvironment=sandbox",
        base_url="https://api.example.com",
    ):
        assert pinata.active_pinata_storage_environment() == "production"

    with app.test_request_context(
        "/",
        base_url="https://api.example.com",
        headers={"X-Pryv-Storage-Environment": "sandbox"},
    ):
        assert pinata.active_pinata_storage_environment() == "sandbox"
        assert (
            pinata.get_pinata_group_id("PNT_USER_SUBSCRIPTIONS_GROUP_ID")
            == "grp_sandbox_subs"
        )


def test_sandbox_stripe_prices_do_not_fall_back_to_live(monkeypatch):
    monkeypatch.setenv("PNT_SANDBOX_STORAGE_ENABLED", "true")
    monkeypatch.setattr(pinata, "STRIPE_SANDBOX_SECRET_KEY", None)
    monkeypatch.setattr(pinata, "STRIPE_SANDBOX_PRICE_ID_BASIC", "price_test_basic")
    monkeypatch.setattr(pinata, "STRIPE_SANDBOX_PRICE_ID_PRO", "price_test_pro")

    app = Flask(__name__)
    with app.test_request_context("/", base_url="https://test.example.com"):
        assert pinata.get_available_price_ids() == {
            "basic": "price_test_basic",
            "pro": "price_test_pro",
        }
        assert pinata.get_active_stripe_secret_key() is None
        try:
            pinata.get_active_stripe_httpx()
        except RuntimeError as exc:
            assert "Stripe sandbox is not configured" in str(exc)
        else:
            raise AssertionError("sandbox Stripe client should require a sandbox secret key")
