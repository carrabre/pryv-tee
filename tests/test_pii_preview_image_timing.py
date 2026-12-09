import base64
import io
import shutil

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


def test_pii_preview_scrubs_only_metadata_when_image_redaction_is_skipped(client, monkeypatch):
    import utils as utils_module

    scrub_calls = []

    def fake_scrub_file_metadata_with_exiftool(file_bytes, *, media_type, keep_orientation=False):
        scrub_calls.append((media_type, keep_orientation))
        return b"scrubbed-image-bytes"

    monkeypatch.setattr(utils_module, "scrub_file_metadata_with_exiftool", fake_scrub_file_metadata_with_exiftool)
    monkeypatch.setattr(
        utils_module,
        "redact_image_with_style",
        lambda *args, **kwargs: pytest.fail("image redaction should not run when it is skipped"),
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
    assert image_part["imageUrl"] == "data:image/png;base64," + base64.b64encode(b"scrubbed-image-bytes").decode("ascii")
    assert scrub_calls == [("image/png", True)]


@pytest.mark.skipif(shutil.which("exiftool") is None, reason="exiftool is not installed")
def test_pii_preview_skipped_image_keeps_orientation_and_drops_location(client):
    exif = Image.Exif()
    exif[0x0112] = 6  # Orientation: rotate 90 degrees clockwise
    exif[0x010F] = "CanaryCam"  # Make
    gps = exif.get_ifd(0x8825)
    gps[1] = "N"  # GPSLatitudeRef
    gps[2] = (37.0, 46.0, 30.0)  # GPSLatitude
    source = io.BytesIO()
    Image.new("RGB", (40, 20), "red").save(source, "JPEG", exif=exif)

    model_id = next(iter(app_module.models.keys()))
    payload = _image_payload(model_id, skip_image_redaction=True)
    payload["images"] = [
        {"url": "data:image/jpeg;base64," + base64.b64encode(source.getvalue()).decode("ascii"), "detail": "auto"}
    ]
    response = client.post(
        "/pii/preview",
        json=payload,
        headers={"X-Request-Id": "preview-corr-image-skip-exif"},
    )

    assert response.status_code == 200
    parts = response.get_json()["preview"]["contentForModel"]
    image_url = next(part for part in parts if part["type"] == "input_image")["imageUrl"]
    header, encoded = image_url.split(",", 1)
    assert header == "data:image/jpeg;base64"
    with Image.open(io.BytesIO(base64.b64decode(encoded))) as scrubbed:
        scrubbed_exif = scrubbed.getexif()
        assert scrubbed.size == (40, 20)
        assert scrubbed_exif.get(0x0112) == 6
        assert scrubbed_exif.get(0x010F) is None
        assert not scrubbed_exif.get_ifd(0x8825)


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
