"""Black out personal data in the text of a picture, and codes that a phone can scan."""
from __future__ import annotations

import hashlib
import marshal
import re
import subprocess
import sys
import time
from collections.abc import Callable
from typing import NamedTuple

import cv2
import numpy as np

from pii_recognizers import REDACTION_DEADLINE, AccountResults, analyze_private_text
from utils import media_output

Quad = list[tuple[float, float]]  # the corners of an area

_BLOCK = "--psm 6 --oem 3"  # one block of lines
_SCATTERED = "--psm 11 --oem 3"  # pieces of text in any place
_LOCAL_CONTRAST = " -c thresholding_method=2"
_FEW_LETTERS = 10
_COULD_BE_PRIVATE = re.compile(r"[\d@]|[A-Z]")
_CARD_SHAPE = re.compile(r"(?<!\d)[2-6](?:\d[ -]?){12,18}(?!\d)")
# Tesseract often sees a space beside the "@": "ann.lee@ example.com"
_SPLIT_EMAIL = re.compile(r"[\w.+-]{1,64} ?@ ?[\w-]{1,63}(?:\.[\w-]{1,63}){1,5}")
_PLAIN_NUMBER = re.compile(r"[\d.,]+")
_STRONG = re.compile(r"@|(?:\d\D{0,2}){5}|https?:|www\.")
_picture_results = AccountResults(500)  # where the black boxes go, so that the send need not read the picture again


class _Word(NamedTuple):
    text: str
    confidence: float
    x: float
    y: float
    width: float
    height: float
    line: tuple[int, int, int]


class _View(NamedTuple):
    """The picture turned or straightened, and the way back to the original."""

    pixels: np.ndarray
    to_original: np.ndarray  # 2 x 3


class ReadingTimeout(RuntimeError):
    """The text of the picture could not be read within the time limit."""


def image_to_data(pixels: np.ndarray, config: str, timeout: float) -> dict[str, list]:
    """Tesseract's table of words, by column. A crafted picture can crash or take over Tesseract, so it
    runs as a media parser, and every box has to lie inside the picture."""
    height, width = pixels.shape[:2]
    header = b"%s\n%d %d\n255\n" % (b"P6" if pixels.ndim == 3 else b"P5", width, height)
    # Tesseract reads "stdin" byte by byte, which is slow. Linux has a second name for it.
    source = "/proc/self/fd/0" if sys.platform == "linux" else "stdin"
    # More threads find the same words and need more than twice the CPU time.
    command = ["env", "OMP_THREAD_LIMIT=1", "tesseract", source, "stdout", "-l", "eng", *config.split(), "-c", "tessedit_create_tsv=1"]
    table = media_output(command, header + pixels.tobytes(), timeout=timeout, max_bytes=8_000_000).decode("utf-8")
    head, page, *words = [line.split("\t") for line in table.rstrip("\n").split("\n")]  # even an empty page has its line
    data = {
        name: values if name == "text" else [int(float(value)) for value in values]
        for name, *values in zip(head, page, *words, strict=True)
    }
    for x, y, w, h in zip(data["left"], data["top"], data["width"], data["height"]):
        if not (0 <= x <= x + w <= width and 0 <= y <= y + h <= height):
            raise ValueError("Tesseract sent no valid table")
    return data


class ImageTextRedactor:
    def __init__(self, analyzer):
        self._analyzer = analyzer

    def redact(self, image, *, source, entities: list[str], score_threshold: float, timeout_s: float):
        """`image` with black boxes over the private text and the codes found in `source`."""
        from PIL import ImageDraw

        def find_spans(text: str, is_running_text: bool) -> list[tuple[int, int]]:
            # The local models take about a second for 1,000 characters, so they read one form of the text. What
            # they find is hidden whatever the threshold, which is for the scores of the rules.
            results = analyze_private_text(
                self._analyzer, text, language="en", entities=entities, score_threshold=score_threshold,
                with_models="elsewhere" if is_running_text else True,
            )
            spans = [(result.start, result.end) for result in results]
            if "EMAIL_ADDRESS" in entities:
                spans += [match.span() for match in _SPLIT_EMAIL.finditer(text)]
            return spans

        pixels = np.asarray(source)
        limit = REDACTION_DEADLINE.set(time.monotonic() + timeout_s)
        try:
            quads = marshal.loads(_picture_results.get(
                lambda: marshal.dumps([*find_private_text(pixels, find_spans, timeout_s=timeout_s), *find_codes(pixels)]),
                hashlib.sha256(pixels).digest(), pixels.shape, sorted(entities), score_threshold,
            ))
        except TimeoutError as exc:
            raise ReadingTimeout("Reading the picture takes too long") from exc
        finally:
            REDACTION_DEADLINE.reset(limit)
        redacted = image.copy()
        draw = ImageDraw.Draw(redacted)
        for quad in quads:
            draw.polygon([tuple(corner) for corner in quad], fill=(0, 0, 0), outline=(0, 0, 0))
        return redacted


def find_private_text(pixels: np.ndarray, find_spans: Callable[[str, bool], list[tuple[int, int]]], *, timeout_s: float) -> list[Quad]:
    """The areas of an RGB picture whose text find_spans() calls private."""
    reader = _Reader(find_spans, time.monotonic() + timeout_s)
    height, width = pixels.shape[:2]
    upright = _straightened(_View(pixels, np.array([[1.0, 0, 0], [0, 1, 0]])))
    words = reader.words(upright.pixels, _BLOCK)
    good, rest = _legible(words)
    if good >= 2 * rest and good > 0:
        return reader.private_quads(upright, words)

    # Little of it reads as text: a page on its side or its head, a poor copy, or a photo.
    turned = (
        _View(np.ascontiguousarray(np.rot90(pixels, 1)), np.array([[0.0, -1, width - 1], [1, 0, 0]])),
        _View(np.ascontiguousarray(np.rot90(pixels, 2)), np.array([[-1.0, 0, width - 1], [0, -1, height - 1]])),
        _View(np.ascontiguousarray(np.rot90(pixels, 3)), np.array([[0.0, 1, 0], [-1, 0, height - 1]])),
    )
    quads = reader.private_quads(upright, words)
    small = min(1.0, 1200 / max(height, width))  # enough to tell which way is up
    legible = [_legible(reader.words(view.pixels, _BLOCK, small))[0] for view in turned]
    if max(legible) > max(good, _FEW_LETTERS):
        view = _straightened(turned[legible.index(max(legible))])
        quads += reader.private_quads(view, reader.words(view.pixels, _BLOCK))
    return quads


class _Reader:
    def __init__(self, find_spans, deadline: float):
        self._find_spans = find_spans
        self._deadline = deadline

    def words(self, pixels: np.ndarray, config: str, scale: float = 1.0) -> list[_Word]:
        remaining = self._deadline - time.monotonic()
        if scale != 1:
            pixels = cv2.resize(pixels, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC if scale > 1 else cv2.INTER_AREA)
        try:
            data = image_to_data(pixels, config, max(remaining, 0.01))
        except subprocess.TimeoutExpired as exc:
            raise ReadingTimeout("Reading the picture takes too long") from exc
        return [
            _Word(
                text, float(data["conf"][i]),
                *(data[side][i] / scale for side in ("left", "top", "width", "height")),
                (data["block_num"][i], data["par_num"][i], data["line_num"][i]),
            )
            for i, text in enumerate(data["text"]) if text.strip()
        ]

    def private_quads(self, view: _View, words: list[_Word]) -> list[Quad]:
        """The private areas of a view, given its first reading. Small or faint print, white text on
        a coloured bubble and loose pieces need another look: only the bands that hold them get one."""
        pixels, size = view.pixels, max(view.pixels.shape)
        areas = _text_like_areas(pixels)
        boxes = self._private_boxes(words)
        good, rest = _legible(words)
        is_photo = good < _FEW_LETTERS

        def look_again(source: np.ndarray, config: str, scale: float, bands: list[tuple[int, int]]) -> None:
            nonlocal boxes, words
            more = _from_bands(self.words(np.concatenate([source[a:b] for a, b in bands]), config, scale), bands)
            boxes += self._private_boxes(more)
            words = words + more

        # A name or number that was read without confidence can be wrong in the letter that matters.
        unsure = [(w.y, w.y + w.height) for w in words if w.confidence < 60 and _COULD_BE_PRIVATE.search(w.text)]
        unread = _unread_rows(areas, words, pixels.shape)
        scale = min(2.0, 1600 / size) if is_photo else 2.0 if size <= 1600 else 1.0
        if unsure or unread:
            look_again(pixels, _SCATTERED + _LOCAL_CONTRAST, scale, _bands(unsure + unread, pixels.shape[0]))
            unread = _unread_rows(areas, words, pixels.shape)
        if unread and not is_photo and _is_colourful(pixels):
            look_again(pixels.min(axis=2), _SCATTERED, 1.0, _bands(unread, pixels.shape[0]))
            unread = _unread_rows(areas, words, pixels.shape)
        if not is_photo and (good < 4 * rest or 4 * len(unread) > len(areas)):
            look_again(_evenly_lit(pixels), _BLOCK, scale, [(0, pixels.shape[0])])
        return [_corners(box, view.to_original) for box in boxes]

    def _private_boxes(self, words: list[_Word]) -> list[tuple[float, float, float, float]]:
        """Every word that a private value touches, whole: OCR glues "Name:Ann" and quotes together."""
        boxes = set()
        # Searched once as running text, because a label and its value can stand apart, and once with
        # lines and columns kept apart, because two values can as well.
        for is_running_text in (True, False):
            text, starts = "", []
            for before, word in zip([None, *words], words):
                if before:
                    is_apart = before.line != word.line or word.x - before.x - before.width > 1.5 * word.height
                    text += "\n" if is_apart and not is_running_text else " "
                starts.append(len(text))
                text += word.text
            # One misread digit breaks the checksum of a card number, but not its shape.
            spans = [*self._find_spans(text, is_running_text), *(match.span() for match in _CARD_SHAPE.finditer(text))]
            for a, b in spans:
                touched = [word for word, start in zip(words, starts) if a < start + len(word.text) and start < b]
                if _are_columns(touched):
                    continue
                # Leaves and grass read as short words that nobody would call sure.
                if any(word.confidence >= 50 and len(word.text) > 2 for word in touched) or _STRONG.search(text[a:b]):
                    boxes.update((word.x, word.y, word.width, word.height) for word in touched)
        return list(boxes)


def _are_columns(words: list[_Word]) -> bool:
    """Numbers side by side in a table that only read like one long number."""
    return all(_PLAIN_NUMBER.fullmatch(word.text) for word in words) and any(
        before.line == word.line and word.x - before.x - before.width > 2 * word.height
        for before, word in zip(words, words[1:])
    )


def _legible(words: list[_Word]) -> tuple[int, int]:
    """Letters in words that Tesseract is sure of, and all others."""
    good = sum(len(word.text) for word in words if word.confidence >= 70 and len(word.text) > 2)
    return good, sum(len(word.text) for word in words) - good


def _corners(box: tuple[float, float, float, float], to_original: np.ndarray) -> Quad:
    """The corners of a word in the original picture, with a margin."""
    x, y, width, height = box
    margin = max(2.0, 0.15 * min(width, height))
    left, top, right, bottom = x - margin, y - margin, x + width + margin, y + height + margin
    corners = np.array([[left, top, 1], [right, top, 1], [right, bottom, 1], [left, bottom, 1]])
    return [tuple(corner) for corner in (corners @ to_original.T).tolist()]


def _straightened(view: _View) -> _View:
    """Turn lines of text that run askew back to horizontal: Tesseract loses them above 3 degrees."""
    height, width = view.pixels.shape[:2]
    scale = min(1.0, 600 / max(height, width))
    small = cv2.resize(cv2.cvtColor(view.pixels, cv2.COLOR_RGB2GRAY), None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    edges = cv2.morphologyEx(small, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8)).astype(np.float32)
    centre = (small.shape[1] / 2, small.shape[0] / 2)

    def line_contrast(angle: float) -> float:
        turned = cv2.warpAffine(edges, cv2.getRotationMatrix2D(centre, angle, 1), (small.shape[1], small.shape[0]))
        return float(np.square(np.diff(turned.sum(axis=1))).sum())

    angle = max(range(-20, 21, 2), key=line_contrast)
    angle = max((angle + step / 4 for step in range(-6, 7)), key=line_contrast)
    if abs(angle) < 1 or line_contrast(angle) < 1.2 * line_contrast(0):
        return view

    matrix = cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1)
    cos, sin = abs(matrix[0, 0]), abs(matrix[0, 1])
    new_width, new_height = int(width * cos + height * sin), int(width * sin + height * cos)
    matrix[:, 2] += (new_width - width) / 2, (new_height - height) / 2
    border = np.median(view.pixels[:, [0, -1]].reshape(-1, 3), axis=0).tolist()
    pixels = cv2.warpAffine(view.pixels, matrix, (new_width, new_height), flags=cv2.INTER_CUBIC, borderValue=border)
    back = np.vstack([cv2.invertAffineTransform(matrix), [0, 0, 1]])
    return _View(pixels, view.to_original @ back)


def _text_like_areas(pixels: np.ndarray) -> list[tuple[int, int, int, int]]:
    """Boxes full of short strokes. Most are lines of text."""
    strokes = np.max([cv2.morphologyEx(pixels[..., i], cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8)) for i in range(3)], axis=0)
    lines = cv2.morphologyEx((strokes > 40).astype(np.uint8), cv2.MORPH_CLOSE, np.ones((3, 13), np.uint8))
    _, _, stats, _ = cv2.connectedComponentsWithStats(lines, connectivity=8)
    return [(x, y, w, h) for x, y, w, h, area in stats[1:].tolist() if 6 <= h <= 200 and w >= 8 and area > 0.25 * w * h]


def _unread_rows(areas: list[tuple[int, int, int, int]], words: list[_Word], shape: tuple[int, ...]) -> list[tuple[int, int]]:
    """Where text-like areas stand (from, to) of which less than half was read with confidence."""
    read = np.zeros(shape[:2], np.uint8)
    previous = None
    for word in words:
        if word.confidence < 60:
            previous = None
            continue
        left = word.x
        if previous and previous.line == word.line and 0 < left - previous.x - previous.width < 2.5 * word.height:
            left = previous.x + previous.width  # the space between two words of a line
        read[max(0, int(word.y - 2)):int(word.y + word.height) + 3, max(0, int(left - 2)):int(word.x + word.width) + 3] = 1
        previous = word
    return [(y, y + h) for x, y, w, h in areas if read[y:y + h, x:x + w].mean() < 0.5]


def _bands(rows: list[tuple[float, float]], height: int) -> list[tuple[int, int]]:
    """Full-width bands around the rows, without overlap."""
    bands: list[tuple[int, int]] = []
    for top, bottom in sorted(rows):
        margin = 8 + (bottom - top) / 2
        top, bottom = max(0, int(top - margin)), min(height, int(bottom + margin) + 1)
        if bands and top <= bands[-1][1]:
            bands[-1] = (bands[-1][0], max(bands[-1][1], bottom))
        else:
            bands.append((top, bottom))
    return bands


def _from_bands(words: list[_Word], bands: list[tuple[int, int]]) -> list[_Word]:
    """Words read from a stack of bands, back at their place in the picture."""
    placed = []
    for word in words:
        middle, start = word.y + word.height / 2, 0
        for top, bottom in bands:
            if middle < start + bottom - top or (top, bottom) == bands[-1]:
                placed.append(word._replace(y=word.y - start + top))
                break
            start += bottom - top
    return placed


def _evenly_lit(pixels: np.ndarray) -> np.ndarray:
    """A photo of a page without its shadows and grain: how much darker each spot is than the paper."""
    gray = cv2.cvtColor(pixels, cv2.COLOR_RGB2GRAY)
    paper = cv2.medianBlur(cv2.dilate(gray, np.ones((7, 7), np.uint8)), 51)
    return cv2.medianBlur(cv2.normalize(255 - cv2.absdiff(gray, paper), None, 0, 255, cv2.NORM_MINMAX), 3)


def _is_colourful(pixels: np.ndarray) -> bool:
    small = pixels[::4, ::4].astype(np.int16)
    return bool((small.max(axis=2) - small.min(axis=2) > 60).mean() > 0.01)


def find_codes(pixels: np.ndarray) -> list[Quad]:
    """QR codes and one-dimensional barcodes. OpenCV finds no PDF417, Aztec or Data Matrix codes."""
    gray = cv2.cvtColor(pixels, cv2.COLOR_RGB2GRAY)
    quads = []
    found, codes = cv2.QRCodeDetectorAruco().detectMulti(gray)
    for corners in codes if found else ():
        centre = corners.mean(axis=0)
        quads.append((centre + (corners - centre) * 1.1).tolist())
    found, codes = cv2.barcode.BarcodeDetector().detectMulti(gray)
    for corners in codes if found else ():
        quads.append(_whole_bars(gray, corners).tolist())
    return quads


def _whole_bars(gray: np.ndarray, corners: np.ndarray) -> np.ndarray:
    """OpenCV reports a strip across the bars. One uncovered row is enough to scan the code, so
    follow the bars up and down for as long as the pattern stays the same."""
    top_left, top_right, bottom_right, bottom_left = _across_the_bars(gray, corners.astype(np.float32))
    down = (bottom_left - top_left + bottom_right - top_right) / 2
    tall = np.float32([top_left - 4 * down, top_right - 4 * down, bottom_right + 4 * down, bottom_left + 4 * down])
    columns, rows = 256, 360
    target = np.float32([[0, 0], [columns, 0], [columns, rows], [0, rows]])
    strip = cv2.warpPerspective(gray, cv2.getPerspectiveTransform(tall, target), (columns, rows), borderMode=cv2.BORDER_REPLICATE).astype(np.float32)
    strip -= strip.mean(axis=1, keepdims=True)
    middle = strip[rows // 2 - 5:rows // 2 + 5].mean(axis=0)
    likeness = strip @ middle / (np.linalg.norm(strip, axis=1) * np.linalg.norm(middle) + 1e-6)
    first = last = rows // 2
    while first > 0 and likeness[max(0, first - 6):first].max() > 0.5:
        first -= 1
    while last < rows - 1 and likeness[last + 1:last + 7].max() > 0.5:
        last += 1
    height, side = np.linalg.norm(down) * 9 / rows, (top_right - top_left) * 0.05
    along = down / (np.linalg.norm(down) + 1e-6)
    start, stop = along * (first * height), along * (last * height)
    return np.array([tall[0] + start - side, tall[1] + start + side, tall[1] + stop + side, tall[0] + stop - side])


def _across_the_bars(gray: np.ndarray, corners: np.ndarray) -> np.ndarray:
    """The corners in an order in which the first side crosses the bars."""
    def changes(order: np.ndarray) -> float:
        square = np.float32([[0, 0], [64, 0], [64, 64], [0, 64]])
        patch = cv2.warpPerspective(gray, cv2.getPerspectiveTransform(order, square), (64, 64)).astype(np.float32)
        return float(np.abs(np.diff(patch, axis=1)).sum())

    return max((corners, np.roll(corners, 1, axis=0)), key=changes)
