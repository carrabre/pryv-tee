# PDF PII Redaction

PDF inputs are supported and redacted server-side by default before model dispatch.

## Supported providers

PDF parts are accepted for:

- OpenAI
- xAI
- Anthropic
- Google Gemini

## Request limits and validation

Common limits:

- Max PDFs per request: `3`
- Combined PDF payload limit: `35 MiB`

Provider-specific limits:

- Anthropic: <= `32 MiB` per file and <= `100` estimated pages per file
- Gemini: <= `15 MiB` per file
- xAI/OpenAI: validated against common limits; xAI path converts PDF pages to images before provider call

## Redaction pipeline

Core helper: `redact_pdf_base64(...)` in `utils.py`.

Tier 1 (preferred): text-layer redaction

1. Parse PDF with PyMuPDF.
2. Analyze text lines for PII with Presidio.
3. Add redaction annotations and apply true content redactions.
4. Scrub metadata/embeds/annotations/JavaScript/form data.

Tier 2 fallback: raster path

1. Render pages to JPEG images.
2. Run image redaction on each page image.
3. Rebuild PDF from redacted pages.
4. Re-apply metadata/security scrubbing.

If both tiers fail, the request errors with `PDF_REDACTION_FAILED`.

## Request-level controls

- `piiEntities: string[]`
  - Restrict entities for this request.
- `skipPiiRedaction.pdf`
  - Skip PDF redaction for trusted flows.
- `piiConfig.pdf`
  - `maxPages`
  - `scoreThreshold`

## Environment controls

- `PII_STYLE`
  - Passed into PDF redaction helper (currently mostly for consistency with text/media styling controls).
- `PII_SCORE_THRESHOLD`
  - Default fallback threshold for PDF detection (defaults to `0.45` if no request override).
- `PII_ENTITIES`
  - Comma-separated default entity list override.

## Provider mapping after redaction

- OpenAI: redacted PDF is converted to `input_file` part for Responses API.
- xAI: redacted PDF pages are converted to inline JPEG images (first 8 pages in xAI conversion path).
- Anthropic: redacted PDF is sent as a document block (`application/pdf`).
- Gemini: redacted PDF is sent as inline PDF data.

## Failure behavior

- Default: fail-closed (`PDF_REDACTION_FAILED`) if preprocessing cannot complete.
- There is no dedicated PDF fail-open equivalent to `PII_IMAGE_FAIL_OPEN`.

## Quick checks

```bash
python tests/test_pii_receipt_redaction.py
python tests/test_pii_validation.py
python tests/test_api_integration.py
```

Related docs:

- `docs/TEXT_PII_REDACTION_README.md`
- `docs/IMAGE_PII_REDACTION_README.md`
- `docs/OPENAI_INFERENCE_PII_README.md`
