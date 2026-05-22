import time

import pytest

import app as app_module
import apple_iap
import pinata
import wallet_auth


class _FakeRateLimiter:
    def check_rate_limit(self, **_kwargs):
        return True, {
            "rpm": {"limit": 60, "remaining": 59, "reset": 1},
            "tpm": {"limit": 100000, "remaining": 99999, "reset": 1},
        }


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("PNT_GATEWAY_HOST", "http://pinata.local")
    monkeypatch.setenv("PNT_JWT", "pinata-jwt")
    monkeypatch.setenv("OPENAI_API_KEY", "openai-test")
    monkeypatch.setenv("XAI_API_KEY", "xai-test")
    monkeypatch.setenv("CLAUDE_API_KEY", "claude-test")
    monkeypatch.setenv("GOOGLE_API_KEY", "google-test")
    monkeypatch.setenv("PLAN_MAX_USD_SPENT_FREE", "0")
    monkeypatch.setenv("PLAN_MAX_USD_SPENT_BASIC", "6")
    monkeypatch.setenv("PLAN_MAX_USD_SPENT_PRO", "19")
    monkeypatch.setenv("WALLET_HASH_SALT", "wallet-salt")
    monkeypatch.setenv("PII_APPROVAL_HMAC_SECRET", "pii-secret")
    monkeypatch.setenv("API_KEY_INDEX_PEPPER", "pepper")

    monkeypatch.setattr(app_module, "check_tesseract", lambda: None)
    monkeypatch.setattr(app_module, "setup_pinata", lambda: None)
    monkeypatch.setattr(app_module, "detect_spacy_model_name", lambda: "en_core_web_sm")
    monkeypatch.setattr(app_module, "build_rate_limiter", lambda: _FakeRateLimiter())
    monkeypatch.setattr(app_module, "_MPP_NONCE_CACHE", {})

    flask_app = app_module.create_app()
    flask_app.config["TESTING"] = True
    return flask_app.test_client()


def test_subscription_status_route_uses_cached_fast_path(client, monkeypatch):
    seen = {}
    user_id = "a" * 64

    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None: (expected_user_id, None),
    )

    def fake_check_user_has_active_subscription(
        received_user_id,
        *,
        allow_live_refresh=True,
        apple_environment=None,
    ):
        seen["user_id"] = received_user_id
        seen["allow_live_refresh"] = allow_live_refresh
        seen["apple_environment"] = apple_environment
        return {
            "has_subscription": True,
            "status": "active",
            "subscription_id": "sub_123",
            "tier": "pro",
            "ui_state": "subscribed_pro",
            "provider": "stripe",
        }

    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        fake_check_user_has_active_subscription,
    )

    response = client.get(f"/subscription-status?userId={user_id}")

    assert response.status_code == 200
    assert response.get_json()["has_subscription"] is True
    assert seen == {
        "user_id": user_id,
        "allow_live_refresh": False,
        "apple_environment": None,
    }


def test_subscription_status_route_allows_live_refresh_when_requested(client, monkeypatch):
    seen = {}
    user_id = "d" * 64

    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None: (expected_user_id, None),
    )

    def fake_check_user_has_active_subscription(
        received_user_id,
        *,
        allow_live_refresh=True,
        apple_environment=None,
    ):
        seen["user_id"] = received_user_id
        seen["allow_live_refresh"] = allow_live_refresh
        seen["apple_environment"] = apple_environment
        return {
            "has_subscription": True,
            "status": "active",
            "subscription_id": "sub_live_123",
            "tier": "basic",
            "ui_state": "subscribed_basic",
            "provider": "apple",
        }

    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        fake_check_user_has_active_subscription,
    )

    response = client.get(
        f"/subscription-status?userId={user_id}&refresh=live&appleEnvironment=Production"
    )

    assert response.status_code == 200
    assert response.get_json()["has_subscription"] is True
    assert seen == {
        "user_id": user_id,
        "allow_live_refresh": True,
        "apple_environment": "Production",
    }


def test_subscription_status_route_includes_apple_iap_context_on_cached_reads(
    client, monkeypatch
):
    user_id = "c" * 64

    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda expected_user_id, expected_action=None: (expected_user_id, None),
    )
    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        lambda _user_id, allow_live_refresh=True, apple_environment=None: {
            "has_subscription": False,
            "status": None,
            "subscription_id": None,
            "tier": "free",
            "ui_state": "free",
            "provider": None,
        },
    )
    monkeypatch.setattr(apple_iap, "APPLE_IAP_ENABLED", True)
    monkeypatch.setattr(
        apple_iap,
        "get_subscription_status_for_user_context",
        lambda _user_id: {
            "appAccountToken": "token-123",
            "productIds": ["pryv.basic", "pryv.pro"],
        },
    )

    response = client.get(f"/subscription-status?userId={user_id}")

    assert response.status_code == 200
    assert response.get_json()["appleIapContext"] == {
      "appAccountToken": "token-123",
      "productIds": ["pryv.basic", "pryv.pro"],
    }


def test_cached_subscription_path_skips_live_stripe_refresh(monkeypatch):
    user_id = "b" * 64

    monkeypatch.setattr(pinata, "get_user_subscription", lambda _user_id: {
        "provider": "stripe",
        "status": "active",
        "subscription_id": "sub_123",
        "plan_id": "price_pro",
        "tier": "pro",
    })
    monkeypatch.setattr(
        pinata,
        "get_plan_by_id",
        lambda plan_id: {"tier": "pro"} if plan_id == "price_pro" else None,
    )
    monkeypatch.setattr(pinata, "_sync_user_tier_with_subscription", lambda *_args, **_kwargs: None)

    def fail_if_refreshed(_subscription_id):
        raise AssertionError("live Stripe refresh should be skipped on cached status reads")

    monkeypatch.setattr(pinata, "get_subscription_from_stripe", fail_if_refreshed)

    result = pinata.check_user_has_active_subscription(user_id, allow_live_refresh=False)

    assert result["has_subscription"] is True
    assert result["status"] == "active"
    assert result["provider"] == "stripe"
    assert result["tier"] == "pro"


def test_cached_apple_subscription_ignores_other_store_environment(monkeypatch):
    user_id = "f" * 64

    monkeypatch.setattr(apple_iap, "APPLE_ENV_DEFAULT", "Production")
    monkeypatch.setattr(
        pinata,
        "get_user_subscription",
        lambda _user_id: {
            "provider": "apple",
            "status": "expired",
            "subscription_id": "tx_sandbox_123",
            "original_transaction_id": "orig_sandbox_123",
            "plan_id": "pryv.pro",
            "tier": "pro",
            "environment": "Sandbox",
            "expires_at": 1_775_071_245_000,
        },
    )

    result = pinata.check_user_has_active_subscription(
        user_id,
        allow_live_refresh=True,
    )

    assert result == {
        "has_subscription": False,
        "status": None,
        "tier": "free",
        "ui_state": "free",
        "provider": None,
        "apple_environment_mismatch": True,
        "requested_apple_environment": "Production",
        "stored_apple_environment": "Sandbox",
    }


def test_cached_apple_subscription_derives_cancellation_state_from_auto_renew_status(
    monkeypatch,
):
    user_id = "e" * 64
    period_end_ms = 1_800_000_000_000

    monkeypatch.setattr(
        pinata,
        "get_user_subscription",
        lambda _user_id: {
            "provider": "apple",
            "status": "active",
            "subscription_id": "tx_123",
            "original_transaction_id": "orig_123",
            "plan_id": "pryv.basic",
            "tier": "basic",
            "auto_renew_status": False,
            "current_period_end": period_end_ms,
            "expires_at": period_end_ms,
            "updated_at": period_end_ms - 1_000,
        },
    )
    monkeypatch.setattr(
        pinata,
        "get_plan_by_id",
        lambda plan_id: {"tier": "basic"} if plan_id == "pryv.basic" else None,
    )
    monkeypatch.setattr(
        pinata,
        "_sync_user_tier_with_subscription",
        lambda *_args, **_kwargs: None,
    )

    result = pinata.check_user_has_active_subscription(user_id, allow_live_refresh=False)

    assert result["has_subscription"] is True
    assert result["provider"] == "apple"
    assert result["tier"] == "basic"
    assert result["cancel_at_period_end"] is True
    assert result["cancel_at"] == period_end_ms
    assert result["expires_at"] == period_end_ms
    assert result["will_auto_renew"] is False
    assert result["auto_renew_status"] is False
    assert result["ui_state"] == "cancelled_ending_soon"


def test_verify_wallet_auth_message_rejects_expired_timestamp(monkeypatch):
    monkeypatch.setattr(wallet_auth, "verify_signature", lambda *_args, **_kwargs: True)
    now_ms = int(time.time() * 1000)
    expired_ms = now_ms - (6 * 60 * 1000)
    expired_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(expired_ms / 1000))

    result = wallet_auth.verify_wallet_auth_message(
        wallet_address="0x3b670a9c9fb78f8a41a2ce2f01d6ee84c1d9e224",
        message=f"Pryv TEE | action=user_hash | nonce=test-nonce | ts={expired_iso}",
        signature="0xsigned",
        expected_action="user_hash",
    )

    assert result.ok is False
    assert result.code == "TS_EXPIRED"
