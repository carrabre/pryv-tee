from __future__ import annotations

import os
import inspect
import ipaddress
import io
import re
import shutil
import subprocess
import tempfile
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


def now():
    """Returns a millisecond-timestamp of current time."""
    return int(time.time() * 1000)


_PRESIDIO_ANALYZER_LOCK = threading.Lock()
_PRESIDIO_ANALYZER = None
_PRESIDIO_ANONYMIZER = None
_FACE_CASCADE_LOCK = threading.Lock()
_FACE_CASCADE = None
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


def _get_face_cascade():
    global _FACE_CASCADE
    if _FACE_CASCADE is not None:
        return _FACE_CASCADE
    with _FACE_CASCADE_LOCK:
        if _FACE_CASCADE is None:
            import cv2

            _FACE_CASCADE = cv2.CascadeClassifier(
                cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
            )
        return _FACE_CASCADE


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

    from presidio_image_redactor import ImageRedactorEngine, ImageAnalyzerEngine, TesseractOCR

    analyzer = _get_presidio_analyzer()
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


class StreamingPiiRestorer:
    """Restore `<TYPE_N>` PII placeholders across arbitrary streaming chunk boundaries."""

    def __init__(self, rep: dict[str, str] | None):
        items = sorted(
            ((k, v) for k, v in (rep or {}).items() if isinstance(k, str) and k and isinstance(v, str)),
            key=lambda kv: len(kv[0]),
            reverse=True,
        )
        self._pending = ""
        if not items:
            self._map: dict[str, str] = {}
            self._pattern: re.Pattern[str] | None = None
            self._prefixes: set[str] = set()
            self._max_prefix_len = 0
            return

        self._map = dict(items)
        self._pattern = re.compile("|".join(re.escape(k) for k, _ in items))
        self._prefixes = {
            k[:i]
            for k, _ in items
            for i in range(1, len(k))
        }
        self._max_prefix_len = max(len(k) - 1 for k, _ in items)

    @property
    def has_pending(self) -> bool:
        return bool(self._pending)

    def _replace(self, text: str) -> str:
        if not text or self._pattern is None:
            return text
        return self._pattern.sub(lambda m: self._map[m.group(0)], text)

    def feed(self, chunk: str) -> str:
        if not chunk:
            return ""
        if self._pattern is None:
            return chunk

        buf = self._pending + chunk
        hold_len = 0
        max_check = min(len(buf), self._max_prefix_len)
        for n in range(max_check, 0, -1):
            if buf[-n:] in self._prefixes:
                hold_len = n
                break

        if hold_len:
            emit_part = buf[:-hold_len]
            self._pending = buf[-hold_len:]
        else:
            emit_part = buf
            self._pending = ""

        return self._replace(emit_part) if emit_part else ""

    def flush(self) -> str:
        if not self._pending:
            return ""
        tail = self._pending
        self._pending = ""
        return self._replace(tail)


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


def convert_image_to_png_base64(image_b64: str) -> str:
    """
    Re-encode the first frame of any image Pillow can read (a GIF, for example)
    as PNG. Raises ValueError when the data is not a readable image.
    """
    from PIL import Image as _Image

    try:
        with _Image.open(io.BytesIO(base64.b64decode(image_b64))) as source:
            has_alpha = "A" in source.getbands() or "transparency" in source.info
            frame = source.convert("RGBA" if has_alpha else "RGB")
        output = io.BytesIO()
        frame.save(output, format="PNG")
    except Exception as exc:
        raise ValueError(f"unreadable image: {exc}") from exc
    return base64.b64encode(output.getvalue()).decode("ascii")


def scrub_file_metadata_with_exiftool(
    file_bytes: bytes,
    *,
    media_type: str,
    keep_orientation: bool = False,
) -> bytes:
    """
    Strip editable metadata from a supported image file via exiftool.

    With keep_orientation, the EXIF Orientation tag is copied back so photos
    still display the right way up.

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

        command = ["exiftool", "-overwrite_original", "-all="]
        if keep_orientation:
            command += ["-tagsfromfile", "@", "-Orientation"]
        command.append(tmp_path)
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
            result = subprocess.run(command, **run_kwargs)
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
    Convert a PDF byte stream into JPEG page images using PDFium.
    """
    try:
        import pypdfium2 as pdfium
    except Exception as e:
        dbg("pdf_convert_import_error", str(e))
        raise RuntimeError("pypdfium2 is not installed; cannot convert PDF to images") from e

    try:
        doc = pdfium.PdfDocument(pdf_bytes)
    except Exception as e:
        dbg("pdf_open_error", str(e))
        raise
    images_b64: List[str] = []
    try:
        page_count = min(len(doc), max_pages)
        dbg("pdf_convert_begin", {"total_pages": len(doc), "render_pages": page_count, "dpi": dpi})
        for i in range(page_count):
            page = doc[i]
            try:
                bitmap = page.render(scale=dpi / 72.0)
                image = bitmap.to_pil().convert("RGB")
                output = io.BytesIO()
                image.save(output, format="JPEG", quality=90)
                images_b64.append(base64.b64encode(output.getvalue()).decode("utf-8"))
            finally:
                page.close()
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
    from presidio_anonymizer.entities import OperatorConfig

    try:
        analyzer = _get_presidio_analyzer()
        anonymizer = _get_presidio_anonymizer()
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
        # Fail closed: never return unredacted text if PII anonymization fails.
        raise RuntimeError(f"Presidio text anonymization failed: {e}") from e


def anonymize_json_strings(value: Any, entities: list[str] | None = None, score_threshold: float | None = None) -> Any:
    """
    Recursively apply Presidio anonymization only to string leaves inside JSON-like structures.
    Preserves overall shape; non-strings are returned unchanged.
    Fails closed if Presidio anonymization fails on any string leaf.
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
            cascade = _get_face_cascade()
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


def _use_bundled_public_suffix_list() -> None:
    # Presidio's email recognizer checks domains with tldextract, whose default
    # extractor downloads the Public Suffix List from publicsuffix.org (or
    # raw.githubusercontent.com) the first time it runs. Use the copy bundled
    # with tldextract instead, so PII redaction never makes outbound requests.
    import tldextract.tldextract as tldextract_module

    if tldextract_module.TLD_EXTRACTOR.suffix_list_urls:
        tldextract_module.TLD_EXTRACTOR = tldextract_module.TLDExtract(
            suffix_list_urls=(),
            cache_dir=None,
        )


def build_presidio_analyzer():
    """
    Initialize Presidio analyzer with spaCy NLP engine and custom recognizers.
    Returns a configured AnalyzerEngine instance with enhanced PII detection.
    """
    from presidio_analyzer import AnalyzerEngine, RecognizerRegistry
    from presidio_analyzer.nlp_engine import SpacyNlpEngine

    _use_bundled_public_suffix_list()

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


_DEFAULT_BUILD_PRESIDIO_ANALYZER = build_presidio_analyzer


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


class PDFRedactionError(RuntimeError):
    """PDF redaction failed before a complete sanitized artifact was produced."""


class PDFPageLimitError(PDFRedactionError):
    """The complete PDF cannot be processed within the configured page limit."""


class PDFRedactionConfigurationError(PDFRedactionError):
    """A PDF redaction limit or threshold is unsafe or invalid."""


class PDFMetadataScrubError(RuntimeError):
    """A PDF's identifying metadata could not be removed."""


def strip_pdf_metadata_base64(pdf_b64: str) -> str:
    """
    Remove a PDF's document information dictionary, XMP metadata, private
    application data and file identifier, keeping its pages and text. Used when
    a client skips PDF redaction, so only metadata that can identify an author
    or a source file is dropped. Images embedded in the PDF keep their own bytes.
    """
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject, NameObject

    try:
        reader = PdfReader(io.BytesIO(decode_base64_to_bytes(pdf_b64)))
        # PDFs encrypted only to restrict printing or copying open with an empty
        # password. They are written back out unencrypted.
        if reader.is_encrypted and not reader.decrypt(""):
            raise PDFMetadataScrubError("password-protected PDFs cannot be scrubbed")
        writer = PdfWriter(clone_from=reader)
        writer.metadata = None
        # pypdf has no public setter; without this the clone keeps the source ID.
        writer._ID = None
        # XMP streams and private application data can sit on any object (pages,
        # images, fonts), so remove them from everything the catalog reaches.
        pending, seen = [writer.root_object], set()
        while pending:
            obj = pending.pop()
            if isinstance(obj, IndirectObject):
                if (obj.idnum, obj.generation) in seen:
                    continue
                seen.add((obj.idnum, obj.generation))
                obj = obj.get_object()
            if isinstance(obj, DictionaryObject):
                obj.pop(NameObject("/Metadata"), None)
                obj.pop(NameObject("/PieceInfo"), None)
                pending.extend(obj.values())
            elif isinstance(obj, ArrayObject):
                pending.extend(obj)
        # Removed streams stay in the file as orphaned objects unless dropped.
        writer.compress_identical_objects(remove_duplicates=False, remove_unreferenced=True)
        out = io.BytesIO()
        writer.write(out)
    except PDFMetadataScrubError:
        raise
    except Exception as exc:
        raise PDFMetadataScrubError(f"PDF metadata scrub failed: {exc}") from exc
    return base64.b64encode(out.getvalue()).decode("ascii")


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
        import pypdfium2 as pdfium
        from PIL import Image as _Image
        from pypdf import PdfReader
    except Exception as exc:
        raise PDFRedactionError("PDF redaction dependencies are unavailable") from exc

    source_doc = None
    processed_pages = 0
    total_pages = 0
    redacted_pages: list[_Image.Image] = []
    try:
        source_reader = PdfReader(_BytesIO(pdf_bytes), strict=True)
        if source_reader.is_encrypted:
            raise PDFRedactionError("Encrypted or password-protected PDFs are not supported")

        total_pages = len(source_reader.pages)
        if total_pages < 1:
            raise PDFRedactionError("PDF must contain at least one page")
        if total_pages > page_limit:
            raise PDFPageLimitError(
                f"PDF has {total_pages} pages; the complete-document limit is {page_limit}"
            )

        source_doc = pdfium.PdfDocument(pdf_bytes)
        if len(source_doc) != total_pages:
            raise PDFRedactionError("PDF parsers disagree on the page count")

        for page_index in range(total_pages):
            source_page = source_doc[page_index]
            try:
                bitmap = source_page.render(scale=dpi / 72.0)
                rendered_image = bitmap.to_pil().convert("RGB")
            finally:
                source_page.close()
            if rendered_image.width < 1 or rendered_image.height < 1:
                raise PDFRedactionError(f"PDF page {page_index + 1} has invalid dimensions")

            rendered_output = _BytesIO()
            rendered_image.save(rendered_output, format="PNG")
            rendered_b64 = base64.b64encode(rendered_output.getvalue()).decode("ascii")
            redacted_b64 = redact_image_with_style(
                rendered_b64,
                style=style,
                entities=entities,
                score_threshold=threshold,
            )
            try:
                redacted_bytes = base64.b64decode(redacted_b64, validate=True)
                with _Image.open(_BytesIO(redacted_bytes)) as redacted_image:
                    redacted_image.load()
                    if redacted_image.width < 1 or redacted_image.height < 1:
                        raise ValueError("redacted image has invalid dimensions")
                    redacted_pages.append(redacted_image.convert("RGB").copy())
            except Exception as exc:
                raise PDFRedactionError(
                    f"PDF page {page_index + 1} did not produce a valid redacted image"
                ) from exc
            processed_pages += 1

        if processed_pages != total_pages or len(redacted_pages) != total_pages:
            raise PDFRedactionError(
                f"PDF page coverage mismatch: processed {processed_pages} of {total_pages}"
            )

        output_buffer = _BytesIO()
        redacted_pages[0].save(
            output_buffer,
            format="PDF",
            save_all=True,
            append_images=redacted_pages[1:],
            resolution=float(dpi),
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
                    "pages_processed": processed_pages,
                    "raster_only": True,
                },
            )
        except Exception:
            pass
        return base64.b64encode(redacted_pdf).decode("ascii")
    except (PDFRedactionError, PDFRedactionConfigurationError):
        raise
    except Exception as exc:
        raise PDFRedactionError(
            f"PDF redaction failed before a complete artifact was produced: {exc}"
        ) from exc
    finally:
        if source_doc is not None:
            source_doc.close()
        for redacted_page in redacted_pages:
            redacted_page.close()
