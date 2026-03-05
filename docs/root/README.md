## Pryv TEE (Backend)

Secure Flask/Gunicorn service designed to run inside a **Trusted Execution Environment (TEE)**. It brokers chat requests between Pryv clients and multiple AI providers, while enforcing **PII redaction**, **spend limits**, and **privacy-preserving networking**.

### What this repo is
- **Backend API**: Flask app (`app.py`) exposing chat + billing + minting endpoints.
- **Persistence**: Pinata/IPFS-backed JSON documents for chats, users, subscriptions, logs (`pinata.py`).
- **Billing**: Stripe subscriptions + Apple IAP entitlements, unified into a “has active subscription?” check.
- **Minting**: optional on-chain minting (ERC-1155 claim + ERC-20 transfer) triggered by subscription events.

---

## Repository tour (where to look)

### Entry points
- `app.py`: `create_app()` and all HTTP routes.
- `wsgi.py`: Gunicorn entrypoint.
- `run_local.py`: local dev entrypoint (loads `.env`, runs Flask debug).

### Core subsystems
- **AI providers + streaming**: `ai_functions.py`
  - `stream_ai_response(...)`: provider abstraction for OpenAI / xAI / Anthropic / Gemini
  - `calculate_price_for_text(...)`: token counting + per-model pricing
  - `generate_title(...)`, `generate_summary(...)`
- **Model catalog**: `models.py` (model IDs, provider/base URL, pricing, web search support)
- **Storage (Pinata/IPFS)**: `pinata.py`
  - Group setup and CRUD for user/chat/chat-history/subscription/error logs
  - Caches and idempotency guards
- **Plans / spend caps**: `plans.py`
- **User accounting**: `user_functions.py`
- **PII recognizers**: `pii_recognizers.py` (custom Presidio pattern recognizers)
- **Wallet signature + hashing**: `crypto_functions.py`
- **Minting**: `minting_service.py`, `minting_config.py`, `minting_award_store.py`, `blockchain_client.py`
- **Network hardening**: `secure_openai_client.py`, `secure_anthropic_client.py`, `secure_http.py`

### UI helpers (dev/debug)
- `templates/`:
  - `debug_prompt.html`, `stripe_test.html`, `success.html`, `mobile_success_close.html`

### Scripts
- `scripts/admin/`: Pinata cleanup/debug utilities
- `scripts/dev/`: pre-commit, cost calculator, limit checkers
- `scripts/test/`: small test scripts (web search, Stripe server, Apple IAP error handling)

### Tests
- `tests/`: PII redaction tests and API integration tests (guide: `docs/tests/README.md`)

---

## Quickstart (local development)

### 1) Install dependencies

```bash
python -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
python -m spacy download en_core_web_lg
```

### 2) Install system requirements
- **Tesseract OCR** is required at startup (used for image redaction).

```bash
# macOS
brew install tesseract

# Debian/Ubuntu
sudo apt-get update && sudo apt-get install -y tesseract-ocr
```

### 3) Configure environment
- Start from `.env.example` and create a `.env` with real values.
- The app expects (at minimum): Pinata + AI provider keys + plan caps.

Key env vars (high-level):
- **Pinata**: `PNT_GATEWAY_HOST`, `PNT_JWT`
- **AI**: `OPENAI_API_KEY`, `XAI_API_KEY`, `CLAUDE_API_KEY`, `GOOGLE_API_KEY`
- **Spend caps**: `PLAN_MAX_USD_SPENT_FREE`, `PLAN_MAX_USD_SPENT_BASIC`, `PLAN_MAX_USD_SPENT_PRO`
- **Stripe**: `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`, `STRIPE_PRICE_ID_BASIC`, `STRIPE_PRICE_ID_PRO`, `STRIPE_PRODUCT_ID_BASIC`, `STRIPE_PRODUCT_ID_PRO`
- **Apple IAP** (optional): `APPLE_IAP_ENABLED=true`, `APPLE_APP_BUNDLE_ID`, `APPLE_IAP_KEY_ID`, `APPLE_IAP_ISSUER_ID`, `APPLE_IAP_PRIVATE_KEY`, `APPLE_IAP_NOTIFICATION_SECRET`
- **Minting** (optional): `MINTING_ENABLED=true`, `RPC_URL`, `CHAIN_ID`, `SIGNER_PRIVATE_KEY`, `PRYV_TOKEN_ADDRESS`, `PRYV_BASIC_AMOUNT`, `PRYV_PRO_AMOUNT`, `BASIC_NFT_ADDRESS`, `BASIC_TOKEN_ID`, `PRO_NFT_ADDRESS`, `PRO_TOKEN_ID`

### 4) Run (local dev)
```bash
python run_local.py
```

Notes:
- `run_local.py` defaults to **port 8000** (or uses `PORT`/`FLASK_RUN_PORT`), and will auto-pick a free port if needed.
- The Docker/Gunicorn configuration (see `Dockerfile`) binds to **port 5000**.

### 5) Run (local production-like Docker)
This mirrors production behavior (read-only FS, Gunicorn) without Caddy:

```bash
docker compose -f docker-compose.local-prod.yml up --build
```

---

## High-level architecture

### Components
- **Client (web/mobile)** → calls **Flask API**
- **Flask API**
  - normalizes identity (wallet → hashed user id)
  - applies PII redaction (text + optional JSON-preserving mode + enforced image/PDF redaction unless skipped)
  - enforces spend limits
  - streams model output (NDJSON)
  - persists user/chat/subscription to Pinata/IPFS
- **Pinata/IPFS** stores JSON files (chats, chat history, users, subscriptions, logs)
- **Stripe + Apple** provide subscription entitlement sources
- **Optional chain**: mint NFT + transfer tokens on subscription events

### Privacy / “network hardening”
All upstream calls are routed through hardened HTTP clients that:
- strip tracking headers (cookies, forwarded IPs)
- disable cookies
- enforce TLS verification
- avoid auto redirects
- include small retry logic for transient transport failures

---

## API surface (summary)

### Public developer API (new)
See `docs/PUBLIC_API_README.md` for:
- API keys + prepaid credits billing
- `/v1/*` OpenAI-compatible endpoints
- `/api/v1/*` key management + credit pack checkout

### Health
- `GET /health/presidio`: returns whether spaCy model and Tesseract are available

### Identity
- `GET /user-hash?walletAddress=...&message=...&signature=...` → `{ user_hash }`
- `GET /user?userHash=...` → spending + tier info

### Chat
- `POST /prompt` (streaming NDJSON; JSON or multipart with `payload` + `file` for video)
- `GET /prompt/metadata?requestId=...` (Gemini metadata cache)
- `GET /jobs` (list active/persisted prompt jobs)
- `GET /jobs/<job_id>` (poll prompt job status/output)
- `GET /chat?userId=...&chatId=...`
- `DELETE /chat` JSON `{ userId, chatId }`
- `GET /chat-history?userId=...`
- `DELETE /chat-history` JSON `{ userId }`
- `DELETE /account` JSON `{ userId, confirm?: "DELETE" }`

### Stripe
- `GET /stripe/prices`
- `GET /stripe/price-details`
- `GET /subscription-status?userId=...`
- `GET /subscription-details?userId=...`
- `POST /stripe/create-checkout-session` (or `POST /api/subscribe` alias)
- `POST /stripe/create-portal-session`
- `POST /stripe/webhook`

### Apple IAP
- `POST /apple-iap/verify`
- `POST /apple-iap/notifications`

### Minting
- `GET /mint/simulate`
- `GET /mint/award-status/<wallet_address>`

### Mobile helpers
- `GET /api/mobile/subscription-status?walletAddress=...`
- `POST /api/mobile/subscribe-simple`
- `POST /api/mobile/create-portal-session`
- `GET /mobile/success-close?session_id=...&redirect=...`

---

## Core flow: `POST /prompt` (streaming chat)

### Request shape (wire format)
The server accepts camelCase and normalizes to snake_case.

Required:
- `userId` (hashed user id, or raw wallet address; wallets are hashed server-side)
- `chatId`
- `modelId` (must exist in `models.py`)
- `message`: `{ id, content, role, createdAt }`

Optional:
- `context`: string (prior turns)
- `tools`: `[{ type: "web_search" }]` or `["web_search"]`
- `images`: `[{ url, detail?: "auto"|"low"|"high" }]`
- `pdfs`: `[{ base64, fileName? }]` (or `base_64`)
- `urls`: `string[]` (Gemini URL context)
- `attachmentIds`: `string[]` (OpenAI attachments)
- `noSave`: boolean
- `noPiiRedaction`: boolean (legacy)
- `skipPiiRedaction`: boolean OR `{ text?: boolean, pdf?: boolean, image?: boolean }`
- `piiEntities`: string[] (restrict which Presidio entities are redacted)

### Response: NDJSON stream
MIME type: `application/x-ndjson`

Events (each line is JSON):
1) **Start**:
- `{ piiParameters, assistantMessageId, jobId, requestId }`
2) **Chunks**:
- `{ w: ["array", "of", "words"] }`
3) **Budget stop**:
- `{ complete: true, limitReached: true }`
4) **Slow-first-token hint** (rare):
- `{ status: "stillWorking", ttftMs }`
5) **Error**:
- `{ error: { code, message } }`
6) **Final**:
- `{ complete: true, limitReached?, geminiMetadata? }`

### What the server does (step-by-step)
1) **Validate** request shape, model id, sizes, and basic media constraints.
2) **Normalize identity**: if `userId` looks like `0x...`, hash it (`crypto_functions.salt_wallet_address`).
3) **Fetch user + chat concurrently** from Pinata/IPFS.
4) **Persist the user message** to the chat (unless `noSave`).
5) **PII redaction**:
   - Text: either placeholder-based or JSON-preserving mode (`PII_JSON_MODE=1`).
   - Images: redacted by default (OCR + masking); can be skipped via `skipPiiRedaction.image`.
   - PDFs: redacted by default; can be skipped via `skipPiiRedaction.pdf`.
6) **Build model input**:
   - Text-only if no media.
   - Multimodal “parts” if images/PDFs exist (provider mapper in `ai_functions.stream_ai_response`).
7) **Preflight spend check**: estimate input cost and block if it would exceed plan cap.
8) **Stream provider output** using `ai_functions.stream_ai_response(...)`.
   - Output is chunked into word arrays and emitted as NDJSON.
   - Spend is re-estimated per chunk to enforce caps **mid-stream**.
9) **Finalize**:
   - Reinsert PII into the assistant message (placeholder map stored per chat).
   - Optionally generate a summary for long responses.
   - Persist user spend + request accounting.
   - Persist assistant message and chat history; may run async persistence with an in-memory overlay so `GET /chat` stays consistent.

---

## End-to-end billing flows

### Stripe subscription lifecycle
1) Client calls `POST /stripe/create-checkout-session` with `{ userId, tier|priceId, walletAddress? }`.
2) Server validates tier/price and (optionally) validates/records `walletAddress` in Stripe metadata.
3) On `GET /success?session_id=...`, server fetches session+subscription from Stripe and persists a subscription record.
4) `POST /stripe/webhook` handles:
   - `checkout.session.completed`: persist subscription and (optionally) mint
   - `customer.subscription.created/updated/deleted`: keep IPFS subscription state accurate
   - `invoice.payment_succeeded/failed`: keep state accurate and (optionally) mint on renewals
5) `GET /subscription-status?userId=...` reads from IPFS and returns a UI-friendly status object.

### Apple IAP lifecycle
1) iOS client calls `POST /apple-iap/verify` with `{ userId, signedTransaction, productId, walletAddress?, environment?, appAccountToken? }`.
2) Server verifies/normalizes the entitlement (with sandbox fallback options) and persists a subscription record (`provider="apple"`).
3) Apple sends ASSN v2 notifications to `POST /apple-iap/notifications`.
   - Server verifies the notification secret header.
   - Resolves the user by `appAccountToken` or `originalTransactionId` by scanning subscription files.
   - Refreshes entitlement and updates stored subscription state.
   - Can mint on renewals when a wallet address is known.

---

## Minting flow (optional)

### What minting does
On certain subscription events, the server can:
- **Mint a tier NFT** (ERC-1155 claim) (optional)
- **Transfer PRYV tokens** (ERC-20 transfer) (required when minting is enabled)

### Idempotency
Minting is guarded by an award record keyed by `(wallet_address, period_end)` persisted to Pinata/IPFS (`minting_award_store.py`).

### Trigger points
- Stripe webhook events: checkout completion and invoice renewal
- Apple verification and renewal notifications

---

## Persistence model (Pinata/IPFS)

Pinata groups are created on startup (best-effort) and their IDs are stored in Flask app config:
- `chats`: `chat.json` keyed by `{ user_id, chat_id }`
- `chat_histories`: `chat-history.json` keyed by `{ user_id }`
- `users`: `user.json` keyed by `{ user_id }`
- `user_subscriptions`: `stripe-subscription.json` keyed by `{ user_id }` (also used for Apple)
- `error_logs`: `error-log.json` keyed by `{ endpoint, ... }`

Shapes (high-level):
- **Chat**: `{ messages: [{ id, content, role, created_at, summary?, model_id? }], pii_parameters: { "<EMAIL_ADDRESS_1>": "real@example.com", ... } }`
- **Chat history**: `[ { id, title, created_at, updated_at, is_pinned, pinned_at }, ... ]`
- **User**: `{ tier, usd_spent_in_period, period_begin_time, spent_on_model, requests_by_model }`
- **Subscription**: `{ provider, status, subscription_id, plan_id, tier, current_period_start, current_period_end, ... }`

Performance notes:
- Pinata calls have small TTL caches for user/subscription/chat history.
- Writes include basic idempotency and duplicate cleanup for subscriptions.

---

## Security notes
- **CORS** is explicitly allowlisted (local dev + pryv.xyz/pryv.ai + subdomains).
- **Redirect allowlist** is enforced for mobile deep links and return URLs.
- **Request size** is capped (`MAX_CONTENT_LENGTH` ~ 40 MiB) to support small inline PDFs.
- **Webhook verification**: Stripe webhooks are verified (enforced in non-debug); Apple notifications require `X-Apple-Notification-Secret`.

---

## Testing

See `docs/tests/README.md` for the PII test suite. Common commands:

```bash
python tests/test_basic_redaction.py
python tests/test_pii_receipt_redaction.py
python tests/test_pii_validation.py

# Requires server running
python tests/test_api_integration.py
```

---

## Deployment (TEE)

- `Dockerfile` builds the service and installs **tesseract-ocr** + **spaCy model**.
- `docker-compose.yml` runs:
  - `caddy-server` (reverse proxy)
  - `pryv-server` (this backend)
- The TEE deployment expects the Caddy config and env files to be injected via init params:
  - `Caddyfile`
  - `.env.caddy`
  - `.env`

### Oyster CVM deploy command
```bash
oyster-cvm deploy --instance-type r6g.2xlarge --wallet-private-key <privateKey> --duration-in-minutes 60 --docker-compose docker-compose.yml --init-params "Caddyfile:0:0:file:./Caddyfile" --init-params ".env.caddy:0:0:file:./.env.caddy" --init-params ".env:1:1:file:./.env" --init-params "subdomain_no:1:0:utf8:47"
```

See existing docs for deeper deployment guidance:
- `docs/MARLIN_DEPLOYMENT.md`
- `docs/guides/network-hardening-playbook.md`

---

## More documentation (deep dives)

This backend README is the canonical entrypoint; detailed guides live in `docs/`.

High-signal starting points:
- API integration: `docs/api/FRONTEND_API_GUIDE.md`
- Responses API notes: `docs/api/RESPONSES_API_IMPLEMENTATION_GUIDE.md`
- Web search: `docs/guides/WEB_SEARCH_GUIDE.md`
- Apple IAP: `docs/guides/APPLE_IAP_SERVER_INTEGRATION.md`
- PII redaction: `docs/TEXT_PII_REDACTION_README.md`, `docs/IMAGE_PII_REDACTION_README.md`, `docs/PDF_PII_REDACTION_README.md`
