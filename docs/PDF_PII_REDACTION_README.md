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

### Tier 1: text-layer redaction

1. parse the PDF with PyMuPDF
2. detect PII in extracted text
3. place redaction annotations
4. apply real removals
5. scrub metadata, form fields, embeds, and JavaScript

### Tier 2: raster fallback

1. render pages to images
2. run image redaction per page
3. rebuild the PDF
4. scrub metadata again

If both tiers fail, the request errors with `PDF_REDACTION_FAILED`.

## Request controls

- `piiEntities`
- `piiConfig.pdf`
- `skipPiiRedaction.pdf`

As with other PII controls, the skip path still exists in current code and should not be treated as a strong external guarantee.

## Provider mapping after redaction

- OpenAI: converted into `input_file` parts
- xAI: converted into JPEG page images
- Anthropic: sent as document blocks
- Gemini: sent as inline PDF data

## Failure mode

The PDF path is designed to fail closed. Unlike image redaction, there is no dedicated PDF fail-open env escape hatch.

## Tests

```bash
python -m pytest tests/test_pii_receipt_redaction.py
python -m pytest tests/test_pii_validation.py
```

## Related docs

- `docs/TEXT_PII_REDACTION_README.md`
- `docs/IMAGE_PII_REDACTION_README.md`
- `docs/OPENAI_INFERENCE_PII_README.md`
- `docs/root/TEE_SERVER_SECURITY_REVIEW_2026-03-05.md`
