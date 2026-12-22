"""Local inference only. Nym multilingual Q4, revision 7ce7f1a4dfc55a8037c3ae539b538fee2d44e5f0."""
import hashlib
import time
from functools import lru_cache
from pathlib import Path
from threading import Lock

import regex

from pii_recognizers import AccountResults, check_deadline
from utils import text_redaction_timeout_ms

_lock = Lock()
# One inference at a time in a process: memory stays bounded, and short texts get their turn between
# the windows of long ones.
_run_lock = Lock()

FILES = {
    "model_q4.onnx": "6302a673dcf5a4782abc8e7a339bacb1215e5b7b2cf280f749d1d82b3598a9ec",
    "model_q4.onnx_data": "e98dc55d9f40d0a53e35b6ff05481af509bdf3c0961671116dd032252349ac07",
    "tokenizer.json": "e977adcc6faffc532cb774decca6a9e4f44ad6075930d625dee7cb1ac3aa6121",
}


@lru_cache(maxsize=1)
def _load(root):
    if not root.is_absolute() or root.is_symlink() or not root.is_dir():
        raise ValueError("Expected absolute local Nym checkpoint directory")
    for name, digest in FILES.items():
        path = root / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("Missing or unsafe Nym checkpoint file")
        with path.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != digest:
                raise ValueError("Nym checkpoint verification failed")
    import onnxruntime as ort
    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(str(root / "tokenizer.json"))
    if tokenizer.truncation is not None:
        raise ValueError("Tokenizer truncation is not allowed")
    tokenizer.model._resize_cache(0)  # it would keep the last 10,000 words that anyone typed
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2
    opts.add_session_config_entry("session.intra_op.allow_spinning", "0")  # idle threads must not burn CPU
    session = ort.InferenceSession(str(root / "model_q4.onnx"), opts, providers=["CPUExecutionProvider"])
    session.disable_fallback()

    return tokenizer, session


# Tokens per window. On long mixed text short windows hide more than one long one (92% of values
# against 87% at 2,048 tokens) and need about 60% of the CPU time per token.
WINDOW, OVERLAP = 254, 32

# The model has 81 classes: none, then a begin and an inside class for each of 40 types. The pinned files
# do not name the types; these were read off labelled text. A name only makes a placeholder easier to
# understand for the model that answers. It never decides what is hidden.
_TYPE_PAIRS = {
    "PERSON": (18, 34), "EMAIL_ADDRESS": (14,), "PHONE_NUMBER": (26,), "ADDRESS": (4, 29, 32, 33, 40), "LOCATION": (5, 7, 31),
    "DATE": (11, 12), "CREDIT_CARD": (8,), "IBAN_CODE": (20,), "VEHICLE_PLATE": (21,), "USERNAME": (39,), "SECRET": (3, 25),
}
_TYPES = {label: name for name, pairs in _TYPE_PAIRS.items() for pair in pairs for label in (2 * pair - 1, 2 * pair)}

_LETTER = r"[\p{L}\p{M}\p{N}--\p{Han}--\p{Hiragana}--\p{Katakana}--\p{Thai}]"
_WORD_START = regex.compile(rf"{_LETTER}+$|.$", regex.V1 | regex.S)
_WORD_END = regex.compile(rf"{_LETTER}+|.", regex.V1 | regex.S)

# Chat history is sent again with every message, so the classes of each window are kept.
_window_results = AccountResults(8192)


def _windows(text, offsets):
    """Token ranges that cover the whole text. A window ends at the last line break in its second
    half; without one, the next window overlaps it so that no value is cut in two."""
    first = 0
    while first + WINDOW < len(offsets):
        last = first + WINDOW
        cut = next((i for i in range(last, first + WINDOW // 2, -1)
                    if "\n" in text[offsets[i - 1][0]:offsets[i][1]]), None)
        yield first, cut or last
        first = cut or last - OVERLAP
    yield first, len(offsets)


def _classes(session, ids):
    """The class of each token, 0 for nothing personal."""
    import numpy as np

    window = np.array([ids], dtype=np.int64)
    with _run_lock:
        check_deadline()
        logits = session.run(None, {"input_ids": window, "attention_mask": np.ones_like(window)})[0]
    if logits.shape != (1, len(ids), 81) or not np.isfinite(logits).all():
        raise ValueError("Invalid detector output")
    return logits[0].argmax(axis=-1).astype(np.uint8).tobytes()


def detect(text, directory):
    from presidio_analyzer import RecognizerResult

    deadline = time.monotonic() + text_redaction_timeout_ms() / 1000
    with _lock:
        tokenizer, session = _load(Path(directory))
    start, end = tokenizer.encode("").ids
    tokens = tokenizer.encode(text, add_special_tokens=False)
    if any(not 0 <= a <= b <= len(text) for a, b in tokens.offsets):
        raise ValueError("Invalid detector offsets")
    labels = bytearray(len(tokens.ids))
    for first, last in _windows(text, tokens.offsets):
        if time.monotonic() > deadline:
            # The windows read so far are kept: a retry continues from here.
            raise TimeoutError("Text too long for the local Nym detector's time limit")
        window = [start, *tokens.ids[first:last], end]
        classes = _window_results.get(lambda: _classes(session, window), window)[1:-1]
        for index, label in enumerate(classes, first):
            labels[index] = labels[index] or label

    spans = []
    for (a, b), label in zip(tokens.offsets, labels, strict=True):
        while a < b and text[a].isspace():  # the tokenizer counts the space before a word
            a += 1
        while b > a and text[b - 1].isspace():
            b -= 1
        if not label or a == b:
            continue
        # A class on half a word means the whole word, except in scripts written without spaces.
        a = _WORD_START.search(text, max(0, a - 40), a + 1).start()
        b = _WORD_END.match(text, b - 1).end()
        name = _TYPES.get(label, "PII")
        gap = text[spans[-1].end:a] if spans else None
        if spans and (not gap or (gap.isspace() and "\n" not in gap and name == spans[-1].entity_type)):
            spans[-1].end = max(b, spans[-1].end)
        else:
            # A rule that finds the same characters knows their type better, so it scores higher.
            spans.append(RecognizerResult(name, a, b, 0.4))
    return spans
