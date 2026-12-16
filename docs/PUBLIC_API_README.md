# Public API

The public developer API is separate from the app subscription flow. It is API-key-authenticated and prepaid-credit-billed.

## Surface area

### Models

- `GET /v1/models`
- `GET /v1/models/<model_id>`

These return an OpenAI-style model list/detail. Current models come from `models.py`:

- `gpt-6.3-astra`
- `gpt-6.2-sol` (default)
- `gpt-6.1-terra`
- `gpt-6-luna`
- `claude-fable-5-2`
- `claude-opus-5-5`
- `claude-sonnet-5-5`
- `claude-haiku-5-5`
- `gemini-4-carbon`
- `gemini-4-neon`
- `gemini-4-hydrogen`
- `grok-4.7`
- `grok-4.3`

All models accept an optional top-level `reasoning` object (effort levels depend on the model; see `GET /v1/models` and `docs/SUPPORTED_MODELS.md`):

```json
{
  "reasoning": {
    "effort": "none"
  }
}
```

Legacy callers can still send `model: "gpt-5.4-pro"`, which the server normalizes to
`model: "gpt-6.2-sol"` plus `reasoning: { "effort": "high" }`.

### Inference

- `POST /v1/chat/completions`
- `POST /v1/pii/preview`
- `POST /v1/pii/redact`

### Key management and billing

- `POST /api/v1/keys`
- `GET /api/v1/keys`
- `DELETE /api/v1/keys/<key_id>`
- `GET /api/v1/billing/credit-packs`
- `POST /api/v1/billing/checkout`
- `GET /api/v1/billing/success`
- `GET /api/v1/billing/cancel`
- `GET /api/v1/billing/balance`
- `GET /api/v1/billing/ledger`

Debug-only helpers also exist for seeding keys and credits.

## Auth

### `/v1/*`

Use bearer auth:

```http
Authorization: Bearer <api_key>
```

Keys are returned only once at creation time.

### `/api/v1/*`

Billing and key-management routes use wallet auth with nonce and timestamp replay protection.

Expected fields:

- `walletAddress`
- `message`
- `signature`

The signed message should include:

- `action=...`
- `nonce=<uuid>`
- `ts=<iso8601>`

## Billing model

Balances are tracked in microusd.

- `1 USD = 1,000,000 microusd`
- insufficient balance returns `402`
- the public API uses prepaid credits, not app subscription state

### Chat billing

`POST /v1/chat/completions` charges:

1. estimated input cost up front
2. streamed or non-streamed output cost afterward
3. provider cost multiplied by `API_PRICE_MARGIN_MULTIPLIER` with a default of `1.25`

The current estimator is text-based and uses `calculate_price_for_text(...)`, so multimodal requests may not perfectly match provider-side metering yet.

### PII preview billing

`POST /v1/pii/preview` is billed as a fixed paid preview operation.

### PII redact billing

`POST /v1/pii/redact` is billed as the same fixed `50,000` microusd operation after redaction succeeds.

### Credit purchase

`POST /api/v1/billing/checkout` accepts either:

- `packId`
- `usdAmount`
- `amountUsd`
- `amount_usd`

Configured packs are typically sourced from `API_CREDIT_PACKS_JSON`.

`GET /api/v1/billing/credit-packs` is intentionally public so clients can render pricing without wallet auth.

## `POST /v1/chat/completions`

This endpoint is OpenAI-style but not a strict clone. It supports the normal top-level fields like:

- `model`
- `messages`
- `stream`
- `max_tokens`

It also supports repo-specific extensions:

- `tools`
- `urls`
- `pdfs`
- `reasoning`
- `piiEntities`
- `skipPiiRedaction`
- `noPiiRedaction`
- `piiConfig`

Images are extracted from OpenAI-style `messages[].content` parts of type `image_url`.

### Capabilities discovery

Use `GET /v1/chat/completions/capabilities` to fetch a machine-readable description of:

- all supported request fields
- camelCase and snake_case aliases
- PII redaction controls
- the default PII entity list
- the extended optional PII entity list

The MPP chat surface exposes the same payload shape at:

- `GET /mpp/v1/chat/completions/capabilities`

The MPP route is intended to match the regular `/v1/chat/completions` request body for:

- `tools`
- `urls`
- `pdfs`
- `piiEntities` / `pii_entities`
- `skipPiiRedaction` / `skip_pii_redaction`
- `noPiiRedaction` / `no_pii_redaction`
- `piiConfig` / `pii_config`

### Streaming

If `stream=true`, the endpoint returns `text/event-stream` with OpenAI-like chunk events followed by `data: [DONE]`.

### Non-streaming

If `stream=false`, the endpoint returns an OpenAI-style `chat.completion` JSON object.

## `POST /v1/pii/preview`

This endpoint reuses the same redaction/build pipeline but does not call the provider. It returns a preview of what would be sent upstream, including the resolved provider and the cleaned prompt.

Use it when you want a paid preview gate before inference.

## `POST /v1/pii/redact`

This endpoint performs public API-key-authenticated redaction only. It does not call a model provider, store a draft, or require an OpenAI chat `messages` payload.

Request body fields may be camelCase or snake_case:

- `text`: optional string
- `images`: optional array of `{ url, detail?, fileName? }`
- `pdfs`: optional array of `{ base64 | base_64, fileName? }`
- `csvs`: optional array of `{ text, fileName?, rowCount?, columnCount? }`
- `piiEntities`: optional string array
- `piiConfig`: optional redaction tuning object
- `includePiiParameters`: optional boolean, default `false`

At least one of `text`, `images`, `pdfs`, or `csvs` is required. `skipPiiRedaction` and `noPiiRedaction` are rejected because this route is always redaction-on.

The response object is `pii.redaction` and includes inline redacted artifacts:

```json
{
  "object": "pii.redaction",
  "id": "piiredact-...",
  "requestId": "...",
  "created": 1778352000,
  "redacted": {
    "text": "Email <EMAIL_ADDRESS_1>",
    "images": [],
    "pdfs": [],
    "csvs": []
  },
  "usage": { "amountMicrousd": 50000 }
}
```

`piiParameters` is returned only when `includePiiParameters` is `true`.

## Separation from app routes

The app routes:

- `POST /prompt`
- `POST /pii/preview`
- subscription status and mobile billing routes

are for the first-party product flow and are not the same billing/auth model as the public API.

Keep the public API mentally separate:

- public API: API key + prepaid credits
- app product: wallet auth and subscription entitlement

## Operational notes

- `pinata.py` persists API accounts, ledgers, and keys alongside the older chat/subscription data sets.
- Rate limiting is applied per key.
- The public model list is generated from the live server catalog, not a separate static file.

## Security note

The public chat and preview APIs use the same shared redaction builder as the app routes. The repo security review still calls out two important caveats for those shared flows:

- bypass flags are currently accepted from callers
- text redaction still has a fail-open exception path

`POST /v1/pii/redact` is stricter: bypass flags are rejected and text redaction errors fail closed with an error response. Do not describe any API as a perfect zero-leak boundary; redaction is a best-effort privacy control.
