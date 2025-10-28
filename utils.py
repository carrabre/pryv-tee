import os
import re
import pydash
import uuid
import time
import urllib.parse
import httpx
import base64
from typing import List, Tuple

DEBUG = os.environ.get("FLASK_DEBUG", "0") == "1"
DISABLE_STRIPE_LOGS = os.environ.get("DISABLE_STRIPE_LOGS", "0") == "1"

MONTH_MILLISECONDS = 2_592_000_000
MAX_USER_PROMPT_LENGTH = 4000  # OpenAI API allows up to 4096 (may vary per model)
MIN_USER_ID_LENGTH = 10
MIN_UUID_LENGTH = 10
MIN_CREATION_TIME = 1753700000000  # Jul 28 2025
MIN_CID_LENGTH = 20
MIN_MESSAGE_LENGTH_FOR_SUMMARY = 400
CONTEXT_TOKEN_BUDGET = int(os.environ.get("CONTEXT_TOKEN_BUDGET", "240000"))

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
if DEBUG:
    print(
        f"Using SYSTEM_PROMPT: {SYSTEM_PROMPT[:50]}[.....]{SYSTEM_PROMPT[-50:]}",
    )
    print(
        f"Using TITLE_SYSTEM_PROMPT: {TITLE_SYSTEM_PROMPT[:50]}[.....]{TITLE_SYSTEM_PROMPT[-50:]}",
    )
    print(
        f"Using SUMMARY_SYSTEM_PROMPT: {SUMMARY_SYSTEM_PROMPT[:50]}[.....]{SUMMARY_SYSTEM_PROMPT[-50:]}",
    )


dbg = (lambda *a, **k: print("[DEBUG]", *a, **k)) if DEBUG else (lambda *a, **k: None)
dbg_stripe = dbg if not DISABLE_STRIPE_LOGS else (lambda *a, **k: None)


def now():
    """Returns a millisecond-timestamp of current time."""
    return int(time.time() * 1000)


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
                new_json[key_modifier(key)] = keyize_json(value)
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
    with httpx.Client(timeout=timeout_s, follow_redirects=True) as http:
        r = http.get(url)
        r.raise_for_status()
        media_type = r.headers.get("content-type", "application/octet-stream").split(";")[0]
        import base64 as _b64

        data_b64 = _b64.b64encode(r.content).decode("utf-8")
        return data_b64, media_type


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
