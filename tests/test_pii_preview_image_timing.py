import base64
import io

import app as app_module
import pytest
from PIL import Image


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
    assert b"exiftool missing" not in response.data


def test_pii_preview_rejects_image_redaction_bypass(client):
    model_id = next(iter(app_module.models.keys()))
    payload = _image_payload(model_id, skip_image_redaction=True)
    response = client.post(
        "/pii/preview",
        json=payload,
        headers={"X-Request-Id": "preview-corr-image-skip"},
    )

    assert response.status_code == 400
    assert response.get_json()["code"] == "PII_REDACTION_BYPASS_UNSUPPORTED"


@pytest.mark.parametrize("failure", ["exception", "missing", "detector", "disabled"])
def test_face_redaction_failure_blocks_image(monkeypatch, failure):
    from unittest.mock import Mock
    import utils

    redactor = Mock()
    redactor.redact.side_effect = lambda image, **kwargs: image
    monkeypatch.setattr(utils, "_get_image_redaction_runtime", lambda: ({"redactor": redactor}, True))
    data = SAMPLE_IMAGE_DATA_URL.split(",")[1]
    if failure == "disabled":
        assert utils.redact_base64_image(data, faces_cfg={"blur": False})
        return

    def failed_blur(image, **kwargs):
        if failure == "exception":
            raise ValueError("private@example.test")
        return image, {
            "enabled": True,
            "method_used": None if failure == "missing" else "opencv",
            "fallback_reason": "opencv_detect_failed",
        }

    monkeypatch.setattr(utils, "apply_face_blur", failed_blur)
    with pytest.raises(RuntimeError, match="^Face redaction failed$"):
        utils.redact_base64_image(data)


def _gif_base64():
    source = io.BytesIO()
    Image.new("RGB", (6, 4), "red").save(source, "GIF")
    return base64.b64encode(source.getvalue()).decode("ascii")


def _record_scrub_and_redaction(monkeypatch, calls):
    import utils as utils_module

    def fake_scrub_file_metadata_with_exiftool(file_bytes, *, media_type):
        calls.append(("scrub", media_type, file_bytes[:8]))
        return file_bytes

    def fake_redact_image_with_style(b64_img, *args, **kwargs):
        calls.append(("redact",))
        return b64_img

    monkeypatch.setattr(utils_module, "scrub_file_metadata_with_exiftool", fake_scrub_file_metadata_with_exiftool)
    monkeypatch.setattr(utils_module, "redact_image_with_style", fake_redact_image_with_style)


def _preview_image_url(client, image_url, request_id):
    model_id = next(iter(app_module.models.keys()))
    payload = _image_payload(model_id)
    payload["images"] = [{"url": image_url, "detail": "auto"}]
    return client.post("/pii/preview", json=payload, headers={"X-Request-Id": request_id})


def _assert_redacted_png(response, calls):
    assert response.status_code == 200
    parts = response.get_json()["preview"]["contentForModel"]
    header, encoded = next(part for part in parts if part["type"] == "input_image")["imageUrl"].split(",", 1)
    assert header == "data:image/png;base64"
    with Image.open(io.BytesIO(base64.b64decode(encoded))) as redacted:
        assert (redacted.format, redacted.size) == ("PNG", (6, 4))
    assert calls == [("scrub", "image/png", b"\x89PNG\r\n\x1a\n"), ("redact",)]


def test_pii_preview_converts_gif_to_png_before_redacting(client, monkeypatch):
    calls = []
    _record_scrub_and_redaction(monkeypatch, calls)

    response = _preview_image_url(client, "data:image/gif;base64," + _gif_base64(), "preview-corr-image-gif")

    _assert_redacted_png(response, calls)


def test_pii_preview_redacts_a_remote_gif_instead_of_forwarding_its_url(client, monkeypatch):
    import utils as utils_module

    calls = []
    _record_scrub_and_redaction(monkeypatch, calls)
    monkeypatch.setattr(utils_module, "fetch_image_to_base64", lambda url: (_gif_base64(), "image/gif"))

    response = _preview_image_url(client, "https://images.example.com/screenshot.gif", "preview-corr-image-remote-gif")

    _assert_redacted_png(response, calls)


@pytest.mark.parametrize(
    "image_url, fetched",
    [
        ("data:image/heic;base64," + base64.b64encode(b"not-a-decodable-image").decode("ascii"), None),
        ("data:image/png,not-base64-encoded", None),
        ("https://images.example.com/page", (base64.b64encode(b"<html></html>").decode("ascii"), "text/html")),
    ],
)
def test_pii_preview_rejects_images_redaction_cannot_read(client, monkeypatch, image_url, fetched):
    import utils as utils_module

    monkeypatch.setattr(
        utils_module,
        "redact_image_with_style",
        lambda *args, **kwargs: pytest.fail("unreadable images must be rejected before redaction"),
    )
    if fetched is not None:
        monkeypatch.setattr(utils_module, "fetch_image_to_base64", lambda url: fetched)

    response = _preview_image_url(client, image_url, "preview-corr-image-unreadable")

    assert response.status_code == 400
    assert response.get_json()["code"] == "UNSUPPORTED_IMAGE_TYPE"


def test_one_size_limit_is_enforced_and_advertised(client, monkeypatch):
    calls = []
    _record_scrub_and_redaction(monkeypatch, calls)
    limit = client.get("/v1/chat/completions/capabilities").get_json()["media"]["images"]["maxBytes"]
    assert limit == 1_572_864  # 1.5 MiB, as in the web app

    def upload(size):
        data = base64.b64encode(b"\x89PNG\r\n\x1a\n" + bytes(size - 8)).decode("ascii")
        return _preview_image_url(client, "data:image/png;base64," + data, "preview-corr-image-size")

    assert upload(limit).status_code == 200
    refused = upload(limit + 1)
    assert (refused.status_code, refused.get_json()["code"]) == (413, "IMAGE_TOO_LARGE")


@pytest.mark.parametrize("code, status", [("IMAGE_TOO_LARGE", 413), ("IMAGE_REDACTION_TIMEOUT", 503)])
def test_a_picture_over_the_redaction_limits_gets_its_own_error(client, monkeypatch, code, status):
    import utils as utils_module

    def refuse(*args, **kwargs):
        raise utils_module.ImageLimitError("over the limit", code=code, status=status)

    monkeypatch.setattr(utils_module, "scrub_file_metadata_with_exiftool", lambda data, *, media_type: data)
    monkeypatch.setattr(utils_module, "redact_image_with_style", refuse)

    response = _preview_image_url(client, SAMPLE_IMAGE_DATA_URL, "preview-corr-image-limit")

    assert (response.status_code, response.get_json()["code"]) == (status, code)
