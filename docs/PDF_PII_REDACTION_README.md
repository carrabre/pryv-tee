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
6. Verify the page count, and check that no embedded file or text layer survived, before returning the result.

The returned PDF has no text layer, so providers read each page as an image.

Any page or verification failure rejects the whole request with `PDF_REDACTION_FAILED`; no original or partially processed PDF is returned. A PDF over the page limit is rejected with `PDF_TOO_MANY_PAGES`, and an invalid `max_pages` or `score_threshold` with `INVALID_PDF_REDACTION_CONFIG`.

## Skipped redaction

When a client sets `skipPiiRedaction.pdf`, the pages are not redacted, but `strip_pdf_metadata_base64(...)` in `utils.py` still removes the document information, every XMP metadata stream, private application data (`/PieceInfo`), and the file identifier. Pages, text, and attached files are kept. A PDF encrypted only to restrict printing or copying is opened with its empty password and sent unencrypted. A PDF that needs a password to open, or that pypdf cannot read, is rejected with `PDF_METADATA_SCRUB_FAILED`.

## Request controls

- `piiEntities`
- `piiConfig.pdf` (`max_pages`, `score_threshold`)
- `skipPiiRedaction.pdf`

Caller `max_pages` can only lower the server cap. A caller `score_threshold` must be between 0 and 1, and a value above the server maximum is lowered to it, so callers can make PDF redaction stricter but never looser. The server controls `PII_PDF_MAX_PAGES` (default 20), `PII_PDF_REDACTION_DPI` (default 144), `PII_PDF_MAX_BYTES` (default 35 MiB), and `PII_PDF_MAX_SCORE_THRESHOLD` (default 0.5).

As with other PII controls, the skip path still exists in current code and should not be treated as a strong external guarantee.

## Failure mode

The PDF path is designed to fail closed and has no fail-open switch of its own. Every page goes through image redaction, though, so setting `PII_IMAGE_FAIL_OPEN=1` would let a page through unredacted if its image redaction fails. Keep that setting off outside local development.

## Tests

```bash
python -m pytest tests/test_pdf_redaction_security.py
python -m pytest tests/test_pii_redact_api.py tests/test_pii_preview.py
```

## Related docs

- `docs/TEXT_PII_REDACTION_README.md`
- `docs/IMAGE_PII_REDACTION_README.md`
- `docs/OPENAI_INFERENCE_PII_README.md`
- `docs/root/TEE_SERVER_SECURITY_REVIEW_2026-03-05.md`
