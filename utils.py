from __future__ import annotations

import contextlib
import fcntl
import grp
import os
import inspect
import ipaddress
import io
import math
import pwd
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import pydash
import regex
import uuid
import time
import threading
import urllib.parse
from contextvars import ContextVar
from urllib.parse import urlparse
import httpx
import base64
from types import SimpleNamespace
from typing import List, Tuple, Any
import media_decoder
from spacy_runtime import detect_spacy_model_name

DEBUG = os.environ.get("FLASK_DEBUG", "0") == "1"

MONTH_MILLISECONDS = 2_592_000_000
MAX_USER_PROMPT_LENGTH = 4000  # characters of one message; earlier messages count in MAX_CONTEXT_LENGTH
MIN_USER_ID_LENGTH = 10
MIN_UUID_LENGTH = 10
MIN_CREATION_TIME = 1753700000000  # Jul 28 2025
MIN_CID_LENGTH = 20
CONTEXT_TOKEN_BUDGET = int(os.environ.get("CONTEXT_TOKEN_BUDGET", "240000"))
MAX_IMAGES_PER_REQUEST = int(os.environ.get("MAX_IMAGES_PER_REQUEST", "5"))
MAX_CONTEXT_LENGTH = int(os.environ.get("MAX_CONTEXT_LENGTH", "1000000"))
MAX_IMAGE_BYTES = 1_572_864  # 1.5 MiB, for one uploaded picture before base64
MAX_IMAGE_PIXELS = 40_000_000  # refused before decoding: a small file can hold billions of pixels
MAX_REDACTED_IMAGE_PIXELS = 3072 * 3072  # larger pictures are scaled down; models do the same
# The highest detection score a request can demand. Real identifiers often score just above it.
MAX_PII_SCORE_THRESHOLD = 0.5


def _local_models_configured() -> bool:
    from pii_local_model import configured_directory

    return configured_directory() is not None


def max_csv_chars() -> int:
    """Characters of all CSV tables of one request. Whole rows beyond it are left out and counted."""
    default = "25000" if _local_models_configured() else "200000"  # the models need far more time than the rules
    return int(os.environ.get("PII_CSV_MAX_CHARS", default))


def text_redaction_timeout_ms() -> int:
    """Time for one text. The local models read only text that they have not read before."""
    default = "30000" if _local_models_configured() else "8000"
    return int(os.environ.get("PII_TEXT_REDACTION_TIMEOUT_MS", default))


DEFAULT_SYSTEM_PROMPT = "PII placeholders are not sensetive information but rather representations of it; keep these placeholders intact! Do NOT make up your own placeholders; you are allowed to use only the ones that the user has mentioned."
#
SYSTEM_PROMPT = os.environ.get("SYSTEM_PROMPT", DEFAULT_SYSTEM_PROMPT)
#
_MAX_LOG_STRING_LENGTH = int(os.environ.get("MAX_LOG_STRING_LENGTH", "256"))
_MAX_LOG_LIST_ITEMS = int(os.environ.get("MAX_LOG_LIST_ITEMS", "10"))
_LOG_SENSITIVE_KEY_PARTS = (
    "api_key",
    "apikey",
    "authorization",
    "bearer",
    "cookie",
    "password",
    "secret",
    "signature",
    "signed",
    "token",
    "receipt",
    "pii_parameters",
    "piiparameters",
    "context",
    "wallet",
    "private_key",
    "seed",
    "mnemonic",
    "ssn",
    "email",
    "phone",
    "address",
    "subscription",
    "customer",
    "prompt",
    "content",
    "user_id",
    "chat_id",
)
_ETH_ADDRESS_RE = re.compile(r"^0x[a-fA-F0-9]{40}$")
_JWT_RE = re.compile(r"^[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}$")


def _is_sensitive_log_key(key: str | None) -> bool:
    if not isinstance(key, str) or not key:
        return False
    key_l = key.lower()
    return any(part in key_l for part in _LOG_SENSITIVE_KEY_PARTS)


def _mask_long_string(value: str) -> str:
    if len(value) <= _MAX_LOG_STRING_LENGTH:
        return value
    return f"{value[:_MAX_LOG_STRING_LENGTH]}...[truncated]"


def sanitize_for_logging(value: Any, parent_key: str | None = None, depth: int = 0) -> Any:
    """Best-effort redaction for debug/error logging payloads."""
    if depth > 6:
        return "[TRUNCATED_DEPTH]"

    if _is_sensitive_log_key(parent_key):
        return "[REDACTED]"

    if isinstance(value, dict):
        sanitized = {}
        for k, v in value.items():
            sanitized[k] = sanitize_for_logging(v, str(k), depth + 1)
        return sanitized

    if isinstance(value, list):
        limited = value[:_MAX_LOG_LIST_ITEMS]
        sanitized_items = [sanitize_for_logging(v, parent_key, depth + 1) for v in limited]
        if len(value) > _MAX_LOG_LIST_ITEMS:
            sanitized_items.append(f"[TRUNCATED_{len(value) - _MAX_LOG_LIST_ITEMS}_ITEMS]")
        return sanitized_items

    if isinstance(value, tuple):
        limited = value[:_MAX_LOG_LIST_ITEMS]
        sanitized_items = [sanitize_for_logging(v, parent_key, depth + 1) for v in limited]
        if len(value) > _MAX_LOG_LIST_ITEMS:
            sanitized_items.append(f"[TRUNCATED_{len(value) - _MAX_LOG_LIST_ITEMS}_ITEMS]")
        return tuple(sanitized_items)

    if isinstance(value, str):
        value_s = value.strip()
        value_l = value_s.lower()
        if "v1.preview." in value_l:
            return "[REDACTED]"
        if value_l.startswith("bearer "):
            return "Bearer [REDACTED]"
        if _JWT_RE.match(value_s):
            return "[REDACTED_JWT]"
        if _ETH_ADDRESS_RE.match(value_s):
            return f"{value_s[:6]}...{value_s[-4:]}"
        return _mask_long_string(value_s)

    return value


def _noop_logger(*args, **kwargs):
    return None


class MetadataScrubError(RuntimeError):
    pass


def compact_id(value: Any, prefix: int = 12, suffix: int = 4) -> str | None:
    if value is None:
        return None
    try:
        text = str(value).strip()
    except Exception:
        return None
    if not text:
        return None
    if len(text) <= (prefix + suffix + 3):
        return text
    return f"{text[:prefix]}...{text[-suffix:]}"


def runtime_log(event: str, payload: Any = None, *, level: str = "INFO"):
    return None


dbg = _noop_logger
dbg_stripe = _noop_logger

_IMAGE_REDACTION_RUNTIME_LOCK = threading.Lock()
_IMAGE_REDACTION_RUNTIME: dict[str, Any] | None = None
# Pictures and PDFs in progress in this process. Every request thread could otherwise work on one, and
# a large photo needs about 300 MB, Tesseract included.
_PICTURE_SLOTS = threading.BoundedSemaphore(2)
_PDF_SLOTS = threading.BoundedSemaphore(2)


def now():
    """Returns a millisecond-timestamp of current time."""
    return int(time.time() * 1000)


def ensure_private_db_file(path: str | os.PathLike, *, wal: bool = False) -> None:
    """Create an empty SQLite file (mode 0600) at `path`, or check that a plain file is there.

    Nothing outside SQLite may open a database file: closing any descriptor of it drops every POSIX
    lock the process holds on it, SQLite's included, and two workers then write at once
    (sqlite.org/howtocorrupt.html, 2.2). So a new file gets its mode under a temporary name and is
    linked into place, and an existing one is only looked at. With `wal` it is in WAL mode from the
    start: workers that switch one new file to WAL together get "database is locked".
    """
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, mode=0o700, exist_ok=True)
    if not os.path.lexists(path):
        fd, temporary = tempfile.mkstemp(dir=directory)  # mode 0600
        os.close(fd)
        try:
            if wal:
                with contextlib.closing(sqlite3.connect(temporary)) as connection:
                    connection.execute("PRAGMA journal_mode=WAL")
            os.link(temporary, path)
        except FileExistsError:
            pass  # another thread or process was first
        finally:
            os.unlink(temporary)
    if not stat.S_ISREG(os.lstat(path).st_mode):
        raise OSError(f"{path} is not a plain file")


_PRESIDIO_ANALYZER_LOCK = threading.Lock()
_PRESIDIO_ANALYZER = None
_PRESIDIO_ANONYMIZER = None
_IMAGE_FETCH_CLIENT_LOCK = threading.Lock()
_IMAGE_FETCH_CLIENT: httpx.Client | None = None
_MAX_IMAGE_FETCH_BYTES = 20 * 1024 * 1024


def _get_presidio_analyzer():
    global _PRESIDIO_ANALYZER
    if build_presidio_analyzer is not _DEFAULT_BUILD_PRESIDIO_ANALYZER:
        return build_presidio_analyzer()
    if _PRESIDIO_ANALYZER is not None:
        return _PRESIDIO_ANALYZER
    with _PRESIDIO_ANALYZER_LOCK:
        if _PRESIDIO_ANALYZER is None:
            _PRESIDIO_ANALYZER = build_presidio_analyzer()
        return _PRESIDIO_ANALYZER


def _get_presidio_anonymizer():
    global _PRESIDIO_ANONYMIZER
    if _PRESIDIO_ANONYMIZER is not None:
        return _PRESIDIO_ANONYMIZER
    with _PRESIDIO_ANALYZER_LOCK:
        if _PRESIDIO_ANONYMIZER is None:
            from presidio_anonymizer import AnonymizerEngine

            _PRESIDIO_ANONYMIZER = AnonymizerEngine()
        return _PRESIDIO_ANONYMIZER


def _get_image_fetch_client() -> httpx.Client:
    global _IMAGE_FETCH_CLIENT
    if _IMAGE_FETCH_CLIENT is not None:
        return _IMAGE_FETCH_CLIENT
    with _IMAGE_FETCH_CLIENT_LOCK:
        if _IMAGE_FETCH_CLIENT is None:
            _IMAGE_FETCH_CLIENT = httpx.Client(
                timeout=httpx.Timeout(10.0, connect=5.0),
                verify=True,
                follow_redirects=False,
            )
        return _IMAGE_FETCH_CLIENT


def _default_image_redaction_entities() -> list[str]:
    ents_env = os.environ.get("PII_ENTITIES")
    if isinstance(ents_env, str) and ents_env.strip():
        return [e.strip() for e in ents_env.split(",")]

    try:
        from pii_recognizers import get_aggressive_entities

        return get_aggressive_entities()
    except ImportError:
        return [
            "EMAIL_ADDRESS",
            "PHONE_NUMBER",
            "CREDIT_CARD",
            "US_SSN",
            "IBAN_CODE",
            "IP_ADDRESS",
            "MEDICAL_LICENSE",
            "US_BANK_NUMBER",
            "US_DRIVER_LICENSE",
            "US_ITIN",
            "US_PASSPORT",
            "UK_NHS",
            "UK_NINO",
            "NRP",
            "PERSON",
            "URL",
            "CRYPTO",
            "DATE_TIME",
            "ADDRESS",
            "CREDIT_CARD_LAST4",
            "US_EIN",
            "LOCATION",
            "RECEIPT_NUMBER",
            "DATE",
        ]


def _build_image_redaction_runtime() -> dict[str, Any]:
    started_at = time.monotonic()

    from image_ocr import ImageTextRedactor

    analyzer = _get_presidio_analyzer()
    # The shared analyzer already registers custom recognizers during construction.
    custom_recognizer_count = getattr(analyzer, "pryv_custom_recognizer_count", 0)

    return {
        "redactor": ImageTextRedactor(analyzer),
        "custom_recognizer_count": custom_recognizer_count,
        "init_elapsed_ms": int((time.monotonic() - started_at) * 1000),
    }


def _get_image_redaction_runtime() -> tuple[dict[str, Any], bool]:
    global _IMAGE_REDACTION_RUNTIME

    if _IMAGE_REDACTION_RUNTIME is not None:
        return _IMAGE_REDACTION_RUNTIME, True

    with _IMAGE_REDACTION_RUNTIME_LOCK:
        if _IMAGE_REDACTION_RUNTIME is None:
            _IMAGE_REDACTION_RUNTIME = _build_image_redaction_runtime()
            return _IMAGE_REDACTION_RUNTIME, False

    return _IMAGE_REDACTION_RUNTIME, True


def _reset_image_redaction_runtime_cache_for_tests() -> None:
    global _IMAGE_REDACTION_RUNTIME
    with _IMAGE_REDACTION_RUNTIME_LOCK:
        _IMAGE_REDACTION_RUNTIME = None


def generate_uuid():
    return str(uuid.uuid4())


def swap_dict_keys_values(key_values_dict: dict[str, str]):
    return dict((v, k) for k, v in key_values_dict.items())


def create_keyize_json(key_modifier):
    def keyize_json(json: dict[str, any] | list[any]):
        """Recursively camelize all keys of all dicts in any given JSON."""
        is_dict = isinstance(json, dict)
        new_json = {} if is_dict else [] if isinstance(json, list) else None
        if new_json is None:
            return json

        for item_or_key in json:
            if is_dict:
                key = item_or_key
                value = json[key]
            else:
                key = None
                value = item_or_key

            if is_dict:
                next_key = key
                if not (isinstance(key, str) and key.startswith("<") and key.endswith(">")):
                    next_key = key_modifier(key)
                new_json[next_key] = keyize_json(value)
            else:
                new_json.append(keyize_json(value))

        return new_json

    return keyize_json


camelize_json = create_keyize_json(pydash.camel_case)
snakeize_json = create_keyize_json(pydash.snake_case)


def multireplace(text: str, rep: dict[str, str]):
    """
    See also:
        https://stackoverflow.com/a/6117124
    """

    if not rep:
        return text  # Return text without any string manipulation being done

    # Sort longest keys first so shorter keys never corrupt longer overlapping tokens.
    sorted_items = sorted(
        ((k, v) for k, v in rep.items() if isinstance(k, str) and k),
        key=lambda kv: len(kv[0]),
        reverse=True,
    )
    if not sorted_items:
        return text
    escaped_rep = {re.escape(k): v for k, v in sorted_items}
    pattern = re.compile("|".join(escaped_rep.keys()))
    return pattern.sub(lambda m: escaped_rep[re.escape(m.group(0))], text)


_LABEL = r"<\w+_\d+>"
# The addresses a reader of the answer could open or load, and the labels outside them.
_ADDRESS_OR_LABEL = regex.compile(
    # [text](address "title") and ![text](address)
    r"(?=[\]\"'`hw/<])(?:\]\((?P<inline>\s*)"
    # [text]: address
    r"|\]:(?<=^[ \t>*+\-\d.)]{0,40}\[(?:\\.|[^\[\]\\\n]){1,999}\]:)\s*(?P<definition>\S*+)"
    # "https://...": a quoted address ends at its quote
    rf"|(?P<quote>[\"'`])(?P<quoted>(?:https?:)?//(?:{_LABEL}|(?!(?P=quote))[^\s<>])*+)"
    # Where Markdown links a plain address, it runs to the next space. A comma can only end the host.
    rf"|(?<![^\s*_~(<\[])(?P<bare>(?:https?://|www\.)(?:[^\s<>/?#,;|]*+(?![,;|])(?:{_LABEL}|[^\s<>])*+)?)"
    # In CSV, code and the like
    rf"|(?P<embedded>(?:https?:|(?<==))//(?:{_LABEL}|[^\s<>\"'`,;|{{}}\\])*+)"
    rf"|(?P<label>{_LABEL}))",
    regex.I | regex.M,
)
_LAST_WORD = regex.compile(r"\S+\Z")
_LINK_SYNTAX = regex.compile(r"\\.|[()\n]")
_OWN_LINK = regex.compile(rf"(?:https?://)?({_LABEL})", regex.I)
_RECIPIENT = regex.compile(r"(?:mailto:(<EMAIL\w*>)|(?:tel|sms):(<PHONE\w*>))(?=$|[?\s])", regex.I)


class StreamingPiiRestorer:
    """
    Put the real values back into an answer that arrives in chunks of any size.

    A value stays out of the address of a link or image. The model, or a page it read, chose that
    address, and opening or drawing it would send the value there. The user's own link and the
    recipient of a mail or phone link are safe. Everywhere else every placeholder is replaced.
    """

    def __init__(self, rep: dict[str, str] | None):
        self._values = {k: v for k, v in (rep or {}).items() if isinstance(k, str) and isinstance(v, str)}
        self._context = ""  # the text just before the pending one, as the model wrote it
        self._pending = ""
        self._gap = ""

    def feed(self, chunk: str, gap: str = "") -> str:
        """`gap` is the space between this chunk and the next. It only disappears where it would
        cut a placeholder in two."""
        if not self._values:
            return chunk + gap
        if self._gap and not self._is_label_part(self._pending[self._pending.rfind("<"):] + chunk):
            chunk = self._gap + chunk
        text, self._gap = self._pending + chunk, ""
        last_label = text.rfind("<")
        if gap and last_label >= 0 and ">" not in text[last_label:] and self._is_label_part(text[last_label:]):
            self._gap = gap
        else:
            text += gap
        return self._restore(text)

    def flush(self) -> str:
        text, self._gap = self._pending + self._gap, ""
        return self._restore(text, finished=True)

    def _is_label_part(self, text: str) -> bool:
        return any(label.startswith(text) or text.startswith(label) for label in self._values)

    def _restore(self, text: str, finished: bool = False) -> str:
        text, copied = self._context + text, len(self._context)
        unfinished = None if finished else _LAST_WORD.search(text, copied)
        end = unfinished.start() if unfinished else len(text)
        pieces, position = [], copied
        while match := _ADDRESS_OR_LABEL.search(text, position):
            position = match.end()
            if match["inline"] is not None:
                position = _link_end(text, position)
            if position > end or (position == len(text) and not finished):
                end = min(end, match.start())  # more of this address may follow
                break
            pieces += [text[copied:match.start()], self._replacement(match, text, position)]
            copied = position
        pieces.append(text[copied:end])
        self._context, self._pending = text[max(0, end - 4000):end], text[end:]
        return "".join(pieces)

    def _replacement(self, match, text: str, end: int) -> str:
        if match["label"]:
            return self._values.get(match[0], match[0])
        kind = next(name for name in ("inline", "definition", "quoted", "bare", "embedded") if match[name] is not None)
        begin = match.end() if kind == "inline" else match.start(kind)
        address, safe = text[begin:end], None
        target = address.split(maxsplit=1)[0] if address.strip() else ""
        if own := _OWN_LINK.fullmatch(target):
            is_link = target != own[1] or self._values.get(own[1], "").lower().startswith(("https://", "http://"))
            if is_link and not (kind == "inline" and _is_image(text, match.start())):
                safe = own[1]
        elif recipient := _RECIPIENT.match(target):
            safe = recipient[1] or recipient[2]
        if safe:
            address = address.replace(safe, self._values.get(safe, safe), 1)
        elif kind == "definition" and not regex.match(r"[^<]*[/:?#=&%\\]", target):
            # "[Tenant]: <PERSON_1>" is a filled-in form, not an address.
            address = regex.sub(_LABEL, lambda label: self._values.get(label[0], label[0]), address)
        return text[match.start():begin] + address


def _link_end(text: str, start: int) -> int:
    """Where the address of a link stops: at its closing parenthesis, or else at the end of the line."""
    depth = 0
    for match in _LINK_SYNTAX.finditer(text, start):
        if match[0] == "\n" or (match[0] == ")" and depth == 0):
            return match.start()
        depth += {"(": 1, ")": -1}.get(match[0], 0)
    return len(text)


def _is_image(text: str, bracket: int) -> bool:
    """Whether the "]" at this position closes the text of an image."""
    depth = 0
    for index in range(bracket, -1, -1):
        if text[index] in "[]" and text[index - 1:index] != "\\":
            depth += 1 if text[index] == "]" else -1
            if depth == 0:
                return text[index - 1:index] == "!"
    return True


def restore_pii(text: str, rep: dict[str, str] | None) -> str:
    """The whole answer with its real values. See StreamingPiiRestorer for the exceptions."""
    restorer = StreamingPiiRestorer(rep)
    return restorer.feed(text) + restorer.flush()


def split_pii_placeholder(pii_placehoder: str):
    parts = pii_placehoder[1:-1].split("_")
    nr = int(parts.pop())
    ph_type = "_".join(parts)
    return (ph_type, nr)


def make_pii_placeholder(ph_type: str, nr: int):
    return f"<{ph_type}_{nr}>"


def estimate_data_uri_bytes(data_uri: str) -> int:
    """
    Estimate decoded byte length of a data: URL.
    Handles base64 and non-base64 payloads. Returns 0 on parse failure.
    """
    try:
        if not isinstance(data_uri, str) or not data_uri.startswith("data:"):
            return 0
        comma_idx = data_uri.find(",")
        if comma_idx < 0:
            return 0
        header = data_uri[5:comma_idx]
        payload = data_uri[comma_idx + 1 :]
        if ";base64" in header.lower():
            # Strip whitespace just in case
            b64 = re.sub(r"\s+", "", payload)
            # Base64 => each 4 chars encode 3 bytes, minus padding
            pad = 0
            if b64.endswith("=="):
                pad = 2
            elif b64.endswith("="):
                pad = 1
            return max(0, (len(b64) * 3) // 4 - pad)
        # Percent-encoded form; unquote to bytes to get length
        try:
            return len(urllib.parse.unquote_to_bytes(payload))
        except Exception:
            return len(urllib.parse.unquote(payload).encode("utf-8", errors="ignore"))
    except Exception:
        return 0


def data_url_to_base64(data_url: str) -> tuple[str, str] | tuple[None, None]:
    """
    Parse a data: URL and return (base64_data, media_type).
    Returns (None, None) on failure or if not base64.
    """
    try:
        if not isinstance(data_url, str) or not data_url.startswith("data:"):
            return (None, None)
        comma_idx = data_url.find(",")
        if comma_idx < 0:
            return (None, None)
        header = data_url[5:comma_idx]
        payload = data_url[comma_idx + 1 :]
        media_type = "application/octet-stream"
        if ";" in header:
            media_type = header.split(";")[0] or media_type
        elif header:
            media_type = header
        if ";base64" not in header.lower():
            return (None, None)
        b64 = re.sub(r"\s+", "", payload)
        return (b64, media_type)
    except Exception:
        return (None, None)


def fetch_image_to_base64(url: str, timeout_s: float = 10.0) -> tuple[str, str]:
    """
    Fetch an HTTPS image (capped at 20 MiB, pooling connections) and return
    (base64_data, media_type). Raises on HTTP or size errors.
    """
    if not is_allowed_image_url(url):
        raise ValueError("Image URL not allowed")
    client = _get_image_fetch_client()
    with client.stream("GET", url, timeout=timeout_s) as r:
        if 300 <= r.status_code < 400:
            raise ValueError("Image URL redirects are not allowed")
        r.raise_for_status()
        cl_header = r.headers.get("content-length")
        if cl_header:
            try:
                if int(cl_header) > _MAX_IMAGE_FETCH_BYTES:
                    raise ValueError("Image exceeds 20 MiB limit")
            except ValueError as exc:
                if "limit" in str(exc):
                    raise
        chunks: list[bytes] = []
        total = 0
        for chunk in r.iter_bytes():
            if not chunk:
                continue
            total += len(chunk)
            if total > _MAX_IMAGE_FETCH_BYTES:
                raise ValueError("Image exceeds 20 MiB limit")
            chunks.append(chunk)
        media_type = r.headers.get("content-type", "application/octet-stream").split(";")[0]
        import base64 as _b64

        data_b64 = _b64.b64encode(b"".join(chunks)).decode("utf-8")
        return data_b64, media_type


# Media parsers read files that anybody can send: media_decoder.py (Pillow, PDFium, pypdf), Tesseract,
# exiftool, ffprobe and ffmpeg. None of them runs in the app's own process, which holds the keys and
# everyone's requests. In the enclave they run as a media user (a member of NITRO_MEDIA_GROUP)
# through a root-owned sudo rule (Dockerfile.nitro) that the media users cannot change: the app user
# may run MEDIA_SANDBOX as one of them, nothing else, with a reset environment and closed
# descriptors. The sandbox (scripts/nitro/media_sandbox.py, installed root-owned) sets its limits and
# seccomp filter (no sockets, no access to other processes, no NSM ioctl) before it runs anything, so
# every media-user process is filtered, timeout(1) and the cleanup included. A media user has
# strictly fewer rights than the app user; only the app group may run sudo.
MEDIA_SUDO = "/usr/bin/sudo"
MEDIA_SANDBOX = "/usr/local/lib/pryv-media-sandbox"
MEDIA_LOCK_PATH = "/tmp/nitro/media.lock"  # nosec B108: enclave tmpfs, owned by the app user
MEDIA_DISABLED_PATH = "/tmp/nitro/media.disabled"  # nosec B108: set once a parser outlives its job
MEDIA_LOCK_WAIT_S = 20.0
MEDIA_SHARED_TMP = ("/tmp", "/var/tmp", "/dev/shm")  # nosec B108: where a parser could leave files
MAX_MEDIA_OUTPUT_BYTES = 64 * 1024 * 1024  # as much as the sandbox lets a parser write
_MEDIA_DISABLED = False  # this worker's copy of MEDIA_DISABLED_PATH, in case the file can't be made
_MEDIA_JOB_USER: ContextVar[pwd.struct_passwd | None] = ContextVar("media_job_user", default=None)


class MediaUnavailable(MetadataScrubError):
    """No media job can run now (HTTP 503): the others kept every media user too long, or a parser
    outlived its job and media processing is disabled until the enclave restarts."""


def _media_users() -> tuple[int, list[pwd.struct_passwd]]:
    """The id of NITRO_MEDIA_GROUP and its members, once sudo and the worker groups are as
    Dockerfile.nitro and the enclave bootstrap set them up."""
    try:
        group = grp.getgrnam(os.environ.get("NITRO_MEDIA_GROUP", ""))
        users = [pwd.getpwnam(name) for name in group.gr_mem]
        sudo = os.stat(MEDIA_SUDO)
        sandbox = os.stat(MEDIA_SANDBOX)
    except (KeyError, OSError):
        raise PermissionError("media isolation is unavailable") from None
    if (
        not users
        or {user.pw_uid for user in users} & {0, os.geteuid()}
        or sudo.st_uid != 0
        or not sudo.st_mode & stat.S_ISUID
        or sudo.st_mode & stat.S_IXOTH
        or sandbox.st_uid != 0
        or sandbox.st_mode & 0o022
        or set(os.getgroups()) != {group.gr_gid, *(user.pw_gid for user in users)}
    ):
        raise PermissionError("media isolation is unavailable")
    return group.gr_gid, users


def media_isolated() -> bool:
    """Whether the media parsers are kept away from the app's memory, files and network. That takes
    the enclave image: elsewhere they are only processes of their own."""
    try:
        return os.environ.get("NITRO_ENCLAVE_MODE") == "1" and bool(_media_users())
    except PermissionError:
        return False


def _as_media_user(user: pwd.struct_passwd) -> list[str]:
    return [MEDIA_SUDO, "-n", "-u", user.pw_name, "-g", user.pw_name, "--", MEDIA_SANDBOX]


def media_command(argv: list[str], *, timeout: int) -> list[str]:
    """The command line for a media parser reading untrusted input. In the enclave it runs in
    MEDIA_SANDBOX as the user of the media_job() around it, and timeout(1) stops it a second before
    the caller's `timeout`. Outside the enclave argv is returned unchanged."""
    if os.environ.get("NITRO_ENCLAVE_MODE") != "1":
        return argv
    user = _MEDIA_JOB_USER.get()
    if user is None:
        raise PermissionError("media parsers run only in a media job")
    return _as_media_user(user) + [
        "/usr/bin/timeout", "-s", "KILL", str(max(1, timeout - 1)), *argv,
    ]


def media_output(argv: list[str], data: bytes, *, timeout: float, max_bytes: int = MAX_MEDIA_OUTPUT_BYTES) -> bytes:
    """What a media parser writes to its standard output for `data` on its standard input. It gets
    nothing else: no other open file, and of the environment only where to find programs. Raises
    subprocess.TimeoutExpired or CalledProcessError. The output is as untrusted as `data`."""
    environment = {name: os.environ[name] for name in ("PATH", "LD_LIBRARY_PATH", "TESSDATA_PREFIX") if name in os.environ}
    in_enclave = os.environ.get("NITRO_ENCLAVE_MODE") == "1"
    seconds = max(1, math.ceil(timeout)) if in_enclave else timeout
    with media_job(), tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as output:
        source.write(data)
        source.seek(0)
        os.fchmod(source.fileno(), 0o444)  # Tesseract opens it again; nobody else can, as it has no name
        started = time.monotonic()
        process = subprocess.Popen(
            media_command(argv, timeout=math.ceil(seconds) + 1),
            stdin=source, stdout=output, stderr=subprocess.DEVNULL, env=environment,
        )
        while process.poll() is None:  # Popen.wait() would notice the end up to 50 ms late
            if time.monotonic() - started > (seconds + 5 if in_enclave else seconds):
                with contextlib.suppress(PermissionError):  # sudo is root's: the end of the job ends the parser
                    process.kill()
                    process.wait()
                raise subprocess.TimeoutExpired(argv, seconds)
            time.sleep(0.003)
        if process.returncode and time.monotonic() - started >= seconds:
            raise subprocess.TimeoutExpired(argv, seconds)
        if process.returncode:
            raise subprocess.CalledProcessError(process.returncode, argv)
        size = os.fstat(output.fileno()).st_size
        if size > max_bytes:
            raise ValueError("a media parser wrote too much")
        return os.pread(output.fileno(), size, 0)


def media_disabled() -> bool:
    """True once a parser outlived its job (in any worker): media jobs answer 503 until restart."""
    return _MEDIA_DISABLED or os.path.exists(MEDIA_DISABLED_PATH)


def _media_processes(uid: int) -> list[int]:
    """Live processes holding `uid` (real, effective, saved or filesystem), read from /proc. Raises
    OSError if /proc hides other users' processes, so the check never passes blind."""
    os.close(os.open("/proc/1/status", os.O_RDONLY))
    found = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/status", encoding="ascii", errors="replace") as status:
                fields = dict(line.split(":", 1) for line in status if ":" in line)
        except OSError:
            continue  # it exited meanwhile
        if fields.get("State", "").split()[:1] in (["Z"], ["X"]):
            continue  # dead, waiting to be reaped
        if str(uid) in fields.get("Uid", "").split():
            found.append(int(entry))
    return found


def _end_media_processes(user: pwd.struct_passwd) -> None:
    """Kill every media-user process and confirm through /proc that none is left, then delete what
    the media user left in the shared temporary directories (best effort; the job's own
    directories are private again and removed by their owner). If a process survives (for example
    the kill could not start), media processing is disabled for this boot."""
    global _MEDIA_DISABLED
    for _ in range(5):
        try:
            _run_as_media_user(user, ["/usr/bin/kill", "-9", "--", "-1"])
            if not _media_processes(user.pw_uid):
                leftovers = [*MEDIA_SHARED_TMP, "-xdev", "-mindepth", "1", "-uid", str(user.pw_uid)]
                with contextlib.suppress(OSError, subprocess.SubprocessError):
                    _run_as_media_user(user, ["/usr/bin/find", *leftovers, "-delete"])
                return
        except (OSError, subprocess.SubprocessError):
            pass
        time.sleep(0.2)
    _MEDIA_DISABLED = True  # this worker even if the file cannot be created
    with contextlib.suppress(OSError):
        os.close(os.open(MEDIA_DISABLED_PATH, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600))
    raise MediaUnavailable("a media parser outlived its job; media processing is disabled")


def _run_as_media_user(user: pwd.struct_passwd, argv: list[str]) -> None:
    subprocess.run(_as_media_user(user) + argv, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=10, check=False)


def _claim_media_user() -> tuple[pwd.struct_passwd, int]:
    """A media user that no other job in any worker has, and the lock that keeps it so until closed."""
    _, users = _media_users()
    deadline = time.monotonic() + MEDIA_LOCK_WAIT_S
    while True:
        for user in users:
            lock_fd = os.open(f"{MEDIA_LOCK_PATH}.{user.pw_name}", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return user, lock_fd
            except BlockingIOError:
                os.close(lock_fd)
        if time.monotonic() >= deadline:
            raise MediaUnavailable("media parsers are busy")
        time.sleep(0.05)


@contextlib.contextmanager
def media_job(*directories: str):
    """The work on one file, isolated from all other work (enclave only). The job has a media user of
    its own, waited for at most MEDIA_LOCK_WAIT_S; the given private directories are shared with
    that user only for the job; afterwards they are private again, every process of the user is
    killed, daemons included, and verified gone, and the user's files in MEDIA_SHARED_TMP are
    deleted, all before another job gets the user. Input files inside are shared with
    share_with_media(). A job inside a job is a part of it. Raises MediaUnavailable (503), or
    PermissionError if the isolation is not in place."""
    if os.environ.get("NITRO_ENCLAVE_MODE") != "1" or (_MEDIA_JOB_USER.get() and not directories):
        yield
        return
    user, lock_fd = _claim_media_user()
    try:
        if media_disabled():
            raise MediaUnavailable("media processing is disabled")
        for directory in directories:
            os.chown(directory, -1, user.pw_gid)
            os.chmod(directory, 0o770)
        job = _MEDIA_JOB_USER.set(user)
        try:
            yield
        finally:
            _MEDIA_JOB_USER.reset(job)
            try:
                for directory in directories:
                    os.chmod(directory, 0o700)
            finally:
                _end_media_processes(user)
    finally:
        os.close(lock_fd)  # releases the lock


def share_with_media(path: str) -> None:
    """Give the media users access to a private temporary file (enclave); its directory is shared
    with one of them, and only while a media_job() runs."""
    if os.environ.get("NITRO_ENCLAVE_MODE") != "1":
        return
    os.chown(path, -1, _media_users()[0])
    os.chmod(path, 0o660)


def scrub_file_metadata_with_exiftool(
    file_bytes: bytes,
    *,
    media_type: str,
) -> bytes:
    """
    Strip editable metadata from a supported image file via exiftool.

    Raises MetadataScrubError when the binary is unavailable, the command fails,
    or no scrubbed output can be read back.
    """
    suffix_by_media_type = {
        "image/jpeg": ".jpg",
        "image/jpg": ".jpg",
        "image/png": ".png",
        "image/webp": ".webp",
    }

    if not isinstance(file_bytes, (bytes, bytearray)) or not file_bytes:
        raise MetadataScrubError("file bytes missing")

    suffix = suffix_by_media_type.get(str(media_type or "").lower())
    if not isinstance(suffix, str):
        raise MetadataScrubError(f"unsupported media type: {media_type}")

    if shutil.which("exiftool") is None:
        raise MetadataScrubError("exiftool binary not available")

    tmp_dir = None
    try:
        tmp_dir = tempfile.mkdtemp(prefix="metadata_scrub_")
        tmp_path = os.path.join(tmp_dir, f"image{suffix}")
        with open(tmp_path, "xb") as tmp_file:
            tmp_file.write(bytes(file_bytes))
        share_with_media(tmp_path)

        try:
            run_kwargs: dict[str, Any] = {
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
                "text": True,
                "check": False,
            }
            try:
                sig = inspect.signature(subprocess.run)
                accepts_timeout = (
                    "timeout" in sig.parameters
                    or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
                )
            except Exception:
                accepts_timeout = True
            if accepts_timeout:
                run_kwargs["timeout"] = 15
            with media_job(tmp_dir):  # exiftool writes its output next to the input
                result = subprocess.run(
                    media_command(["exiftool", "-overwrite_original", "-all=", tmp_path], timeout=15),
                    **run_kwargs,
                )
        except subprocess.TimeoutExpired as exc:
            raise MetadataScrubError("exiftool timed out after 15s") from exc
        if result.returncode != 0:
            stderr_text = (result.stderr or result.stdout or "").strip()
            if stderr_text:
                raise MetadataScrubError(f"exiftool failed: {stderr_text}")
            raise MetadataScrubError("exiftool failed without stderr")

        try:
            with open(tmp_path, "rb") as fh:
                scrubbed_bytes = fh.read()
        except OSError as exc:
            raise MetadataScrubError(f"scrubbed file unreadable: {exc}") from exc

        if not scrubbed_bytes:
            raise MetadataScrubError("scrubbed file empty")
        return scrubbed_bytes
    except MetadataScrubError:
        raise
    except OSError as exc:
        raise MetadataScrubError(f"exiftool invocation failed: {exc}") from exc
    finally:
        if tmp_dir is not None:
            shutil.rmtree(tmp_dir, ignore_errors=True)


def _extract_hostname(raw: str | None) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    raw = raw.strip()
    try:
        parsed = urlparse(raw)
        if parsed.hostname:
            return parsed.hostname.lower()
    except Exception:
        pass
    return raw.lower()


def _image_allowlist_hosts() -> set[str]:
    hosts = {"api.pinata.cloud", "gateway.pinata.cloud"}
    for key in ("PNT_GATEWAY_HOST", "NEXT_PUBLIC_PINATA_GATEWAY", "PINATA_GATEWAY_HOST"):
        host = _extract_hostname(os.environ.get(key))
        if host:
            hosts.add(host)
    return hosts


def is_allowed_image_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except Exception:
        return False
    if parsed.scheme != "https":
        return False
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    if host in ("localhost", "127.0.0.1", "::1", "metadata.google.internal"):
        return False
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False
    except ValueError:
        pass
    allowlist = _image_allowlist_hosts()
    return any(host == allowed or host.endswith(f".{allowed}") for allowed in allowlist)


def estimate_pdf_pages_from_bytes(pdf_bytes: bytes) -> int:
    """
    Fast heuristic: count '/Type /Page' occurrences. Not guaranteed accurate but avoids heavy libs
    when we only need a guardrail before full processing.
    """
    try:
        text = pdf_bytes[:2_000_000].decode("latin1", errors="ignore")
        pages = max(1, text.count("/Type /Page"))
        try:
            dbg("pdf_estimate_pages", {"bytes": len(pdf_bytes), "estimated": pages})
        except Exception:
            pass
        return pages
    except Exception as e:
        try:
            dbg("pdf_estimate_pages_error", str(e))
        except Exception:
            pass
        return 1


def decode_base64_to_bytes(b64: str) -> bytes:
    try:
        return base64.b64decode(b64, validate=True)
    except Exception:
        # Fallback tolerant decode
        return base64.b64decode(b64)


def _decoded(mode: str, data: bytes, *arguments, timeout: float) -> bytes:
    """What media_decoder.py says about a picture or PDF."""
    command = [sys.executable, "-I", "-B", os.path.abspath(media_decoder.__file__), mode, *map(str, arguments)]
    return media_output(command, data, timeout=timeout)


def _decoded_image(answer: bytes, max_pixels: int):
    """The picture that media_decoder.py sent. It has to be exactly as large as it says and as allowed."""
    from PIL import Image

    width, height = (int.from_bytes(answer[start:start + 4], "little") for start in (0, 4))
    # PDFium rounds the sides of a page up.
    if not (width and height and (width - 1) * (height - 1) <= max_pixels and len(answer) == 8 + 3 * width * height):
        raise ValueError("the decoder sent no valid picture")
    return Image.frombytes("RGB", (width, height), memoryview(answer)[8:])


def _pdf_page_count(pdf_bytes: bytes, timeout: float) -> int:
    count = _decoded("page-count", pdf_bytes, timeout=timeout)
    if not re.fullmatch(rb"[1-9]\d{0,5}", count):
        raise ValueError("PDF must contain at least one page")
    return int(count)


def _pdf_page(pdf_bytes: bytes, index: int, dpi: int, max_pixels: int, timeout: float):
    return _decoded_image(_decoded("page", pdf_bytes, index, dpi, max_pixels, timeout=timeout), max_pixels)


def pdf_bytes_to_page_images_jpeg_b64(pdf_bytes: bytes, max_pages: int = 10, dpi: int = 144) -> List[str]:
    """
    Convert a PDF byte stream into JPEG page images.
    """
    images_b64: List[str] = []
    with media_job():
        page_count = _pdf_page_count(pdf_bytes, timeout=60)
        if page_count > max_pages:
            raise ValueError(f"PDF has {page_count} pages; at most {max_pages} can be converted")
        for index in range(page_count):
            output = io.BytesIO()
            _pdf_page(pdf_bytes, index, dpi, MAX_REDACTED_IMAGE_PIXELS, timeout=60).save(output, format="JPEG", quality=90)
            images_b64.append(base64.b64encode(output.getvalue()).decode("utf-8"))
    return images_b64


# =============================================================================
# Presidio-based helpers (text/json/image)
# =============================================================================

def anonymize_text_with_presidio(
    text: str,
    entities: list[str] | None = None,
    score_threshold: float | None = None,
    context: str = "",
) -> str:
    """
    Use Microsoft Presidio to detect PII and anonymize it with simple label replacements.
    - entities: restrict detection to these types; when None, the default set and organizations.
    - score_threshold: override default threshold via env or param.
    - context: text before the value, such as its label. It is read but not returned.
    """
    t0 = time.time()
    try:
        dbg(
            "privacy_step",
            {
                "step": "anonymize_text_with_presidio_start",
                "text_length": len(text or ""),
                "entities_filter": bool(entities),
                "score_threshold_override": score_threshold is not None,
            },
        )
    except Exception:
        pass
    from presidio_anonymizer.entities import OperatorConfig

    try:
        analyzer = _get_presidio_analyzer()
        anonymizer = _get_presidio_anonymizer()
        st = score_threshold if isinstance(score_threshold, (int, float)) else None
        from pii_recognizers import analyze_private_text, get_aggressive_entities
        results = [
            result
            for result in analyze_private_text(
                analyzer, context + text,
                language="en",
                entities=entities or [*get_aggressive_entities(), "ORGANIZATION"],
                score_threshold=(st if st is not None else 0.35),
            )
            if result.end > len(context)
        ]
        for result in results:
            result.start, result.end = max(result.start - len(context), 0), result.end - len(context)

        operators = {
            "PERSON": OperatorConfig("replace", {"new_value": "[NAME]"}),
            "EMAIL_ADDRESS": OperatorConfig("replace", {"new_value": "[EMAIL]"}),
            "PHONE_NUMBER": OperatorConfig("replace", {"new_value": "[PHONE]"}),
            "IBAN_CODE": OperatorConfig("replace", {"new_value": "[IBAN]"}),
            "CREDIT_CARD": OperatorConfig("replace", {"new_value": "[CARD]"}),
            "DEFAULT": OperatorConfig("replace", {"new_value": "[PII]"}),
        }

        redacted = anonymizer.anonymize(text=text, analyzer_results=results, operators=operators)
        try:
            counts: dict[str, int] = {}
            for r in results:
                et = getattr(r, "entity_type", None)
                if isinstance(et, str) and et:
                    counts[et] = counts.get(et, 0) + 1
            dbg(
                "privacy_step",
                {
                    "step": "anonymize_text_with_presidio_complete",
                    "elapsed_ms": int((time.time() - t0) * 1000),
                    "detected": counts,
                    "changed": redacted.text != text,
                },
            )
        except Exception:
            pass
        return redacted.text
    except Exception as e:
        dbg("presidio_anonymize_error", type(e).__name__)
        try:
            dbg(
                "privacy_step",
                {
                    "step": "anonymize_text_with_presidio_failed",
                    "elapsed_ms": int((time.time() - t0) * 1000),
                },
            )
        except Exception:
            pass
        # Fail closed: never return unredacted text if PII anonymization fails.
        raise RuntimeError("Presidio text anonymization failed") from e


def anonymize_json_strings(value: Any, entities: list[str] | None = None, score_threshold: float | None = None) -> Any:
    """
    Recursively apply Presidio anonymization to the strings, numbers and keys of a JSON value.
    Preserves overall shape. A value is read together with its key: 219099999 alone is any number.
    Raises when anonymization fails, so the caller never continues with the original.
    """
    from pii_recognizers import get_aggressive_entities

    t0 = time.time()
    stats = {"strings_processed": 0, "strings_modified": 0}

    try:
        dbg(
            "privacy_step",
            {
                "step": "anonymize_json_strings_start",
                "root_type": type(value).__name__,
            },
        )
    except Exception:
        pass

    seen: dict[tuple[str | None, str], str] = {}

    def _redact(text: str, key: str | None = "") -> str:
        """`key` is None when the text is itself a key."""
        if (key, text) not in seen:
            if (time.time() - t0) * 1000 > text_redaction_timeout_ms():
                raise TimeoutError("JSON redaction timed out")
            stats["strings_processed"] += 1
            seen[key, text] = anonymize_text_with_presidio(
                text,
                # Without organizations, for which the model takes keys such as "sku", "width" and "k10"
                entities=entities or (get_aggressive_entities() if key is None else None),
                score_threshold=score_threshold,
                context=f"{key}: " if key else "",
            )
            if seen[key, text] != text:
                stats["strings_modified"] += 1
        return seen[key, text]

    def _walk(val: Any, key: str = "") -> Any:
        if isinstance(val, str):
            return _redact(val, key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            red = _redact(str(val), key)
            return val if red == str(val) else red
        if isinstance(val, list):
            return [_walk(v, key) for v in val]
        if isinstance(val, dict):
            result = {}
            for name, item in val.items():
                label, count = _redact(name, None), 1
                while label in result:  # two different keys can both become "[EMAIL]"
                    count += 1
                    label = f"{_redact(name, None)} {count}"
                result[label] = _walk(item, name)
            return result
        return val

    result = _walk(value)
    try:
        dbg(
            "privacy_step",
            {
                "step": "anonymize_json_strings_complete",
                "elapsed_ms": int((time.time() - t0) * 1000),
                "strings_processed": stats["strings_processed"],
                "strings_modified": stats["strings_modified"],
            },
        )
    except Exception:
        pass
    return result


def parts_to_data_url(media_type: str, data_b64: str) -> str:
    try:
        mt = media_type or "application/octet-stream"
        return f"data:{mt};base64,{data_b64}"
    except Exception:
        return f"data:application/octet-stream;base64,{data_b64}"


def _expand_xyxy(x1: int, y1: int, x2: int, y2: int, *, w: int, h: int, padding: int) -> tuple[int, int, int, int]:
    try:
        p = int(padding)
    except Exception:
        p = 0
    if p <= 0:
        return (max(0, x1), max(0, y1), min(w, x2), min(h, y2))
    return (max(0, x1 - p), max(0, y1 - p), min(w, x2 + p), min(h, y2 + p))


def _find_faces(gray, *, scale_factor: float, min_neighbors: int, working_size: int) -> list[tuple[int, int, int, int]]:
    """Boxes (x1, y1, x2, y2) of faces, tilted, sideways and upside-down ones included."""
    import cv2
    import numpy as np

    # A classifier of its own: two threads that share one get each other's results.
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
            faces.append((*corners.min(axis=0).astype(int).tolist(), *corners.max(axis=0).astype(int).tolist()))
    return faces


def apply_face_blur(pil_image, faces_cfg: dict | None = None, debug_meta: dict | None = None):
    """
    Find faces in a PIL image and cover each with its average colour. A blurred face can still be
    recognized, so no setting weakens this: settings only make the search more thorough.

    Supported methods:
      - face_recognition (if installed)
      - opencv Haar cascade (if installed)
      - auto: prefer face_recognition, else opencv
    """
    meta = {
        "enabled": True,
        "method_requested": None,
        "method_used": None,
        "faces_detected": 0,
        "faces_blurred": 0,
        "fallback_reason": None,
        "params_used": {},
    }

    cfg = faces_cfg if isinstance(faces_cfg, dict) else {}

    # ---- Strength knobs (0..1) ----
    # If either is present, we derive detection/blur parameters and ignore low-level params.
    def _clamp_01(v):
        try:
            fv = float(v)
        except Exception:
            return None
        if fv < 0.0:
            return 0.0
        if fv > 1.0:
            return 1.0
        return fv

    detection_strength = _clamp_01(cfg.get("detection_strength"))
    blur_strength = _clamp_01(cfg.get("blur_strength"))
    strength_mode = detection_strength is not None or blur_strength is not None
    blur_enabled = bool(cfg.get("blur", True))
    if not blur_enabled:
        meta["enabled"] = False
        if isinstance(debug_meta, dict):
            debug_meta["faces"] = meta
        return pil_image, meta

    method = str(cfg.get("method", "auto") or "auto").strip().lower()
    if method not in ("auto", "opencv", "face_recognition"):
        method = "auto"
    meta["method_requested"] = method

    face_padding_px = int(cfg.get("face_padding_px") or 0)

    # Derived params from strength knobs (override/ignore low-level params when provided)
    derived = {}
    if strength_mode:
        derived["detection_strength"] = detection_strength if detection_strength is not None else 0.6
        face_padding_px = 0

    # Common params
    meta["params_used"].update(
        {
            "method": method,
            "face_padding_px": face_padding_px,
            **({"detection_strength": detection_strength} if detection_strength is not None else {}),
            **({"blur_strength": blur_strength} if blur_strength is not None else {}),
        }
    )

    # Imports are optional; choose method based on availability.
    face_recognition = None
    cv2 = None
    np = None
    try:
        import numpy as _np

        np = _np
    except Exception:
        np = None

    try:
        import cv2 as _cv2

        cv2 = _cv2
    except Exception:
        cv2 = None

    try:
        import face_recognition as _fr

        face_recognition = _fr
    except Exception:
        face_recognition = None

    chosen = method
    if chosen == "auto":
        chosen = "face_recognition" if face_recognition is not None else "opencv"

    if chosen == "face_recognition" and face_recognition is None:
        if method == "face_recognition":
            meta["fallback_reason"] = "face_recognition_not_installed"
            meta["method_used"] = None
            if isinstance(debug_meta, dict):
                debug_meta["faces"] = meta
            return pil_image, meta
        chosen = "opencv"
        meta["fallback_reason"] = "face_recognition_not_installed_fallback_to_opencv"

    if chosen == "opencv" and cv2 is None:
        meta["fallback_reason"] = "opencv_not_installed"
        meta["method_used"] = None
        if isinstance(debug_meta, dict):
            debug_meta["faces"] = meta
        return pil_image, meta

    # If we need arrays but numpy isn't available, skip safely.
    if np is None:
        meta["fallback_reason"] = "numpy_not_installed"
        meta["method_used"] = None
        if isinstance(debug_meta, dict):
            debug_meta["faces"] = meta
        return pil_image, meta

    # Convert image to array once.
    try:
        arr = np.array(pil_image)
        height = int(arr.shape[0])
        width = int(arr.shape[1])
    except Exception:
        meta["fallback_reason"] = "array_convert_failed"
        meta["method_used"] = None
        if isinstance(debug_meta, dict):
            debug_meta["faces"] = meta
        return pil_image, meta

    def _blur_box_xyxy(x1: int, y1: int, x2: int, y2: int):
        nonlocal arr
        x1c, y1c, x2c, y2c = _expand_xyxy(x1, y1, x2, y2, w=width, h=height, padding=face_padding_px)
        if x2c <= x1c or y2c <= y1c:
            return
        roi = arr[y1c:y2c, x1c:x2c]
        roi[:] = roi.reshape(-1, roi.shape[-1]).mean(axis=0)
        meta["faces_blurred"] += 1

    try:
        if chosen == "face_recognition":
            if strength_mode:
                ds = derived.get("detection_strength", 0.6)
                fr_model = "cnn" if ds >= 0.75 else "hog"
                upsample = int(round(ds * 2))
            else:
                fr_model = str(cfg.get("model", "hog") or "hog").strip().lower()
                upsample = int(cfg.get("upsample", 0) or 0)
            if fr_model not in ("hog", "cnn"):
                fr_model = "hog"
            if upsample < 0:
                upsample = 0
            if upsample > 10:
                upsample = 10

            meta["method_used"] = "face_recognition"
            meta["params_used"].update({"model": fr_model, "upsample": upsample})

            face_locs = face_recognition.face_locations(
                arr,
                number_of_times_to_upsample=upsample,
                model=fr_model,
            )
            meta["faces_detected"] = int(len(face_locs))
            for (top, right, bottom, left) in face_locs:
                w, h = right - left, bottom - top
                _blur_box_xyxy(int(left - 0.2 * w), int(top - 0.4 * h), int(right + 0.2 * w), int(bottom + 0.25 * h))

        elif chosen == "opencv":
            meta["method_used"] = "opencv"
            thorough = derived.get("detection_strength", 0) > 0.9
            scale_factor = min(max(float(cfg.get("scale_factor") or 1.1), 1.05), 1.1)
            min_neighbors = 3 if thorough else min(max(int(cfg.get("min_neighbors") or 4), 3), 4)
            working_size = 1400 if thorough else 1000
            meta["params_used"].update(
                {
                    "scale_factor": scale_factor,
                    "min_neighbors": min_neighbors,
                    "working_size": working_size,
                }
            )
            faces = _find_faces(
                cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY),
                scale_factor=scale_factor,
                min_neighbors=min_neighbors,
                working_size=working_size,
            )
            meta["faces_detected"] = len(faces)
            for face in faces:
                _blur_box_xyxy(*face)

        else:
            meta["fallback_reason"] = f"unknown_method:{chosen}"
            meta["method_used"] = None
    except Exception:
        meta["fallback_reason"] = "face_blur_error"

    # Convert back to PIL Image.
    try:
        from PIL import Image

        out = Image.fromarray(arr)
    except Exception:
        meta["fallback_reason"] = "face_image_conversion_failed"
        out = pil_image

    if isinstance(debug_meta, dict):
        debug_meta["faces"] = meta
    return out, meta


class ImageLimitError(RuntimeError):
    """The picture is too large, or takes too long to read, to be redacted here."""

    def __init__(self, message: str, *, code: str, status: int):
        super().__init__(message)
        self.code = code
        self.status = status


def open_image(data: bytes, formats: str = "PNG,JPEG,WEBP"):
    """The picture as a viewer shows it: turned upright, and white where it is transparent."""
    try:
        answer = _decoded(
            "picture", data, formats, MAX_IMAGE_PIXELS, MAX_REDACTED_IMAGE_PIXELS,
            timeout=float(os.environ.get("PII_IMAGE_TIMEOUT_S", "45")),
        )
    except subprocess.TimeoutExpired as exc:
        raise ImageLimitError("image takes too long to read", code="IMAGE_REDACTION_TIMEOUT", status=503) from exc
    except subprocess.CalledProcessError as exc:
        if exc.returncode == media_decoder.TOO_MANY_PIXELS:
            raise ImageLimitError("image has too many pixels", code="IMAGE_TOO_LARGE", status=413) from exc
        raise
    return _decoded_image(answer, MAX_REDACTED_IMAGE_PIXELS)


def convert_image_to_png_base64(image_b64: str) -> str:
    """
    Re-encode the first frame of any image Pillow can read (a GIF, for example)
    as PNG. Raises ValueError when the data is not a readable image.
    """
    try:
        frame = open_image(base64.b64decode(image_b64), "GIF,PNG,JPEG,WEBP,BMP,TIFF")
    except (ValueError, subprocess.CalledProcessError) as exc:
        raise ValueError("unreadable image") from exc
    output = io.BytesIO()
    frame.save(output, format="PNG")
    return base64.b64encode(output.getvalue()).decode("ascii")


def shrink_image_data_url(data_url: str, width: int, quality: int) -> str:
    """A redacted picture at no more than this width, as a JPEG."""
    from PIL import Image as _Image

    image_b64, _ = data_url_to_base64(data_url)
    image = open_image(base64.b64decode(image_b64))
    if image.width > width:
        image = image.resize((width, max(1, image.height * width // image.width)), _Image.Resampling.LANCZOS)
    output = io.BytesIO()
    image.save(output, format="JPEG", quality=quality)
    return parts_to_data_url("image/jpeg", base64.b64encode(output.getvalue()).decode("ascii"))


def image_media_type(image_b64: str) -> str:
    """The type of a redacted picture, read from its first bytes."""
    return "image/jpeg" if image_b64.startswith("/9j/") else "image/png"


@contextlib.contextmanager
def _picture_turn():
    """A turn for one picture or PDF page. A worker reads only a few at a time."""
    if not _PICTURE_SLOTS.acquire(timeout=float(os.environ.get("PII_IMAGE_TIMEOUT_S", "45"))):
        raise ImageLimitError("too many pictures at once", code="IMAGE_REDACTION_TIMEOUT", status=503)
    try:
        with media_job():
            yield
    finally:
        _PICTURE_SLOTS.release()


def redact_base64_image(b64_img: str, entities: list[str] | None = None, score_threshold: float | None = None, **options) -> str:
    """_redact_base64_image, for a few pictures at a time."""
    with _picture_turn():
        return _redact_base64_image(b64_img, entities, score_threshold, **options)


def _redact_base64_image(
    b64_img: str,
    entities: list[str] | None = None,
    score_threshold: float | None = None,
    *,
    faces_cfg: dict | None = None,
    debug: bool = False,
    debug_meta: dict | None = None,
) -> str:
    """
    Cover private text, faces, QR codes and barcodes in a base64 image, and return a new file without metadata.
    
    Args:
        b64_img: Base64-encoded image content
        entities: Optional list of specific PII entity types to redact. If None, uses default list.
        faces_cfg: Optional face controls (method/params/padding).
        debug: If True, populate debug_meta with face pipeline info (best effort).
    
    Raises RuntimeError if core dependencies missing (strict privacy enforcement).
    """
    started_at = time.monotonic()

    timings_ms: dict[str, int | None] = {
        "decode_load_ms": None,
        "engine_setup_ms": None,
        "ocr_redaction_ms": None,
        "face_blur_ms": None,
        "encode_ms": None,
        "total_ms": None,
    }
    engine_cache = {
        "cache_hit": None,
        "init_elapsed_ms": None,
        "custom_recognizer_count": None,
    }

    # Import core dependencies (raise on failure)
    try:
        from io import BytesIO
    except ImportError as e:
        raise RuntimeError(f"Core PII redaction dependencies missing: {e}")

    # Face-related deps are optional; face pipeline picks what it can use.

    # Use provided entities parameter, or fall back to environment/defaults
    if entities is None:
        entities = _default_image_redaction_entities()

    # Allow per-call override, else env, else default
    if score_threshold is None:
        try:
            st_env = os.environ.get("PII_SCORE_THRESHOLD")
            # Aggressive threshold: 0.35 for comprehensive PII detection
            score_threshold = float(st_env) if st_env is not None else 0.35
        except Exception:
            score_threshold = 0.35
    else:
        try:
            score_threshold = float(score_threshold)
        except Exception:
            score_threshold = 0.35
    
    # Decode and load image
    decode_started_at = time.monotonic()
    try:
        image = open_image(base64.b64decode(b64_img))
    except ImageLimitError:
        raise
    except Exception as e:
        raise RuntimeError(f"Failed to decode image: {e}")
    timings_ms["decode_load_ms"] = int((time.monotonic() - decode_started_at) * 1000)

    redacted = _redact_image(
        image, entities, score_threshold, faces_cfg=faces_cfg, debug=debug, debug_meta=debug_meta,
        timings_ms=timings_ms, engine_cache=engine_cache,
    )

    # Re-encode as PNG (lossless), or as JPEG when that exceeds what providers accept
    encode_started_at = time.monotonic()
    buf = BytesIO()
    redacted.info.clear()  # nothing from the source file goes along
    redacted.save(buf, format="PNG")
    if buf.tell() > 5_000_000:
        buf = BytesIO()
        redacted.save(buf, format="JPEG", quality=90)
    output_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    timings_ms["encode_ms"] = int((time.monotonic() - encode_started_at) * 1000)
    timings_ms["total_ms"] = int((time.monotonic() - started_at) * 1000)

    if isinstance(debug_meta, dict):
        debug_meta["timings_ms"] = timings_ms
        debug_meta["engine_cache"] = engine_cache

    try:
        payload = {
            "step": "redact_base64_image_complete",
            "elapsed_ms": timings_ms["total_ms"],
            "entities_checked": len(entities),
            "cache_hit": engine_cache["cache_hit"],
        }
        dbg("privacy_step", payload)
    except Exception:
        pass

    return output_b64


def _redact_image(
    image,
    entities: list[str],
    score_threshold: float,
    *,
    faces_cfg: dict | None = None,
    debug: bool = False,
    debug_meta: dict | None = None,
    timings_ms: dict | None = None,
    engine_cache: dict | None = None,
):
    """_redact_base64_image for a picture that is already decoded. Returns a new one of the same size."""
    timings_ms = {} if timings_ms is None else timings_ms
    engine_cache = {} if engine_cache is None else engine_cache
    engine_setup_started_at = time.monotonic()
    try:
        runtime, cache_hit = _get_image_redaction_runtime()
    except ImportError as e:
        raise RuntimeError(f"Core PII redaction dependencies missing: {e}")
    timings_ms["engine_setup_ms"] = int((time.monotonic() - engine_setup_started_at) * 1000)
    engine_cache["cache_hit"] = bool(cache_hit)
    engine_cache["init_elapsed_ms"] = runtime.get("init_elapsed_ms")
    engine_cache["custom_recognizer_count"] = runtime.get("custom_recognizer_count")
    redactor = runtime["redactor"]
    from image_ocr import ReadingTimeout

    # Faces are filled with one colour unless faces_cfg leaves them visible
    face_blur_started_at = time.monotonic()
    try:
        if debug and isinstance(debug_meta, dict):
            debug_meta.setdefault("faces_cfg", faces_cfg if isinstance(faces_cfg, dict) else None)
        redacted, _face_meta = apply_face_blur(image, faces_cfg=faces_cfg, debug_meta=debug_meta if debug else None)
    except Exception as exc:
        raise RuntimeError("Face redaction failed") from exc
    if _face_meta["enabled"] and (
        not _face_meta["method_used"]
        or _face_meta["fallback_reason"] not in (None, "face_recognition_not_installed_fallback_to_opencv")
    ):
        raise RuntimeError("Face redaction failed")
    timings_ms["face_blur_ms"] = int((time.monotonic() - face_blur_started_at) * 1000)

    # Black out private text and machine-readable codes. They are searched in the original picture:
    # a covered face or a black box could hide part of a name from the search.
    ocr_redaction_started_at = time.monotonic()
    try:
        redacted = redactor.redact(
            redacted,
            source=image,
            entities=entities,
            score_threshold=score_threshold,
            timeout_s=float(os.environ.get("PII_IMAGE_TIMEOUT_S", "45")),
        )
    except ReadingTimeout as e:
        raise ImageLimitError("image takes too long to read", code="IMAGE_REDACTION_TIMEOUT", status=503) from e
    except Exception as e:
        raise RuntimeError(f"OCR-based PII redaction failed: {e}")
    timings_ms["ocr_redaction_ms"] = int((time.monotonic() - ocr_redaction_started_at) * 1000)
    return redacted


# ---- PII Redaction Helper Functions ----

def expand_bounding_box(bbox: tuple, image_width: int, image_height: int, padding: int = 5) -> tuple:
    """
    Expand a bounding box by adding padding on all sides.
    Ensures complete PII coverage with safety margin.
    
    Args:
        bbox: (x1, y1, x2, y2) coordinates
        image_width: Image width for boundary checking
        image_height: Image height for boundary checking
        padding: Pixels to add on each side (default: 5)
    
    Returns:
        Expanded (x1, y1, x2, y2) tuple
    """
    x1, y1, x2, y2 = bbox
    return (
        max(0, x1 - padding),
        max(0, y1 - padding),
        min(image_width, x2 + padding),
        min(image_height, y2 + padding)
    )


def apply_regex_fallback_redaction(image, ocr_results, padding: int = 10):
    """
    Apply regex-based pattern matching as fallback for missed PII.
    Uses aggressive patterns to catch phone numbers, addresses, emails, etc.
    
    Args:
        image: PIL Image object
        ocr_results: OCR data with text and bounding boxes
        padding: Padding around detected regions
    
    Returns:
        PIL Image with additional redactions applied
    """
    import re
    from PIL import ImageDraw
    
    draw = ImageDraw.Draw(image)
    
    # Aggressive regex patterns
    patterns = {
        'email': r'[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}',
        'phone': r'[\+\(]?\d{1,3}[\s\-\.\)]?\(?\d{3}\)?[\s\-\.]?\d{3}[\s\-\.]?\d{4}',
        'ssn': r'\b\d{3}[\-\s]?\d{2}[\-\s]?\d{4}\b',
        'credit_card': r'\b\d{4}[\s\-]?\d{4}[\s\-]?\d{4}[\s\-]?\d{4}\b',
        'zip': r'\b\d{5}(?:\-\d{4})?\b',
        'card_last4': r'(?:card|mastercard|visa|amex|discover)[\s\-\*]+\d{4}',
        'receipt_num': r'(?:receipt|invoice|order)[\s#:]*[A-Z0-9\-]{4,20}',
    }
    
    # This is a simplified version - in production, integrate with OCR bounding boxes
    # For now, return image as-is (main redaction happens in Presidio layer)
    return image


def detect_contextual_pii(text: str, context_keywords: List[str] = None) -> List[dict]:
    """
    Detect PII based on contextual keywords.
    Finds text near keywords like "Bill to:", "Name:", "Contact:", etc.
    
    Args:
        text: Text to analyze
        context_keywords: Keywords that indicate PII follows
    
    Returns:
        List of detected PII regions with positions
    """
    if context_keywords is None:
        context_keywords = [
            "Bill to", "From", "To", "Name", "Contact", "Attention",
            "Attn", "Customer", "Client", "Patient", "Employee"
        ]
    
    import re
    detections = []
    
    for keyword in context_keywords:
        # Look for keyword followed by capitalized names
        pattern = rf'{re.escape(keyword)}[:\s]+([A-Z][a-z]+(?:\s+[A-Z][a-z]+){{1,3}})'
        matches = re.finditer(pattern, text)
        
        for match in matches:
            detections.append({
                'text': match.group(1),
                'start': match.start(1),
                'end': match.end(1),
                'context': keyword,
                'type': 'PERSON'
            })
    
    return detections


def redact_image_with_style(
    b64_img: str,
    style: str = "placeholders",
    entities: list[str] | None = None,
    score_threshold: float | None = None,
    *,
    faces_cfg: dict | None = None,
    debug: bool = False,
    debug_meta: dict | None = None,
) -> str:
    """
    Styled wrapper around image redaction. Currently applies pixel masking via
    Presidio Image Redactor.
    
    Args:
        b64_img: Base64-encoded image content
        style: Redaction style (reserved for future use)
        entities: Optional list of specific PII entity types to redact. If None, uses default list.
    """
    try:
        dbg(
            "privacy_step",
            {
                "step": "redact_image_with_style",
                "style": style,
                "custom_entities": entities is not None,
            },
        )
    except Exception:
        pass
    try:
        return redact_base64_image(
            b64_img,
            entities=entities,
            score_threshold=score_threshold,
            faces_cfg=faces_cfg,
            debug=debug,
            debug_meta=debug_meta,
        )
    except Exception:
        # Returning the original image bytes on failure is a privacy leak.
        if debug and isinstance(debug_meta, dict):
            debug_meta.setdefault("error", "image_redaction_failed")
        raise


# ---- PDF PII Redaction Helpers ----

from dataclasses import dataclass

@dataclass
class Detection:
    """PII detection result with text, span, type, and confidence"""
    text: str
    start: int
    end: int
    entity_type: str
    score: float


def build_presidio_analyzer():
    """
    Initialize Presidio analyzer with spaCy NLP engine and custom recognizers.
    Returns a configured AnalyzerEngine instance with enhanced PII detection.
    """
    import tldextract
    from presidio_analyzer import AnalyzerEngine, RecognizerRegistry
    from presidio_analyzer.nlp_engine import SpacyNlpEngine

    # Presidio's email recognizer delegates domain validation to the module-level
    # tldextract singleton. Replace it with the bundled Public Suffix List
    # snapshot so first use never downloads remote data.
    tldextract.extract = tldextract.TLDExtract(
        cache_dir=None,
        suffix_list_urls=(),
        fallback_to_snapshot=True,
    )

    class NamesOnlyEngine(SpacyNlpEngine):
        """Only spaCy's named entities. Its other steps cost more CPU than all rules together and
        change no detected character. Context words are compared as typed, in lower case."""

        _zone_lock = threading.Lock()

        def load(self):
            import spacy

            unused = ["tok2vec", "tagger", "parser", "senter", "attribute_ruler", "lemmatizer"]
            self.nlp = {model["lang_code"]: spacy.load(model["model_name"], exclude=unused) for model in self.models}

        def process_text(self, text, language):
            # spaCy keeps every new word (names, emails, passwords) until the process ends. A memory
            # zone frees the words of one text after it. A process can have only one zone at a time.
            with self._zone_lock, self.nlp[language].memory_zone():
                return super().process_text(text, language)

        def _doc_to_nlp_artifact(self, doc, language):
            for token in doc:
                token.lemma_ = token.lower_
            found = super()._doc_to_nlp_artifact(doc, language)
            # Copies: nothing that belongs to the zone may be used after it.
            found.tokens = [token.text for token in doc]
            found.entities = [
                SimpleNamespace(label_=entity.label_, start_char=entity.start_char, end_char=entity.end_char)
                for entity in found.entities
            ]
            return found

    nlp_engine = NamesOnlyEngine(
        models=[{"lang_code": "en", "model_name": detect_spacy_model_name()}]
    )
    nlp_engine.load()
    registry = RecognizerRegistry()
    registry.load_predefined_recognizers(languages=["en"], nlp_engine=nlp_engine)
    # A host name starts where its characters start. Without this anchor the rule tries every dot of a
    # row of dots as a start, and 4,000 dots take a minute.
    for recognizer in registry.recognizers:
        if recognizer.name == "UrlRecognizer":
            for pattern in recognizer.patterns:
                pattern.regex = pattern.regex.replace("(?i)((www", r"(?i)(?<![a-z0-9.\-])((www", 1)
                pattern.compiled_regex = None
    analyzer = AnalyzerEngine(
        registry=registry,
        nlp_engine=nlp_engine,
        supported_languages=["en"],
    )
    
    # Missing recognizers must fail initialization, never silently reduce coverage.
    from pii_recognizers import add_custom_recognizers_to_analyzer
    analyzer.pryv_custom_recognizer_count = add_custom_recognizers_to_analyzer(analyzer)

    return analyzer


_DEFAULT_BUILD_PRESIDIO_ANALYZER = build_presidio_analyzer


def analyze_line(analyzer, text: str, entities: List[str], score_threshold: float) -> List[Detection]:
    """
    Analyze a single line of text with Presidio and deduplicate overlapping detections.
    Returns a list of Detection objects sorted and deduplicated.
    """
    from pii_recognizers import analyze_private_text
    results = analyze_private_text(
        analyzer, text, language="en", entities=entities, score_threshold=score_threshold,
    )
    return [
        Detection(text=text[r.start:r.end], start=r.start, end=r.end,
                  entity_type=r.entity_type, score=r.score)
        for r in results
    ]


class PDFRedactionError(RuntimeError):
    """PDF redaction failed before a complete sanitized artifact was produced."""


class PDFPageLimitError(PDFRedactionError):
    """The complete PDF cannot be processed within the configured page limit."""


class PDFTimeLimitError(PDFRedactionError):
    """Redacting every page takes longer than the server allows."""


class PDFRedactionConfigurationError(PDFRedactionError):
    """A PDF redaction limit or threshold is unsafe or invalid."""


def _pdf_redaction_page_limit(max_pages: int | None) -> int:
    try:
        server_limit = int(os.environ.get("PII_PDF_MAX_PAGES", "20"))
    except (TypeError, ValueError) as exc:
        raise PDFRedactionConfigurationError("PII_PDF_MAX_PAGES must be an integer") from exc
    if server_limit < 1 or server_limit > 200:
        raise PDFRedactionConfigurationError("PII_PDF_MAX_PAGES must be between 1 and 200")

    if max_pages is None:
        return server_limit
    if isinstance(max_pages, bool):
        raise PDFRedactionConfigurationError("PDF max_pages must be a positive integer")
    try:
        requested_limit = int(max_pages)
    except (TypeError, ValueError) as exc:
        raise PDFRedactionConfigurationError("PDF max_pages must be a positive integer") from exc
    if requested_limit < 1:
        raise PDFRedactionConfigurationError("PDF max_pages must be at least 1")
    return min(server_limit, requested_limit)


def _pdf_redaction_dpi() -> int:
    try:
        dpi = int(os.environ.get("PII_PDF_REDACTION_DPI", "144"))
    except (TypeError, ValueError) as exc:
        raise PDFRedactionConfigurationError("PII_PDF_REDACTION_DPI must be an integer") from exc
    if dpi < 72 or dpi > 300:
        raise PDFRedactionConfigurationError("PII_PDF_REDACTION_DPI must be between 72 and 300")
    return dpi


def _pdf_redaction_score_threshold(requested: float | str | None) -> float:
    import math as _math

    try:
        server_maximum = float(os.environ.get("PII_PDF_MAX_SCORE_THRESHOLD", "0.5"))
    except (TypeError, ValueError) as exc:
        raise PDFRedactionConfigurationError(
            "PII_PDF_MAX_SCORE_THRESHOLD must be a number"
        ) from exc
    if not _math.isfinite(server_maximum) or server_maximum <= 0.0 or server_maximum > 1.0:
        raise PDFRedactionConfigurationError(
            "PII_PDF_MAX_SCORE_THRESHOLD must be greater than 0 and at most 1"
        )

    value = os.environ.get("PII_SCORE_THRESHOLD", "0.45") if requested is None else requested
    try:
        threshold = float(value)
    except (TypeError, ValueError) as exc:
        raise PDFRedactionConfigurationError("PDF score_threshold must be a number") from exc
    if not _math.isfinite(threshold) or threshold < 0.0 or threshold > 1.0:
        raise PDFRedactionConfigurationError("PDF score_threshold must be between 0 and 1")
    # Callers may ask for stricter redaction, never for looser than the server maximum.
    return min(threshold, server_maximum)


def redact_pdf_base64(
    b64_pdf: str,
    style: str = "placeholders",
    max_pages: int | None = None,
    entities: list[str] | None = None,
    score_threshold: float | None = None,
) -> str:
    """
    Redact every page of a PDF and rebuild a new raster-only document.

    Security invariants:
      * A document is either processed in full or rejected in full.
      * No source page, text layer, attachment, annotation, or metadata object is
        copied into the returned PDF.
      * Image/OCR redaction runs for every page, including scanned/image-only
        pages.
      * Any page failure aborts the entire operation.
    """
    from io import BytesIO as _BytesIO

    started_at = time.monotonic()
    page_limit = _pdf_redaction_page_limit(max_pages)
    dpi = _pdf_redaction_dpi()

    try:
        max_bytes = int(os.environ.get("PII_PDF_MAX_BYTES", str(35 * 1024 * 1024)))
    except (TypeError, ValueError) as exc:
        raise PDFRedactionConfigurationError("PII_PDF_MAX_BYTES must be an integer") from exc
    if max_bytes < 1:
        raise PDFRedactionConfigurationError("PII_PDF_MAX_BYTES must be positive")

    if not isinstance(b64_pdf, str) or not b64_pdf:
        raise PDFRedactionError("PDF base64 content is required")
    try:
        pdf_bytes = base64.b64decode(b64_pdf, validate=True)
    except Exception as exc:
        raise PDFRedactionError("Invalid base64 PDF data") from exc
    if not pdf_bytes or len(pdf_bytes) > max_bytes:
        raise PDFRedactionError(f"PDF size must be between 1 and {max_bytes} bytes")

    if entities is None:
        ents_env = os.environ.get("PII_ENTITIES")
        if isinstance(ents_env, str) and ents_env.strip():
            entities = [value.strip() for value in ents_env.split(",") if value.strip()]
        else:
            try:
                from pii_recognizers import get_aggressive_entities

                entities = get_aggressive_entities()
            except ImportError:
                entities = [
                    "EMAIL_ADDRESS",
                    "PHONE_NUMBER",
                    "CREDIT_CARD",
                    "US_SSN",
                    "IBAN_CODE",
                    "IP_ADDRESS",
                    "MEDICAL_LICENSE",
                    "US_BANK_NUMBER",
                    "US_DRIVER_LICENSE",
                    "US_ITIN",
                    "US_PASSPORT",
                    "UK_NHS",
                    "UK_NINO",
                    "NRP",
                    "PERSON",
                    "URL",
                    "CRYPTO",
                    "DATE_TIME",
                    "ADDRESS",
                    "CREDIT_CARD_LAST4",
                    "US_EIN",
                    "LOCATION",
                    "RECEIPT_NUMBER",
                    "DATE",
                ]

    threshold = _pdf_redaction_score_threshold(score_threshold)

    try:
        from pypdf import PdfReader  # for the new PDF; the source is opened only by media_decoder.py
    except Exception as exc:
        raise PDFRedactionError("PDF redaction dependencies are unavailable") from exc

    time_limit = float(os.environ.get("PII_PDF_TIMEOUT_S", "240"))
    deadline = started_at + time_limit
    if not _PDF_SLOTS.acquire(timeout=time_limit):
        raise PDFTimeLimitError("Too many PDFs at once")
    redacted_pages = []
    try:
        with media_job():
            total_pages = _pdf_page_count(pdf_bytes, timeout=deadline - time.monotonic())
            if total_pages > page_limit:
                raise PDFPageLimitError(
                    f"PDF has {total_pages} pages; the complete-document limit is {page_limit}"
                )
            # A few bytes can describe a page of any size, so bound the pixels of each page and of all.
            page_pixels = min(MAX_REDACTED_IMAGE_PIXELS, 100_000_000 // total_pages)

            for page_index in range(total_pages):
                if time.monotonic() > deadline:
                    raise PDFTimeLimitError("PDF takes too long to redact")
                page = _pdf_page(pdf_bytes, page_index, dpi, page_pixels, timeout=deadline - time.monotonic())
                with _picture_turn():
                    redacted_pages.append(_redact_image(page, entities, threshold))

        if len(redacted_pages) != total_pages:
            raise PDFRedactionError(
                f"PDF page coverage mismatch: processed {len(redacted_pages)} of {total_pages}"
            )

        output_buffer = _BytesIO()
        redacted_pages[0].save(
            output_buffer,
            format="PDF",
            save_all=True,
            append_images=redacted_pages[1:],
            resolution=float(dpi),
            # No timestamps: a stateless send rebuilds this PDF and must match its preview digest.
            creationDate=None,
            modDate=None,
        )
        redacted_pdf = output_buffer.getvalue()
        if not redacted_pdf:
            raise PDFRedactionError("PDF rebuild produced an empty artifact")

        verification_doc = PdfReader(_BytesIO(redacted_pdf), strict=True)
        if len(verification_doc.pages) != total_pages:
            raise PDFRedactionError(
                f"PDF verification mismatch: rebuilt {len(verification_doc.pages)} of {total_pages} pages"
            )
        if getattr(verification_doc, "attachments", {}):
            raise PDFRedactionError("PDF verification found an embedded file")
        if any((page.extract_text() or "").strip() for page in verification_doc.pages):
            raise PDFRedactionError("PDF verification found a surviving text layer")

        try:
            dbg(
                "privacy_step",
                {
                    "step": "redact_pdf_base64_complete",
                    "elapsed_ms": int((time.monotonic() - started_at) * 1000),
                    "pages_total": total_pages,
                    "pages_processed": len(redacted_pages),
                    "raster_only": True,
                },
            )
        except Exception:
            pass
        return base64.b64encode(redacted_pdf).decode("ascii")
    except (PDFRedactionError, PDFRedactionConfigurationError, MediaUnavailable):
        raise
    except subprocess.TimeoutExpired as exc:
        raise PDFTimeLimitError("PDF takes too long to redact") from exc
    except ImageLimitError as exc:  # a page took too long, or waited too long for its turn
        raise PDFTimeLimitError(str(exc)) from exc
    except Exception as exc:
        raise PDFRedactionError(
            f"PDF redaction failed before a complete artifact was produced: {exc}"
        ) from exc
    finally:
        _PDF_SLOTS.release()
        for redacted_page in redacted_pages:
            redacted_page.close()
