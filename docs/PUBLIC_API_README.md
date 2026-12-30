# Public API

The developer API under `/v1/*`: chat with a model, a redaction preview, and redaction alone. A program signs in with an API key and pays with prepaid credits. This is separate from the app's subscription: a plan does not pay for API calls, and credits do not unlock the app.

- [Quick start](#quick-start)
- [What a key can and cannot do](#what-a-key-can-and-cannot-do)
- [Create, list and revoke keys](#create-list-and-revoke-keys)
- [Credits and prices](#credits-and-prices)
- [Models](#models)
- [`POST /v1/chat/completions`](#post-v1chatcompletions)
- [`POST /v1/pii/preview`](#post-v1piipreview)
- [`POST /v1/pii/redact`](#post-v1piiredact)
- [Redaction](#redaction)
- [Limits](#limits)
- [Errors](#errors)

## Quick start

```bash
export PRYV_API=https://api.example.com
export PRYV_API_KEY=pryv_your_key

curl -sS "$PRYV_API/v1/chat/completions" \
  -H "Authorization: Bearer $PRYV_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "gpt-6.2-sol",
    "messages": [{"role": "user", "content": "I am Ada Lovelace, ada@example.com. Say hello to me."}]
  }'
```

The model gets `I am <PERSON_1>, <EMAIL_ADDRESS_1>. Say hello to me.` The answer comes back with the real values in place of the labels:

```json
{
  "id": "chatcmpl-...",
  "object": "chat.completion",
  "created": 1797956788,
  "model": "gpt-6.2-sol",
  "choices": [
    {"index": 0, "message": {"role": "assistant", "content": "Hello Ada Lovelace!"}, "finish_reason": "stop"}
  ],
  "usage": {"prompt_tokens": 21, "completion_tokens": 5, "total_tokens": 26}
}
```

OpenAI's client libraries work for the [fields that are supported](#post-v1chatcompletions):

```python
import os
from openai import OpenAI

client = OpenAI(base_url=f"{os.environ['PRYV_API']}/v1", api_key=os.environ["PRYV_API_KEY"])
answer = client.chat.completions.create(
    model="gpt-6.2-sol",
    messages=[{"role": "user", "content": "I am Ada Lovelace. Say hello to me."}],
    extra_body={"piiEntities": ["PERSON", "EMAIL_ADDRESS"]},  # Pryv's own fields
)
print(answer.choices[0].message.content)
```

## What a key can and cannot do

| A key can | A key cannot |
| --- | --- |
| call `/v1/*` and spend the credits of its account | read or write the account's chats, prompts, profile, subscription or billing. Every such route answers `403 WALLET_AUTH_REQUIRED` |
| be limited in requests and tokens per minute, in spending per day and in time | create or revoke keys, or buy credits. That needs a [wallet signature](PRYV_TEE_API.md#signing-a-request-with-a-wallet) |
| choose which types of personal data are hidden | switch redaction off |

Everyone who uses a key counts as its owner. An app that serves several people with one key shares its limits among them, and [reused results](TEXT_PII_REDACTION_README.md#time-limits-memory-and-reuse) too. Keep the key on your server.

A release that serves only [attested requests](SEALED_INFERENCE.md#enforcement) refuses the three `POST` routes with `403 VERIFIED_INFERENCE_REQUIRED`.

## Create, list and revoke keys

These routes need a wallet signature in the JSON body, or in the query for `GET`: `walletAddress`, `message` and `signature`. The [API reference](PRYV_TEE_API.md#signing-a-request-with-a-wallet) describes the text to sign.

```js
// keys.mjs, for Node 22 or newer after `npm install viem`
import { randomUUID } from 'node:crypto'
import { generatePrivateKey, privateKeyToAccount } from 'viem/accounts'

const API = process.env.PRYV_API
const wallet = privateKeyToAccount(process.env.WALLET_PRIVATE_KEY ?? generatePrivateKey())

async function account(method, path, action, body = {}, keyId = '') {
  const message = `Pryv API key mgmt | action=${action} | keyId=${keyId} | nonce=${randomUUID()} | ts=${new Date().toISOString()}`
  const auth = { walletAddress: wallet.address, message, signature: await wallet.signMessage({ message }) }
  const url = new URL(path, API)
  if (method === 'GET') url.search = new URLSearchParams({ ...body, ...auth })
  const response = await fetch(url, {
    method,
    headers: { 'content-type': 'application/json' },
    body: method === 'GET' ? undefined : JSON.stringify({ ...body, ...auth }),
  })
  if (!response.ok) throw new Error(`${path}: ${response.status} ${await response.text()}`)
  return response.json()
}

const key = await account('POST', '/api/v1/keys', 'create', { name: 'Server', dailySpendLimitUsd: 5, expiresInDays: 90 })
console.log(key.api_key.slice(0, 5), key.rate_limit_rpm, key.rate_limit_tpm, key.daily_spend_limit_usd)

const { url } = await account('POST', '/api/v1/billing/checkout', 'checkout', { usdAmount: 25 })
console.log('Pay here:', url)
console.log(await account('GET', '/api/v1/billing/balance', 'balance'))
console.log(await account('GET', '/api/v1/billing/ledger', 'ledger', { yearMonth: '2026-12' }))

console.log((await account('GET', '/api/v1/keys', 'list')).keys.length, 'key')
console.log(await account('DELETE', `/api/v1/keys/${key.key_id}`, 'revoke', {}, key.key_id))
```

- **The key is shown once,** in `api_key`. The server stores only hashes of it.
- **Revoking** works at once in all worker processes. The answer is `{"success": false}` for an unknown id.
- **A new key ends in a tag** that only the server can compute, so a made-up key is refused without a storage call. Keys from before the tag keep working. Each worker looks up at most 30 keys a minute that turn out not to exist. Past that, one listing a minute tells which keys exist, and a key without the tag that is not in it gets `429 rate_limited` with `Retry-After`.

### Limits of a key

`POST /api/v1/keys` accepts `rateLimitRpm`, `rateLimitTpm`, `dailySpendLimitUsd` and `expiresInDays` (or the snake_case names). No key is unlimited:

| Setting | Left out | Smallest | Largest |
| --- | --- | --- | --- |
| Requests per minute | 60 | 1 | 300 (`MAX_API_KEY_RPM`) |
| Tokens per minute | 100,000 | 1,000 | 1,000,000 (`MAX_API_KEY_TPM`) |
| Spend per UTC day | no cap | 0, which refuses every paid call | the balance |

Higher rates are lowered to the largest value. The answer contains the limits that apply. Calls that run at the same moment can pass the daily cap by what they cost.

Every `/v1/*` call with a key counts as a request. Tokens are estimated before the call, from the length of the messages plus `max_tokens`. The headers `X-RateLimit-Limit-`, `-Remaining-` and `-Reset-`, each with `RPM` and `TPM`, tell what is left and when it resets (Unix time in seconds).

## Credits and prices

Balances and prices are counted in microusd: 1 USD is 1,000,000.

| Call | Price |
| --- | --- |
| `POST /v1/chat/completions` | The model's price per token ([list](SUPPORTED_MODELS.md#current-server-pricing)) times `API_PRICE_MARGIN_MULTIPLIER`, 1.25 by default |
| `POST /v1/pii/preview` | 50,000 (5 cents) |
| `POST /v1/pii/redact` | 50,000 (5 cents) |
| `GET` routes | nothing |

**Buying credits.** `POST /api/v1/billing/checkout` takes `usdAmount` (1 to 1,000,000) or the `packId` of a pack from `GET /api/v1/billing/credit-packs`, and returns the address of a Stripe page. The credits arrive when Stripe reports the payment. One payment is credited once, however often Stripe reports it.

**How a chat call is charged**

- The input is charged before the model is asked, the output while it arrives. A call that the balance cannot start gets `402 insufficient_credits`.
- **Tokens are estimated** from the redacted text of the messages and of the answer, so the numbers differ from what the provider counts.
- **Long requests cost more** for some models, in input and output, as they do at the provider: Claude Haiku 5.5 above 100,000 tokens and Grok from 200,000 ([list](SUPPORTED_MODELS.md#current-server-pricing)).
- **No answer, no charge.** If the provider fails before any text arrived, the whole charge comes back as a `refund` entry in the ledger. Refunds also count for the key's daily cap. If a stream breaks later, or the client hangs up, the text sent until then is charged.
- **Charges of one account are booked one after the other,** so many calls at the same moment wait for each other. A call that waits longer than 30 seconds gets `500 billing_error`. It was not charged and no model was asked: send it again.
- **When the balance runs out,** the answer ends. A stream sends an `insufficient_credits` error. Without streaming, the answer is `402 insufficient_credits` with the text that was paid for in `error.details.partialContent`. An answer that finishes for a little more than what is left is delivered, and takes the rest.

A preview and a redaction are charged only if they succeed.

## Models

`GET /v1/models` and `GET /v1/models/<id>` return OpenAI's list format with ids only. [Supported models](SUPPORTED_MODELS.md) has prices, abilities and reasoning levels. Older names such as `gpt-5.5` still work and are replaced by [their successors](SUPPORTED_MODELS.md#older-ids). The answer names the model that was used.

## `POST /v1/chat/completions`

It accepts OpenAI-style requests, but supports only part of that API.

| Field | Meaning |
| --- | --- |
| `model` | Required |
| `messages` | Required. The last message must contain text. All earlier ones, `system` included, are joined into one text, redacted and sent as context. Content is a text, or a list of `text` and `image_url` parts |
| `stream` | `true` for a [stream](#streaming) |
| `stream_options.include_usage` | `true` for token numbers at the end of a stream |
| `max_tokens` | Only used to estimate the rate limit. It does **not** shorten the answer |
| `reasoning`, `reasoning_effort` | `{"effort": "high"}` or `"high"`. If both are present, `reasoning` counts |
| `tools` | Only web search: `["web_search"]` or `[{"type": "web_search"}]`. xAI models then also search X |
| `urls` | Up to 20 links that a Gemini model may open. Other models never get them. Links that redaction hides, or that contain a hidden value or a credential, are left out, so with the default types no link that also stands in a message is opened. See [Links](TEXT_PII_REDACTION_README.md#links) |
| `pdfs` | Up to 3 of `{"base64": "...", "fileName": "..."}` |
| `piiEntities`, `piiConfig` | [Redaction](#redaction) options, also in snake_case |
| `previewReceipt` | From [`/v1/pii/preview`](#post-v1piipreview): sends only what was previewed |

**Not supported, and ignored without an error:** function calling and other tools, `temperature`, `top_p`, `stop`, `n`, `seed`, `response_format`, `logprobs`, `user` and every other field. There are no endpoints for embeddings, files, images, audio or responses.

**Pictures** come from `image_url` parts of any message: a `data:` address, or an `https://` address on a Pinata gateway. Any other host is refused, today with a plain `500`.

```bash
curl -sS "$PRYV_API/v1/chat/completions" \
  -H "Authorization: Bearer $PRYV_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "claude-sonnet-5-6",
    "reasoning_effort": "low",
    "tools": ["web_search"],
    "messages": [
      {"role": "system", "content": "Answer in one sentence."},
      {"role": "user", "content": [
        {"type": "text", "text": "What is in this picture?"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="}}
      ]}
    ]
  }'
```

`usage` holds estimated token counts, from the same estimator that sets the price. The header `X-Request-Id` is the id under which the call stands in the credit ledger; send your own to choose it. Answers carry `Cache-Control: no-store`.

### Streaming

With `"stream": true` the answer is `text/event-stream`, in OpenAI's format: a first event with the role, events with `delta.content`, one with `finish_reason`, and `data: [DONE]`.

```bash
curl -sSN "$PRYV_API/v1/chat/completions" \
  -H "Authorization: Bearer $PRYV_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "gpt-6.2-sol",
    "stream": true,
    "stream_options": {"include_usage": true},
    "messages": [{"role": "user", "content": "Count to three."}]
  }'
```

```text
data: {"id": "chatcmpl-...", "object": "chat.completion.chunk", "created": 1797956788, "model": "gpt-6.2-sol", "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": null}]}

data: {"id": "chatcmpl-...", "object": "chat.completion.chunk", "created": 1797956788, "model": "gpt-6.2-sol", "choices": [{"index": 0, "delta": {"content": "One, "}, "finish_reason": null}]}

data: {"id": "chatcmpl-...", "object": "chat.completion.chunk", "created": 1797956788, "model": "gpt-6.2-sol", "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}

data: {"id": "chatcmpl-...", "object": "chat.completion.chunk", "created": 1797956788, "model": "gpt-6.2-sol", "choices": [], "usage": {"prompt_tokens": 4, "completion_tokens": 6, "total_tokens": 10}}

data: [DONE]
```

The event with `usage` comes only with `include_usage`. A failure after the stream has started arrives as an event with an `error` object, followed by `[DONE]`.

### Labels in answers

Answers contain the original values again, streamed or not. One place is left out on purpose: a label inside a link or picture address stays a label, so that an answer cannot carry private values to another website.

In the next request, send the restored text, not the labels. New values never get a number that is already used in the messages.

## `POST /v1/pii/preview`

Takes the body of a chat call, redacts it and asks no model. Use it to show people what would be sent.

```bash
curl -sS "$PRYV_API/v1/pii/preview" \
  -H "Authorization: Bearer $PRYV_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "gpt-6.2-sol",
    "messages": [{"role": "user", "content": "Write to ada@example.com"}]
  }'
```

```json
{
  "preview": {
    "provider": "openai",
    "modelId": "gpt-6.2-sol",
    "reasoning": null,
    "cleanPrompt": "Write to <EMAIL_ADDRESS_1>",
    "contentForModel": "Write to <EMAIL_ADDRESS_1>",
    "context": null,
    "urls": null,
    "attachmentIds": null,
    "normalizedTools": null,
    "previewReceipt": "v1.preview.1797957388156.fc59..."
  },
  "piiParameters": {"<EMAIL_ADDRESS_1>": "ada@example.com"}
}
```

Send the same body with this `previewReceipt` to `/v1/chat/completions` within 10 minutes, and the call goes through only if the redacted request is still the same. Otherwise the answer is `409 preview_required`. A server with `PRYV_REQUIRE_PREVIEW=true` demands a receipt for every chat call. The preview has its own price.

## `POST /v1/pii/redact`

Redacts a text, pictures, PDFs and tables, and returns them. It asks no model and stores nothing.

| Field | Meaning |
| --- | --- |
| `text` | At most 20,000 characters |
| `images` | Up to 5 of `{url, detail?, fileName?}` |
| `pdfs` | Up to 3 of `{base64, fileName?}` |
| `csvs` | Up to 5 of `{text, fileName?, rowCount?, columnCount?}` |
| `piiEntities`, `piiConfig` | [Redaction](#redaction) options |
| `includePiiParameters` | `true` returns the hidden values as well. Default `false` |

At least one of the first four is needed. Names may be camelCase or snake_case. `skipPiiRedaction` and `noPiiRedaction` are refused with any value.

```bash
curl -sS "$PRYV_API/v1/pii/redact" \
  -H "Authorization: Bearer $PRYV_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "text": "Email ada@example.com",
    "csvs": [{"fileName": "people.csv", "text": "name,ssn\nAnn Lee,219-09-9999\n"}],
    "includePiiParameters": true
  }'
```

```json
{
  "object": "pii.redaction",
  "id": "piiredact-...",
  "requestId": "11e68724-6186-496f-b987-eebe41703012",
  "created": 1797956788,
  "redacted": {
    "text": "Email <EMAIL_ADDRESS_1>",
    "images": [],
    "pdfs": [],
    "csvs": [{"fileName": "people.csv", "rowCount": 2, "columnCount": 2, "text": "name,ssn\n<PERSON_1>,<US_SSN_1>"}]
  },
  "piiParameters": {
    "<EMAIL_ADDRESS_1>": "ada@example.com",
    "<PERSON_1>": "Ann Lee",
    "<US_SSN_1>": "219-09-9999"
  },
  "usage": {"amountMicrousd": 50000}
}
```

`requestId` is the id in the credit ledger. Pictures come back as PNG, or JPEG above 5 MB, turned upright and at most 9.4 megapixels. A PDF comes back as pictures of its pages, without selectable text. A table keeps its rows, columns and delimiter; `rowCount` includes the title row.

Answers of the preview and of this route carry no `Cache-Control` header. Do not put a cache in front of them.

## Redaction

It is on for every call, and a call fails if redaction fails. What it finds is described, with measured rates and known misses, in the guides for [text and tables](TEXT_PII_REDACTION_README.md), [pictures](IMAGE_PII_REDACTION_README.md) and [PDFs](PDF_PII_REDACTION_README.md). It misses some values, so do not promise your users that nothing personal can reach a model.

- **`piiEntities`** replaces the default list of [29 types](TEXT_PII_REDACTION_README.md#types). An empty or missing list means the default. An unknown name is refused, because ignoring it would leave the value visible.
- **`piiConfig.text.engine`:** `presidio` (default), or `model` if the operator has installed one.
- **`piiConfig.jsonMode.enabled`:** `true` for prompts that are JSON documents.
- **`piiConfig.image.scoreThreshold`, `piiConfig.pdf.scoreThreshold`:** 0 to 1; the lower, the stricter. Values above 0.5 count as 0.5.
- **`piiConfig.image.faces.blur`:** `false` leaves faces visible.
- **`piiConfig.pdf.maxPages`:** lowers the page limit.

`GET /v1/chat/completions/capabilities` needs no key and lists the fields, all 50 types and the picture limit in a form that programs can read. Every type on the list has a detector.

## Limits

- Last message, and `text` of `/v1/pii/redact`: 20,000 characters. Earlier messages: 1,000,000 characters together
- Pictures: 5 per request, 1.5 MiB each (`media.images.maxBytes` in the capabilities), 40 megapixels each
- PDFs: 3 per request, 20 pages each, 35 MiB together. 15 MiB per file for Gemini models, 32 MiB for Claude models
- Tables of `/v1/pii/redact`: 5 per request, 200,000 characters together
- `urls`: 20 per request, 2,048 characters each. More or longer ones are left out
- Body: 105 MiB. Slow uploads are cut, see the [API reference](PRYV_TEE_API.md#limits)

## Errors

```json
{"error": {"message": "The last message has 20,001 characters. The limit is 20,000.", "type": "invalid_request_error", "code": "invalid_params", "details": {"max": 4000}}}
```

| Status | Code | Meaning |
| --- | --- | --- |
| 400 | `invalid_params`, `invalid_model` | A field is missing or wrong. An error about a limit names the limit |
| 400 | `pii_redaction_bypass_unsupported`, `redaction_bypass_unsupported` | The request tries to skip redaction |
| 400 | `UNSUPPORTED_PII_ENTITY` | `piiEntities` names a type without a detector. `details.unsupported` lists the names |
| 400 | `INVALID_REDACTION_THRESHOLD`, `INVALID_PDF_REDACTION_CONFIG` | A `scoreThreshold` is not a number from 0 to 1 |
| 400 | `UNSUPPORTED_IMAGE_TYPE` | The picture is not PNG, JPEG, WebP, GIF, BMP or TIFF |
| 400 | `TOO_MANY_IMAGES`, `TOO_MANY_PDFS`, `TOO_MANY_CSVS`, `PDF_TOO_MANY_PAGES`, `UNSUPPORTED_IMAGE_URL_SCHEME` | See [Limits](#limits) |
| 401 | `missing_api_key`, `invalid_api_key`, `inactive_api_key`, `api_key_expired` | The key is missing, unknown, revoked or expired |
| 402 | `insufficient_credits` | The balance is used up |
| 404 | `invalid_model` | `GET /v1/models/<id>` with an unknown id |
| 409 | `preview_required` | The receipt does not fit the request, or the server demands one |
| 413 | `IMAGE_TOO_LARGE`, `PDF_TOO_LARGE`, `PDFS_TOO_LARGE` | See [Limits](#limits) |
| 413 | `CSV_TOO_LARGE` | `/v1/pii/redact` only: the tables hold more than `details.maxChars` characters |
| 429 | `rate_limit_exceeded_rpm`, `rate_limit_exceeded_tpm`, `rate_limited` | Too many requests, tokens or unknown keys. `Retry-After` says when to try again |
| 429 | `daily_spend_limit_exceeded` | The key reached its cap for the UTC day |
| 500 | `PII_TEXT_REDACTION_FAILED`, `PII_JSON_REDACTION_FAILED`, `CSV_REDACTION_FAILED`, `IMAGE_REDACTION_FAILED`, `METADATA_SCRUB_FAILED`, `PDF_REDACTION_FAILED` | Redaction failed, also because a picture is damaged or a PDF is damaged or encrypted. Nothing was sent to a model and nothing was charged |
| 500 | `billing_error` | The charge could not be booked. No model was asked |
| 502 | `upstream_error` | The provider failed. `details.providerStatus` holds its status code, if any. The charge comes back |
| 503 | `PII_REDACTION_TIMEOUT`, `IMAGE_REDACTION_TIMEOUT`, `PDF_REDACTION_TIMEOUT` | Redaction took too long. Nothing was sent to a model |
| 503 | `storage_unavailable` | Try again |

A request that is refused before it reaches its route has a shorter form, `{"error": "...", "code": "..."}`: `403 VERIFIED_INFERENCE_REQUIRED`, `408 UPLOAD_TOO_SLOW`, `413 REQUEST_TOO_LARGE` and `503 SERVER_BUSY`.
