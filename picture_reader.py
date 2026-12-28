"""Reads one picture in a process of its own that holds nothing else.

    picture_reader.py MODELS WIDTH HEIGHT [SCALE_FACTOR MIN_NEIGHBORS WORKING_SIZE]

MODELS is the directory with the files of pii_model_files.py. The RGB pixels come from standard input.
Standard output gets JSON:

    faces   [left, top, right, bottom] of each face, if the last three arguments say how to look for them
    codes   the corners of each QR code and barcode
    words   [what stands between it and the word before, text, corners] of each word, in reading order.
            That is nothing, a space, a tab for a gap in the row, or a newline.
    unread  the corners of each piece of writing that could not be read

image_ocr.py starts this script and does not trust its answer: a crafted picture may have taken it over.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
import unicodedata
from functools import lru_cache
from typing import NamedTuple

import cv2
import numpy as np

cv2.setNumThreads(1)

FINDER = "finder"
FINDER_SIDE = 1280  # it sees the picture, and then enlarged parts of it, at most this wide and high
FINDER_ZOOM = 2.0  # it sees no part larger than this,
ENLARGED_SIDE = 1920  # nor larger than if the whole picture had this size
FINDER_THRESHOLDS = 0.2, 0.45  # of a pixel and of a whole piece of writing: the publisher's
UNCLIP = 1.4  # and how far writing reaches beyond its middle
FINDER_MEAN, FINDER_SPREAD = np.float32([0.485, 0.456, 0.406]), np.float32([0.229, 0.224, 0.225])
JOIN_GAP = 1.0  # line heights between two pieces of a row that are read as one line
LINE_HEIGHT = 48  # what the readers expect
STEP = 8  # they give one answer for so many columns
BATCH_COLUMNS = 2000  # of lines of similar length that are read together
REACH = 0.9 * LINE_HEIGHT  # columns on each side of the middle of a letter that belong to it
SURE = 85  # out of 100, for a word
LINE_SURE = 90  # for a line: what it read right mostly has more, and a script that it does not know far less
LARGEST_UNREAD = 0.15  # of the longer side. The finder can take a whole scene for one letter; writing that large would be read
QUICK = "latin-cjk-quick"  # reads clean print as well as MAIN in a fifth of the time,
QUICK_SURE = 98  # and passes on every line below this
MAIN = "latin-cjk"  # reads all Latin alphabets, Chinese and Japanese
OTHERS = {  # a script, as Unicode names its letters, and the reader for it, which also knows English
    "CYRILLIC": "cyrillic", "GREEK": "greek", "ARABIC": "arabic", "DEVANAGARI": "devanagari", "THAI": "thai",
    "HANGUL": "korean", "TAMIL": "tamil", "TELUGU": "telugu",
}
RIGHT_TO_LEFT = "ARABIC"
WITHOUT_SPACES = re.compile("[\u0e00-\u0e7f\u2e80-\u9fff\uf900-\ufaff\uff00-\uffef]")  # Thai, Chinese and Japanese
FOREIGN_LETTER = "[^\\W\\d_A-Za-z\u00aa-\u024f\u1e00-\u1eff]"  # no Latin one
TWINS = {  # the letters of an alphabet, and those Latin ones that look the same
    "[\u0400-\u04ff]": ("ABCEHIKMOPTXaceiopxy", "АВСЕНІКМОРТХасеіорху"), "[\u0370-\u03ff]": ("ABEZHIKMNOPTYXo", "ΑΒΕΖΗΙΚΜΝΟΡΤΥΧο"),
}
models = ""  # the directory


class Line(NamedTuple):
    """Writing in one row. The vector `along` has length 1 and points where the writing goes on."""

    centre: np.ndarray
    along: np.ndarray
    length: float
    height: float

    @property
    def down(self) -> np.ndarray:
        return np.array([-self.along[1], self.along[0]])

    def turned(self) -> Line:
        return self._replace(along=-self.along)

    def corners(self, start: float = 0, stop: float = 1) -> list[list[float]]:
        """Of the part between two shares of its length."""
        top = self.centre - self.down * self.height / 2
        first, last = (top + self.along * self.length * (share - 0.5) for share in (start, stop))
        below = self.down * self.height
        return [point.round(1).tolist() for point in (first, last, last + below, first + below)]


class Word(NamedTuple):
    separator: str  # what stands before it in its line: nothing, a space, or a tab for a gap
    text: str
    confidence: float
    start: float  # shares of the length of its line
    stop: float


class Reading(NamedTuple):
    line: Line
    words: list[Word]
    quality: float  # the average confidence of the letters, times the share of the ink that they explain
    unread: list[tuple[float, float]]  # parts with ink that no sure word covers


def model(name: str):
    os.environ["ORT_DISABLE_TELEMETRY"] = "1"  # as in pii_local_model.py: this process gets none of the app's settings
    import onnxruntime

    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = options.inter_op_num_threads = 1  # more gain little, and slow down other pictures
    options.enable_cpu_mem_arena = options.enable_mem_pattern = False  # a third less memory at the same speed
    options.log_severity_level = 3  # errors only
    session = onnxruntime.InferenceSession(os.path.join(models, f"{name}.onnx"), options, providers=["CPUExecutionProvider"])
    return lambda batch: session.run(None, {session.get_inputs()[0].name: batch})[0]


def find_writing(pixels: np.ndarray) -> list[np.ndarray]:
    """The corners of each piece of writing. Large writing is found in the whole picture, small print only
    enlarged. That happens part by part, because the finder's memory grows with what it sees at once, and only
    for parts with strokes that the first look does not explain."""
    height, width = pixels.shape[:2]
    finder = model(FINDER)

    def look(scale: float, left: int = 0, top: int = 0, right: int = width, bottom: int = height) -> list[np.ndarray]:
        part = pixels[top:bottom, left:right]
        size = tuple(max(32, round(side * scale / 32) * 32) for side in (right - left, bottom - top))
        part = cv2.resize(part, size, interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
        likely = finder(((part[..., ::-1] / np.float32(255) - FINDER_MEAN) / FINDER_SPREAD).transpose(2, 0, 1)[None])[0, 0]
        return [quad * ((right - left) / size[0], (bottom - top) / size[1]) + (left, top) for quad in pieces(likely)]

    whole = min(1.0, FINDER_SIDE / max(height, width))
    enlarged = min(FINDER_ZOOM, ENLARGED_SIDE / max(height, width))
    quads = look(whole)
    if enlarged > whole:
        margin = round(48 / enlarged)  # so that each line of small print is whole in one of the parts
        columns, rows = (np.linspace(0, side, math.ceil(side * enlarged / FINDER_SIDE) + 1).astype(int) for side in (width, height))
        rest = strokes_outside(pixels, quads)
        for left, right in zip(columns, columns[1:]):
            for top, bottom in zip(rows, rows[1:]):
                if any(left < x < right and top < y < bottom for x, y in rest):
                    quads += look(enlarged, max(0, left - margin), max(0, top - margin), min(width, right + margin), min(height, bottom + margin))
    return quads


def pieces(likely: np.ndarray) -> list[np.ndarray]:
    """The corners of each piece of writing, given how likely each pixel is part of the middle of one."""
    quads = []
    for outline in cv2.findContours((likely > FINDER_THRESHOLDS[0]).astype(np.uint8), cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[0][:3000]:
        centre, (width, height), angle = cv2.minAreaRect(outline)
        if min(width, height) < 3:
            continue
        x, y, w, h = cv2.boundingRect(outline)
        inside = cv2.fillPoly(np.zeros((h, w), np.uint8), [outline - (x, y)], 1)
        if cv2.mean(likely[y:y + h, x:x + w], inside)[0] >= FINDER_THRESHOLDS[1]:
            margin = UNCLIP * width * height / (width + height)
            quads.append(cv2.boxPoints((centre, (width + margin, height + margin), angle)))
    return quads


def strokes_outside(pixels: np.ndarray, quads: list[np.ndarray]) -> list[tuple[float, float]]:
    """The centres of areas full of short strokes, as writing has them, outside these quads."""
    strokes = np.max([cv2.morphologyEx(pixels[..., colour], cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8)) for colour in range(3)], axis=0)
    strokes = cv2.morphologyEx((strokes > 40).astype(np.uint8), cv2.MORPH_CLOSE, np.ones((3, 13), np.uint8))
    for quad in quads:
        cv2.fillPoly(strokes, [np.round(quad).astype(np.int32)], 0)
    _, _, areas, centres = cv2.connectedComponentsWithStats(strokes, connectivity=8)
    return [
        (x, y) for (_, _, width, height, area), (x, y) in zip(areas[1:].tolist(), centres[1:].tolist())
        if 5 <= height <= 200 and width >= 8 and area > 0.25 * width * height
    ]


def find_lines(pixels: np.ndarray) -> list[Line]:
    quads = find_writing(pixels)
    sides = [sorted((quad[2] - quad[1], quad[1] - quad[0]), key=np.linalg.norm) for quad in quads]
    # Most of the writing tells which way short words run: one of three letters can be higher than wide.
    votes = np.zeros(180)
    for _, long in sides:
        votes[round(np.degrees(np.arctan2(long[1], long[0]))) % 180] += np.linalg.norm(long)
    angle = np.argmax(sum(np.roll(votes, step) for step in range(-3, 4)))
    angle = np.radians(angle - 180 if angle > 135 else angle)  # to the right, not upside down, if it rises a little
    main = np.array([np.cos(angle), np.sin(angle)])
    lines = []
    for quad, (short, long) in zip(quads, sides):
        height, length = np.linalg.norm(short), np.linalg.norm(long)
        if height < 4:
            continue
        if length < 2 * height and abs(long @ main) / length < abs(short @ main) / height:
            long, height, length = short, length, height
        along = long / length
        lines.append(Line(quad.mean(axis=0), along if along @ main >= 0 else -along, float(length), float(height) * 1.1))
    return joined(lines)


def joined(lines: list[Line]) -> list[Line]:
    """Without the pieces that an enlarged look found again, and with neighbours in a row as one line."""
    result: list[Line] = []
    for piece in sorted(lines, key=lambda line: -line.length):
        while True:
            for index, line in enumerate(result):
                corners = (np.array(piece.corners()) - line.centre) @ np.column_stack([line.along, line.down])
                (left, top), (right, bottom) = corners.min(axis=0), corners.max(axis=0)
                half = np.array([line.length, line.height]) / 2
                shared = max(0, min(right, half[0]) - max(left, -half[0])) * max(0, min(bottom, half[1]) - max(top, -half[1]))
                if shared > 0.6 * (right - left) * (bottom - top):
                    break  # the same writing again
                offset, height = (piece.centre - line.centre) @ line.down, max(piece.height, line.height)
                if (
                    max(left, -right) - half[0] < JOIN_GAP * line.height and abs(offset) < 0.2 * height
                    and piece.along @ line.along > 0.99 and min(piece.height, line.height) > 0.6 * height
                ):
                    first, last = min(left, -half[0]), max(right, half[0])
                    centre = line.centre + line.along * (first + last) / 2 + line.down * offset * piece.length / (piece.length + line.length)
                    piece = Line(centre, line.along, float(last - first), height)
                    del result[index]
                    index = None
                    break
            else:
                result.append(piece)
                break
            if index is not None:
                break
    return result


def cut_out(pixels: np.ndarray, line: Line) -> np.ndarray:
    """The line level and LINE_HEIGHT high, in colour."""
    while line.height > 2 * LINE_HEIGHT:  # warpAffine() would skip pixels
        pixels = cv2.resize(pixels, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)
        line = Line(line.centre / 2, line.along, line.length / 2, line.height / 2)
    size = max(LINE_HEIGHT // 2, round(line.length * LINE_HEIGHT / line.height)), LINE_HEIGHT
    corner = np.array(line.corners()[0])
    matrix = np.column_stack([line.along * line.length / size[0], line.down * line.height / size[1], corner])
    return cv2.warpAffine(pixels, matrix, size, flags=cv2.INTER_CUBIC | cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_REPLICATE)


def ink_of(strip: np.ndarray) -> np.ndarray:
    """Whether there is any ink, for each column."""
    # White on a coloured bubble can have hardly any contrast in one of the colours.
    grey = max((strip[..., colour].astype(np.float32) for colour in range(3)), key=np.std)
    dark, paper, light = np.percentile(grey, (1, 50, 99))
    if light - paper > paper - dark:
        grey, dark, paper = -grey, -light, -paper
    return ((grey - dark) / max(paper - dark, 20) < 0.5).any(axis=0)


@lru_cache(maxsize=1)  # the memory of one is enough
def reader(name: str):
    """A model that reads lines, and its alphabet: nothing, the letters, a space."""
    with open(os.path.join(models, f"{name}.yml"), encoding="utf-8") as file:
        letters = file.read().partition("character_dict:\n")[2].splitlines()
    letters = [letter[4:] for letter in letters]
    letters = [letter[1:-1].replace("''", "'") if len(letter) > 2 and letter[0] == "'" else letter for letter in letters]
    return model(name), ["", *letters, " "]


def read(pixels: np.ndarray, lines: list[Line], name: str) -> list[Reading]:
    scores_of, alphabet = reader(name)
    strips = [cut_out(pixels, line) for line in lines]
    readings: dict[int, Reading] = {}
    todo = sorted(range(len(lines)), key=lambda index: strips[index].shape[1])
    while todo:
        width = STEP * math.ceil(strips[todo[-1]].shape[1] / STEP)
        now, todo = todo[-max(1, BATCH_COLUMNS // width):], todo[:-max(1, BATCH_COLUMNS // width)]
        batch = np.zeros((len(now), 3, LINE_HEIGHT, width), np.float32)
        for row, index in enumerate(now):
            batch[row, ..., :strips[index].shape[1]] = strips[index][..., ::-1].transpose(2, 0, 1) / np.float32(127.5) - 1
        scores = scores_of(batch)
        for index, best, confidence in zip(now, scores.argmax(axis=2), scores.max(axis=2) * 100):
            starts = np.flatnonzero((best > 0) & (np.r_[0, best[:-1]] != best))  # a letter lasts until another answer
            stops = [next((after for after in range(start, len(best)) if best[after] != best[start]), len(best)) for start in starts]
            letters = [(alphabet[best[a]], float(confidence[a:b].max()), (a + b) / 2 * STEP) for a, b in zip(starts, stops)]
            readings[index] = as_words(lines[index], letters, ink_of(strips[index]), name == OTHERS[RIGHT_TO_LEFT])
    return [readings[index] for index in range(len(lines))]


def as_words(line: Line, letters: list[tuple[str, float, float]], ink: np.ndarray, right_to_left: bool) -> Reading:
    """The words of a line from its letters, their confidence and the column in which each stands."""
    columns = len(ink)
    seen = [(letter, confidence, min(position, columns - 1)) for letter, confidence, position in letters if letter != " "]
    if not seen:
        return Reading(line, [], 0.0, [(0.0, 1.0)] if ink.any() else [])
    strange = ink.copy()  # ink far from every letter: a reader skips letters that it does not know
    for _, _, position in seen:
        strange[int(max(0, position - REACH)):math.ceil(position + REACH)] = False
    quality = float(np.mean([confidence for _, confidence, _ in seen])) * (1 - strange.sum() / max(1, ink.sum()))

    def gap(a: float, b: float) -> tuple[float, float]:
        """The widest part without ink between two columns."""
        best = (a + b) / 2, (a + b) / 2
        run = None
        for column in range(math.floor(a), math.ceil(b) + 1):
            if column < columns and not ink[column]:
                run = (run[0], column + 1) if run else (column, column + 1)
                best = max(best, run, key=lambda part: part[1] - part[0])
            else:
                run = None
        return best

    spaces = [position for letter, _, position in letters if letter == " "]
    words, start, separator, word = [], 0.0, "", [seen[0]]
    for before, now in zip(seen, seen[1:]):
        left, right = gap(before[2], now[2])
        between = "\t" if right - left > LINE_HEIGHT else " " if any(before[2] < space < now[2] for space in spaces) else ""
        no_spaces = WITHOUT_SPACES.match(before[0]) and WITHOUT_SPACES.match(now[0])
        if not between and not no_spaces and right - left > 0.4 * LINE_HEIGHT:
            between = " "  # the readers sometimes skip it
        if between or no_spaces:
            words.append((separator, word, start, (left + right) / 2))
            start, separator, word = (left + right) / 2, between, []
        word.append(now)
    words.append((separator, word, start, float(columns)))

    left_over = ink.copy()
    result = []
    for separator, word, start, stop in words:
        confidence = float(np.mean([letter[1] for letter in word]))
        if confidence >= SURE and quality >= LINE_SURE:
            left_over[int(start):math.ceil(stop)] &= strange[int(start):math.ceil(stop)]
        text = in_one_alphabet("".join(letter for letter, _, _ in word))
        result.append(Word(separator, text, confidence, start / columns, stop / columns))
    if right_to_left:
        result = logical_order(result)
    parts: list[list[int]] = []
    for column in np.flatnonzero(left_over):
        if parts and column - parts[-1][1] < LINE_HEIGHT // 2:
            parts[-1][1] = column
        else:
            parts.append([column, column])
    unread = [(first / columns, (last + 1) / columns) for first, last in parts if last - first > 0.5 * LINE_HEIGHT]
    return Reading(line, result, quality, unread)


def in_one_alphabet(word: str) -> str:
    """The readers for other alphabets know Latin too, and put letters that look the same into a word of the other."""
    for alphabet, (latin, others) in TWINS.items():
        telling = "".join(set(word) - set(latin) - set(others))
        if set(word) & set(others) and re.search("[A-Za-z]", word) and not re.search(alphabet, telling):
            return word.translate(str.maketrans(others, latin))
        if re.search(alphabet, telling) and not re.search("[A-Za-z]", telling):
            return word.translate(str.maketrans(latin, others))
    return word


def logical_order(words: list[Word]) -> list[Word]:
    """Words of a line in Arabic script, which the reader gives from left to right, as they are read."""
    def logical(text: str) -> str:
        return text[::-1] if any(unicodedata.bidirectional(letter) in ("R", "AL") for letter in text) else text

    backwards = words[::-1]
    separators = ["", *(word.separator for word in backwards)]
    return [word._replace(text=logical(word.text), separator=separator) for word, separator in zip(backwards, separators)]


def is_plausible(reading: Reading) -> bool:
    """One foreign letter without another beside it is a misread digit or stroke."""
    text = "".join(word.text for word in reading.words)
    return not re.search(FOREIGN_LETTER, text) or bool(re.search(FOREIGN_LETTER + "{2}", text))


def read_all(pixels: np.ndarray, lines: list[Line]) -> tuple[list[Reading], str]:
    """Each line in the direction and with the reader that reads it best, and the main script."""
    readings, script = best_readings(pixels, lines)
    largest = LARGEST_UNREAD * max(pixels.shape[:2])
    return [reading for reading in readings if reading.quality >= LINE_SURE or reading.line.height <= largest], script


def best_readings(pixels: np.ndarray, lines: list[Line]) -> tuple[list[Reading], str]:
    readings = read(pixels, lines, QUICK)
    doubtful = [index for index, reading in enumerate(readings) if reading.quality < QUICK_SURE]
    for index, reading in zip(doubtful, read(pixels, [lines[index] for index in doubtful], MAIN) if doubtful else ()):
        readings[index] = reading

    def unsure() -> list[int]:
        return [index for index, reading in enumerate(readings) if reading.quality < LINE_SURE]

    def improve(indexes: list[int], turned: bool, name: str, margin: float = 0) -> list[int]:
        """Read these lines again and keep what is better."""
        others = read(pixels, [lines[index].turned() if turned else lines[index] for index in indexes], name)
        better = [
            (index, other) for index, other in zip(indexes, others)
            if other.quality > readings[index].quality + margin and (other.quality >= LINE_SURE or not turned) and is_plausible(other)
        ]
        for index, other in better:
            readings[index] = other
        return [index for index, _ in better]

    upside_down = improve(unsure(), True, MAIN) if unsure() else []
    if sum(lines[index].length for index in upside_down) > sum(line.length for line in lines) / 2:
        # Some lines of such a page can seem to read well as they are: "SOS", numbers.
        improve([index for index in range(len(lines)) if index not in upside_down], True, MAIN, -SURE)
        lines = [line.turned() for line in lines]
    for turned in (False, True) if len(unsure()) > len(lines) / 2 else (False,):
        sample = sorted(unsure(), key=lambda index: lines[index].length / lines[index].height)[-3:]
        if not sample:
            break
        tries = {}
        for script, name in OTHERS.items():
            found = read(pixels, [lines[index].turned() if turned else lines[index] for index in sample], name)
            tries[script] = sum(reading.quality * reading.line.length for reading in found if is_plausible(reading)) / sum(lines[index].length for index in sample)
        script = max(tries, key=tries.get)
        if tries[script] >= LINE_SURE:
            improve(list(range(len(lines))), turned, OTHERS[script], 5)
            return readings, script
    return readings, "LATIN"


def in_order(readings: list[Reading], script: str) -> list[list]:
    """The words of all lines from top to bottom, with what stands before each: "", " ", "\t" or "\n"."""
    if not readings:
        return []
    along = sum(reading.line.along * reading.line.length for reading in readings)
    along /= np.linalg.norm(along) + 1e-6
    down = np.array([-along[1], along[0]])
    rows: list[list[Reading]] = []
    for reading in sorted(readings, key=lambda reading: reading.line.centre @ down):
        line = reading.line
        if rows and (line.centre - rows[-1][-1].line.centre) @ down < min(line.height, rows[-1][-1].line.height) / 2:
            rows[-1].append(reading)
        else:
            rows.append([reading])
    words = []
    for row in rows:
        separator = "\n"
        for reading in sorted(row, key=lambda reading: reading.line.centre @ along, reverse=script == RIGHT_TO_LEFT):
            for word in reading.words:
                words.append([separator or word.separator, word.text, reading.line.corners(word.start, word.stop)])
                separator = ""
            separator = separator or "\t"  # pieces of a row that joined() did not join stand far apart
    return words


_YUNET_MODEL_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "models", "face_detection_yunet_2023mar.onnx")
_YUNET_MODEL_SHA256 = "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"


@lru_cache(maxsize=1)
def _verified_yunet_path() -> str | None:
    """Return the pinned OpenCV Zoo YuNet ONNX path after one-time SHA-256 verification."""
    try:
        with open(_YUNET_MODEL_PATH, "rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() == _YUNET_MODEL_SHA256:
                return _YUNET_MODEL_PATH
    except OSError:
        return None
    return None


def _find_faces_yunet(pixels: np.ndarray, *, score_threshold: float, working_size: int) -> list[list[int]]:
    """Left, top, right and bottom of faces via OpenCV YuNet (0/90/180/270 + 1.5x small-face pass)."""
    model_path = _verified_yunet_path()
    if not model_path or not hasattr(cv2, "FaceDetectorYN"):
        return []
    bgr = cv2.cvtColor(pixels, cv2.COLOR_RGB2BGR)
    height, width = bgr.shape[:2]
    scale = min(1.0, working_size / max(height, width))
    small = cv2.resize(bgr, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1.0 else bgr
    sh, sw = small.shape[:2]
    faces: list[list[int]] = []
    detector = cv2.FaceDetectorYN.create(model_path, "", (sw, sh), score_threshold, 0.3, 5000)

    def _detect_view(img: np.ndarray, inv) -> None:
        rh, rw = img.shape[:2]
        detector.setInputSize((rw, rh))
        _, raw = detector.detect(img)
        if raw is None:
            return
        for row in raw:
            x, y, fw, fh = (float(row[0]), float(row[1]), float(row[2]), float(row[3]))
            # Expand beyond tight face box so hair, ears, chin and jaw are covered too.
            x1, y1, x2, y2 = x - 0.25 * fw, y - 0.35 * fh, x + 1.25 * fw, y + 1.25 * fh
            pts = (inv(x1, y1), inv(x2, y1), inv(x1, y2), inv(x2, y2))
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            faces.append([max(0, int(min(xs))), max(0, int(min(ys))), min(width, int(max(xs))), min(height, int(max(ys)))])

    _detect_view(small, lambda x, y: (x / scale, y / scale))
    _detect_view(cv2.rotate(small, cv2.ROTATE_90_CLOCKWISE), lambda x, y: (y / scale, (sh - x) / scale))
    _detect_view(cv2.rotate(small, cv2.ROTATE_180), lambda x, y: ((sw - x) / scale, (sh - y) / scale))
    _detect_view(cv2.rotate(small, cv2.ROTATE_90_COUNTERCLOCKWISE), lambda x, y: ((sw - y) / scale, x / scale))

    # Catch small faces (e.g., ~15 px background/crowd portraits) even when larger faces are present.
    if max(height, width) <= 1600:
        up_scale = min(1.5, 1920 / max(height, width))
        if up_scale > 1.1:
            up = cv2.resize(bgr, None, fx=up_scale, fy=up_scale, interpolation=cv2.INTER_CUBIC)
            _detect_view(up, lambda x, y: (x / up_scale, y / up_scale))
    return faces


def find_faces(pixels: np.ndarray, scale_factor: float, min_neighbors: int, working_size: int) -> list[list[int]]:
    """Left, top, right and bottom of faces, tilted, sideways, dark, occluded and upside-down ones included."""
    if _verified_yunet_path() and hasattr(cv2, "FaceDetectorYN"):
        score_threshold = 0.5 if (min_neighbors <= 3 or working_size >= 1400) else 0.6
        return _find_faces_yunet(pixels, score_threshold=score_threshold, working_size=max(working_size, 1280))

    gray = cv2.cvtColor(pixels, cv2.COLOR_RGB2GRAY)
    cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_alt2.xml")
    height, width = gray.shape
    scale = min(1.0, working_size / max(height, width))
    small = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    # A page of text is mostly one flat colour. Looking for tilted faces there only costs time.
    is_page = (np.abs(small.astype(np.int16) - int(np.median(small))) < 12).mean() > 0.6
    small = cv2.equalizeHist(small)
    height, width = small.shape

    faces = []
    for angle in (0,) if is_page else (0, -30, 30, 90, 180, 270):
        matrix = cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1)
        cos, sin = abs(matrix[0, 0]), abs(matrix[0, 1])
        size = (int(width * cos + height * sin), int(width * sin + height * cos))
        matrix[:, 2] += (size[0] - width) / 2, (size[1] - height) / 2
        turned = cv2.warpAffine(small, matrix, size, borderValue=255)
        back = cv2.invertAffineTransform(matrix)
        for x, y, w, h in cascade.detectMultiScale(turned, scale_factor, min_neighbors, minSize=(24, 24)):
            # The detector marks brows to chin. Hair, ears and jaw identify people too.
            left, right, top, bottom = x - 0.2 * w, x + 1.2 * w, y - 0.4 * h, y + 1.25 * h
            corners = np.array([[left, top, 1], [right, top, 1], [left, bottom, 1], [right, bottom, 1]]) @ back.T / scale
            faces.append([*corners.min(axis=0).astype(int).tolist(), *corners.max(axis=0).astype(int).tolist()])
    return faces


def find_codes(pixels: np.ndarray) -> list[list[list[float]]]:
    """QR codes, 1D barcodes and 2D barcodes (PDF417, Aztec, Data Matrix) via zxing-cpp + OpenCV."""
    quads: list[list[list[float]]] = []
    try:
        import zxingcpp
    except ImportError:
        zxingcpp = None
    if zxingcpp is not None:
        for code in zxingcpp.read_barcodes(pixels):
            pos = code.position
            corners = np.array(
                [[pos.top_left.x, pos.top_left.y], [pos.top_right.x, pos.top_right.y],
                 [pos.bottom_right.x, pos.bottom_right.y], [pos.bottom_left.x, pos.bottom_left.y]],
                dtype=np.float32,
            )
            centre = corners.mean(axis=0)
            quads.append((centre + (corners - centre) * 1.1).tolist())

    gray = cv2.cvtColor(pixels, cv2.COLOR_RGB2GRAY)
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


def main(directory: str, width: str, height: str, *face_search: str) -> None:
    global models
    models = directory
    pixels = np.frombuffer(sys.stdin.buffer.read(), np.uint8).reshape(int(height), int(width), 3)
    readings, script = read_all(pixels, find_lines(pixels))
    reader.cache_clear()
    scale_factor, *whole_numbers = face_search or (0,)
    json.dump({
        "faces": find_faces(pixels, float(scale_factor), *map(int, whole_numbers)) if face_search else [],
        "codes": find_codes(pixels),
        "words": in_order(readings, script),
        "unread": [reading.line.corners(*part) for reading in readings for part in reading.unread],
    }, sys.stdout, ensure_ascii=False)


if __name__ == "__main__":
    main(*sys.argv[1:])
