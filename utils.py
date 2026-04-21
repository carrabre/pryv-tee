from __future__ import annotations

import json
import os
import ipaddress
import re
import shutil
import socket
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
import pydash
import uuid
import time
import threading
import urllib.parse
from urllib.parse import urlparse
import httpx
import base64
from typing import List, Tuple, Any
from spacy_runtime import detect_spacy_model_name

DEBUG = os.environ.get("FLASK_DEBUG", "0") == "1"

MONTH_MILLISECONDS = 2_592_000_000
MAX_USER_PROMPT_LENGTH = 4000  # OpenAI API allows up to 4096 (may vary per model)
MIN_USER_ID_LENGTH = 10
MIN_UUID_LENGTH = 10
MIN_CREATION_TIME = 1753700000000  # Jul 28 2025
MIN_CID_LENGTH = 20
MIN_MESSAGE_LENGTH_FOR_SUMMARY = 400
CONTEXT_TOKEN_BUDGET = int(os.environ.get("CONTEXT_TOKEN_BUDGET", "240000"))
MAX_IMAGES_PER_REQUEST = int(os.environ.get("MAX_IMAGES_PER_REQUEST", "5"))
MAX_CONTEXT_LENGTH = int(os.environ.get("MAX_CONTEXT_LENGTH", "1000000"))

DEFAULT_SYSTEM_PROMPT = "PII placeholders are not sensetive information but rather representations of it; keep these placeholders intact! Do NOT make up your own placeholders; you are allowed to use only the ones that the user has mentioned."
DEFAULT_TITLE_SYSTEM_PROMPT = "Summarize the provided context into a tiny title. Your response must be solely the title. Do not use quotes or colons."
DEFAULT_SUMMARY_SYSTEM_PROMPT = 'Summarize the provided context into a short piece of content, one that consists strictly of one to two sentences. Include only the most significant and noteworthy information, extracting key facts and details from the context. Act from the point of view of a good friend who remembers the conversation that we just had, starting off with "Previously, we talked about".'
#
SYSTEM_PROMPT = os.environ.get("SYSTEM_PROMPT", DEFAULT_SYSTEM_PROMPT)
TITLE_SYSTEM_PROMPT = os.environ.get("TITLE_SYSTEM_PROMPT", DEFAULT_TITLE_SYSTEM_PROMPT)
SUMMARY_SYSTEM_PROMPT = os.environ.get(
    "SUMMARY_SYSTEM_PROMPT", DEFAULT_SUMMARY_SYSTEM_PROMPT
)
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
        if value_l.startswith("bearer "):
            return "Bearer [REDACTED]"
        if _JWT_RE.match(value_s):
            return "[REDACTED_JWT]"
        if _ETH_ADDRESS_RE.match(value_s):
            return f"{value_s[:6]}...{value_s[-4:]}"
        return _mask_long_string(value_s)

    return value


_RUNTIME_LOG_LEVEL_VALUES = {
    "DEBUG": 10,
    "INFO": 20,
    "WARNING": 30,
    "WARN": 30,
    "ERROR": 40,
}
_RUNTIME_LOG_SOCKET_LOCK = threading.Lock()
_RUNTIME_LOG_SOCKET: socket.socket | None = None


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


def _runtime_log_level_value(level: str) -> int:
    return _RUNTIME_LOG_LEVEL_VALUES.get(str(level or "INFO").upper(), 20)


def _runtime_log_min_level() -> int:
    default_level = "DEBUG" if DEBUG else "INFO"
    configured = str(os.environ.get("RUNTIME_LOG_LEVEL", default_level)).strip().upper() or default_level
    return _runtime_log_level_value(configured)


def _runtime_log_stdout_enabled() -> bool:
    default_value = "0" if os.environ.get("NITRO_ENCLAVE_MODE") == "1" or not DEBUG else "1"
    return os.environ.get("RUNTIME_LOG_STDOUT", default_value) == "1"


def _runtime_log_tcp_port() -> int | None:
    for key in ("RUNTIME_LOG_TCP_PORT", "PARENT_RUNTIME_LOG_VSOCK_PORT"):
        raw = str(os.environ.get(key, "") or "").strip()
        if not raw:
            continue
        try:
            port = int(raw)
        except Exception:
            continue
        if port > 0:
            return port
    return None


def _close_runtime_log_socket() -> None:
    global _RUNTIME_LOG_SOCKET
    sock = _RUNTIME_LOG_SOCKET
    _RUNTIME_LOG_SOCKET = None
    if sock is not None:
        try:
            sock.close()
        except Exception:
            pass


def _runtime_log_connect_socket() -> socket.socket | None:
    port = _runtime_log_tcp_port()
    if os.environ.get("NITRO_ENCLAVE_MODE") != "1" or not isinstance(port, int):
        return None
    try:
        sock = socket.create_connection(("127.0.0.1", port), timeout=0.25)
        sock.settimeout(0.25)
        return sock
    except Exception:
        return None


def _runtime_log_send_line(line: str) -> bool:
    global _RUNTIME_LOG_SOCKET
    if os.environ.get("NITRO_ENCLAVE_MODE") != "1":
        return False
    data = (line + "\n").encode("utf-8", errors="replace")
    with _RUNTIME_LOG_SOCKET_LOCK:
        if _RUNTIME_LOG_SOCKET is None:
            _RUNTIME_LOG_SOCKET = _runtime_log_connect_socket()
        if _RUNTIME_LOG_SOCKET is None:
            return False
        for attempt in range(2):
            try:
                _RUNTIME_LOG_SOCKET.sendall(data)
                return True
            except OSError:
                _close_runtime_log_socket()
                if attempt == 0:
                    _RUNTIME_LOG_SOCKET = _runtime_log_connect_socket()
        return False


def _runtime_log_print(line: str) -> None:
    try:
        print(line, file=sys.stdout, flush=True)
    except Exception:
        pass


def runtime_log(event: str, payload: Any = None, *, level: str = "INFO"):
    level_name = str(level or "INFO").upper()
    if _runtime_log_level_value(level_name) < _runtime_log_min_level():
        return None

    record: dict[str, Any] = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "level": "WARNING" if level_name == "WARN" else level_name,
        "event": str(event or "runtime_log"),
        "pid": os.getpid(),
        "thread": threading.current_thread().name,
    }
    if payload is not None:
        record["payload"] = sanitize_for_logging(payload)

    try:
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
    except Exception:
        try:
            fallback = sanitize_for_logging({"event": event, "payload": payload, "level": level_name})
            line = json.dumps(fallback, ensure_ascii=False, separators=(",", ":"))
        except Exception:
            return None

    sent = _runtime_log_send_line(line)
    if _runtime_log_stdout_enabled() or not sent:
        _runtime_log_print(line)
    return None


def _debug_logger(*parts):
    if not parts:
        return None
    event = str(parts[0] or "debug")
    if len(parts) == 2 and isinstance(parts[1], dict):
        payload = parts[1]
    elif len(parts) == 2:
        payload = {"value": parts[1]}
    elif len(parts) > 1:
        payload = {"args": list(parts[1:])}
    else:
        payload = None
    runtime_log(event, payload, level="DEBUG")
    return None


def _debug_stripe_logger(*parts):
    if not parts:
        return None
    event = str(parts[0] or "stripe.debug")
    if not event.startswith("stripe."):
        event = f"stripe.{event}"
    if len(parts) == 2 and isinstance(parts[1], dict):
        payload = parts[1]
    elif len(parts) == 2:
        payload = {"value": parts[1]}
    elif len(parts) > 1:
        payload = {"args": list(parts[1:])}
    else:
        payload = None
    runtime_log(event, payload, level="DEBUG")
    return None


dbg = _debug_logger
dbg_stripe = _debug_stripe_logger

_IMAGE_REDACTION_RUNTIME_LOCK = threading.Lock()
_IMAGE_REDACTION_RUNTIME: dict[str, Any] | None = None


def now():
    """Returns a millisecond-timestamp of current time."""
    return int(time.time() * 1000)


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

    from presidio_image_redactor import ImageRedactorEngine, ImageAnalyzerEngine, TesseractOCR

    analyzer = build_presidio_analyzer()
    custom_recognizer_count = 0

    try:
        from pii_recognizers import get_custom_recognizers

        custom_recognizers = get_custom_recognizers()
        custom_recognizer_count = len(custom_recognizers)
        for recognizer in custom_recognizers:
            analyzer.registry.add_recognizer(recognizer)
        dbg("custom_recognizers_loaded", f"Added {custom_recognizer_count} custom PII recognizers")
    except ImportError as e:
        dbg("custom_recognizers_missing", f"Custom recognizers not loaded: {e}")
    except Exception as e:
        dbg("custom_recognizers_error", f"Failed to add custom recognizers: {e}")

    image_analyzer_engine = ImageAnalyzerEngine(analyzer_engine=analyzer, ocr=TesseractOCR())
    redactor = ImageRedactorEngine(image_analyzer_engine=image_analyzer_engine)

    return {
        "redactor": redactor,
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

    rep = dict((re.escape(k), v) for k, v in rep.items())
    pattern = re.compile("|".join(rep.keys()))
    return pattern.sub(lambda m: rep[re.escape(m.group(0))], text)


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
    Fetch an HTTPS image and return (base64_data, media_type).
    Raises on HTTP errors.
    """
    if not is_allowed_image_url(url):
        raise ValueError("Image URL not allowed")
    with httpx.Client(timeout=timeout_s, follow_redirects=False) as http:
        r = http.get(url)
        if 300 <= r.status_code < 400:
            raise ValueError("Image URL redirects are not allowed")
        r.raise_for_status()
        media_type = r.headers.get("content-type", "application/octet-stream").split(";")[0]
        import base64 as _b64

        data_b64 = _b64.b64encode(r.content).decode("utf-8")
        return data_b64, media_type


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

    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix="metadata_scrub_",
            suffix=suffix,
            delete=False,
        ) as tmp_file:
            tmp_file.write(bytes(file_bytes))
            tmp_path = tmp_file.name

        result = subprocess.run(
            ["exiftool", "-overwrite_original", "-all=", tmp_path],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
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
        if isinstance(tmp_path, str):
            try:
                os.remove(tmp_path)
            except FileNotFoundError:
                pass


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


def pdf_bytes_to_page_images_jpeg_b64(pdf_bytes: bytes, max_pages: int = 10, dpi: int = 144) -> List[str]:
    """
    Convert a PDF byte stream into a list of JPEG base64 images (one per page) using PyMuPDF.
    Caps pages for cost and latency. Raises if PyMuPDF not installed.
    """
    try:
        import fitz  # PyMuPDF
    except Exception as e:
        dbg("pdf_convert_import_error", str(e))
        raise RuntimeError("PyMuPDF not installed; cannot convert PDF to images") from e

    try:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    except Exception as e:
        dbg("pdf_open_error", str(e))
        raise
    images_b64: List[str] = []
    try:
        page_count = min(len(doc), max_pages)
        dbg("pdf_convert_begin", {"total_pages": len(doc), "render_pages": page_count, "dpi": dpi})
        for i in range(page_count):
            page = doc.load_page(i)
            mat = fitz.Matrix(dpi / 72.0, dpi / 72.0)
            pix = page.get_pixmap(matrix=mat, alpha=False)
            img_bytes = pix.tobytes("jpg")
            images_b64.append(base64.b64encode(img_bytes).decode("utf-8"))
        dbg("pdf_convert_complete", {"rendered": len(images_b64)})
    finally:
        doc.close()
    return images_b64


# =============================================================================
# Presidio-based helpers (text/json/image)
# =============================================================================

def anonymize_text_with_presidio(text: str, entities: list[str] | None = None, score_threshold: float | None = None) -> str:
    """
    Use Microsoft Presidio to detect PII and anonymize it with simple label replacements.
    - entities: restrict detection to these types; when None, Presidio uses all available.
    - score_threshold: override default threshold via env or param.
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
    try:
        from presidio_analyzer import AnalyzerEngine
        from presidio_anonymizer import AnonymizerEngine
        from presidio_anonymizer.entities import OperatorConfig
    except Exception as e:
        # If Presidio packages are missing, return text unmodified
        dbg("presidio_import_error", str(e))
        return text

    try:
        analyzer = AnalyzerEngine()
        anonymizer = AnonymizerEngine()
        st = score_threshold if isinstance(score_threshold, (int, float)) else None
        results = analyzer.analyze(
            text=text,
            language="en",
            entities=entities,
            score_threshold=(st if st is not None else 0.35),
        )

        operators = {
            "PERSON": OperatorConfig("replace", {"new_value": "[NAME]"}),
            "EMAIL_ADDRESS": OperatorConfig("replace", {"new_value": "[EMAIL]"}),
            "PHONE_NUMBER": OperatorConfig("mask", {"chars_to_mask": 8, "from_end": True, "masking_char": "*"}),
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
        dbg("presidio_anonymize_error", str(e))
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
        return text


def anonymize_json_strings(value: Any, entities: list[str] | None = None, score_threshold: float | None = None) -> Any:
    """
    Recursively apply Presidio anonymization only to string leaves inside JSON-like structures.
    Preserves overall shape; non-strings are returned unchanged.
    """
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

    def _walk(val: Any) -> Any:
        try:
            if isinstance(val, str):
                stats["strings_processed"] += 1
                red = anonymize_text_with_presidio(val, entities=entities, score_threshold=score_threshold)
                if red != val:
                    stats["strings_modified"] += 1
                return red
            if isinstance(val, list):
                return [_walk(v) for v in val]
            if isinstance(val, dict):
                return {k: _walk(v) for k, v in val.items()}
            return val
        except Exception:
            return val

    try:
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
    except Exception:
        return value


def parts_to_data_url(media_type: str, data_b64: str) -> str:
    try:
        mt = media_type or "application/octet-stream"
        return f"data:{mt};base64,{data_b64}"
    except Exception:
        return f"data:application/octet-stream;base64,{data_b64}"


def _odd_kernel_at_most(max_k: int, span: int) -> int:
    """Return an odd blur kernel size <= span (min 3)."""
    try:
        k = int(max_k)
        s = int(span)
    except Exception:
        return 3
    if s <= 3:
        return 3
    if k > s:
        k = s
    if k % 2 == 0:
        k -= 1
    if k < 3:
        k = 3
    return k


def _expand_xyxy(x1: int, y1: int, x2: int, y2: int, *, w: int, h: int, padding: int) -> tuple[int, int, int, int]:
    try:
        p = int(padding)
    except Exception:
        p = 0
    if p <= 0:
        return (max(0, x1), max(0, y1), min(w, x2), min(h, y2))
    return (max(0, x1 - p), max(0, y1 - p), min(w, x2 + p), min(h, y2 + p))


def apply_face_blur(pil_image, faces_cfg: dict | None = None, debug_meta: dict | None = None):
    """
    Apply optional face detection + blurring to a PIL image.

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

    # Slightly-stronger defaults when no knobs provided
    default_face_padding_px = 10
    default_min_face_size_px = 35

    face_padding_px = int(cfg.get("face_padding_px", default_face_padding_px) or default_face_padding_px)
    min_face_size_px = int(cfg.get("min_face_size_px", default_min_face_size_px) or default_min_face_size_px)
    if min_face_size_px < 0:
        min_face_size_px = 0

    # Derived params from strength knobs (override/ignore low-level params when provided)
    derived = {}
    if strength_mode:
        ds = detection_strength if detection_strength is not None else 0.6
        bs = blur_strength if blur_strength is not None else 0.7
        derived["detection_strength"] = ds
        derived["blur_strength"] = bs
        # Coverage: make padding scale a bit with detection strength
        face_padding_px = int(round(10 + ds * 20))
        # Detection: shrink min face size as strength increases
        min_face_size_px = int(round(60 - ds * 40))
        if min_face_size_px < 0:
            min_face_size_px = 0

    # Common params
    meta["params_used"].update(
        {
            "method": method,
            "face_padding_px": face_padding_px,
            "min_face_size_px": min_face_size_px,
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
    except Exception as e:
        meta["fallback_reason"] = f"array_convert_failed:{e}"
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
        if roi.size == 0:
            return

        # Prefer OpenCV blur if available, else fall back to PIL.
        if cv2 is not None:
            # Blur strength: scale kernel cap (odd). Default is slightly stronger than before.
            if strength_mode:
                bs = derived.get("blur_strength", 0.7)
                kcap = int(round(15 + bs * 60))  # ~15..75
            else:
                kcap = 51
            kx = _odd_kernel_at_most(kcap, int(x2c - x1c))
            ky = _odd_kernel_at_most(kcap, int(y2c - y1c))
            try:
                blurred = cv2.GaussianBlur(roi, (kx, ky), 0)
                arr[y1c:y2c, x1c:x2c] = blurred
                meta["faces_blurred"] += 1
                return
            except Exception:
                pass

        try:
            from PIL import ImageFilter, Image

            pil_roi = Image.fromarray(roi)
            pil_roi = pil_roi.filter(ImageFilter.GaussianBlur(radius=15))
            arr[y1c:y2c, x1c:x2c] = np.array(pil_roi)
            meta["faces_blurred"] += 1
        except Exception:
            return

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
                # Filter tiny boxes if requested.
                bw = int(right - left)
                bh = int(bottom - top)
                if min_face_size_px and (bw < min_face_size_px or bh < min_face_size_px):
                    continue
                _blur_box_xyxy(int(left), int(top), int(right), int(bottom))

        elif chosen == "opencv":
            meta["method_used"] = "opencv"
            if strength_mode:
                ds = derived.get("detection_strength", 0.6)
                scale_factor = 1.2 - ds * 0.15  # 1.2..1.05
                min_neighbors = int(round(8 - ds * 6))  # 8..2
            else:
                scale_factor = float(cfg.get("scale_factor", 1.1) or 1.1)
                min_neighbors = int(cfg.get("min_neighbors", 4) or 4)
            if scale_factor < 1.01:
                scale_factor = 1.01
            if scale_factor > 2.0:
                scale_factor = 2.0
            if min_neighbors < 0:
                min_neighbors = 0
            if min_neighbors > 50:
                min_neighbors = 50
            conf_thr = None if strength_mode else cfg.get("confidence_threshold")
            try:
                conf_thr = float(conf_thr) if conf_thr is not None else None
            except Exception:
                conf_thr = None
            if conf_thr is not None and conf_thr < 0:
                conf_thr = None

            meta["params_used"].update(
                {
                    "scale_factor": scale_factor,
                    "min_neighbors": min_neighbors,
                    "confidence_threshold": conf_thr,
                }
            )

            gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
            cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
            min_size = (max(0, int(min_face_size_px)), max(0, int(min_face_size_px)))

            rects = None
            weights = None
            try:
                if hasattr(cascade, "detectMultiScale2"):
                    res = cascade.detectMultiScale2(
                        gray,
                        scaleFactor=scale_factor,
                        minNeighbors=min_neighbors,
                        minSize=min_size,
                    )
                    # OpenCV return signature varies by version/build:
                    # - (rects, rejectLevels, levelWeights)
                    # - (rects, levelWeights)
                    if isinstance(res, tuple) and len(res) == 3:
                        (rects, _reject_levels, level_weights) = res
                        weights = level_weights
                    elif isinstance(res, tuple) and len(res) == 2:
                        (rects, level_weights) = res
                        weights = level_weights
                    else:
                        rects = res
                else:
                    rects = cascade.detectMultiScale(
                        gray,
                        scaleFactor=scale_factor,
                        minNeighbors=min_neighbors,
                        minSize=min_size,
                    )
            except Exception as e:
                meta["fallback_reason"] = f"opencv_detect_failed:{e}"
                rects = None

            faces = rects if rects is not None else []
            meta["faces_detected"] = int(len(faces))

            for idx, (x, y, w, h) in enumerate(faces):
                if weights is not None and conf_thr is not None:
                    try:
                        if float(weights[idx]) < float(conf_thr):
                            continue
                    except Exception:
                        pass
                _blur_box_xyxy(int(x), int(y), int(x + w), int(y + h))

        else:
            meta["fallback_reason"] = f"unknown_method:{chosen}"
            meta["method_used"] = None
    except Exception as e:
        meta["fallback_reason"] = f"face_blur_error:{e}"

    # Convert back to PIL Image.
    try:
        from PIL import Image

        out = Image.fromarray(arr)
    except Exception:
        out = pil_image

    if isinstance(debug_meta, dict):
        debug_meta["faces"] = meta
    return out, meta


def redact_base64_image(
    b64_img: str,
    entities: list[str] | None = None,
    score_threshold: float | None = None,
    *,
    faces_cfg: dict | None = None,
    debug: bool = False,
    debug_meta: dict | None = None,
) -> str:
    """
    Redact PII from base64 image using Presidio OCR + optional face blurring.
    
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
        from PIL import Image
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
        img_bytes = base64.b64decode(b64_img)
        image = Image.open(BytesIO(img_bytes)).convert("RGB")
    except Exception as e:
        raise RuntimeError(f"Failed to decode image: {e}")
    timings_ms["decode_load_ms"] = int((time.monotonic() - decode_started_at) * 1000)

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

    # Redact text PII with OCR (improved settings for better detection)
    ocr_redaction_started_at = time.monotonic()
    try:
        redacted = redactor.redact(
            image,
            fill=(0, 0, 0),  # Black rectangles for irreversible pixel removal
            entities=entities,
            score_threshold=score_threshold,
            # Improved OCR settings: lower threshold, better engine mode
            ocr_kwargs={
                "ocr_threshold": 50,  # Lower threshold for better text detection (was 60)
                "config": "--psm 6 --oem 3",  # PSM 6: uniform block, OEM 3: default+LSTM
                "lang": "eng"
            },
            language="en"
        )

        dbg("image_redaction_pass1", f"Presidio redaction complete with {len(entities)} entity types")

    except Exception as e:
        raise RuntimeError(f"OCR-based PII redaction failed: {e}")
    timings_ms["ocr_redaction_ms"] = int((time.monotonic() - ocr_redaction_started_at) * 1000)

    # Face detection + blur (optional, controlled by faces_cfg)
    face_blur_started_at = time.monotonic()
    try:
        if debug and isinstance(debug_meta, dict):
            debug_meta.setdefault("faces_cfg", faces_cfg if isinstance(faces_cfg, dict) else None)
        redacted, _face_meta = apply_face_blur(redacted, faces_cfg=faces_cfg, debug_meta=debug_meta if debug else None)
    except Exception as e:
        try:
            dbg("face_detection_error", f"Face blurring failed but continuing: {e}")
        except Exception:
            pass
        if debug and isinstance(debug_meta, dict):
            debug_meta.setdefault("faces", {})
            debug_meta["faces"]["fallback_reason"] = f"face_blur_error:{e}"
    timings_ms["face_blur_ms"] = int((time.monotonic() - face_blur_started_at) * 1000)

    # Re-encode as PNG (lossless)
    encode_started_at = time.monotonic()
    buf = BytesIO()
    redacted.save(buf, format="PNG")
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
        # IMPORTANT: returning the original image bytes on failure is a privacy leak.
        # Allow a fail-open mode only when explicitly enabled (e.g., local dev), but
        # default to fail-closed so deployment misconfigurations are surfaced.
        if debug and isinstance(debug_meta, dict):
            debug_meta.setdefault("error", "image_redaction_failed")
        allow_fail_open = os.environ.get("PII_IMAGE_FAIL_OPEN", "0") == "1"
        if allow_fail_open:
            return b64_img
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
    from presidio_analyzer import AnalyzerEngine, RecognizerRegistry
    from presidio_analyzer.nlp_engine import SpacyNlpEngine
    
    nlp_engine = SpacyNlpEngine(
        models=[{"lang_code": "en", "model_name": detect_spacy_model_name()}]
    )
    nlp_engine.load()
    registry = RecognizerRegistry()
    registry.load_predefined_recognizers(languages=["en"], nlp_engine=nlp_engine)
    analyzer = AnalyzerEngine(
        registry=registry,
        nlp_engine=nlp_engine,
        supported_languages=["en"],
    )
    
    # Add custom pattern recognizers for aggressive detection
    try:
        from pii_recognizers import add_custom_recognizers_to_analyzer
        add_custom_recognizers_to_analyzer(analyzer)
        dbg("analyzer_custom_recognizers", "Enhanced analyzer with custom PII recognizers")
    except ImportError as e:
        dbg("analyzer_custom_recognizers_missing", f"Custom recognizers module not found: {e}")
    except Exception as e:
        dbg("analyzer_custom_recognizers_error", f"Failed to add custom recognizers: {e}")
    
    return analyzer


def analyze_line(analyzer, text: str, entities: List[str], score_threshold: float) -> List[Detection]:
    """
    Analyze a single line of text with Presidio and deduplicate overlapping detections.
    Returns a list of Detection objects sorted and deduplicated.
    """
    results = analyzer.analyze(
        text=text,
        language="en",
        entities=entities,
        score_threshold=score_threshold,
    )
    
    # Convert to Detection objects
    dets = [
        Detection(
            text=text[r.start:r.end],
            start=r.start,
            end=r.end,
            entity_type=r.entity_type,
            score=r.score
        )
        for r in results
    ]
    
    # De-duplicate overlapping hits by keeping the highest score
    dets.sort(key=lambda d: (d.start, -(d.end - d.start), -d.score))
    kept: List[Detection] = []
    last_end = -1
    for d in dets:
        if d.start >= last_end:
            kept.append(d)
            last_end = d.end
    
    return kept


def union_rect(rects):
    """
    Compute bounding box union of multiple rectangles.
    Returns a fitz.Rect or None if no rectangles provided.
    """
    import fitz
    
    it = iter(rects)
    first = next(it, None)
    if first is None:
        return None
    
    out = fitz.Rect(first)
    for r in it:
        out |= r
    return out


def scrub_pdf_metadata(doc):
    """
    Apply comprehensive security scrubbing to a PyMuPDF document.
    Removes metadata, embedded files, annotations, JavaScript, and form fields.
    """
    import fitz
    
    # 1. Clear document metadata/XMP
    try:
        doc.set_metadata({})
    except Exception as e:
        dbg("pdf_metadata_clear_error", str(e))
    
    # 2. Remove embedded files
    try:
        for i in reversed(range(doc.embfile_count())):
            doc.embfile_del(i)
    except Exception as e:
        dbg("pdf_embfile_remove_error", str(e))
    
    # 3. Remove non-redaction annotations (comments, highlights, form fields, etc.)
    try:
        for page in doc:
            annot = page.first_annot
            to_delete = []
            while annot:
                # Keep redaction annotations, remove everything else
                if annot.type[1] != "Redact":
                    to_delete.append(annot)
                annot = annot.next
            for a in to_delete:
                page.delete_annot(a)
    except Exception as e:
        dbg("pdf_annotation_remove_error", str(e))
    
    # 4. Remove JavaScript and other active content
    try:
        # PyMuPDF's scrub method with sensitive options
        doc.scrub(
            attached_files=True,
            clean_pages=True,
            embedded_files=True,
            hidden_text=True,
            javascript=True,
            metadata=True,
            redactions=False,  # Keep our redaction annotations
            remove_links=False,  # Preserve navigation
            reset_fields=True,  # Clear form field values
            reset_responses=True,
            thumbnails=True,
            xml_metadata=True,
        )
    except Exception as e:
        dbg("pdf_scrub_error", str(e))
    
    # 5. Scrub bookmarks/outlines that may contain PII
    try:
        # Remove all bookmarks/outline entries
        doc.set_toc([])
    except Exception as e:
        dbg("pdf_bookmark_remove_error", str(e))


def redact_pdf_base64(
    b64_pdf: str,
    style: str = "placeholders",
    max_pages: int = 20,
    entities: list[str] | None = None,
    score_threshold: float | None = None,
) -> str:
    """
    Redact PII in a PDF using a comprehensive two-tier approach with security hardening:
    1) Text-layer redaction (preferred):
       - Extract text by line using PyMuPDF character-level data.
       - Run Presidio Analyzer on each line and map detections to exact bounding boxes.
       - Add redaction annotations and apply true content removal.
       - Scrub metadata, embedded files, JavaScript, form fields, and annotations.
    2) Raster fallback:
       - Render pages to images, apply image redaction, rebuild PDF.
       - Apply the same comprehensive security scrubbing.

    Args:
        b64_pdf: Base64-encoded PDF content
        style: Redaction style ("placeholders" or other)
        max_pages: Maximum number of pages to process
        entities: Optional list of specific PII entity types to redact. If None, uses default list.

    Raises RuntimeError if redaction cannot be performed (libraries missing or all methods fail).
    """
    t0 = time.time()
    try:
        dbg(
            "privacy_step",
            {
                "step": "redact_pdf_base64_start",
                "style": style,
                "max_pages": max_pages,
                "input_length": len(b64_pdf or ""),
            },
        )
    except Exception:
        pass

    try:
        import fitz  # PyMuPDF
    except Exception as e:
        dbg("pdf_redactor_import_error", str(e))
        raise RuntimeError(f"PDF redaction libraries not available: {e}. PDF cannot be processed without redaction.")

    try:
        pdf_bytes = base64.b64decode(b64_pdf)
    except Exception as e:
        dbg("pdf_redactor_b64_decode_error", str(e))
        raise ValueError(f"Invalid base64 PDF data: {e}")

    # Load config from environment or use provided entities
    import os as _os
    
    # Use provided entities parameter, or fall back to environment/defaults
    if entities is None:
        ents_env = _os.environ.get("PII_ENTITIES")
        
        # Use comprehensive entity list matching text/image redaction
        if isinstance(ents_env, str) and ents_env.strip():
            entities = [e.strip() for e in ents_env.split(",")]
        else:
            # Unified comprehensive list - same as text/image redaction
            # Frontend can override by passing custom entity list
            try:
                from pii_recognizers import get_aggressive_entities
                entities = get_aggressive_entities()
            except ImportError:
                # Fallback to comprehensive built-in list (matches get_aggressive_entities)
                entities = [
                    # Standard Presidio entities
                    "EMAIL_ADDRESS", "PHONE_NUMBER", "CREDIT_CARD", "US_SSN",
                    "IBAN_CODE", "IP_ADDRESS", "MEDICAL_LICENSE",
                    "US_BANK_NUMBER", "US_DRIVER_LICENSE", "US_ITIN", "US_PASSPORT",
                    "UK_NHS", "UK_NINO", "NRP", "PERSON", "URL",
                    "CRYPTO", "DATE_TIME",
                    # Custom entities (from pii_recognizers.py)
                    "ADDRESS", "CREDIT_CARD_LAST4", "US_EIN",
                    "LOCATION", "RECEIPT_NUMBER", "DATE"
                ]
    
    # Allow per-call override, else env, else default
    if score_threshold is None:
        try:
            st_env = _os.environ.get("PII_SCORE_THRESHOLD")
            # Balanced threshold for PDF: middle ground between 0.25 and 0.65
            st_val = float(st_env) if st_env is not None else 0.45
        except Exception:
            st_val = 0.45
    else:
        try:
            st_val = float(score_threshold)
        except Exception:
            st_val = 0.45

    # Tier 1: text-layer redaction with line-by-line analysis
    try:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        # Use standard Presidio analyzer without aggressive custom recognizers for PDF
        # (Custom recognizers are too aggressive for PDF text extraction)
        from presidio_analyzer import AnalyzerEngine, RecognizerRegistry
        from presidio_analyzer.nlp_engine import SpacyNlpEngine
        nlp_engine = SpacyNlpEngine(
            models=[{"lang_code": "en", "model_name": detect_spacy_model_name()}]
        )
        nlp_engine.load()
        registry = RecognizerRegistry()
        registry.load_predefined_recognizers(languages=["en"], nlp_engine=nlp_engine)
        analyzer = AnalyzerEngine(
            registry=registry,
            nlp_engine=nlp_engine,
            supported_languages=["en"],
        )
        
        page_count = min(len(doc), max_pages)
        total_matches = 0
        
        for pi in range(page_count):
            page = doc.load_page(pi)
            
            # Use character-level extraction for precise positioning
            chars = page.get_text("dict")["blocks"]
            
            for block in chars:
                if block.get("type") != 0:  # Skip non-text blocks (images, etc.)
                    continue
                    
                for line in block.get("lines", []):
                    # Build line text exactly as it appears
                    line_chars = []
                    line_text_parts = []
                    
                    for span in line.get("spans", []):
                        span_text = span.get("text", "")
                        if span_text:
                            line_text_parts.append(span_text)
                            # Store bounding box for the entire span
                            line_chars.append({
                                "text": span_text,
                                "bbox": span.get("bbox", (0, 0, 0, 0))
                            })
                    
                    if not line_text_parts:
                        continue
                    
                    line_text = "".join(line_text_parts)
                    
                    # Compute line bounding rectangle
                    if line_chars:
                        line_rects = [fitz.Rect(c["bbox"]) for c in line_chars]
                        line_rect = union_rect(line_rects)
                        if line_rect is None:
                            continue
                    else:
                        continue
                    
                    # Run Presidio on the line text
                    detections = analyze_line(analyzer, line_text, entities, st_val)
                    if not detections:
                        continue
                    
                    # For each detection, search for exact bounding boxes within this line
                    for det in detections:
                        entity_text = det.text
                        if not entity_text.strip():
                            continue
                        
                        total_matches += 1
                        
                        # Restrict search to this line's rectangle to avoid matching elsewhere
                        hits = page.search_for(
                            entity_text,
                            clip=line_rect,
                            quads=False  # Get rectangles directly
                        )
                        
                        for hit in hits:
                            # Add redaction annotation with black fill
                            page.add_redact_annot(hit, fill=(0, 0, 0))
            
            # Apply all redactions on this page (removes actual content)
            page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_PIXELS)
        
        # Apply comprehensive security scrubbing
        scrub_pdf_metadata(doc)
        
        # Rebuild with garbage collection and compression
        redacted_bytes = doc.tobytes(deflate=True, garbage=4)
        doc.close()
        
        try:
            dbg(
                "privacy_step",
                {
                    "step": "redact_pdf_base64_text_layer_complete",
                    "elapsed_ms": int((time.time() - t0) * 1000),
                    "pages_processed": page_count,
                    "matches": total_matches,
                },
            )
        except Exception:
            pass
        
        return base64.b64encode(redacted_bytes).decode("ascii")
        
    except Exception as e:
        dbg("pdf_textlayer_redaction_error", str(e))
        # Continue to raster fallback

    # Tier 2: raster fallback for scanned PDFs
    try:
        # Convert pages to JPEG base64s (existing helper)
        pages_b64 = pdf_bytes_to_page_images_jpeg_b64(pdf_bytes, max_pages=max_pages, dpi=144)
        if not pages_b64:
            raise RuntimeError("Failed to extract pages from PDF for redaction")
        
        # Redact each image and rebuild a PDF
        import fitz
        from io import BytesIO as _BytesIO
        from PIL import Image as _Image
        
        out = fitz.open()
        for pb in pages_b64:
            rb = redact_image_with_style(pb, style=style, entities=entities, score_threshold=st_val)
            img_bytes = base64.b64decode(rb)
            
            # Get image size via Pillow
            img = _Image.open(_BytesIO(img_bytes))
            width, height = img.size
            page = out.new_page(width=width, height=height)
            rect = fitz.Rect(0, 0, width, height)
            page.insert_image(rect, stream=img_bytes)
        
        # Apply the same comprehensive security scrubbing to raster fallback
        scrub_pdf_metadata(out)
        
        # Rebuild with garbage collection and compression
        red = out.tobytes(deflate=True, garbage=4)
        out.close()
        
        try:
            dbg(
                "privacy_step",
                {
                    "step": "redact_pdf_base64_raster_complete",
                    "elapsed_ms": int((time.time() - t0) * 1000),
                    "pages_rendered": len(pages_b64),
                },
            )
        except Exception:
            pass
        
        return base64.b64encode(red).decode("ascii")
        
    except Exception as e:
        dbg("pdf_raster_redaction_error", str(e))
        try:
            dbg(
                "privacy_step",
                {
                    "step": "redact_pdf_base64_failed",
                    "elapsed_ms": int((time.time() - t0) * 1000),
                },
            )
        except Exception:
            pass
        raise RuntimeError(f"All PDF redaction methods failed: {e}. PDF cannot be processed without redaction.")
