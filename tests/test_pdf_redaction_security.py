from __future__ import annotations

import base64
from io import BytesIO

import pytest
from PIL import Image, ImageDraw
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    ByteStringObject,
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NumberObject,
    TextStringObject,
)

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


def _pdf_with_identifying_metadata_base64(*, user_password: str | None = None) -> str:
    """One text page, plus metadata everywhere a PDF usually carries it."""
    writer = PdfWriter()
    page = writer.add_blank_page(width=200, height=200)

    def xmp(text: str):
        stream = DecodedStreamObject()
        stream.set_data(f"<x:xmpmeta>{text}</x:xmpmeta>".encode())
        stream.update({NameObject("/Type"): NameObject("/Metadata"), NameObject("/Subtype"): NameObject("/XML")})
        return writer._add_object(stream)

    image = DecodedStreamObject()
    image.set_data(b"\xff\x00\x00")
    image.update(
        {
            NameObject("/Type"): NameObject("/XObject"),
            NameObject("/Subtype"): NameObject("/Image"),
            NameObject("/Width"): NumberObject(1),
            NameObject("/Height"): NumberObject(1),
            NameObject("/ColorSpace"): NameObject("/DeviceRGB"),
            NameObject("/BitsPerComponent"): NumberObject(8),
            NameObject("/Metadata"): xmp("xmp.did:image-document-id"),
        }
    )
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
            NameObject("/XObject"): DictionaryObject({NameObject("/Im1"): writer._add_object(image)}),
        }
    )
    content = DecodedStreamObject()
    content.set_data(b"BT /F1 12 Tf 20 100 Td (Quarterly figures) Tj ET q 10 0 0 10 20 20 cm /Im1 Do Q")
    page[NameObject("/Contents")] = writer._add_object(content)
    page[NameObject("/Metadata")] = xmp("page-author-canary")
    page[NameObject("/PieceInfo")] = DictionaryObject(
        {NameObject("/Illustrator"): DictionaryObject({NameObject("/Private"): TextStringObject("AppDataCanary")})}
    )
    writer.root_object[NameObject("/Metadata")] = xmp("Jane Doe uuid:source-document-id")
    writer.add_metadata({"/Author": "Jane Doe", "/Title": "Tax return 2025", "/Producer": "ProducerCanary"})
    writer._ID = ArrayObject([ByteStringObject(b"source-file-id-1"), ByteStringObject(b"source-file-id-2")])
    if user_password is not None:
        writer.encrypt(user_password=user_password, owner_password="owner-secret", algorithm="AES-256")
    output = BytesIO()
    writer.write(output)
    return base64.b64encode(output.getvalue()).decode("ascii")


def test_pdf_metadata_scrub_keeps_pages_and_text_and_drops_identifying_metadata():
    source_b64 = _pdf_with_identifying_metadata_base64()
    source_bytes = base64.b64decode(source_b64)
    source = PdfReader(BytesIO(source_bytes))
    canaries = (b"Jane Doe", b"Tax return", b"ProducerCanary", b"source-document-id", b"image-document-id", b"page-author-canary", b"AppDataCanary")
    assert all(canary in source_bytes for canary in canaries)
    assert "/ID" in source.trailer

    output_bytes = base64.b64decode(utils.strip_pdf_metadata_base64(source_b64))

    output = PdfReader(BytesIO(output_bytes))
    page = output.pages[0]
    image = page["/Resources"]["/XObject"]["/Im1"].get_object()
    assert len(output.pages) == 1
    assert page.extract_text().strip() == "Quarterly figures"
    assert image.get_data() == b"\xff\x00\x00"
    assert output.metadata is None
    assert "/ID" not in output.trailer
    assert "/Metadata" not in output.trailer["/Root"]
    assert "/Metadata" not in page
    assert "/PieceInfo" not in page
    assert "/Metadata" not in image
    assert not [canary for canary in canaries if canary in output_bytes]


def test_pdf_metadata_scrub_opens_pdfs_encrypted_with_an_empty_password():
    # An empty open password only restricts printing or copying; anyone can read the file.
    source_b64 = _pdf_with_identifying_metadata_base64(user_password="")
    assert PdfReader(BytesIO(base64.b64decode(source_b64))).is_encrypted

    output = PdfReader(BytesIO(base64.b64decode(utils.strip_pdf_metadata_base64(source_b64))))

    assert not output.is_encrypted
    assert output.pages[0].extract_text().strip() == "Quarterly figures"
    assert output.metadata is None
    assert "/ID" not in output.trailer
    assert "/Metadata" not in output.trailer["/Root"]


def test_pdf_metadata_scrub_rejects_password_protected_pdfs():
    source_b64 = _pdf_with_identifying_metadata_base64(user_password="open-sesame")

    with pytest.raises(utils.PDFMetadataScrubError, match="password-protected"):
        utils.strip_pdf_metadata_base64(source_b64)


def test_pdf_metadata_scrub_rejects_malformed_pdf():
    malformed = base64.b64encode(b"%PDF-1.7\nnot-a-valid-document").decode()

    with pytest.raises(utils.PDFMetadataScrubError):
        utils.strip_pdf_metadata_base64(malformed)
