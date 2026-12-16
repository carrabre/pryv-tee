# Pryv MPP Guide

This is the implementation-level guide for Pryv's Machine Payments Protocol surface as it exists in this repo on March 19, 2026. It is based on the live code in `mpp-gateway/src/server.mjs`, `app.py`, `models.py`, `ai_functions.py`, the local `.env`, and the current MPP tests.

## What MPP is in this repo

Pryv exposes a second public API surface under `/mpp/*` for callers that want to pay per request or per stream using MPP instead of sending a Pryv Bearer API key up front.

Today that means:

- free discovery routes under `/mpp/v1/*`
- paid one-shot routes for preview and API-key purchase
- a paid streaming chat route that uses Tempo payment sessions
- the same redaction and model-routing pipeline used by Pryv's regular `/v1/*` API

MPP does not replace Pryv API keys. It gives you a way to:

- pay directly for a preview
- pay directly for a streaming chat session
- buy prepaid Pryv API credits and receive a normal Pryv API key

## Public route map

| Route | Payment | What it does | Current status |
|---|---|---|---|
| `GET /mpp/v1/models` | Free | Returns the public model id list | Implemented |
| `GET /mpp/v1/chat/completions/capabilities` | Free | Returns the accepted request fields and PII capability metadata | Implemented |
| `POST /mpp/v1/pii/preview` | One-shot MPP charge | Builds and returns a redacted preview without calling the model | Implemented |
| `POST /mpp/api/v1/keys` | One-shot MPP charge | Charges `usdAmount`, credits the payer's Pryv balance, and returns a new Pryv API key | Implemented |
| `POST /mpp/v1/chat/completions` | Tempo session | Streams chat completions while charging prompt and output usage incrementally | Implemented |

Internal-only routes exist under `/internal/mpp/*`. They are not public and are meant to be called only by the local gateway.

## What you can do

- Discover supported model ids through `GET /mpp/v1/models`
- Discover the supported Pryv-compatible chat request surface through `GET /mpp/v1/chat/completions/capabilities`
- Send the same extended Pryv chat payload shape used by `/v1/chat/completions`
- Include:
  - `tools`
  - `urls`
  - `pdfs`
  - `piiEntities` or `pii_entities`
  - `piiConfig` or `pii_config`
  - `skipPiiRedaction` or `skip_pii_redaction`
  - `noPiiRedaction` or `no_pii_redaction`
  - OpenAI-style `messages[].content[]` parts with `text` and `image_url`
- Use the preview route to inspect the cleaned prompt and `piiParameters` before a real model call
- Buy prepaid Pryv credits with MPP and immediately receive a normal Pryv API key
- Stream chat with Tempo session vouchers and receive usage + payment events in the same SSE response

## What you cannot do today

- You cannot call `/mpp/v1/chat/completions` in non-streaming mode. `stream=true` is required.
- You cannot call the internal `/internal/mpp/*` routes directly from the public internet.
- You cannot use a Pryv Bearer API key on `/mpp/*`; MPP routes expect the MPP 402 flow.
- You cannot rely on the MPP chat stream being byte-for-byte identical to OpenAI SSE because Pryv adds extra payment and usage events.
- You cannot get model pricing from `GET /mpp/v1/models`; it returns ids only, not price metadata.
- You cannot assume provider-specific image, audio, web-search, or long-context surcharges are itemized separately. Current billing logic only prices text tokens.
- You cannot use a non-Tempo session method for `/mpp/v1/chat/completions`. One-shot routes may expose Stripe if configured, but streaming chat depends on Tempo session support.
- You cannot top up an arbitrary existing key id via `/mpp/api/v1/keys`. That route always creates a new API key record and credits the MPP-derived account.

## Architecture

1. Clients call `https://<domain>/mpp/*`.
2. Caddy routes `/mpp/*` to the Node gateway on `MPP_GATEWAY_PORT`.
3. `mpp-gateway/src/server.mjs` handles the MPP 402 challenge flow with `mppx`.
4. After payment verification, the gateway forwards the raw request body to Flask `/internal/mpp/*`.
5. The gateway signs the internal request with `MPP_INTERNAL_SHARED_SECRET`.
6. Flask validates timestamp skew, HMAC signature, body digest, and nonce uniqueness.
7. Flask runs the same redaction, payload normalization, model routing, and token-pricing helpers used by Pryv's regular `/v1/*` API.
8. For chat, Flask emits NDJSON usage events. The gateway converts those into public SSE events and charges the Tempo channel as usage arrives.

### Internal auth headers sent by the gateway

- `X-Pryv-Mpp-Ts`
- `X-Pryv-Mpp-Nonce`
- `X-Pryv-Mpp-Body-Sha256`
- `X-Pryv-Mpp-Payer-Source`
- `X-Pryv-Mpp-Payment-Method`
- `X-Pryv-Mpp-Challenge-Id`
- optional `X-Pryv-Mpp-Payment-Reference`
- `X-Pryv-Mpp-Signature`

## Discovery and capability routes

### `GET /mpp/v1/models`

Free route. Returns the same minimal OpenAI-style model list shape as Pryv's regular `/v1/models`:

```json
{
  "object": "list",
  "data": [
    {"id": "gpt-6.2-sol", "object": "model", "created": 1677610602, "owned_by": "pryv"}
  ]
}
```

This is intentionally lightweight. It does not currently include pricing, provider names, or per-model capabilities.

### `GET /mpp/v1/chat/completions/capabilities`

Free route. Returns the request field names, aliases, supported tool types, and supported PII entity lists. This is the best discovery endpoint if you want to generate clients dynamically.

Notable details from the current payload:

- `compatibleWith` is `/v1/chat/completions`
- `tools.supported` is `["web_search"]`
- image input comes from OpenAI-style `messages[].content[]`
- PDFs are accepted through top-level `pdfs[]`
- URL grounding is accepted through top-level `urls[]`
- aliases are advertised for `skipPiiRedaction`, `noPiiRedaction`, `piiEntities`, and `piiConfig`

## Pricing

### Source of truth

Current text-token base prices come from `models.py`. The general prepaid Pryv API debit markup comes from `.env`:

- `API_PRICE_MARGIN_MULTIPLIER=1.25`

### Important billing distinction

There are two different billing paths in the current code:

1. Regular Pryv Bearer API usage under `/v1/*`
   - Uses `API_PRICE_MARGIN_MULTIPLIER`
   - Implemented in `app.py` via `_microusd_from_usd(..., margin_multiplier=margin_f)`
2. MPP direct chat usage under `/mpp/v1/chat/completions`
   - Currently uses the raw provider base rate with `margin_multiplier=1.0`
   - Implemented in `internal_mpp_chat()` in `app.py`

That means the current MPP streaming route charges base model token prices, while the prepaid API route debits a marked-up amount from stored credits.

### Current token price table

All values below are USD per 1M text tokens.

| Model | Provider | Current MPP input | Current MPP output | Prepaid API input at `1.25x` | Prepaid API output at `1.25x` |
|---|---|---:|---:|---:|---:|
| `gpt-6.3-astra` | OpenAI | 8.00 | 40.00 | 10.00 | 50.00 |
| `gpt-6.2-sol` | OpenAI | 2.00 | 10.00 | 2.50 | 12.50 |
| `gpt-6.1-terra` | OpenAI | 1.00 | 5.00 | 1.25 | 6.25 |
| `gpt-6-luna` | OpenAI | 0.10 | 0.50 | 0.125 | 0.625 |
| `claude-fable-5-2` | Anthropic | 8.00 | 40.00 | 10.00 | 50.00 |
| `claude-opus-5-5` | Anthropic | 4.00 | 20.00 | 5.00 | 25.00 |
| `claude-sonnet-5-5` | Anthropic | 2.00 | 10.00 | 2.50 | 12.50 |
| `claude-haiku-5-5` | Anthropic | 0.10 | 0.50 | 0.125 | 0.625 |
| `gemini-4-carbon` | Google | 4.00 | 20.00 | 5.00 | 25.00 |
| `gemini-4-neon` | Google | 3.00 | 15.00 | 3.75 | 18.75 |
| `gemini-4-hydrogen` | Google | 1.50 | 7.50 | 1.875 | 9.375 |
| `grok-4.7` | xAI | 2.00 | 6.00 | 2.50 | 7.50 |
| `grok-4.3` | xAI | 1.25 | 2.50 | 1.5625 | 3.125 |

Legacy callers can still send `gpt-5.4-pro`; the server rewrites it to `gpt-6.2-sol` with
`reasoning.effort = "high"` before billing and execution.

### Current fixed-price routes

- `POST /mpp/v1/pii/preview`
  - Fixed `50_000` microusd
  - Equivalent to `$0.05`
- `POST /mpp/api/v1/keys`
  - Charges whatever `usdAmount` you request
  - Credits the same amount into Pryv prepaid balance
  - `1.00 USD = 1_000_000 microusd`

### Current chat billing formula

Current MPP direct chat billing:

```text
input_microusd  = ceil((prompt_tokens     / 1_000_000) * base_input_usd_per_1m  * 1_000_000)
output_microusd = ceil((completion_tokens / 1_000_000) * base_output_usd_per_1m * 1_000_000)
total_microusd  = input_microusd + output_microusd
```

Regular Pryv prepaid API debit for the same text is:

```text
debit_microusd = ceil((tokens / 1_000_000) * base_usd_per_1m * API_PRICE_MARGIN_MULTIPLIER * 1_000_000)
```

### Pricing caveats

- Current billing prices text tokens only.
- Image, PDF, search, and other provider-specific extras are not broken out as separate line items.
- Token counting depends on provider-specific token counting or heuristics:
  - OpenAI: `tiktoken`
  - xAI: heuristic in current code path
  - Anthropic: heuristic in current code path
  - Google: heuristic in current code path

## Route-by-route behavior

### `POST /mpp/v1/pii/preview`

What it does:

- validates a chat-style payload
- runs the normal Pryv redaction and payload builder
- charges only after the preview is successfully built
- returns:
  - `preview.provider`
  - `preview.modelId`
  - `preview.cleanPrompt`
  - `preview.contentForModel`
  - `preview.normalizedTools`
  - `piiParameters`

What it does not do:

- it does not call the model provider
- it does not debit a stored Pryv prepaid balance
- it does not require `stream=true`

### `POST /mpp/api/v1/keys`

Required input:

- `usdAmount`

Also accepts the same key option fields as regular Pryv key creation:

- `name`
- `rate_limit_rpm` or `rateLimitRpm`
- `rate_limit_tpm` or `rateLimitTpm`
- `daily_spend_limit_usd` or `dailySpendLimitUsd`
- `expires_at` or `expiresAt`
- `expires_in_days` or `expiresInDays`

What it does:

- validates `usdAmount`
- enforces min and max purchase bounds using:
  - `API_CREDIT_MIN_USD` default `1.00`
  - `API_CREDIT_MAX_USD` default `1000000.00`
- converts USD to microusd
- credits the MPP-derived account
- creates and returns a fresh Pryv API key

What it returns:

```json
{
  "api_key": "pryv_...",
  "key_id": "uuid",
  "created_at": 1760000000000,
  "balanceMicrousd": 3250000
}
```

### `POST /mpp/v1/chat/completions`

Required input:

- `model`
- `messages`
- `stream=true`

Current validation behavior:

- rejects invalid JSON bodies
- rejects missing `messages`
- rejects missing `model`
- rejects missing text in the last message
- rejects `stream=false`

What it does:

- runs the same redaction and input-building pipeline as `/v1/chat/completions`
- estimates prompt tokens from the cleaned prompt
- emits an internal `input_charge` event before model output begins
- charges incremental output usage as deltas stream
- persists a direct-paid usage record at the end

## Payload and feature compatibility

The MPP chat route intentionally accepts the same extended payload surface as Pryv's regular `/v1/chat/completions` route.

### Supported top-level request fields

- `model`
- `messages`
- `stream`
- `max_tokens`
- `tools`
- `urls`
- `pdfs`
- `skipPiiRedaction`
- `skip_pii_redaction`
- `noPiiRedaction`
- `no_pii_redaction`
- `piiEntities`
- `pii_entities`
- `piiConfig`
- `pii_config`

### Supported message content forms

- plain string content
- array content with:
  - `{ "type": "text", "text": "..." }`
  - `{ "type": "image_url", "image_url": { "url": "...", "detail": "auto|low|high" } }`

### Current tool support

- `web_search`

### Current PII support

- default entity list such as `EMAIL_ADDRESS`, `PHONE_NUMBER`, `US_SSN`, `PERSON`, `ADDRESS`
- additional supported entities such as `AU_ABN`, `IN_AADHAAR`, `FI_PERSONAL_IDENTITY_CODE`

## SSE behavior on MPP chat

The public MPP chat stream is not raw OpenAI SSE. The gateway converts internal NDJSON into SSE and adds payment-specific events.

### Public SSE event types

- `message`
  - carries OpenAI-style `chat.completion.chunk` payloads
  - also carries the terminal `[DONE]`
- `pryv.usage`
  - final prompt token count
  - final completion token count
  - final microusd totals
- `payment-receipt`
  - final Tempo receipt
- `payment-need-voucher`
  - emitted when the stream needs more voucher capacity

### Internal NDJSON events generated by Flask

- `input_charge`
- `delta`
- `done`
- `error`

### Practical client implication

If you already have an OpenAI SSE parser, it is not enough on its own. You also need to handle:

- `payment-need-voucher` so the session can continue
- `payment-receipt` if you want the final settlement receipt
- `pryv.usage` if you want final cost and token counts

The repo's `mpp-gateway/scripts/session-smoke.mjs` uses `sessionManager(...).sse(...)` specifically because it understands the extra payment events.

## Getting started

### 1. Configure the gateway and app

Gateway-side env:

- `MPP_GATEWAY_PORT`
- `MPP_REALM`
- `MPP_SECRET_KEY`
- `MPP_INTERNAL_SHARED_SECRET`
- `MPP_SQLITE_PATH`
- `MPP_TEMPO_RECIPIENT`
- `MPP_TEMPO_CURRENCY`
- `MPP_TEMPO_RPC_URL`
- `MPP_TEMPO_SETTLER_PRIVATE_KEY`
- `MPP_TEMPO_SUGGESTED_DEPOSIT` or `MPP_TEMPO_SUGGESTED_DEPOSIT_MICROUSD`
- optional `MPP_STRIPE_NETWORK_ID`
- optional `STRIPE_SECRET_KEY`
- `MPP_SETTLEMENT_INTERVAL_MS`
- `MPP_BODY_LIMIT`

Enclave/app-side env:

- `MPP_INTERNAL_SHARED_SECRET`
- `MPP_INTERNAL_NONCE_TTL_MS`
- `MPP_INTERNAL_MAX_SKEW_MS`
- `MPP_DEFAULT_RPM`
- `MPP_DEFAULT_TPM`

Key operational note:

- If `MPP_TEMPO_SETTLER_PRIVATE_KEY` does not control `MPP_TEMPO_RECIPIENT`, on-chain settlement can revert.

### 2. Deploy and verify health

The current repo wiring already includes:

- `deploy.sh`
- `scripts/nitro/remote_deploy.sh`
- `scripts/nitro/secret_bundle.py`
- `deployment/nitro/caddy/pryv-nitro-proxy.caddy.tmpl`
- `deployment/nitro/systemd/pryv-mpp-gateway.service`

Basic health check:

```bash
curl -sS http://127.0.0.1:${MPP_GATEWAY_PORT:-3001}/health
```

Expected shape:

```json
{
  "ok": true,
  "gateway": "mpp",
  "configured": true,
  "settlementConfigured": true
}
```

### 3. Discover the public surface

Free discovery calls:

```bash
curl -sS https://<domain>/mpp/v1/models
curl -sS https://<domain>/mpp/v1/chat/completions/capabilities
```

### 4. Test a real streaming chat session

The repo already includes a working smoke script:

```bash
cd mpp-gateway
MPP_SMOKE_URL="https://<domain>/mpp/v1/chat/completions" \
MPP_TEMPO_RPC_URL="<rpc-url>" \
MPP_SMOKE_PRIVATE_KEY="<payer-private-key>" \
MPP_SMOKE_PII_ENTITIES="EMAIL_ADDRESS,US_SSN" \
MPP_SMOKE_SKIP_PII_REDACTION='{"image":true}' \
MPP_SMOKE_PII_CONFIG='{"pdf":{"maxPages":2}}' \
node scripts/session-smoke.mjs
```

What the smoke script does:

- opens a Tempo session
- sends a streaming MPP chat request
- prints message chunks
- records receipts
- closes the channel cleanly
- accepts `MPP_SMOKE_PII_ENTITIES`, `MPP_SMOKE_SKIP_PII_REDACTION`, and `MPP_SMOKE_PII_CONFIG` so you can test granular MPP redaction without editing the script

### 5. Integrate chat in your own Node client

Minimal pattern, based on the repo smoke script:

```js
import { createClient, http } from 'viem'
import { privateKeyToAccount } from 'viem/accounts'
import { sessionManager } from 'mppx/tempo/client'

const client = createClient({ transport: http(process.env.MPP_TEMPO_RPC_URL) })
const account = privateKeyToAccount(process.env.MPP_SMOKE_PRIVATE_KEY)

const session = sessionManager({
  account,
  getClient: () => client,
  maxDeposit: '0.01',
})

const stream = await session.sse('https://<domain>/mpp/v1/chat/completions', {
  method: 'POST',
  headers: { 'content-type': 'application/json' },
  body: JSON.stringify({
    model: 'gpt-6.2-sol',
    messages: [{ role: 'user', content: 'Reply with OK.' }],
    stream: true,
    piiEntities: ['EMAIL_ADDRESS', 'US_SSN'],
    skipPiiRedaction: { image: true },
    piiConfig: { pdf: { maxPages: 2 } },
  }),
})

for await (const chunk of stream) {
  console.log(chunk)
}

await session.close()
```

MPP chat accepts the same redaction controls as the regular Pryv chat surface:

- `piiEntities` / `pii_entities` selects exactly which entity types are redacted
- `skipPiiRedaction` / `skip_pii_redaction` supports full or per-modality bypass
- `piiConfig` / `pii_config` tunes PDF/image/preview behavior

If you omit `piiEntities`, the server falls back to its default entity list.

### 6. Use one-shot paid routes

For one-shot routes such as preview and key purchase, use an MPP-capable client that handles 402 payment challenges and retries the request with a payment credential.

Relevant routes:

- `POST /mpp/v1/pii/preview`
- `POST /mpp/api/v1/keys`

Typical request bodies:

Preview:

```json
{
  "model": "gpt-6.2-sol",
  "messages": [
    {"role": "user", "content": "Email me at test@example.com"}
  ],
  "piiEntities": ["EMAIL_ADDRESS"]
}
```

API key purchase:

```json
{
  "usdAmount": 5,
  "name": "MPP Key",
  "rateLimitRpm": 120,
  "rateLimitTpm": 200000,
  "dailySpendLimitUsd": 20
}
```

### 7. Use the returned Pryv API key for regular `/v1/*` calls

`POST /mpp/api/v1/keys` is the bridge from MPP into the standard Pryv API.

After purchase, you can call:

- `GET /v1/models`
- `POST /v1/chat/completions`
- `POST /v1/pii/preview`
- `POST /v1/pii/redact`

with:

```http
Authorization: Bearer pryv_...
```

## How MPP differs from calling Pryv's regular Bearer API

- Regular Pryv `/v1/*` requires a Pryv API key. MPP `/mpp/*` uses the MPP 402 flow.
- Regular Pryv `/v1/chat/completions` supports streaming and non-streaming. MPP chat currently supports streaming only.
- Regular Pryv prepaid API usage debits stored credits with the configured markup multiplier. MPP direct chat currently charges base provider token rates.
- Regular Pryv SSE is OpenAI-style. MPP chat adds payment-specific SSE events.
- Both routes share the same redaction and payload normalization pipeline.

## Rate limiting

MPP internal usage checks currently default to:

- `MPP_DEFAULT_RPM` default `60`
- `MPP_DEFAULT_TPM` default `100000`

When exceeded, Pryv returns:

- HTTP `429`
- `Retry-After`
- standard rate-limit headers:
  - `X-RateLimit-Limit-RPM`
  - `X-RateLimit-Remaining-RPM`
  - `X-RateLimit-Reset-RPM`
  - `X-RateLimit-Limit-TPM`
  - `X-RateLimit-Remaining-TPM`
  - `X-RateLimit-Reset-TPM`

## Error behavior to expect

### Public gateway errors

- `400 invalid_params`
  - invalid JSON
  - missing `model`
  - missing `messages`
  - `stream=true` missing for chat
- `402`
  - no valid payment credential yet
  - insufficient voucher capacity during the challenge flow
- `503 mpp_not_configured`
  - gateway base config missing

### Internal auth errors

- `401 Missing MPP auth headers`
- `401 Invalid MPP timestamp`
- `401 Stale MPP timestamp`
- `401 MPP body digest mismatch`
- `401 Invalid MPP signature`
- `401 Replayed MPP nonce`

### Upstream application errors

- `400 invalid_model`
- `400 invalid_params`
- `429 rate_limit_exceeded`
- `500 internal_error`
- `500 billing_error`

## Gateway-side accounting and settlement

The gateway persists state in SQLite:

- `channels`
  - accepted cumulative voucher amount
  - spend
  - deposit
  - units
  - settlement state
- `sessions`
  - route
  - challenge id
  - channel id
  - payer source
  - status
- `settlements`
  - on-chain settlement attempts and errors
- `usage_events`
  - route-level paid usage audit trail

A background loop runs every `MPP_SETTLEMENT_INTERVAL_MS` and calls `tempo.settle(...)` for dirty channels when settlement is configured.

## Tests and tools

Implemented coverage in the repo today:

- `tests/test_mpp_internal_routes.py`
  - missing HMAC headers are rejected
  - nonce replay is rejected
  - `issue-key` seeds balance and returns a key
  - preview logs direct paid usage without prepaid debit
  - chat streams NDJSON usage events
  - chat accepts the same extended option surface as `/v1/chat/completions`
  - text redaction can be applied or skipped based on payload flags
- `tests/test_nitro_secret_bundle.py`
  - MPP env vars are preserved in the Nitro secret bundle flow
- `mpp-gateway/scripts/session-smoke.mjs`
  - simple client-side Tempo session smoke test for `/mpp/v1/chat/completions`

## File map

Core implementation files:

- `mpp-gateway/src/server.mjs`
- `app.py`
- `models.py`
- `ai_functions.py`
- `tests/test_mpp_internal_routes.py`
- `deploy.sh`
- `scripts/nitro/remote_deploy.sh`
- `scripts/nitro/secret_bundle.py`
- `deployment/nitro/caddy/pryv-nitro-proxy.caddy.tmpl`
- `deployment/nitro/systemd/pryv-mpp-gateway.service`
- `mpp-gateway/scripts/session-smoke.mjs`

## Current gaps and caveats

- `GET /mpp/v1/models` does not include pricing metadata today.
- MPP chat is streaming-only today.
- The current MPP chat billing path uses base token prices, while the prepaid API path uses the env-configured margin multiplier.
- One-shot charge routes can expose Stripe if Stripe network settings are configured, but streaming chat depends on Tempo session support.
- Settlement can fail if `MPP_TEMPO_SETTLER_PRIVATE_KEY` does not control `MPP_TEMPO_RECIPIENT`.
