import time
from types import SimpleNamespace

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


def test_subscription_status_diagnostics_skip_pinata_by_default(client, monkeypatch):
    calls = []

    monkeypatch.delenv("PINATA_ACCOUNT_DIAGNOSTIC_LOGS_ENABLED", raising=False)
    monkeypatch.setattr(
        app_module,
        "elog_on_pinata",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )

    response = client.get("/subscription-status")

    assert response.status_code == 400
    assert response.get_json()["error"] == "userId is required."
    assert calls == []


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


def test_mobile_subscription_status_uses_cached_fast_path(client, monkeypatch):
    seen = {}
    user_id = "e" * 64

    monkeypatch.setattr(app_module, "salt_wallet_address", lambda _wallet: user_id)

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
            "subscription_id": "sub_mobile_123",
            "tier": "basic",
            "ui_state": "subscribed_basic",
            "provider": "stripe",
        }

    monkeypatch.setattr(
        app_module,
        "check_user_has_active_subscription",
        fake_check_user_has_active_subscription,
    )

    response = client.get(
        "/api/mobile/subscription-status?walletAddress=0xABC&appleEnvironment=Sandbox"
    )

    assert response.status_code == 200
    assert response.get_json()["has_subscription"] is True
    assert seen == {
        "user_id": user_id,
        "allow_live_refresh": False,
        "apple_environment": "Sandbox",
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


def test_save_apple_subscription_preserves_active_record_from_stale_inactive_replay(
    monkeypatch,
):
    user_id = "a" * 64
    active_record = {
        "provider": "apple",
        "status": "active",
        "subscription_id": "tx_pro_current",
        "original_transaction_id": "orig_current",
        "plan_id": "pryv.pro",
        "tier": "pro",
        "environment": "Sandbox",
        "current_period_end": 1_900_000_000_000,
        "expires_at": 1_900_000_000_000,
    }

    monkeypatch.setattr(
        pinata,
        "get_user_subscription_file",
        lambda _user_id: {"cid": "cid-active", "id": "file-active"},
    )
    monkeypatch.setattr(pinata, "get_json_from_cid", lambda _cid: active_record)
    monkeypatch.setattr(
        pinata,
        "get_user",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("stale inactive replay should be skipped before user writes")
        ),
    )

    result = pinata.save_user_subscription(
        user_id=user_id,
        subscription_id="tx_basic_old",
        status="expired",
        webhook_data={
            "environment": "Sandbox",
            "current_period_end": 1_800_000_000_000,
            "expires_at": 1_800_000_000_000,
        },
        provider="apple",
        original_transaction_id="orig_basic_old",
        tier="basic",
        plan_id="pryv.basic",
    )

    assert result == active_record


def test_live_apple_refresh_rechecks_inactive_cached_record(monkeypatch):
    user_id = "b" * 64
    expired_record = {
        "provider": "apple",
        "status": "expired",
        "subscription_id": "tx_basic_old",
        "original_transaction_id": "2000000000",
        "plan_id": "pryv.basic",
        "tier": "basic",
        "environment": "Sandbox",
        "apple": {"environment": "Sandbox"},
        "current_period_start": 1_700_000_000_000,
        "current_period_end": 1_800_000_000_000,
        "expires_at": 1_800_000_000_000,
        "updated_at": 1_800_000_000_000,
    }
    active_record = {
        "provider": "apple",
        "status": "active",
        "subscription_id": "tx_pro_current",
        "original_transaction_id": "2000000000",
        "plan_id": "pryv.pro",
        "tier": "pro",
        "environment": "Sandbox",
        "apple": {"environment": "Sandbox"},
        "current_period_start": 1_850_000_000_000,
        "current_period_end": 1_950_000_000_000,
        "expires_at": 1_950_000_000_000,
        "updated_at": 1_850_000_000_000,
        "auto_renew_status": True,
    }
    state = {"record": expired_record, "refreshed": False}

    monkeypatch.setattr(pinata, "get_user_subscription", lambda _user_id: state["record"])
    monkeypatch.setattr(
        pinata,
        "get_plan_by_id",
        lambda plan_id: {"tier": "pro"} if plan_id == "pryv.pro" else {"tier": "basic"},
    )
    monkeypatch.setattr(pinata, "_sync_user_tier_with_subscription", lambda *_args, **_kwargs: None)

    def fake_fetch_latest_apple_entitlement(original_transaction_id, environment):
        state["refreshed"] = True
        assert original_transaction_id == "2000000000"
        assert environment == "Sandbox"
        return SimpleNamespace(
            subscription_id="tx_pro_current",
            status="active",
            tier="pro",
            product_id="pryv.pro",
            original_transaction_id="2000000000",
            environment="Sandbox",
            app_account_token="app-account-token",
        )

    def fake_save_user_subscription(**kwargs):
        assert kwargs["provider"] == "apple"
        assert kwargs["status"] == "active"
        state["record"] = active_record
        return active_record

    monkeypatch.setattr(
        apple_iap,
        "fetch_latest_apple_entitlement",
        fake_fetch_latest_apple_entitlement,
    )
    monkeypatch.setattr(
        apple_iap,
        "subscription_update_from_entitlement",
        lambda *_args, **_kwargs: {
            "environment": "Sandbox",
            "current_period_start": active_record["current_period_start"],
            "current_period_end": active_record["current_period_end"],
            "expires_at": active_record["expires_at"],
            "auto_renew_status": True,
        },
    )
    monkeypatch.setattr(pinata, "save_user_subscription", fake_save_user_subscription)

    result = pinata.check_user_has_active_subscription(
        user_id,
        allow_live_refresh=True,
        apple_environment="Sandbox",
    )

    assert state["refreshed"] is True
    assert result["has_subscription"] is True
    assert result["provider"] == "apple"
    assert result["tier"] == "pro"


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
