# Public API (Prepaid Credits + API Keys)

This document describes the **new public developer API** added to this repo. It is **separate from** the existing UI/internal endpoints (`/prompt`, `/pii/preview`, etc.).

## What’s new
- **OpenAI-compatible surface** (API-key authenticated):
  - `GET /v1/models`
  - `GET /v1/models/{id}`
  - `POST /v1/chat/completions` (JSON + SSE streaming)
  - `POST /v1/pii/preview` (paid preview)
- **Wallet-auth key management + billing** (anti-replay signatures):
  - `POST /api/v1/keys` (create key; returns key once)
  - `GET /api/v1/keys` (list keys)
  - `DELETE /api/v1/keys/{key_id}` (revoke key)
  - `GET /api/v1/billing/credit-packs` (list credit packs)
  - `POST /api/v1/billing/checkout` (create Stripe checkout session for credits)
  - `GET /api/v1/billing/success` (checkout success page)
  - `GET /api/v1/billing/cancel` (checkout cancel page)
  - `GET /api/v1/billing/balance` (balance in microusd)
  - `GET /api/v1/billing/ledger` (ledger entries)
  - `POST /api/v1/dev/seed-key` (debug-only helper)
  - `POST /api/v1/dev/credit` (debug-only helper)

## Separation: internal vs public
- **Internal/UI API** (existing): `/prompt`, `/pii/preview`, subscription entitlement, spend caps, NDJSON streaming.
- **Public API** (new): `/v1/*` and `/api/v1/*`, gated by API keys + prepaid credits.

Operationally, you should expose `/v1/*` and `/api/v1/*` on a **separate hostname** at the edge (recommended), but the backend supports running both on one host.

## Authentication

### API-key auth (public `/v1/*`)
Send:
`Authorization: Bearer <api_key>`

Keys are created via `POST /api/v1/keys` and are **only returned once**.

### Wallet auth (key mgmt + billing `/api/v1/*`)
These endpoints require:
- `walletAddress`
- `message`
- `signature`

The message must include **anti-replay fields**:
- `action=<action>`
- `nonce=<uuid>`
- `ts=<iso8601>`
- (optional) `keyId=<key_id>` for revoke

Example template:

`Pryv API key mgmt | action=create | keyId= | nonce=<uuid> | ts=<iso8601>`

## Prepaid credits model
- Accounts hold a **balance in microusd** (1e-6 USD).
- Every public API request can debit the balance.
- If balance is insufficient, the API responds with **402** and `code=insufficient_credits`.

### Preview billing
`POST /v1/pii/preview` is billed at a **fixed $0.05** per call:
- `$0.05` = `50_000 microusd`

## Pricing: how it’s computed “under the hood”

### Source of truth: `models.py`
Each model in `models.py` has:
- `input_price`: USD per **1M input tokens**
- `output_price`: USD per **1M output tokens**

### Cost computation: `calculate_price_for_text(...)`
The server estimates token counts using the existing pricing helper:
- `calculate_price_for_text(text, "input"|"output", model_id)`

This returns the **provider-cost USD** for that text (based on `models.py` pricing).

### Customer charge = provider cost × margin
For `/v1/chat/completions`, the server charges:
- `customer_cost = provider_cost * margin_multiplier`
- Default `margin_multiplier = 1.25` (25% margin)
- Configurable via env: `API_PRICE_MARGIN_MULTIPLIER` (default `"1.25"`)

Charges are converted to microusd and rounded up.

### Important note on multimodal/PDF costs
The current pricing uses `calculate_price_for_text(...)`, which is **text-based**.
If you send images/PDFs, upstream providers may charge more than this estimator captures. The system still works (it will debit based on what we can measure today), but you may want to extend metering later to include provider-returned token usage / multimodal metering for perfect accuracy.

## Stripe credit packs
Credit packs are configured via:
- `API_CREDIT_PACKS_JSON` (recommended), e.g.:
  - `[{"id":"pack_10","stripe_price_id":"price_...","credit_microusd":10000000}]`

or via individual env vars:
- `API_CREDIT_PRICE_ID_10`
- `API_CREDIT_PRICE_ID_50`
- `API_CREDIT_PRICE_ID_200`

### Arbitrary amounts (Option B)
`POST /api/v1/billing/checkout` also supports user-entered amounts:
- `usdAmount` (or `amountUsd` / `amount_usd`)

Server enforces a min/max:
- `API_CREDIT_MIN_USD` (default `1.00`)
- `API_CREDIT_MAX_USD` (default `1000000.00`)

Credits are minted as microusd derived from charged cents:
- `credit_microusd = unit_amount_cents * 10_000`

The flow:
1) Client calls `POST /api/v1/billing/checkout` (wallet-auth) with `packId`
2) Server returns Stripe Checkout `url`
3) Stripe webhook `checkout.session.completed` credits the account when `metadata.kind=api_credits`

## Quickstart (curl)

### 1) Create an API key
You must sign a strict anti-replay message with the user wallet.

### 2) Buy credits
Call:
- `POST /api/v1/billing/checkout` with `packId` or `usdAmount`

### 3) Call chat completions
Non-stream:
- `POST /v1/chat/completions` with Bearer auth

Streaming:
- `POST /v1/chat/completions` with `stream=true` returns SSE (`text/event-stream`)

## Request extensions (supported)

### `/v1/chat/completions`
In addition to standard OpenAI fields (`model`, `messages`, `stream`, `max_tokens`), the server accepts:
- `tools`: `[{ "type": "web_search" }]` or `["web_search"]`
- `urls`: string[] (Gemini URL context)
- `pdfs`: `[{ base64, fileName? }]` (or `base_64`)
- `piiEntities`: string[] (restrict which entities are redacted)
- `skipPiiRedaction`: boolean or `{ text?: boolean, pdf?: boolean, image?: boolean }`
- `noPiiRedaction`: legacy boolean (skip text redaction)
- `piiConfig`: `{ preview?: { includeRedactedMedia?: boolean }, image?: { scoreThreshold?: number } }`

### `/v1/pii/preview`
Accepts the same fields as `/v1/chat/completions` (model + messages required), and returns:
- `preview.provider`, `preview.modelId`, `preview.cleanPrompt`
- `preview.contentForModel` (redacted prompt for provider)
- `preview.normalizedTools`

## Billing endpoint details
- `GET /api/v1/billing/credit-packs` does **not** require wallet auth and only returns `id` + `creditMicrousd`.
- `POST /api/v1/billing/checkout` accepts `packId` or `usdAmount` (with optional `successRedirect` / `cancelRedirect`).
- `GET /api/v1/billing/ledger` accepts optional `yearMonth=YYYY-MM` (defaults to current month).

## Files added/changed
- `api_key_functions.py`: API key generation + lookup hash (peppered SHA-256) + optional bcrypt.
- `api_auth.py`: Bearer auth decorator `require_api_key`.
- `wallet_auth.py`: anti-replay wallet auth verifier (nonce + timestamp).
- `rate_limiter.py`: per-key RPM/TPM sliding-window limiter.
- `pinata.py`: new account/ledger/key storage helpers + Pinata groups for public API.
- `data_structures.py`: new TypedDicts for accounts/ledger/api keys.
- `app.py`: new `/v1/*` and `/api/v1/*` routes + Stripe webhook crediting.
