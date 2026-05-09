# Pryv TEE Backend

This is the canonical backend overview for the repo.

Pryv TEE is a Flask service that sits between Pryv clients and upstream model providers. It handles:

- wallet-auth and API-key-auth request access
- chat streaming and async prompt jobs
- PII preview, approval, and redaction
- Stripe subscriptions, Apple IAP, and prepaid API credits
- Pinata-backed persistence for chats, users, subscriptions, prompt jobs, API accounts, ledgers, and keys

## Current reality

The runtime has moved beyond "chat proxy" scope. Current high-signal features are:

- `POST /prompt` supports NDJSON streaming, async accept via `Prefer: respond-async`, job polling via `GET /jobs` and `GET /jobs/<job_id>`, and cancellation with `POST /prompt/cancel`.
- `POST /prompt` also accepts `multipart/form-data` for video uploads; the server samples frames, summarizes them with a vision-capable model, and injects that summary into the request context.
- `POST /pii/preview` and `POST /pii/approve` implement a draft-and-approval workflow before sending content upstream.
- Public API endpoints under `/v1/*` and `/api/v1/*` provide OpenAI-compatible chat completions, billed PII preview, redact-only PII processing, API key management, and prepaid credits.
- Minting and rewards are disabled in current runtime code. `GET /mint/simulate` and `GET /mint/award-status/<wallet_address>` return `410`.

## Security review first

Read `docs/root/TEE_SERVER_SECURITY_REVIEW_2026-03-05.md` before making strong privacy or TEE claims.

Repo-visible caveats called out there:

- text redaction can fail open on shared chat/preview exception paths
- public chat/preview callers can still send `skipPiiRedaction` or `noPiiRedaction`; `/v1/pii/redact` rejects those bypass flags
- chats are persisted to Pinata as plaintext JSON
- `GET /prompt/metadata` is not authenticated in current code
- `GET /api/mobile/subscription-status` is not authenticated in current code
- attestation, attested secret release, sealing, and enclave-boundary controls are not evidenced in this repo

This README reflects those caveats instead of describing aspirational behavior.

## Model catalog

`models.py` is the source of truth. The current server catalog is:

- `gpt-5.5`
- `gpt-5.4`
- `grok-4-1-fast-reasoning`
- `claude-sonnet-4-6`
- `claude-opus-4-7`
- `gemini-3.1-pro-preview`

All five are configured as web-search-capable in the current catalog.
Legacy requests using `gpt-5.4-pro` are still accepted and normalized to `gpt-5.4`
with `reasoning.effort = "high"`.

## Main routes

### Core app routes

- `GET /health/presidio`
- `GET /user-hash`
- `GET /user`
- `POST /pii/preview`
- `POST /pii/approve`
- `POST /prompt`
- `POST /prompt/cancel`
- `GET /prompt/metadata`
- `GET /jobs`
- `GET /jobs/<job_id>`
- `GET /chat`
- `DELETE /chat`
- `GET /chat-history`
- `POST /chat-history/pin`
- `POST /chat-history/unpin`
- `DELETE /chat-history`
- `DELETE /chats`
- `DELETE /account`

### Billing and entitlement routes

- `GET /stripe/prices`
- `GET /stripe/price-details`
- `GET /subscription-status`
- `GET /subscription-details`
- `POST /stripe/create-checkout-session`
- `POST /api/subscribe`
- `POST /stripe/create-portal-session`
- `POST /stripe/webhook`
- `POST /stripe/webhook/test`
- `POST /apple-iap/verify`
- `POST /apple-iap/notifications`
- `GET /api/mobile/subscription-status`
- `POST /api/mobile/subscribe-simple`
- `POST /api/mobile/create-portal-session`

### Public developer API

- `GET /v1/models`
- `GET /v1/models/<model_id>`
- `POST /v1/chat/completions`
- `POST /v1/pii/preview`
- `POST /v1/pii/redact`
- `GET /api/v1/billing/credit-packs`
- `POST /api/v1/billing/checkout`
- `GET /api/v1/billing/success`
- `GET /api/v1/billing/cancel`
- `GET /api/v1/billing/balance`
- `GET /api/v1/billing/ledger`
- `POST /api/v1/keys`
- `GET /api/v1/keys`
- `DELETE /api/v1/keys/<key_id>`

## Auth model

### App routes

Most user-bound app routes accept either:

- wallet auth with action-specific signed messages, or
- bearer API-key auth mapped to an account user ID

The main helpers are `_wallet_user_id_from_request()`, `_api_key_user_id_from_request()`, and `_require_user_auth()` in `app.py`.

### Public API

Public `/v1/*` endpoints require bearer API keys and use prepaid credits rather than subscription status.

### Important auth gap

The current runtime still leaves `GET /prompt/metadata` and `GET /api/mobile/subscription-status` more open than the tests and security review expect. Treat those as known hardening gaps, not solved problems.

## `POST /prompt` flow

The server accepts JSON or `multipart/form-data`.

### Required payload

- `userId`
- `chatId`
- `modelId`
- `message: { id, content, role, createdAt }`

### Common optional fields

- `context`
- `tools`
- `images`
- `pdfs`
- `urls`
- `attachmentIds`
- `noSave`
- `piiEntities`
- `piiConfig`
- `skipPiiRedaction`
- `noPiiRedaction`
- `piiDraftId`
- `piiApprovalToken`

### Streaming mode

`POST /prompt` returns `application/x-ndjson`.

Typical event sequence:

1. accepted metadata with `assistantMessageId`, `jobId`, and `requestId`
2. token chunks as `{ w: [...] }`
3. optional slow-first-token hints
4. final completion or error event

### Async mode

If the request includes `Prefer: respond-async`, the server can return `202`, persist a prompt job, and continue generation in the background.

Clients then use:

- `GET /jobs?requestId=<requestId>&userId=<userId>`
- `GET /jobs/<job_id>?userId=<userId>`
- `POST /prompt/cancel`

### Video uploads

For `multipart/form-data`, the request can include a video file. The server:

1. validates size and content type
2. samples frames with ffmpeg/ffprobe helpers
3. summarizes frame batches with a vision-capable model
4. appends that summary into `context`
5. proceeds through normal prompt routing

## PII workflow

### Preview and approval

`POST /pii/preview` builds a send-ready payload without calling the provider and returns:

- `draftId`
- `draftDigest`
- `expiresAt`
- `preview.provider`
- `preview.cleanPrompt`
- `preview.contentForModel`
- `preview.normalizedTools`

`POST /pii/approve` takes `draftId` and optional `clientDigest`, validates auth, and returns an approval token. `POST /prompt` can then accept `piiDraftId` and `piiApprovalToken`.

### Media handling

- images: up to 5, `data:` or `https://`, optional `detail`
- PDFs: up to 3, combined payload limit 35 MiB
- video: multipart upload path, max size controlled by `VIDEO_MAX_MB`
  - web clients authenticate video uploads with the normal wallet auth headers; multipart `payload` may also duplicate the auth fields for compatibility
  - the Flask request cap is kept slightly above `VIDEO_MAX_MB` so multipart overhead does not reject valid uploads early

See the dedicated PII READMEs for specifics.

## Billing model

### App experience

The app path is subscription-gated. `POST /prompt` can return `402` with `code: "SUBSCRIPTION_REQUIRED"` for users without an active entitlement.

Entitlements are currently unified across:

- Stripe subscriptions
- Apple IAP verification and notifications

### Public API

The public API is credit-gated, not subscription-gated.

- balances are tracked in microusd
- input cost is debited up front
- streamed output is debited incrementally
- insufficient funds return `402` with `code: "insufficient_credits"`

See `docs/PUBLIC_API_README.md`.

## Persistence model

`pinata.py` now stores and caches more than older docs suggested:

- chats
- chat histories
- user records
- subscription records
- prompt jobs
- API accounts
- API ledgers
- API keys
- error logs

It also contains TTL caches and cache invalidation paths for user, subscription, chat-history, API billing, key, and prompt-job reads.

## Local development

```bash
python -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
python -m spacy download en_core_web_lg
python run_local.py
```

If you work on image or PDF redaction, install Tesseract locally.

Key env groups:

- AI providers: `OPENAI_API_KEY`, `XAI_API_KEY`, `CLAUDE_API_KEY`, `GOOGLE_API_KEY`
- Pinata: `PNT_GATEWAY_HOST`, `PNT_JWT`
- spend caps: `PLAN_MAX_USD_SPENT_FREE`, `PLAN_MAX_USD_SPENT_BASIC`, `PLAN_MAX_USD_SPENT_PRO`
- PII approval: `PII_APPROVAL_HMAC_SECRET`
- wallet hashing: `WALLET_HASH_SALT`
- Stripe and Apple IAP variables as needed

## Direct AWS Nitro deployment

The repo now includes a repo-owned direct AWS Nitro Enclaves deployment flow:

```bash
./deploy.sh
```

High-signal notes:

- Caddy stays on the parent EC2 instance; the enclave stays on port `5000`.
- The deploy builds and signs the EIF on the parent instance, verifies it, and restarts the managed Nitro systemd units.
- Runtime app secrets are fetched from AWS Secrets Manager on the operator machine, encrypted with KMS, and decrypted inside the enclave during bootstrap.

See `docs/NITRO_DEPLOYMENT.md` for the required env vars, secret bundle schema, AWS prerequisites, and the Marlin-to-direct-AWS operational changes.

## Tests

See `docs/tests/README.md`.

Recent tests worth knowing about:

- `tests/test_auth_guards.py`
- `tests/test_pii_preview_approval.py`
- `tests/test_prompt_stream_resilience.py`
- `tests/test_streaming_smoothness.py`
- `tests/test_models_catalog.py`

## Related docs

- `docs/README.md`
- `docs/NITRO_DEPLOYMENT.md`
- `docs/PUBLIC_API_README.md`
- `docs/api/FRONTEND_API_GUIDE.md`
- `docs/STRIPE_BILLING_FRONTEND.md`
- `docs/tests/README.md`
- `docs/TEXT_PII_REDACTION_README.md`
- `docs/IMAGE_PII_REDACTION_README.md`
- `docs/PDF_PII_REDACTION_README.md`
