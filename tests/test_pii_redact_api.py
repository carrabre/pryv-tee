from __future__ import annotations

from functools import wraps

import pytest
from flask import request

import app as app_module


SAMPLE_PDF_BASE64 = "JVBERi0xLjQKMSAwIG9iago8PC9UeXBlL0NhdGFsb2cvUGFnZXMgMiAwIFI+PgplbmRvYmoKMiAwIG9iago8PC9UeXBlL1BhZ2VzL0NvdW50IDE+PgplbmRvYmoKJSVFT0Y="
REDACTED_PDF_BASE64 = "cmVkYWN0ZWQtcGRm"
IMAGE_BASE64 = "aW1hZ2UtYnl0ZXM="
REDACTED_IMAGE_BASE64 = "cmVkYWN0ZWQtaW1hZ2U="


class _FakeRateLimiter:
    def check_rate_limit(self, **_kwargs):
        return True, {
            "rpm": {"limit": 60, "remaining": 59, "reset": 1},
            "tpm": {"limit": 100000, "remaining": 99999, "reset": 1},
        }


def _fake_anonymize_prompt(prompt, entities=None):
    text = str(prompt)
    clean_prompt = (
        text.replace("ada@example.com", "<EMAIL_ADDRESS_1>")
        .replace("test@example.com", "<EMAIL_ADDRESS_1>")
        .replace("415-555-0123", "<PHONE_NUMBER_1>")
    )
    pii_parameters = {}
    if "ada@example.com" in text:
        pii_parameters["<EMAIL_ADDRESS_1>"] = "ada@example.com"
    if "test@example.com" in text:
        pii_parameters["<EMAIL_ADDRESS_1>"] = "test@example.com"
    if "415-555-0123" in text:
        pii_parameters["<PHONE_NUMBER_1>"] = "415-555-0123"
    return {"clean_prompt": clean_prompt, "pii_parameters": pii_parameters}


@pytest.fixture
def billing_calls(monkeypatch):
    calls = []

    def fake_apply_api_balance_delta(**kwargs):
        calls.append(kwargs)
        return {"balance_microusd": 1_000_000}, {"id": "ledger_1"}

    monkeypatch.setattr(app_module, "apply_api_balance_delta", fake_apply_api_balance_delta)
    return calls


@pytest.fixture
def flask_app(monkeypatch, billing_calls):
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
    monkeypatch.setenv("PII_IMAGE_REDACTION", "1")

    monkeypatch.setattr(app_module, "check_picture_models", lambda: None)
    monkeypatch.setattr(app_module, "setup_pinata", lambda: None)
    monkeypatch.setattr(app_module, "detect_spacy_model_name", lambda: "en_core_web_sm")
    monkeypatch.setattr(app_module, "build_rate_limiter", lambda: _FakeRateLimiter())
    monkeypatch.setattr(app_module, "anonymize_prompt", _fake_anonymize_prompt)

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

    app = app_module.create_app()
    app.config["TESTING"] = True
    return app


@pytest.fixture
def client(flask_app):
    return flask_app.test_client()


def test_pii_redact_text_omits_pii_parameters_by_default(client, billing_calls):
    response = client.post(
        "/v1/pii/redact",
        json={"text": "Email ada@example.com", "piiEntities": ["EMAIL_ADDRESS"]},
        headers={"X-Request-Id": "redact_req_1"},
    )

    assert response.status_code == 200
    data = response.get_json()
    assert data["object"] == "pii.redaction"
    assert data["requestId"] == "redact_req_1"
    assert data["redacted"]["text"] == "Email <EMAIL_ADDRESS_1>"
    assert "piiParameters" not in data
    assert data["usage"]["amountMicrousd"] == 50_000
    assert billing_calls == [
        {
            "user_id": "api_user_1234567890",
            "delta_microusd": -50_000,
            "reason": "redact",
            "request_id": "redact_req_1",
            "key_id": "key_123",
            "model_id": None,
        }
    ]


def test_pii_redact_can_include_pii_parameters(client, billing_calls):
    response = client.post(
        "/v1/pii/redact",
        json={"text": "Email test@example.com", "include_pii_parameters": True},
    )

    assert response.status_code == 200
    data = response.get_json()
    assert data["redacted"]["text"] == "Email <EMAIL_ADDRESS_1>"
    assert data["piiParameters"] == {"<EMAIL_ADDRESS_1>": "test@example.com"}
    assert len(billing_calls) == 1


def test_pii_redact_rejects_bypass_flags_without_billing(client, billing_calls):
    for flag in ("skipPiiRedaction", "noPiiRedaction", "skip_pii_redaction", "no_pii_redaction"):
        response = client.post(
            "/v1/pii/redact",
            json={"text": "Email ada@example.com", flag: True},
        )

        assert response.status_code == 400
        assert response.get_json()["error"]["code"] == "redaction_bypass_unsupported"
    assert billing_calls == []


def test_pii_redact_csv_returns_inline_redacted_csv(client, billing_calls):
    response = client.post(
        "/v1/pii/redact",
        json={
            "csvs": [
                {
                    "fileName": "contacts.csv",
                    "text": "name,email,phone\nAda,ada@example.com,415-555-0123",
                    "rowCount": 2,
                    "columnCount": 3,
                }
            ],
            "includePiiParameters": True,
        },
    )

    assert response.status_code == 200
    data = response.get_json()
    assert data["redacted"]["text"] is None
    assert data["redacted"]["csvs"] == [
        {
            "fileName": "contacts.csv",
            "text": "name,email,phone\nAda,<EMAIL_ADDRESS_1>,<PHONE_NUMBER_1>",
            "rowCount": 2,
            "columnCount": 3,
        }
    ]
    assert data["piiParameters"] == {
        "<EMAIL_ADDRESS_1>": "ada@example.com",
        "<PHONE_NUMBER_1>": "415-555-0123",
    }
    assert len(billing_calls) == 1


def test_pii_redact_image_and_pdf_return_inline_artifacts(client, billing_calls, monkeypatch):
    import utils as utils_module

    monkeypatch.setattr(
        utils_module,
        "scrub_file_metadata_with_exiftool",
        lambda file_bytes, *, media_type: file_bytes,
    )
    monkeypatch.setattr(
        utils_module,
        "redact_image_with_style",
        lambda *args, **kwargs: REDACTED_IMAGE_BASE64,
    )
    monkeypatch.setattr(
        utils_module,
        "redact_pdf_base64",
        lambda *args, **kwargs: REDACTED_PDF_BASE64,
        raising=False,
    )

    response = client.post(
        "/v1/pii/redact",
        json={
            "images": [
                {
                    "url": f"data:image/png;base64,{IMAGE_BASE64}",
                    "detail": "low",
                    "fileName": "receipt.png",
                }
            ],
            "pdfs": [{"base64": SAMPLE_PDF_BASE64, "fileName": "statement.pdf"}],
        },
    )

    assert response.status_code == 200
    data = response.get_json()
    assert data["redacted"]["images"] == [
        {
            "url": f"data:image/png;base64,{REDACTED_IMAGE_BASE64}",
            "detail": "low",
            "fileName": "receipt.png",
        }
    ]
    assert data["redacted"]["pdfs"] == [
        {"base64": REDACTED_PDF_BASE64, "fileName": "statement.pdf"}
    ]
    assert len(billing_calls) == 1


def test_pii_redact_accepts_snake_case_pdf_fields(client, billing_calls, monkeypatch):
    import utils as utils_module

    monkeypatch.setattr(
        utils_module,
        "redact_pdf_base64",
        lambda *args, **kwargs: REDACTED_PDF_BASE64,
        raising=False,
    )

    response = client.post(
        "/v1/pii/redact",
        json={"pdfs": [{"base_64": SAMPLE_PDF_BASE64, "file_name": "statement.pdf"}]},
    )

    assert response.status_code == 200
    data = response.get_json()
    assert data["redacted"]["pdfs"] == [
        {"base64": REDACTED_PDF_BASE64, "fileName": "statement.pdf"}
    ]
    assert len(billing_calls) == 1


def test_pii_redact_validation_failure_does_not_bill(client, billing_calls):
    response = client.post("/v1/pii/redact", json={})

    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "invalid_params"
    assert billing_calls == []


def test_pii_redact_text_redaction_failure_is_fail_closed(client, billing_calls, monkeypatch):
    def fail_anonymize(*_args, **_kwargs):
        raise RuntimeError("redactor unavailable")

    monkeypatch.setattr(app_module, "anonymize_prompt", fail_anonymize)

    response = client.post("/v1/pii/redact", json={"text": "Email ada@example.com"})

    assert response.status_code == 500
    assert response.get_json()["error"]["code"] == "PII_TEXT_REDACTION_FAILED"
    assert billing_calls == []


def test_pii_redact_insufficient_credits_returns_402(client, monkeypatch):
    def fail_billing(**_kwargs):
        raise ValueError("INSUFFICIENT_CREDITS")

    monkeypatch.setattr(app_module, "apply_api_balance_delta", fail_billing)

    response = client.post("/v1/pii/redact", json={"text": "Email ada@example.com"})

    assert response.status_code == 402
    assert response.get_json()["error"]["code"] == "insufficient_credits"
