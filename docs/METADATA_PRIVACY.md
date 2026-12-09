# Metadata PII Controls

This note is about transport and request metadata, not message-body PII.

## What counts as metadata here

- IP addresses and forwarded-IP headers
- user-agent and referer-like headers
- timestamps and request IDs
- wallet identifiers before hashing
- provider-routing metadata such as Gemini grounding details

## Current protections

- wallet addresses are salted before normal chat persistence uses them as `userId`
- outbound provider clients strip tracking-oriented headers and the SDKs' `X-Stainless-*` host and version headers, and never store or replay cookies
- live image redaction now strips editable image metadata with `exiftool` before OCR/PII masking
- PDF processing scrubs embedded metadata from uploaded documents
- attachment file names never reach providers; OpenAI PDF inputs are named `document-1.pdf`, `document-2.pdf`, and so on
- OpenAI and xAI Responses API calls set `store: false`, so neither provider keeps its default 30-day copy of prompts and responses
- request bodies are size-limited to reduce oversized hidden-payload abuse
- the server does not intentionally persist raw request headers to Pinata

## Known caveats

### Rate limiting still sees IP data

The app still reads client IP information from request environment fields for rate-limiting behavior. That is transient in app code, but upstream proxies or logging layers could still observe it.

### Proxy posture matters

The repo assumes edge/proxy hardening from `docs/guides/network-hardening-playbook.md`. If the deployed proxy preserves forwarded IPs, cookies, referers, or verbose logs, that weakens the metadata story.

### Prompt metadata endpoint

`GET /prompt/metadata` returns Gemini-related metadata keyed by `requestId`. The backend security review flags this route as under-protected in current runtime code.

### Persistence caveat

The March 2026 security review concludes that chat transcripts and `pii_parameters` are persisted to Pinata as plaintext JSON. That is not metadata storage, but it is still part of the overall privacy posture and should be disclosed alongside metadata claims.

### Opaque attachment caveat

The current repo still cannot inspect opaque `attachmentIds`. When PII redaction is live, those requests are rejected instead of guessing that an upstream upload path already scrubbed metadata.

### Redaction bypass caveat

Image metadata scrubbing and PDF rebuilding run as part of PII redaction. When a client skips redaction (`noPiiRedaction` on `/prompt`, or `skipPiiRedaction` on the public API and agent commands), images and PDFs can reach the provider as supplied, including any EXIF location data or document metadata they carry.

## Safe claims

Reasonable current claims:

- "Outbound provider requests use hardened HTTP clients that strip common tracking headers."
- "The app salts wallet addresses before standard chat persistence."
- "Live image redaction strips editable image metadata before provider dispatch."
- "The repo does not intentionally persist raw request headers to Pinata."

Claims to avoid:

- "No metadata can ever leave the enclave"
- "All metadata endpoints are authenticated"
- "All upstream infrastructure logs are scrubbed by default"

## Recommended next hardening steps

- enforce header scrubbing and log minimization at the edge proxy
- authenticate and owner-bind `GET /prompt/metadata`
- reduce reliance on raw IP values where possible
- keep redaction bypass flags away from untrusted callers

## Related docs

- `docs/root/TEE_SERVER_SECURITY_REVIEW_2026-03-05.md`
- `docs/guides/network-hardening-playbook.md`
- `docs/OPENAI_INFERENCE_PII_README.md`
