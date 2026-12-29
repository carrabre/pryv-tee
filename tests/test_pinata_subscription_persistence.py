from __future__ import annotations

from flask import Flask

import pinata


def _app_with_subscription_group() -> Flask:
    app = Flask(__name__)
    app.config["PNT_USER_SUBSCRIPTIONS_GROUP_ID"] = "user-subscriptions"
    return app


def _mock_subscription_storage(
    monkeypatch,
    user_id: str,
    existing_data: dict | None,
    *,
    user_data: dict | None = None,
):
    saved: dict[str, object] = {}
    pinata._recent_subscription_events.pop(user_id, None)

    monkeypatch.setattr(
        pinata,
        "get_user_subscription_file",
        lambda _user_id: {"id": "subscription-file", "cid": "subscription-cid"},
    )
    monkeypatch.setattr(pinata, "get_json_from_cid", lambda _cid: existing_data)
    monkeypatch.setattr(
        pinata,
        "get_user",
        lambda _user_hash: (dict(user_data or {"tier": "free"}), "user-file"),
    )
    monkeypatch.setattr(
        pinata,
        "save_user",
        lambda user, *_args: saved.setdefault("users", []).append(dict(user)),
    )
    monkeypatch.setattr(pinata, "remove_older_subscription_files", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        pinata,
        "replace_json",
        lambda json_data, **_kwargs: saved.setdefault("record", dict(json_data)) or "saved-file",
    )
    monkeypatch.setattr(
        pinata,
        "save_json",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("expected replace_json")),
    )
    return saved


def test_save_user_subscription_keeps_apple_epoch_fields_in_milliseconds(monkeypatch):
    user_id = "f" * 64
    start_ms = 1_760_000_000_000
    end_ms = 1_762_600_000_000
    grace_ms = 1_763_000_000_000
    seen_ms = 1_760_000_005_000

    existing_data = {
        "provider": "apple",
        "subscription_id": "tx_old",
        "status": "expired",
        "current_period_end": end_ms * 1000,
        "cancel_at": end_ms * 1000,
        "expires_at": end_ms,
        "plan_id": "pryv.basic",
        "tier": "basic",
    }
    saved = _mock_subscription_storage(monkeypatch, user_id, existing_data)
    monkeypatch.setattr(
        pinata,
        "get_plan_by_id",
        lambda plan_id: {"tier": "pro"} if plan_id == "pryv.pro" else {"tier": "basic"},
    )

    with _app_with_subscription_group().app_context():
        result = pinata.save_user_subscription(
            user_id=user_id,
            subscription_id="tx_123",
            status="expired",
            provider="apple",
            original_transaction_id="orig_123",
            tier="pro",
            plan_id="pryv.pro",
            webhook_data={
                "current_period_start": start_ms,
                "current_period_end": end_ms,
                "expires_at": end_ms,
                "grace_period_expires_at": grace_ms,
                "auto_renew_status": False,
                "last_seen_at": seen_ms,
                "last_reconciled_at": str(seen_ms * 1000),
            },
        )

    record = saved["record"]
    assert result["current_period_start"] == start_ms
    assert result["current_period_end"] == end_ms
    assert result["expires_at"] == end_ms
    assert result["grace_period_expires_at"] == grace_ms
    assert result["cancel_at"] == end_ms
    assert result["last_seen_at"] == seen_ms
    assert result["last_reconciled_at"] == seen_ms
    assert record["current_period_end"] == end_ms
    assert record["expires_at"] == end_ms
    assert record["cancel_at"] == end_ms


def test_save_user_subscription_converts_stripe_epoch_fields_from_seconds(monkeypatch):
    user_id = "7" * 64
    start_seconds = 1_760_000_000
    end_seconds = 1_762_600_000
    cancel_seconds = 1_762_700_000

    saved = _mock_subscription_storage(monkeypatch, user_id, None)
    monkeypatch.setattr(
        pinata,
        "get_plan_by_id",
        lambda plan_id: {"tier": "basic"} if plan_id == "price_basic" else None,
    )

    with _app_with_subscription_group().app_context():
        result = pinata.save_user_subscription(
            user_id=user_id,
            subscription_id="sub_123",
            status="active",
            provider="stripe",
            webhook_data={
                "current_period_start": start_seconds,
                "current_period_end": end_seconds,
                "cancel_at": cancel_seconds,
                "cancel_at_period_end": True,
                "customer": "cus_123",
                "items": {"data": [{"price": {"id": "price_basic"}}]},
            },
        )

    record = saved["record"]
    assert result["current_period_start"] == start_seconds * 1000
    assert result["current_period_end"] == end_seconds * 1000
    assert result["cancel_at"] == cancel_seconds * 1000
    assert record["current_period_start"] == start_seconds * 1000
    assert record["current_period_end"] == end_seconds * 1000
    assert record["cancel_at"] == cancel_seconds * 1000
    assert saved["users"][-1]["tier"] == "basic"


def test_save_user_subscription_resets_user_tier_for_expired_apple_entitlement(
    monkeypatch,
):
    user_id = "8" * 64
    end_ms = 1_762_600_000_000

    saved = _mock_subscription_storage(
        monkeypatch,
        user_id,
        {
            "provider": "apple",
            "subscription_id": "tx_123",
            "status": "active",
            "plan_id": "pryv.pro",
            "tier": "pro",
        },
        user_data={"tier": "pro", "usd_spent_in_period": 100},
    )
    monkeypatch.setattr(
        pinata,
        "get_plan_by_id",
        lambda plan_id: {"tier": "pro"} if plan_id == "pryv.pro" else None,
    )

    with _app_with_subscription_group().app_context():
        result = pinata.save_user_subscription(
            user_id=user_id,
            subscription_id="tx_123",
            status="expired",
            provider="apple",
            original_transaction_id="orig_123",
            tier="pro",
            plan_id="pryv.pro",
            webhook_data={
                "current_period_end": end_ms,
                "expires_at": end_ms,
            },
        )

    assert result["status"] == "expired"
    assert result["tier"] == "pro"
    assert saved["record"]["tier"] == "pro"
    assert saved["users"][-1]["tier"] == "free"


def test_save_user_subscription_does_not_overwrite_active_production_apple_with_expired_sandbox(
    monkeypatch,
):
    user_id = "9" * 64
    existing_data = {
        "provider": "apple",
        "subscription_id": "tx_prod_123",
        "status": "active",
        "environment": "Production",
        "plan_id": "pryv.pro",
        "tier": "pro",
        "current_period_end": 1_800_000_000_000,
        "expires_at": 1_800_000_000_000,
    }
    saved = _mock_subscription_storage(monkeypatch, user_id, existing_data)

    with _app_with_subscription_group().app_context():
        result = pinata.save_user_subscription(
            user_id=user_id,
            subscription_id="tx_sandbox_123",
            status="expired",
            provider="apple",
            original_transaction_id="orig_sandbox_123",
            tier="pro",
            plan_id="pryv.pro",
            webhook_data={
                "environment": "Sandbox",
                "current_period_end": 1_775_071_245_000,
                "expires_at": 1_775_071_245_000,
            },
        )

    assert result == existing_data
    assert "record" not in saved
    assert "users" not in saved


def test_one_setting_moves_the_whole_storage():
    import json
    import os
    import subprocess
    import sys
    from pathlib import Path

    code = "import json, pinata; print(json.dumps([pinata.PNT_BASE_URL, pinata.PNT_UPLOADS_BASE_URL, pinata.PNT_API_HOST]))"

    def addresses(**settings):
        done = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parents[1], env={**os.environ, **settings},
                              capture_output=True, text=True, check=True)
        return json.loads(done.stdout.splitlines()[-1])

    assert addresses(STORAGE_BASE_URL="") == ["https://api.pinata.cloud/v3", "https://uploads.pinata.cloud/v3", "api.pinata.cloud"]
    own = "https://store.example.com"
    assert addresses(STORAGE_BASE_URL=own + "/") == [own + "/v3", own + "/v3", "store.example.com"]
