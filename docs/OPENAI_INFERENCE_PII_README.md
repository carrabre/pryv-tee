# OpenAI-Path PII Controls

This document is for reviewers who want the current OpenAI-path story without overstating the guarantees.

## Short version

The backend does apply server-side text, image, and PDF redaction by default before OpenAI inference. It also uses hardened outbound HTTP clients.

But the current repo security review still flags important gaps:

- text redaction can fail open on shared chat/preview exception paths
- bypass flags are still accepted from callers on shared chat/preview routes
- chats and `pii_parameters` are persisted to Pinata as plaintext JSON

So the correct statement is "default privacy controls exist" rather than "PII can never reach OpenAI."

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

PDFs are rebuilt as raster-only documents: every page is rendered, redacted as an image, and reassembled without the source text layer, metadata, or active content.

## Transport posture

OpenAI calls use the hardened HTTP client wrappers in `secure_openai_client.py` and related modules. The goal is to avoid leaking cookies, forwarded IP headers, and similar tracking metadata.

## What is not a solved guarantee yet

### Text fail-open

If the text anonymization path throws, shared chat/preview code can still fall back to the raw prompt in some exception paths. The public redact-only route fails closed instead.

### Caller-controlled bypass

`skipPiiRedaction` and `noPiiRedaction` are still accepted by shared chat/preview code and are not yet fully restricted to trusted-only flows. The public redact-only route rejects both flags.

### Persistence

Even when provider-bound content is cleaned, app chat history and placeholder maps are still persisted to Pinata as plaintext JSON according to the repo review.

## Good security-language to use

Use phrasing like:

- "Pryv applies server-side redaction by default before provider dispatch."
- "The repo includes image and PDF fail-closed behavior in the common path."
- "The current implementation still has known hardening gaps documented in the March 2026 backend security review."

Avoid phrasing like:

- "PII never leaves the enclave"
- "Pinata chat storage is encrypted"
- "All metadata endpoints are authenticated"

## Validation

Useful tests:

```bash
python -m pytest tests/test_pii_preview_approval.py
python -m pytest tests/test_pii_validation.py
python -m pytest tests/test_api_integration.py
```

## Related docs

- `docs/TEXT_PII_REDACTION_README.md`
- `docs/IMAGE_PII_REDACTION_README.md`
- `docs/PDF_PII_REDACTION_README.md`
- `docs/root/TEE_SERVER_SECURITY_REVIEW_2026-03-05.md`
