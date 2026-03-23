import json

import pytest

import app as app_module
import pinata


class _FakeRateLimiter:
    def check_rate_limit(self, **_kwargs):
        return True, {
            "rpm": {"limit": 60, "remaining": 59, "reset": 1},
            "tpm": {"limit": 100000, "remaining": 99999, "reset": 1},
        }


class _FakeStripeResponse:
    def __init__(self, payload: dict, *, status_code: int = 200) -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = json.dumps(payload)

    def json(self) -> dict:
        return self._payload


class _FakeStripeClient:
    def __init__(self, payloads: dict[str, dict]) -> None:
        self._payloads = payloads

    def get(self, url: str) -> _FakeStripeResponse:
        price_id = url.rsplit("/", 1)[-1]
        payload = self._payloads.get(price_id)
        if payload is None:
            return _FakeStripeResponse({"error": "not found"}, status_code=404)
        return _FakeStripeResponse(payload)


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
    monkeypatch.setattr(
        app_module,
        "get_available_price_ids",
        lambda: {"basic": "price_basic", "pro": "price_pro"},
    )
    monkeypatch.setitem(app_module.plans["basic"], "max_usd_spent", 6)
    monkeypatch.setitem(app_module.plans["pro"], "max_usd_spent", 19)

    flask_app = app_module.create_app()
    flask_app.config["TESTING"] = True
    return flask_app.test_client()


def test_price_details_include_ui_safe_amount_fields(client, monkeypatch):
    fake_client = _FakeStripeClient(
        {
            "price_basic": {
                "id": "price_basic",
                "unit_amount": 1000,
                "currency": "usd",
                "recurring": {"interval": "month", "interval_count": 1},
                "nickname": "Basic",
                "product": "prod_basic",
            },
            "price_pro": {
                "id": "price_pro",
                "unit_amount": 2500,
                "currency": "usd",
                "recurring": {"interval": "month", "interval_count": 1},
                "nickname": "Pro",
                "product": "prod_pro",
            },
        }
    )
    monkeypatch.setattr(pinata, "stripe_httpx", fake_client)

    response = client.get("/stripe/price-details")

    assert response.status_code == 200
    body = response.get_json()
    assert body["prices"]["basic"] == {
        "id": "price_basic",
        "unit_amount": 1000,
        "unit_amount_major": 10.0,
        "unit_amount_decimal": "10.00",
        "display_amount": "$10.00",
        "display_price": "$10.00/month",
        "currency": "usd",
        "recurring": {"interval": "month", "interval_count": 1},
        "nickname": "Basic",
        "product": "prod_basic",
        "plan_max_usd_spent": 6,
    }
    assert body["prices"]["pro"] == {
        "id": "price_pro",
        "unit_amount": 2500,
        "unit_amount_major": 25.0,
        "unit_amount_decimal": "25.00",
        "display_amount": "$25.00",
        "display_price": "$25.00/month",
        "currency": "usd",
        "recurring": {"interval": "month", "interval_count": 1},
        "nickname": "Pro",
        "product": "prod_pro",
        "plan_max_usd_spent": 19,
    }
