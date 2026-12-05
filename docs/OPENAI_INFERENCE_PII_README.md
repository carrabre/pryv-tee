# OpenAI-Path PII Controls

This document is for reviewers who want the current OpenAI-path story without overstating the guarantees.

## Short version

The backend does apply server-side text, image, and PDF redaction by default before OpenAI inference. It also uses hardened outbound HTTP clients.

Redaction errors fail closed and client requests cannot disable redaction.
Legacy chat modes can still persist chats and placeholder maps to the configured
storage provider, so the correct statement is "privacy controls exist" rather
than "PII can never reach a provider or storage system."

## OpenAI-relevant routes

- `POST /prompt`
- `POST /pii/preview`
- `POST /v1/chat/completions`
- `POST /v1/pii/preview`

`POST /v1/pii/redact` is intentionally excluded from this provider-dispatch list: it redacts inline artifacts only and does not call OpenAI or any other model provider.

## What is sanitized before provider dispatch

### Text

The shared builder anonymizes prompt text with Presidio and custom recognizers, producing:

- `clean_prompt`
- `pii_parameters`
- provider-ready content parts

Typical entity classes include:

- names
- emails
- phone numbers
- addresses and locations
- IP addresses and URLs
- government and payment identifiers
- dates and receipt-related identifiers

### Images

Images are OCR-processed and redacted before dispatch. Remote image URLs are fetched server-side and converted into processed data before provider calls.

### PDFs

PDFs go through text-layer redaction first, with raster fallback if needed. Metadata and active content are scrubbed as part of the pipeline.

## Transport posture

OpenAI calls use the hardened HTTP client wrappers in `secure_openai_client.py` and related modules. The goal is to avoid leaking cookies, forwarded IP headers, and similar tracking metadata.

## What is not a solved guarantee

### Persistence

Even when provider-bound content is cleaned, app chat history and placeholder maps are still persisted to Pinata as plaintext JSON according to the repo review.

## Good security-language to use

Use phrasing like:

- "Pryv applies server-side redaction by default before provider dispatch."
- "The repo includes image and PDF fail-closed behavior in the common path."
- "Recognizer coverage and deployment configuration determine the effective privacy boundary."

Avoid phrasing like:

- "PII never leaves the enclave"
- "Pinata chat storage is encrypted"
- "All metadata endpoints are authenticated"

## Validation

Useful tests:

```bash
python -m pytest tests/test_pii_preview.py
python -m pytest tests/test_pii_redaction.py
python -m pytest tests/test_secure_openai_client.py
```

## Related docs

- `docs/TEXT_PII_REDACTION_README.md`
- `docs/IMAGE_PII_REDACTION_README.md`
- `docs/PDF_PII_REDACTION_README.md`
- `SECURITY.md`
