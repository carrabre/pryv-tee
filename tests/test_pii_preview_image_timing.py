import app as app_module
import pytest


SAMPLE_IMAGE_DATA_URL = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO2lX3sAAAAASUVORK5CYII="
)


@pytest.fixture
def runtime_events(monkeypatch):
    events = []

    def capture_runtime_log(event, payload=None, *, level="INFO"):
        events.append({"event": event, "payload": payload or {}, "level": level})

    monkeypatch.setattr(app_module, "runtime_log", capture_runtime_log)
    return events


@pytest.fixture
def flask_app(monkeypatch, runtime_events):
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

    monkeypatch.setattr(app_module, "check_tesseract", lambda: None)
    monkeypatch.setattr(app_module, "setup_pinata", lambda: None)
    monkeypatch.setattr(app_module, "detect_spacy_model_name", lambda: "en_core_web_sm")
    monkeypatch.setattr(
        app_module,
        "_require_user_auth",
        lambda user_id, expected_action=None: (user_id, None),
    )
    monkeypatch.setattr(
        app_module,
        "get_chat",
        lambda user_id, chat_id: ({"messages": [], "pii_parameters": {}}, None),
    )

    app = app_module.create_app()
    app.config["TESTING"] = True
    return app


@pytest.fixture
def client(flask_app):
    return flask_app.test_client()


def test_pii_preview_logs_image_stage_summary(client, runtime_events, monkeypatch):
    import utils as utils_module

    def fake_redact_image_with_style(
        b64_img,
        style="placeholders",
        entities=None,
        score_threshold=None,
        *,
        faces_cfg=None,
        debug=False,
        debug_meta=None,
    ):
        if isinstance(debug_meta, dict):
            debug_meta["timings_ms"] = {
                "decode_load_ms": 4,
                "engine_setup_ms": 6,
                "ocr_redaction_ms": 18,
                "face_blur_ms": 5,
                "encode_ms": 3,
                "total_ms": 36,
            }
            debug_meta["engine_cache"] = {
                "cache_hit": True,
                "init_elapsed_ms": 21,
                "custom_recognizer_count": 5,
            }
        return b64_img

    monkeypatch.setattr(utils_module, "redact_image_with_style", fake_redact_image_with_style)

    model_id = next(iter(app_module.models.keys()))
    response = client.post(
        "/pii/preview",
        json={
            "userId": "0x1111111111111111111111111111111111111111",
            "chatId": "chat_preview_12345",
            "modelId": model_id,
            "message": {
                "id": "message_preview_12345",
                "content": "Please preview the redacted image.",
                "role": "user",
                "createdAt": 1760000000000,
            },
            "piiEntities": ["EMAIL_ADDRESS", "PHONE_NUMBER"],
            "skipPiiRedaction": {
                "text": False,
                "image": False,
                "pdf": False,
            },
            "piiConfig": {
                "preview": {"includeRedactedMedia": True},
                "image": {
                    "enabled": True,
                    "scoreThreshold": 0.35,
                    "faces": {"blur": True},
                },
            },
            "images": [{"url": SAMPLE_IMAGE_DATA_URL, "detail": "auto"}],
        },
        headers={"X-Request-Id": "preview-corr-image"},
    )

    assert response.status_code == 200
    body = response.get_json()
    parts = body["preview"]["contentForModel"]
    image_part = next(part for part in parts if part["type"] == "input_image")
    assert isinstance(image_part["imageUrl"], str)
    assert image_part["imageUrl"].startswith("data:image/png;base64,")

    image_event = next(
        entry for entry in runtime_events if entry["event"] == "pii.preview.image.finish"
    )
    assert image_event["payload"]["corr"] == "preview-corr-image"
    assert image_event["payload"]["fetch_or_extract_ms"] is not None
    assert image_event["payload"]["decode_load_ms"] == 4
    assert image_event["payload"]["analyzer_setup_ms"] == 6
    assert image_event["payload"]["ocr_redaction_ms"] == 18
    assert image_event["payload"]["face_blur_ms"] == 5
    assert image_event["payload"]["encode_ms"] == 3
    assert image_event["payload"]["engine_cache"]["cache_hit"] is True

    summary_event = next(
        entry for entry in runtime_events if entry["event"] == "pii.preview.summary"
    )
    assert summary_event["payload"]["corr"] == "preview-corr-image"
    assert summary_event["payload"]["route_stages_ms"]["payload_build_ms"] is not None
    assert summary_event["payload"]["build_stage_summary"]["text_redaction_ms"] is not None
    assert summary_event["payload"]["build_stage_summary"]["payload_build_ms"] is not None
    assert summary_event["payload"]["build_stage_summary"]["images"][0]["engine_cache"]["cache_hit"] is True
