# Pryv TEE Docs

This file is the docs index. For the backend overview, start with `docs/root/README.md`.

## What changed recently

The codebase now centers around a broader API and billing surface than older docs implied:

- The active model catalog is `gpt-5.4`, `gpt-5.4-pro`, `grok-4-1-fast-reasoning`, `claude-sonnet-4-6`, `claude-opus-4-6`, and `gemini-3.1-pro-preview`.
- `POST /prompt` supports wallet auth or API-key auth, NDJSON streaming, async jobs via `Prefer: respond-async`, cancellation via `POST /prompt/cancel`, and multipart video uploads that are summarized into prompt context.
- PII handling now includes a preview-and-approve flow: `POST /pii/preview` and `POST /pii/approve`.
- The public developer API is first-class: `GET /v1/models`, `POST /v1/chat/completions`, `POST /v1/pii/preview`, plus `/api/v1/keys` and `/api/v1/billing/*`.
- Billing is split between app subscriptions and prepaid public API credits.
- Minting and rewards are currently disabled in runtime code; mint endpoints return `410`.

## Canonical entry points

- `docs/root/README.md`: backend overview, architecture, auth, billing, jobs, deployment, and security caveats.
- `docs/PUBLIC_API_README.md`: public API keys, prepaid credits, OpenAI-compatible chat completions, and billed PII preview.
- `docs/HARD_PAYWALL_FRONTEND_README.md`: app-only paid access flow for `/prompt`.
- `docs/tests/README.md`: current automated test surface.
- `docs/TEXT_PII_REDACTION_README.md`, `docs/IMAGE_PII_REDACTION_README.md`, `docs/PDF_PII_REDACTION_README.md`: current redaction behavior and limits.
- `docs/OPENAI_INFERENCE_PII_README.md`: reviewer-facing summary of OpenAI-path privacy controls and known gaps.

## Main code files

- `app.py`: Flask routes for app chat, public API, subscriptions, Apple IAP, jobs, and webhooks.
- `ai_functions.py`: provider dispatch, stream chunking, pricing, and prompt/title/summary helpers.
- `models.py`: canonical model catalog and pricing metadata.
- `pinata.py`: Pinata/IPFS storage, TTL caches, prompt-job persistence, API accounts, ledgers, and API keys.
- `crypto_functions.py`, `wallet_auth.py`, `api_auth.py`: wallet auth, salted user IDs, and API-key auth.
- `secure_openai_client.py`, `secure_anthropic_client.py`, `secure_http.py`: outbound transport hardening.

## API surfaces

### App/internal API

- `POST /prompt`
- `POST /pii/preview`
- `POST /pii/approve`
- `POST /prompt/cancel`
- `GET /jobs`
- `GET /jobs/<job_id>`
- `GET /chat`
- `GET /chat-history`
- Stripe, Apple IAP, and mobile-helper endpoints

### Public developer API

- `GET /v1/models`
- `GET /v1/models/<model_id>`
- `POST /v1/chat/completions`
- `POST /v1/pii/preview`
- `GET|POST|DELETE /api/v1/keys`
- `GET|POST /api/v1/billing/*`

## Feature guides

- `docs/api/FRONTEND_API_GUIDE.md`: end-to-end frontend integration for the main app routes.
- `docs/api/RESPONSES_API_IMPLEMENTATION_GUIDE.md`: Responses API mapping and provider behavior.
- `docs/guides/WEB_SEARCH_GUIDE.md`: web search across supported providers.
- `docs/guides/EXPO_REACT_NATIVE_SUBSCRIPTIONS.md`: current Expo React Native subscription architecture.
- `docs/guides/chat-retrieval-guide.md`: chat-history retrieval patterns.
- `docs/guides/network-hardening-playbook.md`: proxy and transport hardening expectations.

## Testing and troubleshooting

- `docs/tests/README.md`: auth, streaming, PII preview/approval, model-catalog, billing-math, webhook, and redaction tests.
- `docs/test_data/README.md`: receipt and image fixtures used by the redaction suite.
- `docs/troubleshooting/MOBILE_AUTH_PROPER_FIX_README.md`: mobile wallet-auth contract.
- `docs/troubleshooting/FRONTEND_AUTH_REQUEST_FIX_README.md`: fast-path chat retrieval and request-shaping guidance.
- `docs/troubleshooting/OPENAI_PDF_FIX.md` and `docs/troubleshooting/IMAGE_VISION_TROUBLESHOOTING.md`: media-specific debugging.

## Security review

Before making strong privacy or TEE claims, read `docs/root/TEE_SERVER_SECURITY_REVIEW_2026-03-05.md`.

Important repo-visible caveats from that review:

- text redaction can fail open on exception paths
- redaction bypass flags are still accepted from callers
- chats are persisted to Pinata as plaintext JSON
- `GET /prompt/metadata` is not yet authenticated in current runtime code
- `GET /api/mobile/subscription-status` is not yet authenticated in current runtime code
- enclave attestation and attested secret release are not evidenced in this repo

## Local development

```bash
python -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
python -m spacy download en_core_web_lg
python run_local.py
```

If you work on image/PDF redaction, install Tesseract locally as well.
