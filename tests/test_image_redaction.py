"""Pictures and PDFs through the real redactor. The result is read back with OCR, upright and turned."""
from __future__ import annotations

import base64
import concurrent.futures
import io
import pathlib
import re
import time

import cv2
import matplotlib
import numpy as np
import pytesseract
import pytest
from PIL import Image, ImageDraw, ImageFont
from presidio_analyzer import RecognizerResult
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, FloatObject, NameObject, TextStringObject

import image_ocr
import media_decoder
import pii_local_model
import pii_recognizers
import utils

LINES = ["Name: Ann Lee", "Email: ann.lee@example.com", "SSN: 536-22-8841", "Phone: (415) 555-0132", "Topic: garden furniture"]
VALUES = ["annlee", "annleeexamplecom", "536228841", "4155550132"]


def _draw(lines=LINES, *, fg="black", bg="white", size=30) -> Image.Image:
    font = ImageFont.load_default(size)
    image = Image.new("RGB", (size * 20, int(size * 1.8 * len(lines)) + size), bg)
    for index, line in enumerate(lines):
        ImageDraw.Draw(image).text((size, size // 2 + index * size * 1.8), line, font=font, fill=fg)
    return image


def _encode(image: Image.Image, fmt: str = "PNG", **options) -> str:
    output = io.BytesIO()
    image.save(output, fmt, **options)
    return base64.b64encode(output.getvalue()).decode("ascii")


def _redact(image_b64: str, **options) -> Image.Image:
    return Image.open(io.BytesIO(base64.b64decode(utils.redact_base64_image(image_b64, **options)))).convert("RGB")


def _read(image: Image.Image) -> str:
    texts = [pytesseract.image_to_string(image.rotate(turn, expand=True), config="--psm 6") for turn in (0, 90, 180, 270)]
    return re.sub(r"[^a-z0-9\n]", "", " ".join(texts).lower())


def _still_readable(image: Image.Image) -> list[str]:
    text = _read(image)
    return [value for value in VALUES if value in text]


def test_an_upright_picture_keeps_what_is_not_private():
    result = _redact(_encode(_draw()))
    assert _still_readable(result) == []
    assert "topicgardenfurniture" in _read(result)


@pytest.mark.parametrize("tag", [3, 6, 8])
def test_a_phone_photo_is_turned_upright_and_redacted(tag):
    upright = _draw()
    turned = upright.transpose({3: Image.Transpose.ROTATE_180, 6: Image.Transpose.ROTATE_90, 8: Image.Transpose.ROTATE_270}[tag])
    exif = Image.Exif()
    exif[0x0112] = tag

    result = _redact(_encode(turned, "JPEG", quality=92, exif=exif))

    assert result.size == upright.size
    assert _still_readable(result) == []


@pytest.mark.parametrize("turn", [90, 180, 270, 8, -8])
def test_turned_and_tilted_pages_without_a_tag_are_redacted(turn):
    assert _still_readable(_redact(_encode(_draw().rotate(turn, expand=True, fillcolor="white")))) == []


def test_a_dark_chat_screenshot_is_redacted():
    font, image = ImageFont.load_default(32), Image.new("RGB", (780, 740), "black")
    draw = ImageDraw.Draw(image)
    questions, answers = ("Can you send me your details?", "and the email?", "What is the SSN?"), ("my number is (415) 555-0132", "ann.lee@example.com", "SSN 536-22-8841")
    for row, text in enumerate(text for pair in zip(questions, answers) for text in pair):
        width = draw.textlength(text, font=font) + 60
        left, y = 760 - width if row % 2 else 20, 30 + row * 115
        draw.rounded_rectangle([left, y, left + width, y + 90], 36, fill="#0b84fe" if row % 2 else "#26252a")
        draw.text((left + 30, y + 29), text, font=font, fill="white")
    result = _redact(_encode(image))
    # White on blue stands out in the red channel, for a reader as for a model.
    assert _still_readable(image.split()[0]) != [] and _still_readable(result.split()[0]) == []
    assert "canyousendmeyourdetails" in _read(result)


@pytest.mark.parametrize("line", ["Name:Thomas Whitaker", 'Signed "Thomas Whitaker" today', "Card:4111 1111 1111 1111", "SSN:536 22 8841"])
def test_values_glued_to_a_label_or_a_quote_are_covered_whole(line):
    text = _read(_redact(_encode(_draw([line], size=36))))
    assert not re.search(r"thomas|whitaker|4111|536|8841", text)


@pytest.mark.parametrize("words", [
    [("nadia.seidl@", 90), ("proton.me", 90)],
    [("nadia_seidl", 90), ("@", 40), ("proton.me", 90)],
    [("https://www.example.com/u/nadiaseidl", 0)],  # Tesseract can be right without being sure
])
def test_an_address_that_was_read_in_pieces_or_without_confidence_is_covered_whole(monkeypatch, words):
    read = {key: [] for key in ("text", "conf", "left", "top", "width", "height", "block_num", "par_num", "line_num")}
    for index, (text, confidence) in enumerate(words):
        row = (text, confidence, 10 + 150 * index, 20, 140, 30, 1, 1, 1)
        for key, value in zip(read, row):
            read[key].append(value)
    monkeypatch.setattr(image_ocr, "image_to_data", lambda *_: read)
    page = Image.new("RGB", (500, 200), "white")
    ImageDraw.Draw(page).rectangle((10, 120, 490, 130), fill="grey")  # shows which way is up
    result = np.asarray(_redact(_encode(page)).convert("L"))

    for index in range(len(words)):
        assert result[25:45, 15 + 150 * index:145 + 150 * index].max() < 10


@pytest.fixture
def local_models(monkeypatch):
    """Stand-ins for the local text models: they know a name that no rule knows. Returns what they read."""
    texts = []

    def detect(text, directory):
        texts.append(text)
        return [RecognizerResult("PERSON", *match.span(), 0.4) for match in re.finditer("zorblat", text)]

    monkeypatch.setattr(pii_local_model, "configured_directory", lambda: "/models")
    monkeypatch.setattr(pii_local_model, "detect", detect)
    return texts


NOTE = ["please ask zorblat about it", "topic garden furniture"]


def test_pictures_and_pages_are_searched_with_the_local_models_too(local_models):
    # The loosest threshold a request can choose: it is for the rules.
    picture = _read(_redact(_encode(_draw(NOTE)), score_threshold=0.5))
    assert "zorblat" not in picture and "please" in picture and "topicgardenfurniture" in picture
    # Every look is read once, with its lines kept apart
    assert local_models and len(local_models) == len(set(local_models)) and all("\n" in text for text in local_models)

    page = _read(_pages(utils.redact_pdf_base64(_pdf(_draw(NOTE))))[0])
    assert "zorblat" not in page and "topicgardenfurniture" in page


def test_without_the_local_models_the_english_model_searches_both_forms(monkeypatch):
    with_language_model = []
    rule_hits = pii_recognizers._rule_hits
    monkeypatch.setattr(pii_recognizers, "_rule_hits", lambda *args: with_language_model.append(args[3]) or rule_hits(*args))
    assert "zorblat" in _read(_redact(_encode(_draw(NOTE))))
    assert with_language_model and all(with_language_model)


def test_local_models_that_take_too_long_stop_the_picture(local_models, monkeypatch):
    monkeypatch.setattr(pii_local_model, "detect", lambda *_: pii_recognizers.check_deadline())
    monkeypatch.setattr(image_ocr, "find_codes", lambda _: [])
    find = image_ocr.find_private_text
    monkeypatch.setattr(image_ocr, "find_private_text", lambda *args, **options: time.sleep(0.1) or find(*args, **options))
    picture = np.asarray(_draw(NOTE))
    redactor = image_ocr.ImageTextRedactor(utils._get_presidio_analyzer())
    monkeypatch.setattr(image_ocr, "image_to_data", lambda *_: {
        "text": ["zorblat"], "conf": [90], "left": [10], "top": [10], "width": [90], "height": [20], "block_num": [1], "par_num": [1], "line_num": [1]})
    with pytest.raises(image_ocr.ReadingTimeout):
        redactor.redact(_draw(NOTE), source=picture, entities=["PERSON"], score_threshold=0.35, timeout_s=0.05)
    assert pii_recognizers.REDACTION_DEADLINE.get() is None


def test_numbers_in_table_columns_are_not_taken_for_one_long_number():
    font, image = ImageFont.load_default(26), Image.new("RGB", (1000, 260), "white")
    for row in range(5):
        for column in range(4):
            ImageDraw.Draw(image).text((40 + column * 240, 20 + row * 46), str(4021 + row * 37 + column * 411), font=font, fill="black")
    assert _redact(_encode(image)).getcolors() == image.getcolors()


def test_erased_parts_stay_erased_and_transparent_backgrounds_turn_white():
    image = _draw(["Lab report", "Result HIV positive", "Signed copy"]).convert("RGBA")
    pixels = np.array(image)
    pixels[70:110, :, 3] = 0  # erased in an editor: transparent, but the colours are still there
    text = _read(_redact(_encode(Image.fromarray(pixels))))
    assert "labreport" in text and "positive" not in text

    diagram = Image.new("RGBA", (400, 120), (0, 0, 0, 0))
    ImageDraw.Draw(diagram).text((20, 40), "Quarterly plan", font=ImageFont.load_default(34), fill="black")
    assert "quarterlyplan" in _read(_redact(_encode(diagram)))


def _ean13(digits: str) -> Image.Image:
    left = ["0001101", "0011001", "0010011", "0111101", "0100011", "0110001", "0101111", "0111011", "0110111", "0001011"]
    right = ["".join("10"[int(bit)] for bit in code) for code in left]
    parity = ["LLLLLL", "LLGLGG", "LLGGLG", "LLGGGL", "LGLLGG", "LGGLLG", "LGGGLL", "LGLGLG", "LGLGGL", "LGGLGL"][int(digits[0])]
    bars = "101" + "".join(left[int(d)] if p == "L" else right[int(d)][::-1] for d, p in zip(digits[1:7], parity))
    bars += "01010" + "".join(right[int(d)] for d in digits[7:]) + "101"
    row = np.repeat([0 if bar == "1" else 255 for bar in bars], 4).astype(np.uint8)
    return Image.fromarray(np.tile(row, (180, 1)))


def test_qr_codes_and_barcodes_cannot_be_scanned_afterwards():
    image = Image.new("RGB", (900, 760), "white")
    card = cv2.QRCodeEncoder.create().encode("BEGIN:VCARD N:Lee;Ann TEL:+14155550132 END:VCARD")
    image.paste(Image.fromarray(card).resize((300, 300), Image.Resampling.NEAREST), (60, 60))
    image.paste(_ean13("4006381333931"), (420, 480))

    def scan(picture):
        pixels = cv2.cvtColor(np.asarray(picture), cv2.COLOR_RGB2GRAY)
        return [cv2.QRCodeDetector().detectAndDecode(pixels)[0], cv2.barcode.BarcodeDetector().detectAndDecode(pixels)[0]]

    assert all(scan(image))
    assert scan(_redact(_encode(image))) == ["", ""]


@pytest.fixture
def portrait() -> Image.Image:
    """The public-domain portrait that comes with matplotlib."""
    folder = pathlib.Path(matplotlib.__file__).parent
    return Image.open(folder / "mpl-data/sample_data/grace_hopper.jpg").convert("RGB")


@pytest.mark.parametrize("settings", [
    {}, {"blur_strength": 0, "detection_strength": 0}, {"min_face_size_px": 4096, "min_neighbors": 50, "scale_factor": 2.0, "confidence_threshold": 99},
])
@pytest.mark.parametrize("turn", [0, 30, 180])
def test_a_face_is_covered_completely_whatever_the_settings(portrait, settings, turn):
    portrait = portrait.rotate(turn, fillcolor="white")

    covered, meta = utils.apply_face_blur(portrait, {"blur": True, **settings})

    assert meta["faces_blurred"] >= 1
    face = {0: (155, 105, 377, 327), 30: (150, 130, 330, 310), 180: (135, 273, 357, 495)}[turn]
    before, after = (np.asarray(picture.convert("L").crop(face), np.float32) for picture in (portrait, covered))
    assert before.std() > 30 and after.std() < 6


def test_two_pictures_at_once_do_not_mix_up_their_faces(portrait):
    pictures = [portrait.resize((size, size)) for size in (200, 340, 520, 760)] * 4
    alone = [utils.apply_face_blur(picture)[1]["faces_detected"] for picture in pictures]
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        together = [meta["faces_detected"] for _, meta in pool.map(utils.apply_face_blur, pictures)]
    assert min(alone) >= 1 and together == alone


@pytest.mark.parametrize("size", [(7000, 7000), (15_000, 15_000)])  # Pillow itself refuses the second
def test_a_small_file_with_too_many_pixels_is_refused_before_decoding(monkeypatch, size):
    bomb = _encode(Image.new("1", size, 1))
    with pytest.raises(utils.ImageLimitError) as error:
        utils.redact_base64_image(bomb)
    assert (error.value.code, error.value.status) == ("IMAGE_TOO_LARGE", 413)

    monkeypatch.setattr(Image.Image, "load", lambda self: pytest.fail("the picture was decoded"))
    with pytest.raises(SystemExit) as refused:  # what the other process did
        media_decoder.picture(base64.b64decode(bomb), "PNG", "40000000", "9000000")
    assert refused.value.code == media_decoder.TOO_MANY_PIXELS


def test_reading_stops_at_the_time_limit(monkeypatch):
    monkeypatch.setenv("PII_IMAGE_TIMEOUT_S", "0.01")
    with pytest.raises(utils.ImageLimitError) as error:
        utils.redact_base64_image(_encode(_draw()))
    assert (error.value.code, error.value.status) == ("IMAGE_REDACTION_TIMEOUT", 503)


def test_a_large_result_is_a_jpeg_and_is_labelled_as_one(monkeypatch):
    class Nothing:
        def redact(self, image, **_):
            return image

    monkeypatch.setattr(utils, "_get_image_redaction_runtime", lambda: ({"redactor": Nothing()}, True))
    noise = Image.fromarray(np.random.default_rng(1).integers(0, 255, (1800, 1800, 3), dtype=np.uint8))
    result = utils.redact_base64_image(_encode(noise, "JPEG", quality=30), faces_cfg={"blur": False})
    assert utils.image_media_type(result) == "image/jpeg"
    assert Image.open(io.BytesIO(base64.b64decode(result))).format == "JPEG"
    assert utils.image_media_type(_encode(_draw())) == "image/png"


# PDFs


def _pdf(*pages: Image.Image) -> str:
    output = io.BytesIO()
    pages[0].save(output, "PDF", save_all=True, append_images=list(pages[1:]), resolution=144)
    return base64.b64encode(output.getvalue()).decode("ascii")


def _pages(pdf_b64: str) -> list[Image.Image]:
    return [page.images[0].image.convert("RGB") for page in PdfReader(io.BytesIO(base64.b64decode(pdf_b64))).pages]


def test_pages_scanned_sideways_are_redacted():
    sideways, upside_down = _draw().rotate(90, expand=True), _draw().rotate(180, expand=True)
    assert [_still_readable(page) for page in _pages(utils.redact_pdf_base64(_pdf(sideways, upside_down)))] == [[], []]


def test_answers_typed_into_a_form_reach_the_model_redacted():
    writer = PdfWriter()
    page = writer.add_blank_page(400, 200)
    fields = ArrayObject()
    for name, value, y in (("colour", "dark green", 120), ("mail", "ann.lee@example.com", 60)):
        field = writer._add_object(DictionaryObject({
            NameObject("/Type"): NameObject("/Annot"), NameObject("/Subtype"): NameObject("/Widget"), NameObject("/FT"): NameObject("/Tx"),
            NameObject("/T"): TextStringObject(name), NameObject("/V"): TextStringObject(value), NameObject("/F"): FloatObject(4),
            NameObject("/DA"): TextStringObject("/Helv 20 Tf 0 g"), NameObject("/Rect"): ArrayObject(map(FloatObject, (20, y, 380, y + 30))),
        }))
        fields.append(field)
    page[NameObject("/Annots")] = fields
    helvetica = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"), NameObject("/BaseFont"): NameObject("/Helvetica")})
    writer._root_object[NameObject("/AcroForm")] = DictionaryObject({
        NameObject("/Fields"): fields, NameObject("/NeedAppearances"): NameObject("/true"), NameObject("/DA"): TextStringObject("/Helv 0 Tf 0 g"),
        NameObject("/DR"): DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/Helv"): writer._add_object(helvetica)})}),
    })
    output = io.BytesIO()
    writer.write(output)

    text = _read(_pages(utils.redact_pdf_base64(base64.b64encode(output.getvalue()).decode("ascii")))[0])

    assert "darkgreen" in text and "annlee" not in text


def test_a_huge_page_is_drawn_smaller_and_a_slow_document_is_refused(monkeypatch):
    writer = PdfWriter()
    writer.add_blank_page(14_000, 14_000)
    output = io.BytesIO()
    writer.write(output)
    huge = base64.b64encode(output.getvalue()).decode("ascii")
    sizes = []

    def redact(page, *_):
        sizes.append(page.size)
        return page

    monkeypatch.setattr(utils, "_redact_image", redact)
    utils.redact_pdf_base64(huge)
    assert sizes[0][0] * sizes[0][1] <= utils.MAX_REDACTED_IMAGE_PIXELS * 1.01

    monkeypatch.setenv("PII_PDF_TIMEOUT_S", "0")
    with pytest.raises(utils.PDFTimeLimitError):
        utils.redact_pdf_base64(_pdf(_draw()))


def test_grok_gets_every_page_or_an_error(monkeypatch):
    import ai_functions

    pages = ai_functions._pdf_pages_for_xai(_pdf(*[Image.new("RGB", (60, 60), "white")] * 12))
    assert len(pages) == 12
    monkeypatch.setenv("PII_PDF_MAX_PAGES", "11")
    with pytest.raises(ValueError, match="12 pages"):
        ai_functions._pdf_pages_for_xai(_pdf(*[Image.new("RGB", (60, 60), "white")] * 12))
