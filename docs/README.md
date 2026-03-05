# 🐍 Pryv TEE Enclave

Secure Flask + Gunicorn application designed to run inside a Trusted Execution Environment (TEE) while brokering chat requests between a front-end client, Pinata IPFS storage, Stripe subscriptions, and multiple AI providers.

> **Start here**: see [`docs/root/README.md`](./root/README.md) for the canonical backend overview. This `docs/README.md` is the documentation index.

## 🧭 Repository Layout

### Core Application (Root Directory)
- `app.py` – primary Flask app: chat streaming (`POST /prompt`), chat/state CRUD, Stripe webhooks, and network-hardening aware responses.
- `ai_functions.py` – PII-aware prompt handling, streaming helpers, pricing calculations, and provider-specific logic for OpenAI, xAI (Grok), Anthropic, and Gemini.
- `models.py` – canonical model catalog with provider metadata, base URLs, and plan pricing.
- `pinata.py` – Pinata Cloud adapters for chats, histories, subscriptions, Stripe interaction, and controlled retries via `SecureHTTPXClient`.
- `secure_openai_client.py` / `secure_anthropic_client.py` / `secure_http.py` – network-hardening compliant HTTP clients wrapping `openai`, `anthropic`, and generic HTTP/S requests.
- `plans.py`, `user_functions.py`, `utils.py`, `data_structures.py` – plan limits, request accounting, helpers, and validation utilities.
- `crypto_functions.py` – wallet address hashing and signature verification.
- `templates/` – success/debug HTML helpers used by local and subscription flows.
- `static/` – static assets (logos, etc.).
- `Dockerfile`, `docker-compose*.yml`, `run_local.py`, `wsgi.py` – deployment and local bootstrap assets.

### Documentation (`docs/`)
- **docs/api/** – API guides and specifications
  - `FRONTEND_API_GUIDE.md` – comprehensive frontend integration guide
  - `RESPONSES_API_IMPLEMENTATION_GUIDE.md` – OpenAI Responses API implementation details
- **PII Preview/Approval**
  - `FRONTEND_PII_REDACTION_INTEGRATION.md` – PII controls + preview/approve workflow
- **docs/guides/** – implementation and feature guides
  - `network-hardening-playbook.md` – reference checklist the HTTP client wrappers implement
  - `chat-retrieval-guide.md` – chat history and retrieval patterns
  - `CHAT_PINNING_UI_GUIDE.md` – pin/unpin integration for mobile and web chat lists
  - `WEB_SEARCH_GUIDE.md` – web search integration guide
  - `GROK_SEARCH_IMPLEMENTATION.md` – xAI Grok search implementation
  - `MOBILE_APP_INTEGRATION.md` – mobile app integration patterns
  - `MOBILE_DEEP_LINK_GUIDE.md` – deep linking for mobile apps
- **docs/troubleshooting/** – debugging and troubleshooting resources
  - `OPENAI_PDF_FIX.md` – PDF handling issues and fixes
  - `IMAGE_VISION_TROUBLESHOOTING.md` – diagnosing image URL/data URI issues and limits
  - `FRONTEND_FIX_REQUIRED.md` – known frontend issues
- **docs/** – quick start guides
  - `README.md` – this file
  - `SUPPORTED_MODELS.md` – current backend-supported model IDs (synced with `models.py`)
  - `HARD_PAYWALL_FRONTEND_README.md` – frontend enforcement pattern for paid-only app access
  - `FRONTEND_CLAUDE_OPUS_4_6_INTEGRATION.md` – frontend updates required to add Claude Opus 4.6
  - `QUICK_START_WEB_SEARCH.md` – quick start for web search
  - `WEB_SEARCH_SETUP_COMPLETE.md` – web search setup completion guide
  - `GEMINI_3_OVERVIEW.md` – Gemini 3 model capabilities, APIs, and migration notes
  - `MARLIN_DEPLOYMENT.md` – instructions for deploying Pryv TEE on Marlin enclaves

### Scripts (`scripts/`)
- **scripts/admin/** – administrative and maintenance tools
  - `cleanup_chats.py` – purge all chat data from Pinata
  - `cleanup_subscriptions_and_duplicates.py` – dedupe user files and purge subscriptions
  - `debug_pinata_chats.py` – diagnostic tool for Pinata storage
- **scripts/dev/** – development utilities
  - `check_user_chats.py` – inspect user chat history
  - `check_user_limits.py` – verify free tier limits and spending
  - `simple_limit_checker.py` – demonstrate limit enforcement logic
  - `cost_calculator.py` – estimate API costs for text inputs
- **scripts/test/** – test and example scripts
  - `test_web_search.py` – test web search integration
  - `example_web_search.py` – simple web search example
  - `test_stripe_server.py` – minimal Stripe test server
- **scripts/deploy/** – deployment scripts
  - `build_push_arm64.sh` – build and push ARM64 Docker image
  - `get_server_url.sh` – retrieve server URL
  - `monitor_and_refuel.sh` – monitor and refuel Oyster enclave
  - `refuel.sh` – refuel enclave balance

### Repo hygiene helpers
- `scripts/dev/clean.sh` – remove caches/logs/bytecode; add `--with-test-outputs` to clear ignored redaction artifacts.
- `scripts/dev/install-hooks.sh` – point Git to `.githooks/` and make hook scripts executable.
- `.githooks/pre-commit` – runs `scripts/dev/pre-commit.sh` (syntax check + targeted pytest) before each commit; install via the script above.

## 🤖 AI Provider Integration
All AI calls share a hardened transport layer created by `create_secure_openai_client` using a customized `httpx` client that strips tracking headers, enforces TLS verification, and retries idempotent requests.

### OpenAI (Responses API)
- **Base URL**: `https://api.openai.com/v1` (default SDK target)
- **Endpoints used**:
  - `POST /responses` via `OpenAI.responses.create` for non-streaming tasks (summaries, titles).
  - `POST /responses` + server-sent events via `OpenAI.responses.stream` for streaming assistant replies in `stream_ai_response`.
- **Models**: `gpt-5.2` – defined in `models.py` with per-model pricing and plan metadata.
- **Token accounting**: uses local `tiktoken` encoders for OpenAI models; pricing is derived from model metadata in `calculate_price_for_text`.

### Usage examples (Node.js)

```javascript
import OpenAI from "openai";
const client = new OpenAI();

// 1) Web search with GPT-5.2
const resp1 = await client.responses.create({
  model: "gpt-5.2",
  tools: [{ type: "web_search" }],
  input: "What was a positive news story from today?",
});
console.log(resp1.output_text);

// 2) Add image for context (vision) using GPT-5.2
const resp2 = await client.responses.create({
  model: "gpt-5.2",
  input: [
    {
      role: "user",
      content: [
        { type: "input_text", text: "what is in this image?" },
        {
          type: "input_image",
          image_url: "https://upload.wikimedia.org/wikipedia/commons/thumb/d/dd/Gfp-wisconsin-madison-the-nature-boardwalk.jpg/2560px-Gfp-wisconsin-madison-the-nature-boardwalk.jpg",
          detail: "auto",
        },
      ],
    },
  ],
});
console.log(resp2.output_text ?? resp2);

// 3) Streaming
const response = await client.responses.create({
  model: "gpt-5.2",
  instructions: "You are a helpful assistant.",
  input: "Hello!",
  stream: true,
});
for await (const event of response) {
  console.log(event);
}
```

### xAI / Grok (Responses API)
- **Base URL**: `https://api.x.ai/v1` (configured per-model in `models.py`).
- **Endpoints used**:
  - `POST /responses` via `OpenAI.responses.create` and `.stream` for Grok chat responses when `provider == "xai"`.
  - `POST /tokenize-text` for server-side token counting when calculating usage costs.
- **Models**: `grok-4-1-fast-reasoning` – defined in `models.py` with per-model pricing and plan metadata.
- **Streaming behaviour**: chunks are converted into word arrays before being sent to the client to support incremental billing and budget enforcement inside `stream_ai_response`.

### Anthropic (Messages API)
- **Base URL**: `https://api.anthropic.com`
- **Endpoints used**:
  - Streaming via `Anthropic.messages.stream` for assistant replies in `stream_ai_response`.
- **Models**: `claude-sonnet-4-6`, `claude-opus-4-6` – defined in `models.py` with pricing and web search support.
- **Vision**: the backend converts `images` into base64 blocks for Anthropic when using `data:` URLs or fetches `https:` images and encodes them server-side.
- **Tools**: when `tools` includes `web_search`, the server maps it to Anthropic's `web_search_20250305` tool.

### Google Gemini (REST)
- **Base URL**: `https://generativelanguage.googleapis.com`
- **Endpoints used**:
  - Streaming via `models/{id}:streamGenerateContent?alt=sse&key=...` using server-side SSE in `stream_ai_response`.
  - Non-streaming via `models/{id}:generateContent`.
- **Models**: `gemini-3.1-pro-preview` – defined in `models.py`.
- **Grounding & URL Context**: when `tools` includes `web_search`, the server enables Google Search grounding. When `urls` are provided, the server hints Gemini's UrlContext tool.
- **Metadata**: final NDJSON line may include `geminiMetadata` (grounding/url context/usage). It can also be fetched via `GET /prompt/metadata?requestId=...` shortly after the stream.

### Prompt Preparation & PII Controls
- Prompts are scrubbed with Microsoft Presidio (`AnalyzerEngine`) before dispatch to either provider.
- Placeholders are merged and tracked per chat, allowing deterministic reinsertion of PII after responses.
- Title (`generate_title`) and summary (`generate_summary`) helpers reuse the same provider abstraction but swap model IDs for best latency/cost trade-offs.

#### Presidio configuration
- Install extras:
  - `pip install presidio-anonymizer presidio-image-redactor pillow`
  - spaCy model: `python -m spacy download en_core_web_lg`
- Env flags:
  - `PII_SCORE_THRESHOLD` (default `0.35`; range `0.0–1.0`; lower = more aggressive, higher = stricter)
  - `PII_ENTITIES` (comma-separated allowlist to restrict detection, e.g. `PERSON,EMAIL_ADDRESS,PHONE_NUMBER`)
  - `PII_IMAGE_REDACTION` (`1` = ON/default, `0` = OFF; controls server-side image OCR redaction)
  - `PII_JSON_MODE` (`1` = ON; anonymize only string values inside JSON while preserving structure)
  - `PII_STYLE` (`placeholders` | `labels`): text style for anonymization; media is masked (overlay reserved for future)

Notes:
- PDF redaction runs server-side by default using the same Presidio pipeline (text layer first, raster fallback). Clients can override with `skipPiiRedaction.pdf` for trusted flows.
- Ensure spaCy model and OCR are available: `en_core_web_lg` for Presidio (spaCy), and Tesseract for OCR-based image redaction when enabled.
- Image redaction applies to both `data:` and `https:` URLs; `https:` images are fetched server-side and converted to `data:` after redaction.
- PDF redaction attempts text-layer redactions first; on failure, it rasterizes pages, redacts images, and rebuilds a PDF.
- If image redaction fails, requests fail closed by default. Use `PII_IMAGE_FAIL_OPEN=1` only in controlled environments to allow image pass-through.


## 🧪 Local Development
1. **Python environment**
   ```bash
   python -m venv venv
   source venv/bin/activate  # Windows: venv\Scripts\activate
   pip install --upgrade pip
   pip install -r requirements.txt
   ```
2. **Environment variables**: copy `.env` from your secrets store (see list below).
3. **Run the server**
   - Simplest: `python run_local.py` (loads `.env`, binds to `0.0.0.0:8000`, disables Flask reloader).
   - Alternatively: `FLASK_APP=app:create_app flask run --debug`.
4. **Manual testing**: open `http://localhost:8000/stripe-test` (DEBUG only) to exercise billing integrations.

## ⚙️ Configuration & Secrets
| Variable | Purpose |
| --- | --- |
| `OPENAI_API_KEY` | Server-side key for OpenAI Responses API. |
| `XAI_API_KEY` | Key for xAI Grok endpoints (`responses`, `tokenize-text`). |
| `CLAUDE_API_KEY` | Server-side key for Anthropic Messages API. |
| `PNT_GATEWAY_HOST`, `PNT_JWT` | Pinata gateway hostname and JWT for authenticated API access. |
| `PLAN_MAX_USD_SPENT_FREE/BASIC/PRO` | Monthly USD caps per tier, used during request pre-flight checks. |
| `STRIPE_SECRET_KEY` | Server-side Stripe API key for subscription management. |
| `STRIPE_WEBHOOK_SECRET` | Signature verification for incoming webhook events. |
| `STRIPE_PRICE_ID_BASIC/PRO`, `STRIPE_PRODUCT_ID_BASIC/PRO` | Plan metadata surfaced to the front-end. |
| `PNT_CHATS_GROUP_ID`, `PNT_CHAT_HISTORIES_GROUP_ID`, `PNT_USER_SUBSCRIPTIONS_GROUP_ID`, `PNT_USERS`, `PNT_ERROR_LOGS` | Optional overrides for existing Pinata group IDs (autocreated when absent). |
| `SYSTEM_PROMPT`, `TITLE_SYSTEM_PROMPT`, `SUMMARY_SYSTEM_PROMPT` | Optional overrides for default system prompts. |
| `CONTEXT_TOKEN_BUDGET` | Max tokens preserved from conversation context when sending follow-up prompts. |
| `DISABLE_STRIPE_LOGS` | Suppresses verbose Stripe debug logs when set to `1`. |
| `STREAM_MIN_BUFFER_CHARS` | Stream flush threshold (chars). Lower values reduce perceived latency. Default: `16`. |
| `STREAM_FLUSH_MS` | Stream flush cadence (ms). Forces periodic flush even with small buffers. Default: `25`. |
| `STREAM_EAGER_FIRST_CHUNK` | Flush the first chunk as soon as a word boundary appears. Default: `1`. |

> Tip: `app.py` enforces that missing critical variables raise during DEBUG sessions, making misconfiguration obvious while developing locally.

## 🛠️ Core Request Flow (`POST /prompt`)
1. Validate payload shape, enforce UUID/string length, rate-limit basics.
2. Normalize wallet-based `user_id`s through `salt_wallet_address`.
3. Retrieve or create user/chat documents via Pinata and append user messages unless `no_save` is requested.
4. Redact PII with Presidio, merge placeholders, optionally bypass redaction in debug scenarios.
5. Estimate cost (`calculate_price_for_text`) and stop immediately if the projected spend exceeds the user’s plan limit.
6. Stream provider output chunk-by-chunk, recomputing spend for each chunk before emitting to the client. Limits are enforced mid-stream to prevent overspend.
7. Persist assistant message, update usage counters, generate summaries if the message is long, and sync updated documents back to Pinata.
   - On persistence failure, the server keeps the assistant message in a short-lived in-memory overlay and retries background persistence so `GET /chat` remains consistent.

## 📡 API Reference

- User
  - `GET /user-hash?walletAddress=<addr>&message=<msg>&signature=<sig>` → `{ user_hash }` after on-chain style signature verification.
  - `GET /user?userHash=<id>` → `{ user: { tier, requestsLeft, usdSpentInPeriod, maxUsdSpent, usdLeftInPeriod, timeUntilReset, daysUntilReset } }`.

- Chat
  - `POST /prompt` (Content-Type: application/json)
    - Request body (camelCase on wire; server normalizes to snake_case internally):
      - `message`: `{ id: string, content: string, role: "user"|"assistant", createdAt: number }`
      - `modelId`: string (must exist in `models.py`)
      - `userId`: string (≥10 chars; ETH addresses are salted to user hash)
      - `chatId`: string (≥10 chars)
      - Optional: `context`: string; `tools`: `[{ type: string }]` or `[string]`; `images`: `[{ url: string, detail?: "low"|"high"|"auto" }]`; `urls`: `string[]` (Gemini URL Context); `pdfs`: `[{ base64: string, fileName?: string }]`; `attachmentIds`: `string[]` (OpenAI file IDs); `noSave`: boolean; `noPiiRedaction`: boolean (legacy); `skipPiiRedaction`: boolean or `{ text?: boolean, pdf?: boolean, image?: boolean }`; `piiEntities`: `string[]`; `piiConfig`: object
    - Streaming response: `application/x-ndjson` lines
      - First line: `{ piiParameters, assistantMessageId, jobId, requestId }`
      - Stream lines: `{ w: ["array", "of", "words"] }`
      - Slow TTFT hint (rare): `{ status: "stillWorking", ttftMs }`
      - Final line: `{ complete: true, limitReached?, geminiMetadata? }` or `{ error: { code, message } }`
    - Vision/image input rules:
      - Up to 5 images; each item must be `{ url, detail? }`
      - `data:` URIs allowed up to ~1.5 MiB (decoded payload)
      - Only `https://` URLs; max URL length 8192; `detail` must be one of `low|high|auto`
      - Vision is supported for OpenAI, xAI, Anthropic, and Gemini providers
    - PDF input rules:
      - Max `pdfs` per request: `3`; combined payload limit: `35 MiB`.
      - Anthropic: ≤32 MiB per file and ≤100 estimated pages.
      - Gemini: ≤15 MiB per file.
      - xAI: inline `pdfs` are converted to inline JPEG page images (first 8 pages) before provider calls.
      - OpenAI: inline `pdfs` are converted to `input_file` parts; `attachmentIds` are also accepted for pre-uploaded files.
      - Note: for each `pdfs` item the server accepts either `base64` or `base_64` as the key for backward-compatibility with request key normalization.
  - `GET /chat?userId=<id>&chatId=<id>` → returns chat document
  - `DELETE /chat` (JSON body: `{ userId, chatId }`) → 204
  - `GET /chat-history?userId=<id>` → `[{ id, title, createdAt, updatedAt }]`
  - `DELETE /chat-history` (JSON body: `{ userId }`) → 204
  - `GET /prompt/metadata?requestId=<id>` → returns `geminiMetadata` for recent Gemini requests (ephemeral)

- Stripe
  - `GET /stripe/prices` → `{ prices: { tier: priceId } }`
  - `GET /stripe/price-details` → details for configured price IDs (amount, currency, interval)
  - `GET /subscription-status?userId=<id>` → `{ has_subscription, status, tier, ui_state, expires_at, ... }`
  - `GET /subscription-details?userId=<id>` → latest subscription object from Stripe
  - `POST /stripe/create-checkout-session` → JSON `{ userId, priceId? , tier? }` returns `{ sessionId, url }`
  - `POST /api/subscribe` → alias to checkout-session
  - `GET /stripe/user-data/<user_id>` → consolidated subscription snapshot from IPFS
  - `POST /stripe/create-portal-session` → JSON `{ userId? , subscriptionId? , returnUrl? }` returns `{ url }`
  - `POST /stripe/webhook` → Stripe webhooks handler (signature verification enforced when not in DEBUG)
  - `POST /stripe/webhook/test` → DEV-only; seeds a mock active subscription
  - `GET /success` and `GET /cancel` → post-checkout flows (in DEBUG, success auto-stores subscription)

### 🔐 Security & Headers
- CORS is enabled, and security headers are set on all responses: `X-Content-Type-Options`, `X-Frame-Options`, `X-XSS-Protection`, `Referrer-Policy`, `Permissions-Policy`, `Content-Security-Policy`, `Strict-Transport-Security`, and `X-Permitted-Cross-Domain-Policies`. Server identification headers are stripped.
- The network hardening rationale is documented at `/network-hardening-playbook.md`.

### 🧩 PII Redaction & Titles/Summaries
- Prompts are analyzed with Microsoft Presidio and placeholders like `<EMAIL_ADDRESS_1>` are inserted. Placeholders are deterministically merged across the chat and reinserted into outputs.
- Title and summary generation use dedicated models (`grok-4-1-fast-reasoning` for titles, `gpt-5.2` for summaries) with swappable prompts via environment variables.

## 📦 Deployment Notes
- **Gunicorn**: `Dockerfile` installs model dependencies (SpaCy `en_core_web_lg`) and serves via `gunicorn wsgi:app` with threaded workers.
- **Docker image**: build/push script `build_push_arm64.sh` targets ARM to line up with Oyster CVM requirements.
- **Oyster CVM**: `docker-compose.yml` runs two services inside the enclave (Caddy reverse proxy + `pryv-server`), with `.env` and Caddy config injected through enclave init parameters (see existing CLI commands in `README` history or `deployment_info.txt`).

## 🔧 Utilities & Maintenance

All utility scripts are organized in the `scripts/` directory:

- **Admin tools** (`scripts/admin/`):
  - `cleanup_chats.py` – purge all chat data from Pinata
  - `cleanup_subscriptions_and_duplicates.py` – dedupe user files and purge subscriptions
  - `debug_pinata_chats.py` – diagnostic tool for Pinata storage

- **Development tools** (`scripts/dev/`):
  - `check_user_chats.py` – inspect user chat history
  - `check_user_limits.py` – verify free tier limits and spending
  - `simple_limit_checker.py` – demonstrate limit enforcement logic
  - `cost_calculator.py` – estimate API costs for text inputs

- **Test scripts** (`scripts/test/`):
  - `test_web_search.py` – test web search integration
  - `example_web_search.py` – simple web search example
  - `test_stripe_server.py` – minimal Stripe test server

- **Deployment scripts** (`scripts/deploy/`):
  - `build_push_arm64.sh` – build and push ARM64 Docker image
  - `monitor_and_refuel.sh`, `refuel.sh` – Oyster enclave lifecycle management

Note: All scripts in the `scripts/` subdirectories automatically add the project root to their Python path, so they can import from the main application modules regardless of where they're executed from.

## 📚 Further Reading

All documentation is organized in the `docs/` directory:

- **API Documentation** (`docs/api/`):
  - `FRONTEND_API_GUIDE.md` – comprehensive frontend integration guide
  - `RESPONSES_API_IMPLEMENTATION_GUIDE.md` – guidance for using OpenAI Responses API and streaming

- **Implementation Guides** (`docs/guides/`):
  - `network-hardening-playbook.md` – detailed rationale for the secure client configuration
  - `WEB_SEARCH_GUIDE.md` – web search integration patterns
  - `MOBILE_APP_INTEGRATION.md` – mobile app integration guide
  - `chat-retrieval-guide.md` – chat history retrieval patterns

- **Troubleshooting** (`docs/troubleshooting/`):
  - `IMAGE_VISION_TROUBLESHOOTING.md` – diagnosing image URL/data URI issues and limits
  - `OPENAI_PDF_FIX.md` – PDF handling fixes
  - `FRONTEND_FIX_REQUIRED.md` – known frontend issues

- **Testing Tools** (`templates/`):
  - `debug_prompt.html` & `stripe_test.html` – manual QA utilities for development

## 💻 Frontend Integration

### Streaming chat from TypeScript (NDJSON)

```ts
type StreamEvent =
  | { piiParameters: Record<string, string>; assistantMessageId: string; jobId: string; requestId: string }
  | { w: string[] }
  | { status: 'stillWorking'; ttftMs: number }
  | { complete: true; limitReached?: boolean; geminiMetadata?: any }
  | { error: { code: string; message: string } };

export async function streamPrompt(baseUrl: string, body: any, onChunk: (text: string) => void) {
  const res = await fetch(`${baseUrl}/prompt`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`);
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let idx;
      while ((idx = buffer.indexOf('\n')) >= 0) {
        const line = buffer.slice(0, idx).trim();
        buffer = buffer.slice(idx + 1);
        if (!line) continue;
        const evt = JSON.parse(line) as StreamEvent;
        if ('w' in evt) onChunk(evt.w.join(' '));
        if ('error' in evt) throw new Error(evt.error.message || 'stream error');
        if ('complete' in evt) return;
      }
    }
  } finally {
    reader.releaseLock();
  }
}
```

Examples:
- Web search: include `tools: [{ type: 'web_search' }]` for models with `supports_web_search`.
- Images (vision): include `images: [{ url, detail?: 'auto'|'low'|'high' }]`.
- Gemini URL context: include `urls: string[]`; final line may include `geminiMetadata`. You can also GET `/prompt/metadata?requestId=...`.

Local dev CORS: allowed origins are `http://localhost:8743`, `http://127.0.0.1:8743`, `http://localhost:8473`, `http://127.0.0.1:8473`, and `http://localhost:1147`. Use `http://127.0.0.1:8000` as base URL.

### Minimal request builder

```ts
export function buildPromptBody(params: {
  content: string; modelId: string; userId: string; chatId: string; context?: string;
  webSearch?: boolean; images?: Array<{ url: string; detail?: 'low' | 'high' | 'auto' }>;
  urls?: string[]; pdfs?: Array<{ base64: string; fileName?: string }>;
}) {
  return {
    message: { id: crypto.randomUUID(), content: params.content, role: 'user' as const, createdAt: Date.now() },
    modelId: params.modelId, userId: params.userId, chatId: params.chatId,
    context: params.context,
    tools: params.webSearch ? [{ type: 'web_search' }] : undefined,
    images: params.images && params.images.length > 0 ? params.images : undefined,
    urls: params.urls && params.urls.length > 0 ? params.urls : undefined,
    pdfs: params.pdfs && params.pdfs.length > 0 ? params.pdfs : undefined,
  };
}
```

### Media inputs (images and PDFs)
- Images: supported for OpenAI, xAI, Anthropic, and Gemini. Use small `data:` URLs (≤~1.5 MiB decoded) or `https:` URLs (≤8192 chars). Up to 5 images.
- PDFs:
  - Max `pdfs` per request: `3`; combined payload limit: `35 MiB`.
  - Anthropic: inline base64 `pdfs` supported (≤32 MiB/file, ≤100 pages).
  - Gemini: inline base64 `pdfs` supported (≤15 MiB/file).
  - xAI: inline `pdfs` accepted; server converts to JPEG page images (first 8 pages) before sending.
  - OpenAI: inline `pdfs` are supported via server-side `input_file` conversion; `attachmentIds` are also accepted.
  - Note: for each `pdfs` item, the server accepts either `base64` or `base_64` as the key to accommodate snake_case normalization on the wire.

### Error cases to handle in UI
- 400 invalid parameters (unsupported model/tools/vision, image/PDF constraints)
- Final `{ "complete": true, "limitReached": true }`
- Transient network interruptions during NDJSON

## 🗺️ Planned
- File uploads and attachments for OpenAI via `POST /files/upload` + `attachmentIds`
- File management endpoints: list and delete user files
- Image generation endpoints
- Structured output endpoint
