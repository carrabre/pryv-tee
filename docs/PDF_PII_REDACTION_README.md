# PDF PII Redaction

PDFs are accepted by the shared prompt builder and are redacted before provider dispatch by default.

## Supported providers

- OpenAI
- xAI
- Anthropic
- Gemini

## Limits

Current common limits:

- up to 3 PDFs per request
- combined PDF payload limit of 35 MiB

Additional provider checks apply for Anthropic and Gemini, and xAI converts PDFs into page images before provider calls.

## Pipeline

Primary helper: `redact_pdf_base64(...)` in `utils.py`.

1. Decode the complete PDF with pypdf and PDFium.
2. Reject malformed, encrypted, empty, oversized, or over-page-limit documents before redacting any page.
3. Render every page to an RGB image at the server-controlled DPI.
4. Run OCR/image redaction on every rendered page, including scanned and mixed-content pages.
5. Rebuild a new raster-only PDF without copying source text, objects, annotations, metadata, JavaScript, forms, or attachments.
6. Verify page-count coverage and the absence of embedded files before returning the result.

Any page or verification failure rejects the whole request with `PDF_REDACTION_FAILED`; no original or partially processed PDF is returned.

## Request controls

- `piiEntities`
- `piiConfig.pdf`

Caller `max_pages` can only lower the server cap, and caller `score_threshold` cannot exceed the server maximum. The server controls `PII_PDF_MAX_PAGES`, `PII_PDF_REDACTION_DPI`, `PII_PDF_MAX_BYTES`, and `PII_PDF_MAX_SCORE_THRESHOLD`.

Client requests cannot disable PDF redaction.

## Provider mapping after redaction

- OpenAI: converted into `input_file` parts
- xAI: converted into JPEG page images
- Anthropic: sent as document blocks
- Gemini: sent as inline PDF data

## Failure mode

The PDF path fails closed.

## Tests

```bash
python -m pytest tests/test_pii_redact_api.py
python -m pytest tests/test_pii_redaction.py
```

## Related docs

- `docs/TEXT_PII_REDACTION_README.md`
- `docs/IMAGE_PII_REDACTION_README.md`
- `docs/OPENAI_INFERENCE_PII_README.md`
- `SECURITY.md`
