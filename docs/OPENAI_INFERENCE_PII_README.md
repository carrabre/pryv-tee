# OpenAI Inference PII Guardrails (External-Facing)

This document explains, end-to-end, how we stop personally identifiable information (PII) from reaching OpenAI during inference. It is written for readers **without repo access** and includes all relevant endpoints, payload shapes, code snippets, technologies, and the exact PII types we remove across text, images, and PDFs.

---

## Audience & TL;DR
- Audience: Security reviewers, integrators, auditors, and customers who want to know exactly how we prevent PII from reaching OpenAI.
- TL;DR: OpenAI-bound requests use server-side PII anonymization/redaction by default (text, images, PDFs). Image/PDF failures are fail-closed by default. Transport to OpenAI uses a hardened HTTP client.

---

## API Surface (served by our backend)

### Core inference
- `POST /prompt` — Primary chat/inference endpoint (streams NDJSON).
  - Request body (camelCase on wire):
    - `message`: `{ id, content, role: "user"|"assistant", createdAt }`
    - `modelId`: string (must exist in our catalog)
    - `userId`, `chatId`: strings (≥10 chars; wallet addresses are salted server-side)
    - Optional:
      - `context`: string
      - `tools`: `[{ type: string }]` or `[string]`
      - `images`: `[{ url: string, detail?: "low"|"high"|"auto" }]`
      - `urls`: `string[]` (Gemini URL context)
      - `pdfs`: `[{ base64: string, fileName?: string }]` (supported for OpenAI/Anthropic/xAI/Gemini)
      - `attachmentIds`: `string[]` (OpenAI file references)
      - `noSave`: boolean (skip persistence)
      - `noPiiRedaction`: boolean (bypass PII controls; **only for trusted/internal use**)
      - `piiEntities`: `string[]` (optional override of entity list)
  - Streaming response (NDJSON):
    - First line: `{ piiParameters, assistantMessageId, jobId, requestId }`
    - Stream lines: `{ w: ["array","of","words"] }`
    - Final: `{ complete: true, limitReached?, geminiMetadata? }` or `{ error: { code, message } }`

### Retrieval / metadata
- `GET /chat?userId=<id>&chatId=<id>` → chat document (app chat messages + `piiParameters` map)
- `GET /chat-history?userId=<id>` → list of chats
- `DELETE /chat` (JSON `{ userId, chatId }`) → delete chat
- `DELETE /chat-history` (JSON `{ userId }`) → delete all chats
- `GET /prompt/metadata?requestId=<id>` → returns recent Gemini metadata; no PII

### User
- `GET /user-hash?walletAddress=<addr>&message=<msg>&signature=<sig>` → `{ user_hash }`
- `GET /user?userHash=<id>` → `{ tier, requestsLeft, usdSpentInPeriod, maxUsdSpent, usdLeftInPeriod, timeUntilReset, daysUntilReset }`

### Stripe (non-PII guardrails, but part of surface)
- `GET /stripe/prices`, `GET /stripe/price-details`
- `GET /subscription-status?userId=<id>`, `GET /subscription-details?userId=<id>`
- `POST /stripe/create-checkout-session`, `POST /stripe/create-portal-session`
- `POST /stripe/webhook` (verified signatures), `POST /stripe/webhook/test` (DEBUG)

---

## What We Strip Before OpenAI

### Text entities (Presidio + custom recognizers)
- Financial: `CREDIT_CARD`, `CREDIT_CARD_LAST4`, `US_BANK_NUMBER`, `IBAN_CODE`, `CRYPTO`, `RECEIPT_NUMBER`
- Government IDs: `US_SSN`, `US_EIN`, `US_PASSPORT`, `US_DRIVER_LICENSE`, `US_ITIN`, `UK_NHS`, `UK_NINO`
- Contact/Personal: `EMAIL_ADDRESS`, `PHONE_NUMBER`, `PERSON`, `ADDRESS`, `LOCATION`, `IP_ADDRESS`, `URL`, `NRP` (nationality/religious/political), `DATE_TIME`, `DATE`
- Medical licensing: `MEDICAL_LICENSE`

### Images
- All text entities above via OCR
- Faces (45x45 Gaussian blur)
- Same custom recognizers as text (phones, addresses, last-4, receipts, dates, EIN)

### PDFs
- Text-layer redaction for the same core entities (names, emails, phones, credit cards, SSN, EIN)
- Metadata scrub (author, subject, embedded files, JS, form fields)
- Raster fallback applies image pipeline + face blur

---

## Redaction & Anonymization Flow (OpenAI path)

1) **Text anonymization** (`ai_functions.py::anonymize_prompt`)  
Replaces detected PII with deterministic placeholders `<ENTITY_n>`; only the placeholderized `clean_prompt` goes to OpenAI.

```python
def anonymize_prompt(prompt: str, entities: list[str] | None = None):
    results = analyzer.analyze(text=prompt, entities=entities or AGGRESSIVE_LIST, language="en")
    results.sort(key=lambda r: r.score, reverse=True)
    text_replacements = {}
    entity_counts = {}
    for result in results:
        sensitive_text = prompt[result.start: result.end]
        if sensitive_text and sensitive_text not in text_replacements:
            idx = entity_counts.get(result.entity_type, 0) + 1
            text_replacements[sensitive_text] = f"<{result.entity_type}_{idx}>"
            entity_counts[result.entity_type] = idx
    clean_prompt = multireplace(text=prompt, rep=text_replacements)
    pii_replacements = swap_dict_keys_values(text_replacements)
    return {"clean_prompt": clean_prompt, "pii_parameters": pii_replacements}
```

2) **Image redaction at intake** (`app.py::/prompt`, fail-closed)  
`data:` and `https://` images are fetched server-side, redacted, then converted to data URLs. Errors abort the request.

```python
if not skip_pii_image and isinstance(images, list):
    for img in images:
        url = resolve_image_url(img)
        if url.startswith("data:"):
            b64, media_type = data_url_to_base64(url)
            rb64 = redact_image_with_style(b64, style="enforced", entities=pii_entities)
            img = {**img, "url": parts_to_data_url(media_type, rb64)}
        elif url.startswith("https://"):
            b64, media_type = fetch_image_to_base64(url)
            rb64 = redact_image_with_style(b64, style="enforced", entities=pii_entities)
            img = {**img, "url": parts_to_data_url(media_type, rb64)}
        redacted_images.append(img)
    images = redacted_images
```

Fail-closed guard (same block):  
```python
except Exception as e:
    return log_and_return_error(
        f"Image PII redaction failed: {str(e)}",
        code="IMAGE_REDACTION_FAILED"
    )
```

3) **Image redaction engine** (`utils.py::redact_base64_image`)  
OCR + Presidio + custom recognizers + optional face_recognition/OpenCV; black rectangles for irreversible removal.

```python
redacted = redactor.redact(
    image,
    fill=(0, 0, 0),          # irreversible black boxes
    entities=entities,       # aggressive list by default
    score_threshold=0.35,    # aggressive detection
    ocr_kwargs={
        "ocr_threshold": 50,
        "config": "--psm 6 --oem 3",
        "lang": "eng",
    },
    language="en",
)
```

4) **PDF redaction** (`utils.py::redact_pdf_base64`)  
Text-layer removal first; raster fallback if needed; metadata scrubbed. Runtime errors raise, causing fail-closed behavior upstream.

```python
def redact_pdf_base64(b64_pdf: str, style: str = "placeholders", max_pages: int = 20) -> str:
    # Tier 1: text-layer redaction (PyMuPDF + Presidio)
    # Tier 2: rasterize → image redaction → rebuild PDF
    # Raises RuntimeError if both methods fail (caller rejects request)
```

5) **OpenAI call** (`ai_functions.py::stream_ai_response`)  
Uses hardened client; only redacted/placeholderized text and redacted media are sent. Remote images are converted to redacted data URLs before dispatch.

6) **Persistence** (`pinata.py`)  
For app chat flows, user/assistant messages are persisted for chat history and `pii_parameters` maps are stored for deterministic reinsertion. Redacted prompt/media artifacts are what gets sent upstream to OpenAI.

---

## Technology Stack
- **Detection/Redaction**: Microsoft Presidio (Analyzer + Image), spaCy `en_core_web_lg`, Tesseract OCR, OpenCV + face_recognition, PyMuPDF, Pillow.
- **Custom recognizers** (`pii_recognizers.py`): phone (7 formats), address, card last-4, receipt/invoice IDs, context-aware names, dates, EIN/Tax IDs.
- **Transport hardening** (`secure_openai_client.py`): httpx client with tracking-header stripping, TLS verify, no cookies, limited pools, retries with backoff.

Key transport snippet:
```python
default_headers = {"User-Agent": "Mozilla/5.0 (TEEProxy)", "DNT": "1", "Sec-GPC": "1"}
tracking_headers = ["cookie", "set-cookie", "referer", "x-forwarded-for", "x-real-ip", "x-originating-ip"]
http_client = SecureHTTPXClient(verify=True, follow_redirects=False)
return OpenAI(api_key=api_key, http_client=http_client, base_url=base_url)
```

---

## Configuration (env flags)
- `PII_SCORE_THRESHOLD` — default `0.35` (lower = more aggressive); images use this; PDFs default to `0.45`.
- `PII_ENTITIES` — override entity list (comma-separated). If unset, uses aggressive defaults from `get_aggressive_entities()`.
- `PII_IMAGE_REDACTION` — `1` enables OCR redaction for images (on in production).
- `PII_JSON_MODE` — `1` anonymizes only string values inside JSON while keeping structure.
- `PII_STYLE` — `placeholders` | `labels` for text output style (media is always masked).

Runtime dependencies:
- spaCy model: `python -m spacy download en_core_web_lg`
- Tesseract OCR: `brew install tesseract` (macOS) / `apt-get install tesseract-ocr` (Debian/Ubuntu)
- Python libs (pinned in `requirements.txt`): `presidio-analyzer`, `presidio-anonymizer`, `presidio-image-redactor`, `pytesseract`, `pymupdf`, `opencv-python`, `face-recognition`, `pillow`, `tiktoken`

---

## Fail-Safes & Guarantees
- **Server-enforced by default**: Redaction/anonymization happens in the backend before OpenAI calls.
- **Fail-closed by default**: Redaction/anonymization errors abort the OpenAI call unless explicitly configured otherwise (for example `PII_IMAGE_FAIL_OPEN=1`).
- **Overrides exist for trusted clients**: request-level toggles (`skipPiiRedaction`, legacy `noPiiRedaction`) can bypass selected redaction steps.
- **Deterministic placeholders**: Text placeholders are stable per request to allow downstream reinsertion if needed.
- **Remote image handling**: `https://` images are fetched, redacted, converted to data URLs, then sent; original URLs are not forwarded to OpenAI.
- **Metadata scrub**: PDFs have metadata, embeds, JS, and form fields removed.

---

## Testing & Validation
- Full suite (text + image + PDF): `python tests/run_all_pii_tests.py`
- Validation (no leaks via OCR): `python tests/test_pii_validation.py`
- Manual: compare `pii_parameters` to the rendered prompt before dispatch; verify images are black-boxed and faces blurred.

---

## Where to Look in Code (for auditors)
- Text anonymization: `ai_functions.py::anonymize_prompt`
- Prompt intake + fail-closed guards: `app.py::/prompt` handler (image/PDF preprocessing)
- Image redaction engine: `utils.py::redact_base64_image`
- PDF redaction engine + metadata scrub: `utils.py::redact_pdf_base64`
- Custom recognizers + entity list: `pii_recognizers.py`
- Hardened OpenAI transport: `secure_openai_client.py`
- Storage + chat persistence: `pinata.py`

---

## Safety Toggle (use sparingly)
- `skipPiiRedaction` (object or boolean) and legacy `noPiiRedaction` are request-level bypass controls. Use only for trusted/internal flows.

---

## Operational Notes
- Thresholds favor privacy over false negatives (aggressive by default).
- Image redaction produces PNGs (lossless, irreversible). xAI-only compression may convert to JPEG; OpenAI receives PNG data URLs.
- Logging is privacy-safe: we log counts and timings, never the raw PII payload.
