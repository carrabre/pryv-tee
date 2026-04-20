import app as app_module
import pytest


SAMPLE_IMAGE_DATA_URL = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO2lX3sAAAAASUVORK5CYII="
)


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
    monkeypatch.setenv("WALLET_HASH_SALT", "wallet-salt")
    monkeypatch.setenv("PII_APPROVAL_HMAC_SECRET", "pii-secret")
    monkeypatch.setenv("PII_DRAFT_DB_PATH", str(tmp_path / "pii-drafts.sqlite3"))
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
    app_module._pii_draft_reset_store_for_testing()

    app = app_module.create_app()
    app.config["TESTING"] = True
    return app


@pytest.fixture
def client(flask_app):
    return flask_app.test_client()


def _image_payload(model_id, *, skip_image_redaction=False):
    return {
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
            "image": bool(skip_image_redaction),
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
    }


def test_pii_preview_returns_redacted_image_preview(client, monkeypatch):
    import utils as utils_module
    call_order = []

    def fake_scrub_file_metadata_with_exiftool(file_bytes, *, media_type):
        call_order.append("scrub")
        assert media_type == "image/png"
        assert file_bytes
        return file_bytes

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
        call_order.append("redact")
        assert call_order == ["scrub", "redact"]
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

    monkeypatch.setattr(
        utils_module,
        "scrub_file_metadata_with_exiftool",
        fake_scrub_file_metadata_with_exiftool,
    )
    monkeypatch.setattr(utils_module, "redact_image_with_style", fake_redact_image_with_style)

    model_id = next(iter(app_module.models.keys()))
    response = client.post(
        "/pii/preview",
        json=_image_payload(model_id),
        headers={"X-Request-Id": "preview-corr-image"},
    )

    assert response.status_code == 200
    body = response.get_json()
    parts = body["preview"]["contentForModel"]
    image_part = next(part for part in parts if part["type"] == "input_image")
    assert isinstance(image_part["imageUrl"], str)
    assert image_part["imageUrl"].startswith("data:image/png;base64,")
    assert call_order == ["scrub", "redact"]


def test_pii_preview_returns_metadata_scrub_error_when_exiftool_fails(client, monkeypatch):
    import utils as utils_module

    monkeypatch.setattr(
        utils_module,
        "scrub_file_metadata_with_exiftool",
        lambda *args, **kwargs: (_ for _ in ()).throw(utils_module.MetadataScrubError("exiftool missing")),
    )
    monkeypatch.setattr(
        utils_module,
        "redact_image_with_style",
        lambda *args, **kwargs: pytest.fail("redaction should not run after metadata scrub failure"),
    )

    model_id = next(iter(app_module.models.keys()))
    response = client.post(
        "/pii/preview",
        json=_image_payload(model_id),
        headers={"X-Request-Id": "preview-corr-image-fail"},
    )

    assert response.status_code == 500
    body = response.get_json()
    assert body["code"] == "METADATA_SCRUB_FAILED"


def test_pii_preview_skips_metadata_scrub_when_image_redaction_is_skipped(client, monkeypatch):
    import utils as utils_module

    monkeypatch.setattr(
        utils_module,
        "scrub_file_metadata_with_exiftool",
        lambda *args, **kwargs: pytest.fail("metadata scrub should not run when image redaction is skipped"),
    )

    model_id = next(iter(app_module.models.keys()))
    payload = _image_payload(model_id, skip_image_redaction=True)
    response = client.post(
        "/pii/preview",
        json=payload,
        headers={"X-Request-Id": "preview-corr-image-skip"},
    )

    assert response.status_code == 200
    body = response.get_json()
    parts = body["preview"]["contentForModel"]
    image_part = next(part for part in parts if part["type"] == "input_image")
    assert image_part["imageUrl"] == SAMPLE_IMAGE_DATA_URL
