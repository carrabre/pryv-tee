"""Pictures and PDFs through the real redactor. The result is read back with OCR, upright and turned."""
from __future__ import annotations

import base64
import io
import pathlib
import re

import cv2
import matplotlib
import numpy as np
import pytesseract
import pytest
from PIL import Image, ImageDraw, ImageFont, ImageOps
from presidio_analyzer import RecognizerResult
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, FloatObject, NameObject, TextStringObject

import image_ocr
import media_decoder
import picture_reader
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


def _box(left, top, right, bottom):
    return [[left, top], [right, top], [right, bottom], [left, bottom]]


@pytest.mark.parametrize("words", [["nadia.seidl@", "proton.me"], ["nadia_seidl", "@", "proton.me"]])
def test_an_address_that_was_read_in_pieces_is_covered_whole(monkeypatch, words):
    boxes = [_box(10 + 150 * index, 20, 150 + 150 * index, 50) for index in range(len(words))]
    monkeypatch.setattr(image_ocr, "read_picture", lambda *_: {
        "faces": [], "codes": [], "unread": [], "words": [[" ", word, box] for word, box in zip(words, boxes)]})
    result = np.asarray(_redact(_encode(Image.new("RGB", (500, 200), "white"))).convert("L"))

    for index in range(len(words)):
        assert result[25:45, 15 + 150 * index:145 + 150 * index].max() < 10


# Other scripts, and writing that cannot be read


def _covered(before: Image.Image, after: Image.Image, area) -> float:
    """The share of the ink in an area that black covers."""
    before, after = (np.asarray(image.convert("L").crop(area)) for image in (before, after))
    return float((after[before < 200] < 10).mean())


def _page(*lines: str) -> Image.Image:
    """In DejaVu Sans, which comes with matplotlib and has more letters than Pillow's own font."""
    font = ImageFont.truetype(str(pathlib.Path(matplotlib.__file__).parent / "mpl-data/fonts/ttf/DejaVuSans.ttf"), 30)
    page = Image.new("RGB", (900, 40 + 70 * len(lines)), "white")
    ImageDraw.Draw(page).multiline_text((30, 30), "\n".join(lines), font=font, fill="black", spacing=30)
    return page


@pytest.mark.parametrize("lines", [
    ["Имя: Людмила Астахова", "Адрес: Тверь, Садовый бульвар, 11", "Она любит читать книги"],
    ["Όνομα: Ουρανία Βλάχου", "Διεύθυνση: Δάφνης 7, Ιωάννινα", "Το μάθημα αρχίζει αύριο"],
    ["Población: Málaga", "Teléfono: 612 345 678", "Größe, œuvre, żółć, çiçek"],
])
def test_other_alphabets_are_read_letter_by_letter(monkeypatch, lines):
    texts = []
    monkeypatch.setattr(image_ocr, "analyze_private_text", lambda _, text, **__: texts.append(text) or [])
    page = _page(*lines)
    assert _redact(_encode(page)).getcolors() == page.getcolors()  # nothing was called private, and nothing stayed unread
    assert texts[0].split() == " ".join(lines).split()


def test_a_script_without_a_reader_is_covered():
    page = _page("שם: תהילה גולן", "כתובת: רחוב הרימון", "Topic: garden furniture")
    result = _redact(_encode(page))
    assert _covered(page, result, (0, 0, 900, 140)) > 0.9
    assert "topicgardenfurniture" in _read(result)


def test_writing_that_cannot_be_read_is_covered():
    page = _draw(["Topic: garden furniture", "Friederike Lee", "sends her regards"], size=40)
    name = (30, 85, 350, 145)
    page.paste(ImageOps.mirror(page.crop(name)), name[:2])  # a model may read mirror writing, the reader does not

    result = _redact(_encode(page))

    assert _covered(page, result, name) > 0.95
    assert "topicgardenfurniture" in _read(result)


def _reading(*letters, ink=slice(None), columns=480, right_to_left=False):
    """as_words() of letters with their confidence and column, on a line whose ink is where `ink` says."""
    drawn = np.zeros(columns, bool)
    drawn[ink] = True
    for _, _, column in letters:
        drawn[column - 10:column + 10] = True
    line = picture_reader.Line(np.array([240.0, 24]), np.array([1.0, 0]), 480.0, 48.0)
    return picture_reader.as_words(line, [letter for letter in letters], drawn, right_to_left)


def test_a_whole_scene_is_not_taken_for_unreadable_writing(monkeypatch):
    def line(length, height):
        return picture_reader.Line(np.array([400.0, 250]), np.array([1.0, 0]), length, height)

    def readings(quality):
        monkeypatch.setattr(picture_reader, "best_readings", lambda _, lines: ([
            picture_reader.Reading(line, [], quality, [(0.0, 1.0)]) for line in lines], "LATIN"))
        found, _ = picture_reader.read_all(np.zeros((500, 800, 3), np.uint8), [line(600.0, 400.0), line(300.0, 100.0)])
        return [reading.line.height for reading in found]

    assert readings(20) == [100.0]  # so that a photo does not come out black
    assert readings(99) == [400.0, 100.0]


def test_a_line_is_cut_into_words_where_its_ink_has_gaps():
    row = [("n", 99, 20), ("r", 99, 45), ("7", 99, 100), ("B", 99, 300), ("東", 99, 420), ("京", 99, 445)]
    words = _reading(*row, ink=slice(0, 0)).words
    # A gap in the row is a column. The reader left out the space before the 7. Chinese has none.
    assert [(word.separator, word.text) for word in words] == [("", "nr"), (" ", "7"), ("\t", "B"), ("\t", "東"), ("", "京")]
    assert words[0].start == 0 and words[-1].stop == 1
    assert all(before.stop == after.start for before, after in zip(words, words[1:]))


def test_what_a_reader_skips_or_doubts_is_unread():
    sure = [("A", 99, 20), ("n", 99, 45), ("n", 99, 70)]
    assert _reading(*sure, ink=slice(0, 0)).unread == []
    # Ink without letters makes the line doubtful, so all of it is covered
    skipped = _reading(*sure, ink=slice(200, 480))
    assert skipped.quality < picture_reader.LINE_SURE and skipped.unread == [(10 / 480, 80 / 480), (200 / 480, 1)]
    # One doubtful word in a good line
    row = [*sure, *((letter, 99, 150 + 25 * index) for index, letter in enumerate("lives here")), ("x", 60, 440), ("y", 60, 462)]
    (first, last), = _reading(*row, ink=slice(0, 0)).unread
    assert 395 / 480 < first < 435 / 480 and last > 470 / 480


def test_arabic_words_come_in_the_order_in_which_they_are_read():
    # "14 شارع" as a reader gives it, from left to right
    row = [("ع", 99, 20), ("ر", 99, 45), ("ا", 99, 70), ("ش", 99, 95), (" ", 99, 120), ("1", 99, 150), ("4", 99, 175)]
    assert [(word.separator, word.text) for word in _reading(*row, ink=slice(0, 0), right_to_left=True).words] == [("", "14"), (" ", "شارع")]


@pytest.mark.parametrize("word, expected", [
    ("Наrriеt", "Harriet"), ("Cтeпaн", "Степан"), ("Αnn", "Ann"), ("Oυρανία", "Ουρανία"), ("Анна", "Анна"), ("Ann", "Ann"), ("№5a", "№5a"),
])
def test_a_word_has_letters_of_one_alphabet(word, expected):
    assert picture_reader.in_one_alphabet(word) == expected


def test_one_foreign_letter_among_digits_is_a_misreading():
    def reading(text):
        return picture_reader.Reading(None, [picture_reader.Word("", text, 99, 0, 1)], 99, [])

    assert picture_reader.is_plausible(reading("tel 555 0149")) and picture_reader.is_plausible(reading("г. Тверь, 11"))
    assert not picture_reader.is_plausible(reading("555 の/グ6"))


@pytest.mark.parametrize("rise", [-60, -30, 0, 30, 60])  # up to 6 degrees
def test_lines_are_first_read_from_left_to_right(monkeypatch, rise):
    corners = [np.float32([[20, 100 * row + rise + 30], [20, 100 * row + rise], [620, 100 * row], [620, 100 * row + 30]]) for row in (1, 2)]
    monkeypatch.setattr(picture_reader, "find_writing", lambda _: corners)
    assert all(line.along[0] > 0.9 for line in picture_reader.find_lines(np.zeros((400, 640, 3), np.uint8)))


def test_neighbours_in_a_row_become_one_line_and_duplicates_go():
    def line(left, right, y, height=30.0):
        return picture_reader.Line(np.array([(left + right) / 2, y]), np.array([1.0, 0.0]), float(right - left), height)

    # Two words, the same again as an enlarged look sees them, a column far to the right, and the next row
    lines = picture_reader.joined([line(10, 100, 50), line(115, 400, 50), line(20, 90, 51, 22), line(200, 395, 49, 34), line(700, 800, 50), line(10, 300, 95)])

    assert sorted((round(found.centre[0] - found.length / 2), round(found.centre[0] + found.length / 2)) for found in lines) == [(10, 300), (10, 400), (700, 800)]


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
    assert len(local_models) == 1 and "\n" in local_models[0]  # they read a picture once, with its lines kept apart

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
    words = [["", "zorblat", _box(10, 10, 100, 30)]]
    monkeypatch.setattr(image_ocr, "read_picture", lambda *_: {"faces": [], "codes": [], "unread": [], "words": words})
    redactor = image_ocr.ImageTextRedactor(utils._get_presidio_analyzer())
    with pytest.raises(image_ocr.ReadingTimeout):
        redactor.redact(_draw(NOTE), face_search=None, face_padding=0, entities=["PERSON"], score_threshold=0.35, timeout_s=0)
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
    covered = _redact(_encode(portrait), faces_cfg={"blur": True, **settings})
    face = {0: (155, 105, 377, 327), 30: (150, 130, 330, 310), 180: (135, 273, 357, 495)}[turn]
    before, after = (np.asarray(picture.convert("L").crop(face), np.float32) for picture in (portrait, covered))
    # The stars on the flag beside her count as writing that cannot be read, so a corner can be black.
    assert before.std() > 30 and after[after > 0].std() < 6


def test_a_face_stays_visible_only_if_that_is_asked_for(portrait):
    face = (200, 105, 377, 327)
    assert _redact(_encode(portrait), faces_cfg={"blur": False}).crop(face).tobytes() == portrait.crop(face).tobytes()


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


@pytest.mark.parametrize("fmt_name", ["PDF417", "Aztec", "DataMatrix"])
def test_2d_barcodes_beyond_qr_are_found_by_picture_reader(fmt_name):
    import picture_reader

    zxingcpp = pytest.importorskip("zxingcpp")
    fmt = getattr(zxingcpp.BarcodeFormat, fmt_name)
    barcode = zxingcpp.create_barcode("DL:D8968528 NAME:ANN LEE", fmt)
    rendered = zxingcpp.write_barcode_to_image(barcode, scale=3)
    bc_img = Image.fromarray(np.asarray(rendered)).convert("RGB")
    canvas = Image.new("RGB", (max(400, bc_img.width + 120), max(300, bc_img.height + 120)), "white")
    canvas.paste(bc_img, (60, 60))
    pixels = np.asarray(canvas)
    quads = picture_reader.find_codes(pixels)
    assert quads, f"find_codes missed {fmt_name}"
    # Covering the returned quads must make the barcode unscannable.
    masked = pixels.copy()
    for quad in quads:
        cv2.fillConvexPoly(masked, np.array(quad, dtype=np.int32), (0, 0, 0))
    assert zxingcpp.read_barcodes(masked) == []


def test_yunet_detects_dark_occluded_and_small_crowd_faces(portrait):
    import picture_reader

    assert picture_reader._verified_yunet_path() is not None
    arr = np.asarray(portrait)
    cx, cy = (155 + 377) / 2, (105 + 327) / 2

    def hits(boxes, tx, ty):
        return any(x0 <= tx <= x1 and y0 <= ty <= y1 for x0, y0, x1, y1 in boxes)

    dark = np.clip(arr.astype(np.float32) * 0.2, 0, 255).astype(np.uint8)
    assert hits(picture_reader.find_faces(dark, 1.05, 3, 1400), cx, cy)

    masked = arr.copy()
    cv2.rectangle(masked, (175, 225), (355, 335), (160, 200, 235), -1)
    assert hits(picture_reader.find_faces(masked, 1.05, 3, 1400), cx, cy)

    # Large foreground face + tiny 15 px background face in one frame
    canvas = np.full((900, 1200, 3), 210, dtype=np.uint8)
    canvas[100:700, 50:562] = arr
    sc = 15 / 222.0
    small = cv2.resize(arr, (int(512 * sc), int(600 * sc)), interpolation=cv2.INTER_AREA)
    canvas[250:250 + small.shape[0], 900:900 + small.shape[1]] = small
    boxes = picture_reader.find_faces(canvas, 1.05, 3, 1400)
    assert hits(boxes, 50 + cx, 100 + cy)
    assert hits(boxes, 900 + cx * sc, 250 + cy * sc)
