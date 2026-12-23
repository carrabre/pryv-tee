"""Cover personal data in a picture: private text, faces, codes that a phone can scan, and what cannot be read."""
from __future__ import annotations

import hashlib
import json
import marshal
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

from PIL import ImageDraw, ImageStat

from pii_model_files import DEFAULT_DIRECTORY, PICTURE_FILES, verify
from pii_recognizers import REDACTION_DEADLINE, AccountResults, analyze_private_text
from utils import media_output

Quad = list[tuple[float, float]]  # the corners of an area

_READER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "picture_reader.py")
_CARD_SHAPE = re.compile(r"(?<!\d)[2-6](?:\d[ -]?){12,18}(?!\d)")
# A reader can see a space beside the "@": "ann.lee@ example.com"
_SPLIT_EMAIL = re.compile(r"[\w.+-]{1,64} ?@ ?[\w-]{1,63}(?:\.[\w-]{1,63}){1,5}")
_PLAIN_NUMBER = re.compile(r"[\d.,]+")
_picture_results = AccountResults(500)  # what to cover, so that the send need not read the picture again


class ReadingTimeout(RuntimeError):
    """The picture could not be read within the time limit."""


@lru_cache(maxsize=1)
def models_directory() -> str:
    """Where the models are that find and read writing in pictures. Raises ValueError if they are not the reviewed ones."""
    directory = Path(os.environ.get("PICTURE_MODELS") or DEFAULT_DIRECTORY)
    verify(directory, PICTURE_FILES)
    return str(directory)


def read_picture(image, face_search: tuple | None, timeout: float) -> dict[str, list]:
    """What picture_reader.py finds in an RGB picture. A crafted picture can crash or take over the libraries it
    uses, so it runs as a media parser, and its answer is checked."""
    command = [sys.executable, "-I", "-B", _READER, models_directory(), *map(str, (*image.size, *(face_search or ())))]
    found = json.loads(media_output(command, image.tobytes(), timeout=timeout, max_bytes=8_000_000))
    limit = 2 * max(image.size)

    def is_place(corners) -> bool:
        return len(corners) == 4 and all(-limit <= float(value) <= limit for point in corners for value in (point[0], point[1]))

    if not (
        all(is_place([(left, top), (right, top), (right, bottom), (left, bottom)]) for left, top, right, bottom in found["faces"])
        and all(map(is_place, [*found["codes"], *found["unread"]]))
        and all(separator in ("", " ", "\t", "\n") and isinstance(text, str) and is_place(corners) for separator, text, corners in found["words"])
    ):
        raise ValueError("the picture reader sent no valid answer")
    return found


def private_places(words: list[tuple[str, str, Quad]], find_spans: Callable[[str, bool], list[tuple[int, int]]]) -> list[Quad]:
    """The corners of every word that a private value touches, whole: OCR glues "Name:Ann" and quotes together."""
    places = {}
    # Searched once as running text, because a label and its value can stand apart, and once with
    # lines and columns kept apart, because two values can as well.
    for is_running_text in (True, False):
        text, starts = "", []
        for separator, word, _ in words:
            text += (" " if is_running_text else "\n") if separator in ("\t", "\n") else separator
            starts.append(len(text))
            text += word
        # One misread digit breaks the checksum of a card number, but not its shape.
        for a, b in [*find_spans(text, is_running_text), *(match.span() for match in _CARD_SHAPE.finditer(text))]:
            touched = [index for index, start in enumerate(starts) if a < start + len(words[index][1]) and start < b]
            if not _are_columns([words[index] for index in touched]):
                places.update((index, words[index][2]) for index in touched)
    return list(places.values())


def _are_columns(words: list[tuple[str, str, Quad]]) -> bool:
    """Numbers side by side in a table that only read like one long number."""
    return all(_PLAIN_NUMBER.fullmatch(word) for _, word, _ in words) and any(separator == "\t" for separator, _, _ in words[1:])


class ImageTextRedactor:
    def __init__(self, analyzer):
        self._analyzer = analyzer

    def redact(self, image, *, face_search: tuple | None, face_padding: int, entities: list[str], score_threshold: float, timeout_s: float):
        """A copy of an RGB picture without private text, faces, codes and writing that could not be read."""
        started = time.monotonic()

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

        def find() -> bytes:
            found = read_picture(image, face_search, timeout_s)
            return marshal.dumps((found["faces"], [*private_places(found["words"], find_spans), *found["codes"], *found["unread"]]))

        limit = REDACTION_DEADLINE.set(started + timeout_s)
        try:
            faces, places = marshal.loads(_picture_results.get(
                find, hashlib.sha256(image.tobytes()).digest(), image.size, face_search, sorted(entities), score_threshold,
            ))
        except (TimeoutError, subprocess.TimeoutExpired) as exc:
            raise ReadingTimeout("Reading the picture takes too long") from exc
        finally:
            REDACTION_DEADLINE.reset(limit)
        redacted = image.copy()
        draw = ImageDraw.Draw(redacted)
        for left, top, right, bottom in faces:
            box = max(0, left - face_padding), max(0, top - face_padding), min(image.width, right + face_padding), min(image.height, bottom + face_padding)
            if box[0] < box[2] and box[1] < box[3]:  # A blurred face can still be recognized. Its average colour cannot.
                draw.rectangle((box[0], box[1], box[2] - 1, box[3] - 1), fill=tuple(map(round, ImageStat.Stat(image.crop(box)).mean)))
        for corners in places:
            draw.polygon([tuple(corner) for corner in corners], fill=(0, 0, 0), outline=(0, 0, 0))
        return redacted
