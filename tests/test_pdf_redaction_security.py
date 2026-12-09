from __future__ import annotations

import base64
from io import BytesIO

import pytest
from PIL import Image, ImageDraw
from pypdf import PdfReader, PdfWriter

import utils


def _pdf_base64(page_texts: list[str], *, embedded_canary: bytes | None = None) -> str:
    images = []
    for page_text in page_texts:
        image = Image.new("RGB", (640, 400), "white")
        ImageDraw.Draw(image).text((48, 144), page_text, fill="black")
        images.append(image)
    source = BytesIO()
    images[0].save(
        source,
        format="PDF",
        save_all=True,
        append_images=images[1:],
        resolution=144,
    )
    reader = PdfReader(BytesIO(source.getvalue()))
    writer = PdfWriter()
    writer.append_pages_from_reader(reader)
    writer.add_metadata(
        {"/Author": "security-canary", "/Subject": "must-not-survive"}
    )
    if embedded_canary is not None:
        writer.add_attachment("secret.txt", embedded_canary)
    output = BytesIO()
    writer.write(output)
    return base64.b64encode(output.getvalue()).decode("ascii")


def _solid_redactor(calls: list[tuple[int, int]]):
    def redact(page_b64: str, *args, **kwargs) -> str:
        with Image.open(BytesIO(base64.b64decode(page_b64))) as source:
            calls.append(source.size)
            redacted = Image.new("RGB", source.size, "black")
            output = BytesIO()
            redacted.save(output, format="PNG")
        return base64.b64encode(output.getvalue()).decode("ascii")

    return redact


def test_pdf_redaction_rebuilds_every_page_and_drops_source_objects(monkeypatch):
    canary = "last-page-canary@example.com"
    embedded = b"embedded-canary-should-not-survive"
    source_b64 = _pdf_base64(["first page", canary], embedded_canary=embedded)
    calls: list[tuple[int, int]] = []
    monkeypatch.setattr(utils, "redact_image_with_style", _solid_redactor(calls))

    output_b64 = utils.redact_pdf_base64(source_b64, max_pages=2)
    output_bytes = base64.b64decode(output_b64)

    assert len(calls) == 2
    assert canary.encode() not in output_bytes
    assert embedded not in output_bytes

    output_doc = PdfReader(BytesIO(output_bytes))
    assert len(output_doc.pages) == 2
    assert not output_doc.attachments
    assert output_doc.metadata.get("/Author") in ("", None)
    assert output_doc.metadata.get("/Subject") in ("", None)
    assert all((page.extract_text() or "").strip() == "" for page in output_doc.pages)
    assert all(len(list(page.images)) == 1 for page in output_doc.pages)


@pytest.mark.parametrize("unsafe_limit", [0, -1, True, "not-an-int"])
def test_pdf_redaction_rejects_unsafe_page_limits_before_processing(monkeypatch, unsafe_limit):
    calls: list[tuple[int, int]] = []
    monkeypatch.setattr(utils, "redact_image_with_style", _solid_redactor(calls))

    with pytest.raises(utils.PDFRedactionConfigurationError):
        utils.redact_pdf_base64(_pdf_base64(["one page"]), max_pages=unsafe_limit)

    assert calls == []


def test_pdf_redaction_rejects_whole_document_when_over_limit(monkeypatch):
    calls: list[tuple[int, int]] = []
    monkeypatch.setattr(utils, "redact_image_with_style", _solid_redactor(calls))

    with pytest.raises(utils.PDFPageLimitError, match="complete-document limit"):
        utils.redact_pdf_base64(
            _pdf_base64(["page one", "page two contains pii@example.com"]),
            max_pages=1,
        )

    assert calls == []


def test_pdf_redaction_fails_closed_when_any_page_fails(monkeypatch):
    calls = 0

    def fail_second_page(page_b64: str, *args, **kwargs) -> str:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("simulated OCR outage")
        return _solid_redactor([])(page_b64)

    monkeypatch.setattr(utils, "redact_image_with_style", fail_second_page)

    with pytest.raises(utils.PDFRedactionError, match="complete artifact"):
        utils.redact_pdf_base64(_pdf_base64(["one", "two", "three"]), max_pages=3)

    assert calls == 2


def test_pdf_redaction_fails_closed_when_image_redaction_fails(monkeypatch):
    def fail_redaction(*args, **kwargs):
        raise RuntimeError("simulated OCR outage")

    monkeypatch.setattr(utils, "redact_base64_image", fail_redaction)

    with pytest.raises(utils.PDFRedactionError, match="complete artifact"):
        utils.redact_pdf_base64(_pdf_base64(["pii@example.com"]), max_pages=1)


def test_pdf_redaction_processes_image_only_pages(monkeypatch):
    source_b64 = _pdf_base64(["", ""])

    calls: list[tuple[int, int]] = []
    monkeypatch.setattr(utils, "redact_image_with_style", _solid_redactor(calls))

    output_b64 = utils.redact_pdf_base64(source_b64, max_pages=2)

    assert len(calls) == 2
    output_doc = PdfReader(BytesIO(base64.b64decode(output_b64)))
    assert len(output_doc.pages) == 2
    assert all(len(list(page.images)) == 1 for page in output_doc.pages)


@pytest.mark.parametrize(
    "invalid_threshold",
    [-0.1, 1.1, float("nan"), float("inf"), "not-a-number"],
)
def test_pdf_redaction_rejects_invalid_thresholds(monkeypatch, invalid_threshold):
    calls: list[tuple[int, int]] = []
    monkeypatch.setattr(utils, "redact_image_with_style", _solid_redactor(calls))

    with pytest.raises(utils.PDFRedactionConfigurationError):
        utils.redact_pdf_base64(
            _pdf_base64(["pii@example.com"]),
            score_threshold=invalid_threshold,
        )

    assert calls == []


@pytest.mark.parametrize(
    ("requested", "applied"),
    [(0, 0.0), (0.35, 0.35), (0.5, 0.5), (0.5001, 0.5), (1, 0.5)],
)
def test_pdf_redaction_never_applies_a_threshold_above_the_server_maximum(
    monkeypatch, requested, applied
):
    applied_thresholds: list[float] = []
    redact = _solid_redactor([])

    def record_threshold(page_b64: str, *args, **kwargs) -> str:
        applied_thresholds.append(kwargs["score_threshold"])
        return redact(page_b64)

    monkeypatch.setattr(utils, "redact_image_with_style", record_threshold)

    utils.redact_pdf_base64(_pdf_base64(["pii@example.com"]), score_threshold=requested)

    assert applied_thresholds == [applied]


def test_pdf_redaction_rejects_malformed_pdf_without_processing(monkeypatch):
    calls: list[tuple[int, int]] = []
    monkeypatch.setattr(utils, "redact_image_with_style", _solid_redactor(calls))

    malformed = base64.b64encode(b"%PDF-1.7\nnot-a-valid-document").decode()
    with pytest.raises(utils.PDFRedactionError):
        utils.redact_pdf_base64(malformed)

    assert calls == []
