"""Local CPU detection with Nym FT4 Q4 or the Horizon and Bards pair.

Horizon and Bards were made from mmBERT and share its vocabulary, but by different teams and
from different texts, so they miss different things. A piece of a word stays visible only if both together
are sure enough that it is nothing personal (SURE)."""
import os
import time
from functools import lru_cache
from pathlib import Path
from threading import Lock

import regex

# ONNX Runtime, which runs the models, tells Microsoft how often and how long it works, unless this is set before
# it is loaded. Presidio loads it where GLiNER is installed, so app.py imports this file first.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"

from pii_model_files import DEFAULT_DIRECTORY, FILES, verify  # noqa: E402
from pii_recognizers import AccountResults, check_deadline  # noqa: E402
from utils import text_redaction_timeout_ms  # noqa: E402

_lock = Lock()
# One inference at a time in a process: memory stays bounded, and short texts get their turn between
# the windows of long ones.
_run_lock = Lock()

# The classes of each model in the order of its output: 0 is none, then a begin and an inside class for each name.
# "NAME:TYPE" gives the type of the product. Without a type the class does not count: the product does not
# hide ages, job titles, amounts or illnesses, and it hides organizations only on request (see _rule_hits).
_CLASSES = {
    "horizon.onnx": (
        "ACCOUNT_ID:NATIONAL_ID AGE BANK_ACCOUNT:US_BANK_NUMBER COORDINATE:LOCATION CREDIT_CARD:CREDIT_CARD CREDIT_CARD_CVV:CREDIT_CARD DATE:DATE "
        "DATE_OF_BIRTH:DATE DEVICE_ID:NATIONAL_ID DRIVER_LICENSE:US_DRIVER_LICENSE EMAIL:EMAIL_ADDRESS IP_ADDRESS:IP_ADDRESS LICENSE_NUMBER:NATIONAL_ID "
        "LOCATION:LOCATION MAC_ADDRESS:MAC_ADDRESS MEDICAL_ID:NATIONAL_ID NATIONAL_ID:NATIONAL_ID ORGANIZATION PASSPORT:US_PASSPORT PASSWORD:SECRET "
        "PERSON:PERSON PHONE:PHONE_NUMBER POSTCODE:ADDRESS SECRET:SECRET STREET_ADDRESS:ADDRESS TAX_ID:NATIONAL_ID URL:URL USERNAME:USERNAME "
        "VEHICLE_ID:VEHICLE_PLATE"
    ),
    "bards.onnx": (
        "ACCOUNT_IDENTIFIER:NATIONAL_ID AUTH_SECRET:SECRET BANK_ACCOUNT_IDENTIFIER:US_BANK_NUMBER BIOMETRIC_DATA CONTACT_HANDLE:USERNAME "
        "CRIMINAL_OFFENCE_DATA DATE_OF_BIRTH:DATE DEVICE_IDENTIFIER:NATIONAL_ID DOCUMENT_IDENTIFIER:NATIONAL_ID DOCUMENT_REFERENCE:NATIONAL_ID "
        "EMAIL_ADDRESS:EMAIL_ADDRESS ETHNIC_ORIGIN:NRP FINANCIAL_AMOUNT GEO_LOCATION:LOCATION HEALTH_DATA IDENTIFYING_LINK:URL IP_ADDRESS:IP_ADDRESS "
        "LOCATION:LOCATION ORGANIZATION_IDENTIFIER ORGANIZATION_NAME PAYMENT_CARD:CREDIT_CARD PAYMENT_CARD_SECURITY:CREDIT_CARD PERSON_ALIAS:PERSON "
        "PERSON_ATTRIBUTE PERSON_IDENTIFIER:NATIONAL_ID PERSON_NAME:PERSON PERSON_ROLE_OR_TITLE PHONE_NUMBER:PHONE_NUMBER POLITICAL_OPINION:NRP "
        "POSTAL_ADDRESS:ADDRESS PROPER_NAME RELIGION_OR_BELIEF:NRP SEXUAL_ORIENTATION TRADE_UNION_MEMBERSHIP VEHICLE_IDENTIFIER:VEHICLE_PLATE DATE_TIME:DATE "
        "URL:URL"
    ),
}
TYPES = sorted({name.partition(":")[2] for names in _CLASSES.values() for name in names.split()} - {""})
# For each model, the type (1 to len(TYPES)) of each of its classes, or 0.
_TYPE_OF_CLASS = {
    file: [0, *(TYPES.index(kind) + 1 if (kind := name.partition(":")[2]) else 0 for name in names.split() for _ in "BI")]
    for file, names in _CLASSES.items()
}

# A piece of a word stays visible only if it is at least this likely, on average, to be nothing personal.
SURE = 0.85

# Tokens per window. On long mixed text short windows hide more than one long one, and cost less per token.
WINDOW, OVERLAP = 254, 32

NYM_FILES = {
    "model_q4.onnx": "f70f6af8cd6f26a60ca6f238fa7a221ddf48130acb631998c9f977f035d87145",
    "model_q4.onnx_data": "5cb08d372c46f3d9769b316771ef4ed871a071c6bb67e18556c70673f4a88376",
    "tokenizer.json": "609d8f4c067cd3950f88594c5a802616cea245823836ef5848ee4fc40aab5b6f",
}

# Subtracted from class 0 ("nothing personal") before argmax so borderline private spans are hidden.
NONE_LOGIT_BIAS = 2.5

# Per-class logit adjustments on top of NONE_LOGIT_BIAS (pairs 1..40, B/I = 2*p-1, 2*p):
# boost high-sensitivity prose classes (medical conditions, addresses, names) and dampen noisy
# lookalike classes (order numbers, org names, dates/times, generic URLs) already covered by rules.
_PAIR_BIAS = {
    1: -2.0,   # ACCOUNT_NUMBER
    6: -2.0,   # COMPANY_NAME
    9: -2.0,   # CUSTOMER_ID
    11: -2.0,  # DATE
    15: -2.0,  # EMPLOYEE_ID
    18: +0.5,  # GIVEN_NAME
    23: +1.5,  # MEDICAL_RECORD_NUMBER (also carries fine-tuned medical conditions)
    29: +1.5,  # SECONDARY_ADDRESS
    32: +1.5,  # STREET_ADDRESS
    33: +1.5,  # STREET_NAME
    34: +0.5,  # SURNAME
    37: -2.0,  # TIME
    38: -2.0,  # URL
}


@lru_cache(maxsize=1)
def _logit_bias():
    import numpy as np

    bias = np.zeros(81, dtype=np.float32)
    bias[0] = -NONE_LOGIT_BIAS
    for pair, delta in _PAIR_BIAS.items():
        bias[2 * pair - 1:2 * pair + 1] = delta
    return bias


_TYPE_PAIRS = {
    "PERSON": (18, 34), "EMAIL_ADDRESS": (14,), "PHONE_NUMBER": (26,), "ADDRESS": (4, 29, 32, 33, 40), "LOCATION": (5, 7, 31),
    "DATE": (11, 12), "CREDIT_CARD": (8,), "IBAN_CODE": (20,), "VEHICLE_PLATE": (21,), "USERNAME": (39,), "SECRET": (3, 25),
}
_NYM_TYPES = {label: name for name, pairs in _TYPE_PAIRS.items() for pair in pairs for label in (2 * pair - 1, 2 * pair)}

TYPES.extend(sorted({"PII", *_TYPE_PAIRS} - set(TYPES)))
_NYM_IDS = [0] + [TYPES.index(_NYM_TYPES.get(label, "PII")) + 1 for label in range(1, 81)]


def is_nym(directory: str | Path) -> bool:
    return Path(directory).name == "nym-ft4-q4"


def configured_directory() -> str | None:
    """Where the models are, or None if this server works with the rules alone. An explicit directory must hold
    them: without them every text is refused, and an enclave does not start."""
    if "PII_NYM_DIRECTORY" in os.environ:
        raise ValueError("PII_NYM_DIRECTORY is no longer read: set PII_LOCAL_MODEL (docs/TEXT_PII_REDACTION_README.md)")
    choice = os.environ.get("PII_LOCAL_MODEL")
    if choice is None:
        return str(DEFAULT_DIRECTORY) if any((DEFAULT_DIRECTORY / name).exists() for name in FILES) else None
    return None if choice.strip().lower() == "off" else choice


def text_detector() -> str:
    """What this server searches text with, for the health check and the capabilities."""
    return "rules-and-local-models" if configured_directory() else "rules"


@lru_cache(maxsize=1)
def _load(root):
    nym = is_nym(root)
    verify(root, NYM_FILES if nym else FILES)
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(str(root / "tokenizer.json"))
    if tokenizer.truncation is not None:
        raise ValueError("Tokenizer truncation is not allowed")
    tokenizer.model._resize_cache(0)  # it would keep the last 10,000 words that anyone typed
    opts = ort.SessionOptions()
    # One for each core: a second thread on the same core gains nothing.
    opts.intra_op_num_threads = min(4, max(2, (os.cpu_count() or 4) // 2))
    opts.add_session_config_entry("session.intra_op.allow_spinning", "0")  # idle threads must not burn CPU
    models = []
    if nym:
        session = ort.InferenceSession(str(root / "model_q4.onnx"), opts, providers=["CPUExecutionProvider"])
        session.disable_fallback()
        return tokenizer, [(session, None)]
    for file, types in _TYPE_OF_CLASS.items():
        session = ort.InferenceSession(str(root / file), opts, providers=["CPUExecutionProvider"])
        session.disable_fallback()
        models.append((session, np.eye(len(TYPES) + 1, dtype=np.float32)[types]))
    return tokenizer, models


_LETTER = r"[\p{L}\p{M}\p{N}--\p{Han}--\p{Hiragana}--\p{Katakana}--\p{Thai}]"
_WORD_START = regex.compile(rf"{_LETTER}+$|.$", regex.V1 | regex.S)
_WORD_END = regex.compile(rf"{_LETTER}+|.", regex.V1 | regex.S)

# Chat history is sent again with every message, so the types of each window are kept.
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


def _types(models, ids):
    """The type of each token, 0 for nothing personal."""
    import numpy as np

    window = np.array([ids], dtype=np.int64)
    total = 0
    for session, type_of_class in models:
        with _run_lock:
            check_deadline()
            logits = session.run(None, {"input_ids": window, "attention_mask": np.ones_like(window)})[0]
        if type_of_class is None:
            if logits.shape != (1, len(ids), 81) or not np.isfinite(logits).all():
                raise ValueError("Invalid Nym detector output")
            classes = (logits[0] + _logit_bias()).argmax(axis=-1)
            return bytes(_NYM_IDS[label] for label in classes)
        if logits.shape != (1, len(ids), len(type_of_class)) or not np.isfinite(logits).all():
            raise ValueError("Invalid detector output")
        odds = np.exp(logits[0] - logits[0].max(axis=-1, keepdims=True))
        total = total + odds / odds.sum(axis=-1, keepdims=True) @ type_of_class
    chance = total / len(models)
    return np.where(chance[:, 0] < SURE, chance[:, 1:].argmax(axis=-1) + 1, 0).astype(np.uint8).tobytes()


def detect(text, directory):
    from presidio_analyzer import RecognizerResult

    deadline = time.monotonic() + text_redaction_timeout_ms() / 1000
    with _lock:
        tokenizer, models = _load(Path(directory))
    start, end = tokenizer.encode("").ids
    tokens = tokenizer.encode(text, add_special_tokens=False)
    if any(not 0 <= a <= b <= len(text) for a, b in tokens.offsets):
        raise ValueError("Invalid detector offsets")
    labels = bytearray(len(tokens.ids))
    for first, last in _windows(text, tokens.offsets):
        if time.monotonic() > deadline:
            # The windows read so far are kept: a retry continues from here.
            raise TimeoutError("Text too long for the time limit of the local models")
        window = [start, *tokens.ids[first:last], end]
        types = _window_results.get(lambda: _types(models, window), directory, window)[1:-1]
        for index, label in enumerate(types, first):
            labels[index] = labels[index] or label

    spans = []
    for (a, b), label in zip(tokens.offsets, labels, strict=True):
        while a < b and text[a].isspace():  # the tokenizer counts the space before a word
            a += 1
        while b > a and text[b - 1].isspace():
            b -= 1
        if not label or a == b:
            continue
        # A type on half a word means the whole word, except in scripts written without spaces.
        a = _WORD_START.search(text, max(0, a - 40), a + 1).start()
        b = _WORD_END.match(text, b - 1).end()
        name = TYPES[label - 1]
        gap = text[spans[-1].end:a] if spans else None
        if spans and (not gap or (gap.isspace() and "\n" not in gap and name == spans[-1].entity_type)):
            spans[-1].end = max(b, spans[-1].end)
        else:
            # A rule that finds the same characters knows their type better, so it scores higher.
            spans.append(RecognizerResult(name, a, b, 0.4))
    return spans
