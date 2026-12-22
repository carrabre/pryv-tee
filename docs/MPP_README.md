# Machine-payment gateway (MPP)

`mpp-gateway/` is a Node service that is meant to let programs pay per request with the Machine Payments Protocol instead of an API key.

> [!CAUTION]
> The gateway is not ready for real payments, and nobody can pay with it today. The [enclave deployment](NITRO_DEPLOYMENT.md#7-feature-impact) does not run it either.

## Not ready for real payments

**What works today**

- The two free routes, `GET /mpp/v1/models` and `GET /mpp/v1/chat/completions/capabilities`.
- With `MPP_TEMPO_*` settings the gateway does not start. It says that Tempo payments are switched off.
- With only the Stripe settings it starts, but every paid route fails: the two one-shot routes with `400`, because the currency's decimals are missing in the payment request, and the chat with `500`.
- If a required setting is missing, it stops with one line that names it: `MPP_SECRET_KEY`, `MPP_INTERNAL_SHARED_SECRET`, `STRIPE_SECRET_KEY` or `MPP_STRIPE_NETWORK_ID`.

**Do not repair the start alone.** A review of the payment code found that it must not handle money as it is. Before it can, it needs

- a lasting record of used payments that all requests and restarts share;
- a payment that is tied to the person who made it, and one account for each verified payer;
- one amount that gateway and backend both use and check;
- a free check of the request before the charge, and a way to refund;
- prices above the payment provider's minimum (the preview's $0.05 is below Stripe's $0.50);
- version 0.8.2 or newer of the `mppx` library: with 0.4, a client can raise the gas that a server pays for it (GHSA-vc9j-9wph-qghj, GHSA-727h-3vm5-qwq6).

The alternative is to remove it. The rest of this page describes the intended behaviour, for whoever takes this on.

## Routes

| Route | Payment | What it is meant to do | Status |
| --- | --- | --- | --- |
| `GET /health` | free | State of the gateway | works |
| `GET /mpp/v1/models` | free | Model ids, like `GET /v1/models` | works |
| `GET /mpp/v1/chat/completions/capabilities` | free | Request fields and redaction types | works |
| `POST /mpp/v1/pii/preview` | one charge of $0.05 | Redacted preview, like [`/v1/pii/preview`](PUBLIC_API_README.md#post-v1piipreview) | switched off |
| `POST /mpp/api/v1/keys` | one charge of `usdAmount` | Credits the payer and returns a new API key. Takes the [limits of a key](PUBLIC_API_README.md#limits-of-a-key) as well | switched off |
| `POST /mpp/v1/chat/completions` | Tempo session | Streams a chat and charges while it runs. `stream: true` is required | switched off |

The preview and the chat take the same body as [`POST /v1/chat/completions`](PUBLIC_API_README.md#post-v1chatcompletions), including `piiEntities` and `piiConfig`. Redaction cannot be switched off here either. API keys do not work on `/mpp/*`.

## How a call travels

1. A client calls `/mpp/*`. A reverse proxy that you set up yourself passes it to the gateway. This repository has no configuration for it.
2. The gateway answers `402` with a payment request and checks the payment with `mppx`.
3. It signs the original body and forwards it to `/internal/mpp/*` of the backend, over plain HTTP on `127.0.0.1:${PARENT_PROXY_PORT:-5000}`. The enclave answers only TLS there, so the gateway cannot work with it.
4. The backend checks the signature, redacts, asks the model and answers with NDJSON events (`input_charge`, `delta`, `done`, `error`).
5. The gateway turns them into server-sent events and charges the session as usage arrives.

**The signature** is an HMAC-SHA256 with `MPP_INTERNAL_SHARED_SECRET` over these values, joined with newlines: the method, the path with its query, and the headers `X-Pryv-Mpp-Ts`, `-Nonce`, `-Body-Sha256`, `-Payer-Source`, `-Payment-Method`, `-Challenge-Id` and, if sent, `-Payment-Reference`. It is valid for five minutes, and each nonce is accepted once by all workers together. Nothing else keeps outsiders away from `/internal/mpp/*`: use at least 32 random bytes, and block the path in your proxy. Release gateway and backend together, because they must agree on what is signed.

**One payment buys one key and one credit.** When the same payment is reported again, the backend answers `409 key_already_issued` with the `key_id`, or the key itself if the first attempt could not store it. The key is shown only once.

## Prices

A chat is meant to cost the [provider's price per token](SUPPORTED_MODELS.md#current-server-pricing) without the margin of the prepaid API. Tokens are estimated from the redacted text. Limits: 60 requests and 100,000 tokens per minute and payer (`MPP_DEFAULT_RPM`, `MPP_DEFAULT_TPM`), then `429` with `Retry-After`.

## Events of a chat stream

| Event | Content |
| --- | --- |
| `message` | OpenAI-style chunks, then `[DONE]` |
| `pryv.usage` | Tokens and cost at the end |
| `payment-need-voucher` | The session needs a higher voucher to go on |
| `payment-receipt` | Final receipt |

A parser for OpenAI's stream is not enough: a client has to answer `payment-need-voucher`. `mpp-gateway/scripts/session-smoke.mjs` shows how, with `sessionManager(...).sse(...)` from `mppx`. It needs Tempo payments, so it cannot run today.

## Start it

[Configuration](CONFIGURATION.md#payment-gateway) lists all settings.

```bash
cd mpp-gateway && npm ci && node src/server.mjs
```

```bash
curl -sS http://127.0.0.1:3001/health
```

```json
{"ok": true, "gateway": "mpp", "configured": true, "settlementConfigured": false}
```

The gateway keeps channels, sessions, settlements and usage in its SQLite file (`MPP_SQLITE_PATH`), with the payers' wallets. The backend stores only salted account ids.

## Errors

| Status | Meaning |
| --- | --- |
| `400 invalid_params`, `invalid_model` | The body is wrong, or `stream: true` is missing |
| `402` | No valid payment yet, or the voucher is used up |
| `429` | Too many requests or tokens |
| `503 mpp_not_configured` | A setting is missing |
| `401`, `503` between gateway and backend | Missing, stale, wrong or repeated signature, or the nonce store cannot be read |

## Tests

```bash
cd mpp-gateway && node --test test/start.test.mjs
python -m pytest tests/test_mpp_internal_routes.py
```

The first checks that a missing setting stops the gateway with one line, that Tempo payments cannot be switched on, and that outgoing connections follow `PRYV_TLS_MODE`. The second checks the backend's side: signatures, nonces, one key per payment, redaction and the stream.
