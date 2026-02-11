# Frontend Integration Guide — Pryv API Platform (Public API Keys + Credits)

> **Audience**: Frontend engineers new to this codebase integrating the **API Platform** (developer-facing keys + credits + docs) on top of the existing Pryv TEE backend.
>
> **Canonical scope**: the **public developer API** (`/v1/*` and `/api/v1/*`) plus the UI needed to manage keys + prepaid credits + usage.

## Where should this live? (`platform.pryv.ai` vs `pryv.ai/api`)

**Recommendation**: build the API Platform UI as a **separate site** (e.g. `platform.pryv.ai`) and expose the public API on a **separate API hostname** (e.g. `api.pryv.ai`).

You *can* build it at `pryv.ai/api`, but a dedicated subdomain is usually the better long-term choice.

### Why a separate platform site is better
- **Security isolation**
  - You can enforce different cookies, CSP, and security headers than the marketing site.
  - You avoid accidental coupling to `pryv.ai` auth/session assumptions.
- **Clearer CORS & API policy**
  - The public API (`api.pryv.ai`) can be server-to-server by default (no browser CORS), while the dashboard (`platform.pryv.ai`) is the only browser origin you intentionally allow for `/api/v1/*`.
- **Operational separation**
  - Deploy platform UI independently of marketing site.
  - Apply WAF/rate limits separately for `api.*` vs `platform.*`.
- **Product clarity**
  - Users learn: “Platform for keys/billing; API hostname for requests.”

### Suggested topology (production)
- **API Platform dashboard (frontend)**: `https://platform.pryv.ai`
- **Public developer API (backend)**: `https://api.pryv.ai`
  - Public endpoints: `/v1/*` (Bearer API keys)
  - Wallet-auth management: `/api/v1/*` (wallet signature)
- **Existing consumer app**: `https://pryv.ai` (or `https://pryv.xyz`) continues to use `/prompt` etc.

### If you must use `pryv.ai/api`
It can work, but keep the *API itself* on a separate host if possible:
- `https://pryv.ai/api` → dashboard UI
- `https://api.pryv.ai` → API endpoints

---

## Existing docs (reuse + suggested edits)

These already exist and are useful references (but this doc is designed to be readable without repo access):

- **Public API overview (keys + credits)**: [`docs/PUBLIC_API_README.md`](PUBLIC_API_README.md)
- **Internal UI API guide (`/prompt`)**: [`docs/api/FRONTEND_API_GUIDE.md`](api/FRONTEND_API_GUIDE.md)
- **PII controls guide (internal `/prompt`)**: [`docs/FRONTEND_PII_REDACTION_INTEGRATION.md`](FRONTEND_PII_REDACTION_INTEGRATION.md)
- **Stripe subscription billing frontend** (existing app billing, not credits): [`docs/STRIPE_BILLING_FRONTEND.md`](STRIPE_BILLING_FRONTEND.md)
- **Full backend API reference**: [`docs/PRYV_TEE_API.md`](PRYV_TEE_API.md)

If you’re building a single “API Platform” settings area in the frontend, this doc is the canonical UX+contract guide.

---

## Overview

### Personas
- **Developer**
  - Primary jobs: create/label/rotate/revoke keys; purchase credits; view usage; copy key; run quickstarts.
- **Admin (support/operator)**
  - Primary jobs: view account state; assist with failed payments; revoke compromised keys; monitor abuse/rate limits.

### Primary jobs-to-be-done
- **Get started**
  - Purchase credits → create API key → call `/v1/chat/completions` → ship.
- **Operate safely**
  - Rotate key; restrict usage; respond to “insufficient credits”; handle rate limit.
- **Understand spend**
  - See remaining credits; view usage and debits; correlate request IDs with logs.

### Environments
- **Sandbox**
  - Uses Stripe test mode, separate webhook secret, and a sandbox base URL (recommended).
- **Production**
  - Uses live Stripe, production base URL (recommended separate hostname).

Recommended frontend configuration:
- `API_BASE_URL` (e.g. `https://api.pryv.xyz`)
- `WEB_APP_BASE_URL` (existing UI host)

### Auth model
- **Public API calls** (`/v1/*`): `Authorization: Bearer <api_key>`
  - Key is shown **once** at creation; store securely.
- **Key mgmt + billing** (`/api/v1/*`): wallet signature + anti-replay message:
  - Required fields: `walletAddress`, `message`, `signature`
  - Message must include: `action`, `nonce`, `ts` (and `keyId` for revoke).

**Important**: the frontend must never “assert” entitlement. The backend is the source of truth:
- It verifies Stripe webhooks and updates credit balances.
- It enforces balance debits and returns `402 insufficient_credits`.

### Key concepts and data formats (self-contained)
- **User/account identity**: `userId` is typically the salted hash of a wallet address (string).
- **Credits unit**: backend stores balance in `microusd` (1e-6 USD).
  - `$10.00` = `10_000_000` microusd
- **Preview cost**: `/v1/pii/preview` charges `$0.05` = `50_000` microusd per call.
- **Pricing**: debits for `/v1/chat/completions` are calculated from model prices (USD per 1M tokens) with a margin multiplier (default 1.25).

### Model availability (dynamic)
- **Always call `GET /v1/models`** and treat it as the source of truth.
- Providers can return **`429`** even when your key is valid (for example Gemini provider rate limits).
- UI should surface a clear “provider rate limit” message and allow retry with backoff.

Current model catalog example:
- `gpt-5.1`
- `gpt-5.2`
- `grok-4-1-fast-reasoning`
- `claude-sonnet-4-5`
- `claude-opus-4-5`
- `claude-opus-4-6`
- `gemini-3-pro-preview`

---

## Base URLs and configuration (frontend)

Recommended frontend env variables:

- `NEXT_PUBLIC_PLATFORM_URL` (dashboard origin), e.g. `https://platform.pryv.ai`
- `NEXT_PUBLIC_API_BASE_URL` (API origin), e.g. `https://api.pryv.ai`

In dev you can point at local Flask:
- `NEXT_PUBLIC_API_BASE_URL=http://127.0.0.1:5001`

**Production:** All client-side URLs (API base, analytics/ingest, etc.) must be HTTPS. Never use `http://127.0.0.1` or `http://localhost` in production; CSP (`connect-src`) will block them and cause console errors.

---

## TypeScript foundations (shared client helpers)

### Fetch helper (typed + consistent errors)

```typescript
export type ApiError = {
  error: { message: string; type?: string; code?: string; details?: unknown }
}

export async function fetchJson<T>(
  baseUrl: string,
  path: string,
  init?: RequestInit
): Promise<T> {
  const res = await fetch(`${baseUrl}${path}`, {
    ...init,
    headers: {
      'Content-Type': 'application/json',
      ...(init?.headers || {})
    }
  })

  const text = await res.text()
  const body = text ? (JSON.parse(text) as unknown) : null

  if (!res.ok) {
    const apiErr = body as ApiError | null
    const msg = apiErr?.error?.message || `Request failed: ${res.status}`
    const err = new Error(msg)
    ;(err as any).status = res.status
    ;(err as any).code = apiErr?.error?.code
    ;(err as any).details = apiErr?.error?.details
    throw err
  }

  return body as T
}
```

### Wallet signing helper (ethers v6 example)

```typescript
import { BrowserProvider } from 'ethers'

export async function signWalletMessage(message: string) {
  const provider = new BrowserProvider((window as any).ethereum)
  const signer = await provider.getSigner()
  const walletAddress = await signer.getAddress()
  const signature = await signer.signMessage(message)
  return { walletAddress, signature }
}

export function buildWalletAuthMessage(params: {
  action: 'create' | 'list' | 'revoke' | 'checkout' | 'balance' | 'ledger'
  keyId?: string
}) {
  const nonce = crypto.randomUUID()
  const ts = new Date().toISOString()
  const keyId = params.keyId ?? ''
  return `Pryv API key mgmt | action=${params.action} | keyId=${keyId} | nonce=${nonce} | ts=${ts}`
}
```

---

## API contracts (payload examples)

### Public API: list models

Request:

```http
GET /v1/models
Authorization: Bearer pryv_...
```

Response:

```json
{ "object": "list", "data": [{ "id": "gpt-5.2", "object": "model", "owned_by": "pryv" }] }
```

### Public API: chat completions (non-stream)

Request:

```http
POST /v1/chat/completions
Authorization: Bearer pryv_...
Content-Type: application/json
```

Body:

```json
{
  "model": "gpt-5.2",
  "messages": [{ "role": "user", "content": "Hello!" }],
  "stream": false
}
```

Response:

```json
{
  "id": "chatcmpl-...",
  "object": "chat.completion",
  "model": "gpt-5.2",
  "choices": [{ "message": { "role": "assistant", "content": "Hi!" }, "finish_reason": "stop" }]
}
```

### Public API: chat completions (streaming SSE)

Body:

```json
{
  "model": "gpt-5.2",
  "messages": [{ "role": "user", "content": "Stream a short answer." }],
  "stream": true
}
```

Response is SSE (`text/event-stream`) with chunks:
- `data: {...}\n\n`
- ends with `data: [DONE]\n\n`

---

## End-to-end API reference (public + management)

This section is the canonical reference for `/v1/*` (public, API key) and `/api/v1/*` (wallet-auth management + billing). It includes parameters, example responses, and potential error responses.

### Conventions
- **Base URL**: `https://api.pryv.ai` (recommended); swap with your env `NEXT_PUBLIC_API_BASE_URL`
- **Timestamps**: epoch milliseconds (`created_at`, `last_used_at`, `timestamp_ms`)
- **Credits**: `microusd` (1e-6 USD), so `$10.00 = 10_000_000`
- **Content types**: JSON endpoints require `Content-Type: application/json`
- **Rate limit headers** (public API): `X-RateLimit-*` + `Retry-After` on `429`

### Authentication and error envelopes

#### Public API (`/v1/*`) auth + errors
- Auth: `Authorization: Bearer <api_key>`
- Error envelope (OpenAI-style):

```json
{
  "error": {
    "message": "Missing or invalid API key",
    "type": "authentication_error",
    "code": "invalid_api_key",
    "details": { "optional": "context" }
  }
}
```

Common error codes:
- `missing_api_key`, `invalid_api_key`, `inactive_api_key`
- `invalid_model`, `invalid_params`
- `insufficient_credits`
- `rate_limit_exceeded_rpm`, `rate_limit_exceeded_tpm`
- `rate_limit` (provider limit, for example Gemini)
- `internal_error`, `billing_error`

#### Wallet-auth (`/api/v1/*`) auth + errors
- Required fields: `walletAddress`, `message`, `signature`
- Message must include `action`, `nonce`, `ts` (and `keyId` for revoke)
- Error formats are not fully normalized; expect either:
  - `{"error": {"message": "...", "code": "..."}}` (wallet-auth failures), or
  - `{"error": "..."}` (validation/Stripe errors)

Wallet-auth error codes (403):
- `ACTION_MISMATCH`, `KEY_ID_MISMATCH`, `MISSING_NONCE_OR_TS`, `INVALID_TS`
- `TS_EXPIRED`, `NONCE_REPLAY`, `SIGNATURE_INVALID`, `SIGNATURE_VERIFY_ERROR`

Missing wallet fields (401):
- `{"error": {"message": "Missing wallet auth fields", "code": "missing_wallet_auth"}}`

### Public API (Bearer)

#### GET /v1/models
Lists available models.

Response:
```json
{
  "object": "list",
  "data": [
    { "id": "gpt-5.2", "object": "model", "created": 1677610602, "owned_by": "pryv" }
  ]
}
```

Errors:
- `401` auth errors (`missing_api_key`, `invalid_api_key`, `inactive_api_key`)
- `429` rate limit (`rate_limit_exceeded_rpm` or `rate_limit_exceeded_tpm`)
- `429` provider rate limit (`rate_limit`)

#### GET /v1/models/{model_id}
Path params:
- `model_id` (string)

Response:
```json
{ "id": "gpt-5.2", "object": "model", "created": 1677610602, "owned_by": "pryv" }
```

Errors:
- `404` `invalid_model` (unknown model id)
- `401` auth errors
- `429` rate limit

#### POST /v1/chat/completions
OpenAI-compatible chat completions with PII controls and prepaid billing.

Body parameters:
| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `model` | string | yes | Model id from `GET /v1/models` |
| `messages` | array | yes | OpenAI-style messages; last message must include text |
| `stream` | boolean | no | When true, returns SSE stream |
| `max_tokens` | number | no | Used for rate-limit estimation |
| `tools` | array | no | OpenAI-style tool definitions |
| `urls` | array | no | URL list to fetch and include |
| `pdfs` | array | no | PDFs as `{ base64, file_name }` |
| `piiEntities` | array | no | List of PII entity strings |
| `piiConfig` | object | no | PII config for image/pdf thresholds |
| `skip_pii_redaction` | bool/object | no | `true` or `{ text, image, pdf }` |

Notes:
- `messages[].content` can be a string or array of parts (`{ type: "text", text: "..." }`, `{ type: "image_url", image_url: { url, detail } }`).
- Aliases accepted: `pii_entities`, `pii_config`, `skipPiiRedaction`, `no_pii_redaction`, `noPiiRedaction`.
- Optional header `X-Request-Id` is echoed into ledger entries for correlation.

Non-stream response:
```json
{
  "id": "chatcmpl-1234",
  "object": "chat.completion",
  "created": 1713380000,
  "model": "gpt-5.2",
  "choices": [
    {
      "index": 0,
      "message": { "role": "assistant", "content": "Hi!" },
      "finish_reason": "stop"
    }
  ],
  "usage": { "prompt_tokens": null, "completion_tokens": null, "total_tokens": null }
}
```

Streaming response (SSE):
```
data: {"id":"chatcmpl-1234","object":"chat.completion.chunk","created":1713380000,"model":"gpt-5.2","choices":[{"index":0,"delta":{"role":"assistant"},"finish_reason":null}]}

data: {"id":"chatcmpl-1234","object":"chat.completion.chunk","created":1713380000,"model":"gpt-5.2","choices":[{"index":0,"delta":{"content":"Hello "},"finish_reason":null}]}

data: {"id":"chatcmpl-1234","object":"chat.completion.chunk","created":1713380000,"model":"gpt-5.2","choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}

data: [DONE]
```

Errors:
- `400` `invalid_model`, `invalid_params`
- `401` auth errors
- `402` `insufficient_credits`
- `429` rate limit (`rate_limit_exceeded_rpm`, `rate_limit_exceeded_tpm`)
- `429` provider limit (`rate_limit`, for example Gemini)
- `500` `billing_error` or `internal_error`

Example error:
```json
{
  "error": {
    "message": "Insufficient credits",
    "type": "billing_error",
    "code": "insufficient_credits"
  }
}
```

#### POST /v1/pii/preview
Returns a redaction preview and charges a fixed fee ($0.05 = 50_000 microusd).

Body parameters: same as `/v1/chat/completions` (no `stream`).

Response:
```json
{
  "preview": {
    "provider": "openai",
    "modelId": "gpt-5.2",
    "cleanPrompt": "Hello [EMAIL_ADDRESS_1]",
    "contentForModel": "Hello <REDACTED_EMAIL>",
    "normalizedTools": []
  },
  "piiParameters": { "[EMAIL_ADDRESS_1]": "hello@example.com" }
}
```

Errors:
- `400` `invalid_model`, `invalid_params`, and PII build errors like `MODEL_NOT_VISION_CAPABLE`, `TOO_MANY_PDFS`, `PDF_TOO_LARGE`
- `401` auth errors
- `402` `insufficient_credits`
- `429` rate limit
- `429` provider limit (`rate_limit`)
- `500` `billing_error`

### Management + Billing API (Wallet auth)

Wallet auth message template:
```
Pryv API key mgmt | action=create | keyId= | nonce=<uuid> | ts=<iso8601>
```

Wallet-auth fields can be passed via query params (GET) or JSON body (POST/DELETE).

#### GET /api/v1/keys
Query parameters:
| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `walletAddress` | string | yes | Wallet address (0x...) |
| `message` | string | yes | Signed message (action=list) |
| `signature` | string | yes | Wallet signature |

Response:
```json
{
  "keys": [
    {
      "key_id": "key_123",
      "name": "Prod key",
      "created_at": 1713380000000,
      "last_used_at": 1713381000000,
      "rate_limit_rpm": 60,
      "rate_limit_tpm": 100000,
      "daily_spend_limit_usd": null,
      "is_active": true,
      "metadata": {}
    }
  ]
}
```

Errors:
- `401` missing wallet auth
- `403` invalid wallet auth (see codes above)

#### POST /api/v1/keys
Body parameters:
| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `walletAddress` | string | yes | Wallet address |
| `message` | string | yes | Signed message (action=create) |
| `signature` | string | yes | Wallet signature |
| `name` | string | yes | Key label |
| `rate_limit_rpm` | number | no | Default 60 |
| `rate_limit_tpm` | number | no | Default 100000 |
| `daily_spend_limit_usd` | number | no | Optional limit |

Also accepted: `rateLimitRpm`, `rateLimitTpm`, `dailySpendLimitUsd`.

Response:
```json
{ "api_key": "pryv_...", "key_id": "key_123", "created_at": 1713380000000 }
```

Errors:
- `400` `name is required`, `Invalid rate limits`
- `401` missing wallet auth
- `403` invalid wallet auth

#### DELETE /api/v1/keys/{key_id}
Body parameters: wallet auth fields (action=revoke, keyId=<key_id>).

Response:
```json
{ "success": true }
```

Notes:
- If the key does not exist, `success` may be `false`.

Errors:
- `401` missing wallet auth
- `403` invalid wallet auth

#### GET /api/v1/billing/credit-packs
Lists configured credit packs (no auth required).

Response:
```json
{
  "packs": [
    { "id": "pack_10", "creditMicrousd": 10000000 },
    { "id": "pack_50", "creditMicrousd": 50000000 }
  ]
}
```

#### POST /api/v1/billing/checkout
Creates a Stripe Checkout session for credits.

Body parameters:
| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `walletAddress` | string | yes | Wallet address |
| `message` | string | yes | Signed message (action=checkout) |
| `signature` | string | yes | Wallet signature |
| `usdAmount` | number | no | Arbitrary amount (preferred) |
| `packId` | string | no | Pack id (legacy) |
| `successRedirect` | string | no | Custom success URL |
| `cancelRedirect` | string | no | Custom cancel URL |

Aliases accepted: `amountUsd`, `amount_usd`, `pack_id`.

Response:
```json
{ "sessionId": "cs_test_...", "url": "https://checkout.stripe.com/..." }
```

Errors:
- `400` `usdAmount must be a number`
- `400` `usdAmount out of range` + `{ "minUsd": 1, "maxUsd": 1000000 }`
- `400` `usdAmount too small`
- `400` `usdAmount or packId is required`
- `400` `Unknown packId or missing Stripe price id`
- `400` `Invalid successRedirect URL` / `Invalid cancelRedirect URL`
- `400` `Failed to create checkout session`
- `401` missing wallet auth
- `403` invalid wallet auth

#### GET /api/v1/billing/balance
Query parameters: wallet auth fields (action=balance).

Response:
```json
{ "balanceMicrousd": 12500000 }
```

Errors:
- `401` missing wallet auth
- `403` invalid wallet auth

#### GET /api/v1/billing/ledger
Query parameters:
| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `walletAddress` | string | yes | Wallet address |
| `message` | string | yes | Signed message (action=ledger) |
| `signature` | string | yes | Wallet signature |
| `yearMonth` | string | no | `YYYY-MM` (defaults to current UTC month) |

Response:
```json
{
  "yearMonth": "2025-03",
  "entries": [
    {
      "id": "led_123",
      "user_id": "user_abc",
      "type": "debit",
      "reason": "usage",
      "amount_microusd": 250000,
      "balance_after_microusd": 9750000,
      "timestamp_ms": 1713381000000,
      "request_id": "req_123",
      "key_id": "key_123",
      "model_id": "gpt-5.2"
    }
  ]
}
```

Errors:
- `401` missing wallet auth
- `403` invalid wallet auth

#### GET /api/v1/billing/success and /api/v1/billing/cancel
Browser-only redirect pages for Stripe Checkout.

## Feature: API Keys

---

## Information architecture (recommended nav)

### Top-level nav (suggested)
- **Docs**
- **API Keys**
- **Usage**
- **Billing**
- **Settings**

### Settings structure (suggested)
- **API Platform**
  - **API Keys**
  - **Billing & Credits**
  - **Usage**
  - **Webhooks** (future; optional)
  - **Security**

### Roles/permissions assumptions
Current backend behavior is effectively **single-owner**:
- No org/team roles are implemented.
- The wallet that signs management requests is treated as the owner for that account.

Frontend should still be role-ready:
- Assume “Developer” can manage their own keys and billing.
- Reserve “Admin” UI for internal operators (feature-flagged) until backend supports it explicitly.

---

## Feature guides

Each feature guide includes:
- **UI flow** (bullet diagram)
- **API contract**
- **States** (loading/success/error/empty)

---

## Feature: API Keys

### UI: Keys list
Show:
- Key name/label
- Created date
- Last used
- Rate limits (RPM/TPM)
- Status (Active/Revoked)
- Actions: Copy (disabled after creation), Rotate, Revoke

#### UI flow (bullet diagram)
- **User opens** “API Keys”
  - → frontend wallet-signs `action=list`
  - → `GET /api/v1/keys?...`
  - ← list of keys (no secret shown)
  - → render table

#### API contract
- `GET /api/v1/keys?walletAddress=...&message=...&signature=...`
- Response: `{ keys: ApiKeySummary[] }` (no `api_key` field)

#### TypeScript example (list keys)

```typescript
export type ApiKeySummary = {
  key_id: string
  name: string
  created_at: number
  last_used_at: number | null
  rate_limit_rpm: number
  rate_limit_tpm: number
  daily_spend_limit_usd: number | null
  is_active: boolean
  metadata: Record<string, unknown>
}

export async function listApiKeys(apiBaseUrl: string) {
  const message = buildWalletAuthMessage({ action: 'list' })
  const { walletAddress, signature } = await signWalletMessage(message)
  const qs = new URLSearchParams({
    walletAddress,
    message,
    signature
  })
  return fetchJson<{ keys: ApiKeySummary[] }>(apiBaseUrl, `/api/v1/keys?${qs.toString()}`)
}
```

#### States
- **Empty**: “No keys yet. Create your first key.”
- **Loading**: skeleton table
- **Error**:
  - `401/403`: show “Wallet signature required/invalid”
  - network failures: retry

---

### UI: Create key
Create modal should include:
- Key name/label (required)
- Optional rate limits (advanced)
- Security warning: “This key is shown once. Copy and store it now.”

#### UI flow (bullet diagram)
- User clicks **Create API Key**
  - → generate `nonce` + `ts`
  - → wallet signs `action=create`
  - → `POST /api/v1/keys`
  - ← `{ api_key, key_id, created_at }`
  - → show **one-time** key view
  - → require user to click “I saved it” before closing

#### API contract
- `POST /api/v1/keys`
- Body:
  - `walletAddress`, `message`, `signature`
  - `name`
  - optional: `rate_limit_rpm`, `rate_limit_tpm`, `daily_spend_limit_usd` (future best-effort)

#### States
- **Success**: show key, copy-to-clipboard, “download .env snippet” button.
- **Error**: display backend error code/message.

#### Security warnings (required UX)
- “Never commit this key to Git.”
- “If leaked, revoke it immediately.”
- “Key is shown once; we cannot recover it.”

#### TypeScript example (create key)

```typescript
export async function createApiKey(
  apiBaseUrl: string,
  input: { name: string; rate_limit_rpm?: number; rate_limit_tpm?: number }
) {
  const message = buildWalletAuthMessage({ action: 'create' })
  const { walletAddress, signature } = await signWalletMessage(message)

  return fetchJson<{ api_key: string; key_id: string; created_at: number }>(
    apiBaseUrl,
    '/api/v1/keys',
    {
      method: 'POST',
      body: JSON.stringify({
        walletAddress,
        message,
        signature,
        name: input.name,
        rate_limit_rpm: input.rate_limit_rpm,
        rate_limit_tpm: input.rate_limit_tpm
      })
    }
  )
}
```

#### “Show once” UI behavior (recommended)
- Show `api_key` in a modal with:
  - copy-to-clipboard button
  - “Download .env snippet” button
  - a required checkbox: “I stored this key securely”
- After closing, never show the key again (only the metadata).

---

### UI: Rotate key
Rotation UX (recommended):
- Create a new key
- Update consumers
- Revoke old key

#### UI flow (bullet diagram)
- Click **Rotate**
  - → Create key (same as above)
  - → Show “Update your deployments first”
  - → After confirmation, revoke old key

#### API contract
- Create: `POST /api/v1/keys`
- Revoke: `DELETE /api/v1/keys/{key_id}`

---

### UI: Revoke key
#### UI flow (bullet diagram)
- Click **Revoke**
  - → confirm dialog (type “REVOKE”)
  - → wallet signs `action=revoke` with `keyId=<id>`
  - → `DELETE /api/v1/keys/{key_id}`
  - ← `{ success: true }`

#### API contract
- `DELETE /api/v1/keys/{key_id}`
- Body includes wallet auth fields.

#### TypeScript example (revoke key)

```typescript
export async function revokeApiKey(apiBaseUrl: string, keyId: string) {
  const message = buildWalletAuthMessage({ action: 'revoke', keyId })
  const { walletAddress, signature } = await signWalletMessage(message)

  return fetchJson<{ success: boolean }>(apiBaseUrl, `/api/v1/keys/${encodeURIComponent(keyId)}`, {
    method: 'DELETE',
    body: JSON.stringify({ walletAddress, message, signature })
  })
}
```

---

### Permission scopes (if any)
Not implemented yet.

Frontend design suggestion:
- Include a “Scopes” field in the create form (feature-flagged)
- For now, store as UI-only metadata and warn “Scopes not enforced server-side yet.”

### Audit/history
Not fully implemented as a dedicated endpoint yet.

Current best-effort:
- Use billing ledger entries (`/api/v1/billing/ledger`) to show debits by key_id.

---

## Feature: Docs / Integration

### Quickstart content placement
In your API Platform “Docs” page:
- “Get API base URL”
- “Create key”
- “Buy credits”
- “Hello world request”
- “Streaming example”
- “Preview redaction example”

Recommended UI sections:
- **Quickstart**
- **SDK snippets**
- **Endpoint catalog**
- **Error codes**
- **PII controls**

### Endpoint catalog (public)
API-key authenticated:
- `GET /v1/models`
- `GET /v1/models/{id}`
- `POST /v1/chat/completions` (SSE when `stream=true`)
- `POST /v1/pii/preview` (paid $0.05)

Public (no auth):
- `GET /api/v1/billing/credit-packs`

Wallet-auth (management/billing):
- `POST /api/v1/keys`
- `GET /api/v1/keys`
- `DELETE /api/v1/keys/{key_id}`
- `POST /api/v1/billing/checkout` (supports `usdAmount` or `packId`)
- `GET /api/v1/billing/balance`
- `GET /api/v1/billing/ledger`

Stripe redirect pages (browser):
- `GET /api/v1/billing/success`
- `GET /api/v1/billing/cancel`

### Error codes (frontend must handle)
- `401`: `missing_api_key`, `invalid_api_key`, `inactive_api_key`, `missing_wallet_auth`
- `403`: wallet auth failures (`ACTION_MISMATCH`, `NONCE_REPLAY`, `SIGNATURE_INVALID`, etc.)
- `402`: `insufficient_credits`
- `429`: rate limit exceeded (`rate_limit_exceeded_rpm`, `rate_limit_exceeded_tpm`)
- `429`: provider rate limit (`rate_limit`, for example Gemini)
- `400`: invalid params (`invalid_model`, `invalid_params`, etc.)
- `500`: server error (`internal_error`, `billing_error`)

### Webhooks (frontend)
Frontend does not receive webhooks directly.
- Stripe → backend webhook (`/stripe/webhook`) → backend updates balance.

### PII removal options (public API)
For public API requests, surface “Privacy controls” UI:
- `piiEntities`: list of entity strings (e.g. `EMAIL_ADDRESS`, `PERSON`, `PHONE_NUMBER`, `ADDRESS`, etc.)
- `piiConfig`:
  - `image.faces.*` (face blur controls)
  - `image.scoreThreshold` (OCR/PII strictness)
  - `pdf.scoreThreshold`, `pdf.maxPages`
- `skip_pii_redaction` (boolean or `{ text, image, pdf }`)

UI examples to include:
- “Redact emails only”
- “Disable image redaction”
- “Blur faces strongly”

### TypeScript example (call chat completions)

```typescript
export type ChatCompletionRequest = {
  model: string
  messages: Array<{ role: 'system' | 'user' | 'assistant'; content: string }>
  stream?: boolean
  piiEntities?: string[]
  piiConfig?: Record<string, unknown>
  skip_pii_redaction?: boolean | { text?: boolean; image?: boolean; pdf?: boolean }
}

export async function chatCompletion(
  apiBaseUrl: string,
  apiKey: string,
  req: ChatCompletionRequest
) {
  return fetchJson<any>(apiBaseUrl, '/v1/chat/completions', {
    method: 'POST',
    headers: { Authorization: `Bearer ${apiKey}` },
    body: JSON.stringify(req)
  })
}
```

### TypeScript example (stream chat completions via SSE)

```typescript
export async function streamChatCompletion(
  apiBaseUrl: string,
  apiKey: string,
  req: ChatCompletionRequest,
  onDelta: (text: string) => void
) {
  const res = await fetch(`${apiBaseUrl}/v1/chat/completions`, {
    method: 'POST',
    headers: {
      Authorization: `Bearer ${apiKey}`,
      'Content-Type': 'application/json'
    },
    body: JSON.stringify({ ...req, stream: true })
  })

  if (!res.ok || !res.body) {
    const text = await res.text()
    throw new Error(`stream failed: ${res.status} ${text}`)
  }

  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''

  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })

    // SSE frames separated by double newline
    const frames = buffer.split('\n\n')
    buffer = frames.pop() || ''

    for (const frame of frames) {
      const line = frame.trim()
      if (!line.startsWith('data:')) continue
      const data = line.slice('data:'.length).trim()
      if (data === '[DONE]') return
      const evt = JSON.parse(data) as any
      const delta = evt?.choices?.[0]?.delta?.content
      if (typeof delta === 'string' && delta) onDelta(delta)
    }
  }
}
```

### TypeScript example (public preview)

```typescript
export async function piiPreview(
  apiBaseUrl: string,
  apiKey: string,
  req: ChatCompletionRequest & {
    // for images: use OpenAI-style multimodal parts in messages[].content in your app
    // for pdfs: use extension field:
    pdfs?: Array<{ base64: string; file_name?: string }>
  }
) {
  return fetchJson<{ preview: any; piiParameters: Record<string, string> }>(
    apiBaseUrl,
    '/v1/pii/preview',
    {
      method: 'POST',
      headers: { Authorization: `Bearer ${apiKey}` },
      body: JSON.stringify(req)
    }
  )
}
```

---

## Feature: Billing / Usage (Credits)

### Credits balance
Display:
- Balance in dollars (convert microusd → USD)
- “Low balance” warning threshold
- CTA: “Add credits”

#### UI flow (bullet diagram)
- Open “Billing”
  - → wallet signs `action=balance`
  - → `GET /api/v1/billing/balance`
  - ← `{ balanceMicrousd }`
  - → render

#### TypeScript example (balance)

```typescript
export async function getCreditsBalance(apiBaseUrl: string) {
  const message = buildWalletAuthMessage({ action: 'balance' })
  const { walletAddress, signature } = await signWalletMessage(message)
  const qs = new URLSearchParams({ walletAddress, message, signature })
  return fetchJson<{ balanceMicrousd: number }>(apiBaseUrl, `/api/v1/billing/balance?${qs.toString()}`)
}
```

### Add credits (arbitrary amount + suggested presets)
UX:
- Preset buttons ($10, $25, $50, $100) + custom input
- Enforce min/max in UI (mirror server)

#### UI flow (bullet diagram)
- User enters `$amount`
  - → wallet signs `action=checkout`
  - → `POST /api/v1/billing/checkout { usdAmount }`
  - ← `{ url }`
  - → redirect to Stripe Checkout
  - → poll balance after return (exponential backoff)

#### API contract (checkout)
- `POST /api/v1/billing/checkout`
- Body:
  - wallet auth fields: `walletAddress`, `message`, `signature`
  - either:
    - `usdAmount` (preferred, arbitrary amount), or
    - `packId` (optional legacy)

#### TypeScript example (start checkout with arbitrary amount)

```typescript
export async function startCreditsCheckout(
  apiBaseUrl: string,
  usdAmount: number
) {
  const message = buildWalletAuthMessage({ action: 'checkout' })
  const { walletAddress, signature } = await signWalletMessage(message)

  const { url } = await fetchJson<{ url: string }>(apiBaseUrl, '/api/v1/billing/checkout', {
    method: 'POST',
    body: JSON.stringify({ walletAddress, message, signature, usdAmount })
  })

  window.location.assign(url)
}
```

### Usage charts
Backend data source today:
- `/api/v1/billing/ledger?yearMonth=YYYY-MM`
  - contains credits/debits with metadata (reason, key_id, model_id, request_id)

#### TypeScript example (ledger)

```typescript
export type LedgerEntry = {
  id: string
  user_id: string
  type: 'credit' | 'debit' | 'adjustment'
  reason: 'purchase' | 'usage' | 'preview' | 'refund' | 'admin_adjust'
  amount_microusd: number
  balance_after_microusd: number
  timestamp_ms: number
  request_id?: string | null
  key_id?: string | null
  model_id?: string | null
}

export async function getLedger(apiBaseUrl: string, yearMonth: string) {
  const message = buildWalletAuthMessage({ action: 'ledger' })
  const { walletAddress, signature } = await signWalletMessage(message)
  const qs = new URLSearchParams({ walletAddress, message, signature, yearMonth })
  return fetchJson<{ yearMonth: string; entries: LedgerEntry[] }>(
    apiBaseUrl,
    `/api/v1/billing/ledger?${qs.toString()}`
  )
}
```

UI suggestions:
- Chart: daily spend (sum of debits)
- Table: recent debits by key/model
- Search: request_id

### Metering granularity
Current behavior:
- `/v1/chat/completions` debits on input up front and output as it streams (buffered).
- `/v1/pii/preview` debits fixed `$0.05`.

### Upgrade/downgrade / invoices / payment methods
With prepaid credits:
- No subscriptions, no invoices.
- Payment method management is effectively handled by Stripe Checkout per purchase.

If you later add “enterprise invoices,” build a separate tab and do not block the prepaid flow.

### Failed payment states
Frontend should handle:
- Checkout canceled → show “No credits were added”
- Webhook delay → show “Credits may take a few seconds to appear” and poll balance

---

## Cross-cutting concerns

### Rate limits
When you get `429`:
- Read `Retry-After` header and backoff.
- Show remaining limits using headers:
  - `X-RateLimit-Limit-RPM`, `X-RateLimit-Remaining-RPM`, `X-RateLimit-Reset-RPM`
  - `X-RateLimit-Limit-TPM`, `X-RateLimit-Remaining-TPM`, `X-RateLimit-Reset-TPM`
- If the error code is `rate_limit`, treat it as a provider limit and show “Provider is rate limiting this model.”

#### TypeScript: 429 handling (recommended)

```typescript
export function parseRetryAfterSeconds(res: Response): number | null {
  const ra = res.headers.get('Retry-After')
  if (!ra) return null
  const n = Number(ra)
  return Number.isFinite(n) ? n : null
}
```

### Pagination
Not implemented yet for keys/ledger (they return full lists).
Frontend should still design list views as if pagination exists (page size, cursor) to be future-proof.

### Retries
Recommended:
- Retry idempotent GETs with exponential backoff
- Do not auto-retry key creation or checkout creation without explicit user action

### Caching
Cache `GET /v1/models` for long TTL (hours).
Cache keys/balance for short TTL (5–15s) with “refresh” button.

### Accessibility
- Copy-to-clipboard should be keyboard accessible and announce success (ARIA live region).
- “Show once” key modal must be focus-trapped and readable by screen readers.

### Localization
All user-facing strings (errors, warnings, tooltips) must be localizable.

### Telemetry / analytics events (suggested)
- `api_keys_viewed`
- `api_key_created`
- `api_key_revoked`
- `billing_checkout_started`
- `billing_checkout_completed` (client-side; server is source of truth)
- `credits_balance_viewed`
- `insufficient_credits_error_shown`
- `rate_limit_error_shown`

---

## Edge cases & error handling

### Auth failures
- **Wallet auth**:
  - show “Signature expired” / “Nonce replay” / “Invalid signature”
  - prompt re-sign
- **API key auth**:
  - `401 invalid_api_key` → key revoked/pepper mismatch
  - `401 inactive_api_key` → key revoked

### Insufficient credits
- `402` with code `insufficient_credits`
  - Show “Add credits” CTA
  - Suggest presets + custom amount

### Rate limit exceeded
- `429` with `Retry-After`
  - Show wait time
  - Auto-retry button after timer
- `429` with code `rate_limit`
  - Show “Provider rate limit reached” and offer retry

---

## Launch checklist

### QA cases (minimum)
- Create key → show once → copy → close → key not retrievable again
- Revoke key → bearer calls fail with 401
- Checkout with `usdAmount` min/max boundaries
- Credits applied after webhook; polling balance updates
- `/v1/chat/completions` streaming works
- `/v1/pii/preview` charges $0.05 and returns redacted content
- Insufficient credits returns 402 and UI reacts correctly
- Rate limit 429 handling respects Retry-After

### Security review
- No API keys logged or stored in localStorage by default (prefer secure storage)
- “Show once” modal cannot be reopened
- Frontend never trusts itself for entitlement
- CSRF considerations for wallet-auth GET query params (prefer POST for sensitive operations)

### Monitoring
- Track 401/402/429 rates and spikes
- Stripe webhook error rate
- Ledger write failures / Pinata failures

---

## Screen → API calls → data needed (mapping table)

| Screen | API calls | Data needed | Notes |
| --- | --- | --- | --- |
| Docs (Quickstart) | `GET /v1/models` | models list | Cache long TTL |
| API Keys (List) | `GET /api/v1/keys` (wallet-auth) | keys metadata | No secrets returned |
| API Keys (Create) | `POST /api/v1/keys` (wallet-auth) | `api_key` (one-time), key_id | Must “show once” |
| API Keys (Revoke) | `DELETE /api/v1/keys/{id}` (wallet-auth) | success boolean | Confirm dialog |
| Billing (Balance) | `GET /api/v1/billing/balance` (wallet-auth) | `balanceMicrousd` | Convert to USD |
| Billing (Add credits) | `POST /api/v1/billing/checkout` (wallet-auth) | checkout `url` | Redirect to Stripe |
| Usage (Charts) | `GET /api/v1/billing/ledger` (wallet-auth) | ledger entries | Aggregate client-side |
| API Playground | `POST /v1/chat/completions` | responses + errors | Handle 402/429 |
| Privacy Preview | `POST /v1/pii/preview` | preview + placeholders | Charges $0.05 |
