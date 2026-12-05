# Metadata privacy

This note covers transport and request metadata rather than message-body PII.

## Relevant metadata

- IP addresses and forwarded-IP headers
- user-agent and referer-like headers
- timestamps and request IDs
- wallet identifiers before hashing
- provider-routing metadata such as grounding details

## Current controls

- wallet addresses are salted before standard chat persistence uses them as user IDs
- outbound provider clients strip tracking-oriented headers, disable cookies, verify TLS, and reject redirects
- image and PDF processing removes editable metadata before provider dispatch
- request bodies are size-limited
- application code does not intentionally persist raw request headers to Pinata

## Caveats

Rate limiting observes request IP data, and upstream proxies or logs may also
retain it. Operators must document and review their own edge, logging, and
retention configuration.

`GET /prompt/metadata` returns provider metadata keyed by request ID and is identified as under-protected in the archived security review. Opaque attachment IDs are rejected while PII redaction is active because this repository cannot inspect their bytes.

Do not claim that no metadata can leave an enclave, that every metadata endpoint is authenticated, or that upstream infrastructure logs are scrubbed by default.
