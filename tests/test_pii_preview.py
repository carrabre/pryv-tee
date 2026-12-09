import base64
from io import BytesIO

import pytest
from pypdf import PdfReader, PdfWriter

import app as app_module

SAMPLE_PDF_BASE64 = (
    "JVBERi0xLjQKJcTl8uXrp/Og0MTGCjEgMCBvYmoKPDwvVHlwZS9DYXRhbG9nL1BhZ2VzIDIgMCBSPj4K"
    "ZW5kb2JqCjIgMCBvYmoKPDwvVHlwZS9QYWdlcy9LaWRzIFszIDAgUl0vQ291bnQgMT4+CmVuZG9iagoz"
    "IDAgb2JqCjw8L1R5cGUvUGFnZS9QYXJlbnQgMiAwIFIvTWVkaWFCb3ggWzAgMCAyMDAgMjAwXS9Db250"
    "ZW50cyA0IDAgUi9SZXNvdXJjZXMgPDwvRm9udCA8PC9GMSA1IDAgUj4+Pj4+CmVuZG9iago0IDAgb2Jq"
    "Cjw8L0xlbmd0aCA0ND4+CnN0cmVhbQpCVAovRjEgMTIgVGYKNzIgMTIwIFRkCihQaXZ2IHByZXZpZXcg"
    "c2FtcGxlKSBUagpFVAplbmRzdHJlYW0KZW5kb2JqCjUgMCBvYmoKPDwvVHlwZS9Gb250L1N1YnR5cGUv"
    "VHlwZTEvTmFtZS9GMS9CYXNlRm9udC9IZWx2ZXRpY2E+PgplbmRvYmoKeHJlZgowIDYKMDAwMDAwMDAw"
    "MCA2NTUzNSBmIAowMDAwMDAwMDEwIDAwMDAwIG4gCjAwMDAwMDAwNjAgMDAwMDAgbiAKMDAwMDAwMDEx"
    "NyAwMDAwMCBuIAowMDAwMDAwMjQxIDAwMDAwIG4gCjAwMDAwMDAzMzUgMDAwMDAgbiAKdHJhaWxlcgo8"
    "PC9TaXplIDYvUm9vdCAxIDAgUj4+CnN0YXJ0eHJlZgo0MTEKJSVFT0Y="
)
REDACTED_PDF_BASE64 = SAMPLE_PDF_BASE64[:-8] + "cmVkYWN0"


def _fake_anonymize_prompt(prompt, entities=None):
    clean_prompt = (
        str(prompt)
        .replace("ada@example.com", "<EMAIL_ADDRESS_1>")
        .replace("415-555-0123", "<PHONE_NUMBER_1>")
    )
    pii_parameters = {}
    if "ada@example.com" in str(prompt):
        pii_parameters["<EMAIL_ADDRESS_1>"] = "ada@example.com"
    if "415-555-0123" in str(prompt):
        pii_parameters["<PHONE_NUMBER_1>"] = "415-555-0123"
    return {
        "clean_prompt": clean_prompt,
        "pii_parameters": pii_parameters,
    }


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
    monkeypatch.setenv("PII_IMAGE_REDACTION", "0")

    monkeypatch.setattr(app_module, "check_tesseract", lambda: None)
    monkeypatch.setattr(app_module, "setup_pinata", lambda: None)
    monkeypatch.setattr(app_module, "detect_spacy_model_name", lambda: "en_core_web_sm")
    monkeypatch.setattr(app_module, "anonymize_prompt", _fake_anonymize_prompt)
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


def _make_payload(model_id):
    return {
        "userId": "0x1111111111111111111111111111111111111111",
        "chatId": "chat_preview_12345",
        "modelId": model_id,
        "message": {
            "id": "message_preview_12345",
            "content": "Please redact ada@example.com and 415-555-0123 in this CSV.",
            "role": "user",
            "createdAt": 1760000000000,
        },
        "piiEntities": ["EMAIL_ADDRESS", "PHONE_NUMBER"],
        "skipPiiRedaction": {
            "text": False,
            "image": False,
            "pdf": False,
            "csv": False,
        },
        "piiConfig": {
            "preview": {"includeRedactedMedia": True},
            "analysis": {"scoreThreshold": 0.2},
            "csv": {
                "enabled": True,
                "scoreThreshold": 0.2,
                "maxRowsPreview": 10,
                "maxColumnsPreview": 5,
            },
        },
        "csvs": [
            {
                "fileName": "contacts.csv",
                "text": "name,email,phone\nAda Lovelace,ada@example.com,415-555-0123",
                "rowCount": 2,
                "columnCount": 3,
            }
        ],
    }


def test_pii_preview_returns_redacted_csv_preview(client):
    model_id = next(iter(app_module.models.keys()))
    response = client.post(
        "/pii/preview",
        json=_make_payload(model_id),
        headers={"X-Request-Id": "preview-corr-123"},
    )

    assert response.status_code == 200
    body = response.get_json()
    parts = body["preview"]["contentForModel"]
    csv_part = next(part for part in parts if part["type"] == "input_csv")
    assert csv_part["rowCount"] == 2
    assert csv_part["columnCount"] == 3
    assert "<EMAIL_ADDRESS_1>" in csv_part["text"]
    assert "<PHONE_NUMBER_1>" in csv_part["text"]
    assert "ada@example.com" not in csv_part["text"]
    assert "415-555-0123" not in csv_part["text"]


def test_pii_preview_defaults_to_presidio_text_engine(client, monkeypatch):
    monkeypatch.setattr(
        app_module,
        "anonymize_prompt_with_model",
        lambda *_args, **_kwargs: pytest.fail("model engine should not run by default"),
    )

    model_id = next(iter(app_module.models.keys()))
    payload = _make_payload(model_id)
    payload.pop("csvs", None)

    response = client.post("/pii/preview", json=payload, headers={"X-Request-Id": "preview-corr-default-engine"})

    assert response.status_code == 200
    body = response.get_json()
    assert body["preview"]["cleanPrompt"] == "Please redact <EMAIL_ADDRESS_1> and <PHONE_NUMBER_1> in this CSV."
    assert body["piiParameters"] == {
        "<EMAIL_ADDRESS_1>": "ada@example.com",
        "<PHONE_NUMBER_1>": "415-555-0123",
    }


def test_pii_preview_uses_model_text_engine_when_requested(client, monkeypatch):
    calls = []

    def fake_model_anonymizer(prompt, entities=None, score_threshold=None):
        calls.append({"prompt": prompt, "entities": entities, "score_threshold": score_threshold})
        return {
            "clean_prompt": "Please redact <EMAIL_1> and <PHONE_NUMBER_1> in this CSV.",
            "pii_parameters": {
                "<EMAIL_1>": "ada@example.com",
                "<PHONE_NUMBER_1>": "415-555-0123",
            },
        }

    monkeypatch.setattr(
        app_module,
        "anonymize_prompt",
        lambda *_args, **_kwargs: pytest.fail("Presidio path should not run when model is requested"),
    )
    monkeypatch.setattr(app_module, "anonymize_prompt_with_model", fake_model_anonymizer)

    model_id = next(iter(app_module.models.keys()))
    payload = _make_payload(model_id)
    payload.pop("csvs", None)
    payload["piiConfig"]["text"] = {"engine": "model", "scoreThreshold": 0.42}

    response = client.post("/pii/preview", json=payload, headers={"X-Request-Id": "preview-corr-model-engine"})

    assert response.status_code == 200
    body = response.get_json()
    assert body["preview"]["cleanPrompt"] == "Please redact <EMAIL_1> and <PHONE_NUMBER_1> in this CSV."
    assert body["piiParameters"] == {
        "<EMAIL_1>": "ada@example.com",
        "<PHONE_NUMBER_1>": "415-555-0123",
    }
    assert calls == [
        {
            "prompt": "Please redact ada@example.com and 415-555-0123 in this CSV.",
            "entities": ["EMAIL_ADDRESS", "PHONE_NUMBER"],
            "score_threshold": 0.42,
        }
    ]


def test_pii_preview_hides_csv_body_when_redacted_media_is_disabled(client):
    model_id = next(iter(app_module.models.keys()))
    payload = _make_payload(model_id)
    payload["piiConfig"]["preview"]["includeRedactedMedia"] = False

    response = client.post("/pii/preview", json=payload, headers={"X-Request-Id": "preview-corr-hide"})

    assert response.status_code == 200
    body = response.get_json()
    parts = body["preview"]["contentForModel"]
    csv_part = next(part for part in parts if part["type"] == "input_csv")
    assert csv_part["text"]["omitted"] is True


def test_pii_preview_respects_skip_csv_redaction(client):
    model_id = next(iter(app_module.models.keys()))
    payload = _make_payload(model_id)
    payload["skipPiiRedaction"]["csv"] = True

    response = client.post("/pii/preview", json=payload, headers={"X-Request-Id": "preview-corr-skip"})

    assert response.status_code == 200
    body = response.get_json()
    parts = body["preview"]["contentForModel"]
    csv_part = next(part for part in parts if part["type"] == "input_csv")
    assert "ada@example.com" in csv_part["text"]
    assert "415-555-0123" in csv_part["text"]


def test_pii_preview_returns_redacted_pdf_preview(client, monkeypatch):
    import utils as utils_module

    monkeypatch.setattr(
        utils_module,
        "redact_pdf_base64",
        lambda *args, **kwargs: REDACTED_PDF_BASE64,
        raising=False,
    )

    model_id = next(iter(app_module.models.keys()))
    payload = _make_payload(model_id)
    payload["pdfs"] = [{"base64": SAMPLE_PDF_BASE64, "fileName": "sample.pdf"}]
    payload["piiConfig"]["pdf"] = {
        "enabled": True,
        "scoreThreshold": 0.2,
        "maxPages": 3,
    }

    response = client.post("/pii/preview", json=payload, headers={"X-Request-Id": "preview-corr-pdf"})

    assert response.status_code == 200
    body = response.get_json()
    parts = body["preview"]["contentForModel"]
    pdf_part = next(part for part in parts if part["type"] == "input_pdf")
    assert pdf_part["fileName"] == "sample.pdf"
    assert pdf_part["base64"] == REDACTED_PDF_BASE64
    assert pdf_part["base64"] != SAMPLE_PDF_BASE64


def test_pii_preview_hides_pdf_body_when_redacted_media_is_disabled(client, monkeypatch):
    import utils as utils_module

    monkeypatch.setattr(
        utils_module,
        "redact_pdf_base64",
        lambda *args, **kwargs: REDACTED_PDF_BASE64,
        raising=False,
    )

    model_id = next(iter(app_module.models.keys()))
    payload = _make_payload(model_id)
    payload["pdfs"] = [{"base64": SAMPLE_PDF_BASE64, "fileName": "sample.pdf"}]
    payload["piiConfig"]["preview"]["includeRedactedMedia"] = False
    payload["piiConfig"]["pdf"] = {
        "enabled": True,
        "scoreThreshold": 0.2,
        "maxPages": 3,
    }

    response = client.post("/pii/preview", json=payload, headers={"X-Request-Id": "preview-corr-pdf-hide"})

    assert response.status_code == 200
    body = response.get_json()
    parts = body["preview"]["contentForModel"]
    pdf_part = next(part for part in parts if part["type"] == "input_pdf")
    assert pdf_part["base64"]["omitted"] is True


@pytest.mark.parametrize(
    ("error_name", "expected_code"),
    [
        ("PDFPageLimitError", "PDF_TOO_MANY_PAGES"),
        ("PDFRedactionConfigurationError", "INVALID_PDF_REDACTION_CONFIG"),
    ],
)
def test_pii_preview_reports_rejected_pdf_requests_as_client_errors(
    client, monkeypatch, error_name, expected_code
):
    import utils as utils_module

    error_class = getattr(utils_module, error_name)

    def reject(*args, **kwargs):
        raise error_class("rejected before any page was redacted")

    monkeypatch.setattr(utils_module, "redact_pdf_base64", reject)

    model_id = next(iter(app_module.models.keys()))
    payload = _make_payload(model_id)
    payload["pdfs"] = [{"base64": SAMPLE_PDF_BASE64, "fileName": "sample.pdf"}]

    response = client.post("/pii/preview", json=payload, headers={"X-Request-Id": "preview-corr-pdf-reject"})

    assert response.status_code == 400
    body = response.get_json()
    assert body["code"] == expected_code
    assert body["details"] == {"pdfIndex": 0}


def test_pii_preview_does_not_emit_runtime_logs(client, capsys):
    model_id = next(iter(app_module.models.keys()))

    response = client.post(
        "/pii/preview",
        json=_make_payload(model_id),
        headers={"X-Request-Id": "preview-corr-silent"},
    )

    assert response.status_code == 200
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_pii_preview_respects_skip_pdf_redaction(client, monkeypatch):
    import utils as utils_module

    monkeypatch.setattr(
        utils_module,
        "redact_pdf_base64",
        lambda *args, **kwargs: REDACTED_PDF_BASE64,
        raising=False,
    )

    source = PdfWriter(clone_from=PdfReader(BytesIO(base64.b64decode(SAMPLE_PDF_BASE64))))
    source.add_metadata({"/Author": "Jane Doe"})
    source_pdf = BytesIO()
    source.write(source_pdf)

    model_id = next(iter(app_module.models.keys()))
    payload = _make_payload(model_id)
    payload["pdfs"] = [{"base64": base64.b64encode(source_pdf.getvalue()).decode("ascii"), "fileName": "sample.pdf"}]
    payload["skipPiiRedaction"]["pdf"] = True
    payload["piiConfig"]["pdf"] = {
        "enabled": True,
        "scoreThreshold": 0.2,
        "maxPages": 3,
    }

    response = client.post("/pii/preview", json=payload, headers={"X-Request-Id": "preview-corr-pdf-skip"})

    assert response.status_code == 200
    body = response.get_json()
    parts = body["preview"]["contentForModel"]
    pdf_part = next(part for part in parts if part["type"] == "input_pdf")
    assert pdf_part["base64"] != REDACTED_PDF_BASE64
    # Only metadata is removed; the page and its text reach the model unchanged.
    scrubbed = PdfReader(BytesIO(base64.b64decode(pdf_part["base64"])))
    assert [page.extract_text().strip() for page in scrubbed.pages] == ["Pivv preview sample"]
    assert scrubbed.metadata is None


def test_pii_preview_rejects_attachment_ids_when_redaction_is_live(client):
    model_id = next(iter(app_module.models.keys()))
    payload = _make_payload(model_id)
    payload["attachmentIds"] = ["file_opaque_123"]

    response = client.post(
        "/pii/preview",
        json=payload,
        headers={"X-Request-Id": "preview-corr-attachment-reject"},
    )

    assert response.status_code == 400
    body = response.get_json()
    assert body["code"] == "OPAQUE_ATTACHMENTS_UNSUPPORTED_WHEN_PII_REDACTION_ACTIVE"


def test_pii_preview_preserves_attachment_ids_when_redaction_is_fully_bypassed(client):
    model_id = next(iter(app_module.models.keys()))
    payload = _make_payload(model_id)
    payload["attachmentIds"] = ["file_opaque_123"]
    payload["skipPiiRedaction"] = True

    response = client.post(
        "/pii/preview",
        json=payload,
        headers={"X-Request-Id": "preview-corr-attachment-bypass"},
    )

    assert response.status_code == 200
    body = response.get_json()
    draft = app_module._pii_draft_get_for_testing(body["draftId"])
    assert draft is not None
    assert draft["attachment_ids"] == ["file_opaque_123"]


def test_pii_preview_pdf_path_does_not_use_exiftool_scrub(client, monkeypatch):
    import utils as utils_module

    monkeypatch.setattr(
        utils_module,
        "scrub_file_metadata_with_exiftool",
        lambda *args, **kwargs: pytest.fail("pdf preview should not call exiftool image scrub"),
    )
    monkeypatch.setattr(
        utils_module,
        "redact_pdf_base64",
        lambda *args, **kwargs: REDACTED_PDF_BASE64,
        raising=False,
    )

    model_id = next(iter(app_module.models.keys()))
    payload = _make_payload(model_id)
    payload["pdfs"] = [{"base64": SAMPLE_PDF_BASE64, "fileName": "sample.pdf"}]
    payload["piiConfig"]["pdf"] = {
        "enabled": True,
        "scoreThreshold": 0.2,
        "maxPages": 3,
    }

    response = client.post(
        "/pii/preview",
        json=payload,
        headers={"X-Request-Id": "preview-corr-pdf-no-exiftool"},
    )

    assert response.status_code == 200
    body = response.get_json()
    parts = body["preview"]["contentForModel"]
    pdf_part = next(part for part in parts if part["type"] == "input_pdf")
    assert pdf_part["base64"] == REDACTED_PDF_BASE64
