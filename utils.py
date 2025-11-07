import os
import re
import pydash
import uuid
import time
import urllib.parse
import httpx
import base64
from typing import List, Tuple, Any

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


def redact_base64_image(b64_img: str) -> str:
    """
    Attempt OCR-based redaction of PII in an image using Presidio Image Redactor.
    Returns the original base64 if redaction cannot be performed.
    """
    t0 = time.time()
    try:
        dbg(
            "privacy_step",
            {
                "step": "redact_base64_image_start",
                "input_length": len(b64_img or ""),
            },
        )
    except Exception:
        pass
    try:
        from io import BytesIO
        from PIL import Image
        from presidio_image_redactor import ImageRedactorEngine
    except Exception as e:
        dbg("image_redactor_import_error", str(e))
        return b64_img

    try:
        img_bytes = base64.b64decode(b64_img)
        image = Image.open(BytesIO(img_bytes))
        engine = ImageRedactorEngine()
        redacted = engine.redact(image)
        buf = BytesIO()
        fmt = image.format or "PNG"
        redacted.save(buf, format=fmt)
        output_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        try:
            dbg(
                "privacy_step",
                {
                    "step": "redact_base64_image_complete",
                    "elapsed_ms": int((time.time() - t0) * 1000),
                    "changed": output_b64 != b64_img,
                },
            )
        except Exception:
            pass
        return output_b64
    except Exception as e:
        dbg("image_redactor_error", str(e))
        try:
            dbg(
                "privacy_step",
                {
                    "step": "redact_base64_image_failed",
                    "elapsed_ms": int((time.time() - t0) * 1000),
                },
            )
        except Exception:
            pass
        return b64_img


def redact_image_with_style(b64_img: str, style: str = "placeholders") -> str:
    """
    Styled wrapper around image redaction. Currently applies pixel masking via
    Presidio Image Redactor. The `style` parameter is reserved for future
    overlay of labels/placeholders; masking behavior is identical for now.
    """
    try:
        dbg(
            "privacy_step",
            {
                "step": "redact_image_with_style",
                "style": style,
            },
        )
    except Exception:
        pass
    try:
        return redact_base64_image(b64_img)
    except Exception:
        return b64_img


def redact_pdf_base64(b64_pdf: str, style: str = "placeholders", max_pages: int = 20) -> str:
    """
    Redact PII in a PDF using a two-tier approach:
    1) Text-layer redaction (preferred):
       - Extract words with coordinates using PyMuPDF.
       - Run Presidio Analyzer on the page text and map spans to word boxes.
       - Add redaction annotations and apply.
    2) Raster fallback:
       - Render pages to images, call image redactor, and rebuild a PDF.

    Raises RuntimeError if redaction cannot be performed (libraries missing or all methods fail).
    PDF redaction is always enforced server-side for security.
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
        from presidio_analyzer import AnalyzerEngine
        import json as _json
    except Exception as e:
        dbg("pdf_redactor_import_error", str(e))
        raise RuntimeError(f"PDF redaction libraries not available: {e}. PDF cannot be processed without redaction.")

    try:
        pdf_bytes = base64.b64decode(b64_pdf)
    except Exception as e:
        dbg("pdf_redactor_b64_decode_error", str(e))
        raise ValueError(f"Invalid base64 PDF data: {e}")

    # Load config from environment
    import os as _os
    ents_env = _os.environ.get("PII_ENTITIES")
    entities = [e.strip() for e in ents_env.split(",")] if isinstance(ents_env, str) and ents_env.strip() else None
    try:
        st_env = _os.environ.get("PII_SCORE_THRESHOLD")
        st_val = float(st_env) if st_env is not None else 0.35
    except Exception:
        st_val = 0.35

    # Tier 1: text-layer redaction
    try:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        analyzer = AnalyzerEngine()
        page_count = min(len(doc), max_pages)
        total_matches = 0
        for pi in range(page_count):
            page = doc.load_page(pi)
            words = page.get_text("words") or []
            # words: [x0, y0, x1, y1, word, block_no, line_no, word_no]
            if not words:
                continue
            # Build page text and index mapping
            page_text_parts: List[str] = []
            spans: List[Tuple[int, int, Tuple[float, float, float, float]]] = []
            idx = 0
            for w in words:
                x0, y0, x1, y1, wtext = w[0], w[1], w[2], w[3], w[4]
                if not isinstance(wtext, str) or not wtext:
                    continue
                if page_text_parts:
                    page_text_parts.append(" ")
                    idx += 1
                start = idx
                page_text_parts.append(wtext)
                idx += len(wtext)
                end = idx
                spans.append((start, end, (x0, y0, x1, y1)))
            page_text = "".join(page_text_parts)

            results = analyzer.analyze(
                text=page_text,
                language="en",
                entities=entities,
                score_threshold=st_val,
            )
            # For each result span, find overlapping words and redact their union box
            for r in results:
                total_matches += 1
                rs, re = int(getattr(r, "start", 0) or 0), int(getattr(r, "end", 0) or 0)
                x0 = y0 = float("inf")
                x1 = y1 = float("-inf")
                any_hit = False
                for (ws, we, (wx0, wy0, wx1, wy1)) in spans:
                    if (ws < re) and (we > rs):
                        any_hit = True
                        x0 = min(x0, wx0); y0 = min(y0, wy0)
                        x1 = max(x1, wx1); y1 = max(y1, wy1)
                if any_hit:
                    rect = fitz.Rect(x0, y0, x1, y1)
                    page.add_redact_annot(rect, fill=(0, 0, 0))
            # Apply redactions for this page
            page.apply_redactions()

        redacted_bytes = doc.tobytes()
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

    # Tier 2: raster fallback
    try:
        # Convert pages to JPEG base64s (existing helper)
        pages_b64 = pdf_bytes_to_page_images_jpeg_b64(pdf_bytes, max_pages=max_pages, dpi=144)
        if not pages_b64:
            raise RuntimeError("Failed to extract pages from PDF for redaction")
        # Redact each image and rebuild a PDF
        import fitz  # type: ignore
        from io import BytesIO as _BytesIO
        from PIL import Image as _Image
        out = fitz.open()
        for pb in pages_b64:
            rb = redact_image_with_style(pb, style=style)
            img_bytes = base64.b64decode(rb)
            # Get image size via Pillow
            img = _Image.open(_BytesIO(img_bytes))
            width, height = img.size
            page = out.new_page(width=width, height=height)
            rect = fitz.Rect(0, 0, width, height)
            page.insert_image(rect, stream=img_bytes)
        red = out.tobytes()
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
