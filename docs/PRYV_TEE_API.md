# API overview

This document summarizes the public route families. The Flask route table and
tests are the source of truth for exact request and response schemas.

## Authentication

User-scoped routes require a signed wallet-auth request or the documented
service authentication for that route. Internal MCP and MPP routes require
their own shared secrets. Do not expose internal routes directly to the public
internet.

## Route families

- `/health` and `/models`: health and model discovery.
- `/prompt` and `/pii/preview`: authenticated prompt preparation and preview.
- `/v1/pii/redact`: authenticated redaction-only API.
- `/v1/chat/completions`: OpenAI-compatible inference.
- `/v1/mcp/*` and `/v1/mpp/*`: authenticated integration routes.
- `/v2/chat*`: encrypted-chat storage and history operations.
- `/stripe/*` and `/apple-iap/*`: optional billing integrations.
- account, API-key, subscription, and deletion routes documented in the
  focused guides under `docs/guides/`.

## Privacy contract

Client-supplied redaction-bypass fields are unsupported. A request that tries
to enable one is rejected. Text redaction, attachment redaction, metadata
scrubbing, and signature verification fail closed.

Opaque attachment identifiers are rejected while live redaction is active,
because the service cannot verify content that it cannot inspect.

## Errors

Validation failures return a JSON error and an HTTP 4xx status. Missing
dependencies, unavailable required redaction tooling, and provider failures
return 5xx responses without forwarding an unredacted payload.

See the focused [public API](PUBLIC_API_README.md), [MPP](MPP_README.md),
[encrypted chat](ENCRYPTED_CHAT_V2.md), and [PII](TEXT_PII_REDACTION_README.md)
documents.
