# API reference

Every route of the server: who may call it, what it takes and what it answers. Three parts have a page of their own:

- [Public API](PUBLIC_API_README.md): the paid `/v1/*` routes for developers, API keys and credits
- [Encrypted chat V2](ENCRYPTED_CHAT_V2.md): the rules of the `/v2/*` storage routes
- [Sealed inference](SEALED_INFERENCE.md): the attested channel `/v3/sealed`

- [Who may call what](#who-may-call-what)
- [Signing a request with a wallet](#signing-a-request-with-a-wallet)
- [Routes](#routes)
- [Preview and send a prompt](#preview-and-send-a-prompt)
- [Limits](#limits)
- [Errors](#errors)
- [What is stored about a prompt](#what-is-stored-about-a-prompt)
- [When a plan starts and ends](#when-a-plan-starts-and-ends)

## Who may call what

| Caller | Proves it with | Opens |
| --- | --- | --- |
| Anyone | nothing | health, discovery, prices and the pages that Stripe returns to |
| The user of an account | a [wallet signature](#signing-a-request-with-a-wallet), new for every request | that account: prompts, chats, subscription, deletion, API keys, credits |
| A developer's program | an API key, `Authorization: Bearer pryv_...` | `/v1/*` only. Every other route that needs a user answers `403 WALLET_AUTH_REQUIRED` |
| Stripe and Apple | their own signature on the event | the two webhook routes |
| The MCP sidecar and the MPP gateway | an HMAC with a shared secret | `/internal/*` |

A release that was built with `PRYV_REQUIRE_VERIFIED_INFERENCE=true` answers `403 VERIFIED_INFERENCE_REQUIRED` on every route marked **sealed** below, and serves the six routes that [the sealed channel allows](SEALED_INFERENCE.md#request-handling) only through `POST /v3/sealed`.

## Signing a request with a wallet

The wallet signs this text (EIP-191, `personal_sign`), character for character:

```text
Pryv TEE | action=<action> | nonce=<uuid> | ts=<UTC time, ISO 8601>
```

- `action` belongs to the route, see the tables below.
- `nonce` is a new UUID for every request, or up to 64 letters, digits and `-`. It counts once.
- `ts` may differ from the server's clock by up to five minutes.
- **Routes marked "body"** also sign the request body, so that a signed request cannot be pointed at something else. Append ` | body=<sha256 of the exact body bytes, hex>`.

Send three headers: `x-wallet-address`, `x-pryv-tee-auth-message` and `x-pryv-tee-auth-signature`. Older clients send the same values in the JSON body (`walletAddress`, `authMessage`, `signature`) or, for `GET`, as query parameters (`walletAddress`, `message`, `signature`). That still works, but signatures in addresses end up in proxy logs. `/api/v1/*` reads only the body or the query, with the text in `message`, and also accepts the text of the developer platform:

```text
Pryv API key mgmt | action=<action> | keyId=<id or empty> | nonce=<uuid> | ts=<UTC time, ISO 8601>
```

Nothing may stand before, between or after these fields. No other text is accepted, so what a user signs for another purpose cannot be used here. The text does not name the website that asks for it: tell users to sign it only in your own client. Contract wallets (EIP-1271) work if `RPC_URL` is set.

**Pryv's mobile app** signs in with Clerk. It signs the same text with a key on the device, and the signature field holds that signature and the Clerk session token, joined by a dot (`clerk_auth.py`). Needs `CLERK_ISSUER` and `CLERK_JWT_PUBLIC_KEY`.

**The account id** (`userId`) is a salted hash of the address. `GET /user-hash` returns it. Most routes also accept the `0x` address as `userId`.

## Routes

Request bodies are JSON, and query parameters are camelCase. The routes for prompts, chats and the account accept camelCase and snake_case names. The Stripe, Apple and `/api/mobile` routes read camelCase only. Answers are camelCase, except for `/subscription-status`, `/subscription-details`, `/stripe/*` and `/api/v1/keys`, and for stored messages and histories of older chats (`created_at`, `model_id`), which are snake_case.

### Health and discovery (anyone)

| Route | Answer |
| --- | --- |
| `GET /health/presidio` | `spacyModel`, `pictureModels`, `textRedaction` (`null` while the worker starts), `textDetector` (`rules-and-local-models` or `rules`), `mediaDisabled`. `503` when text redaction cannot run |
| `GET /.well-known/pryv-capabilities` | TLS profile, the hosts a strict release may reach [without hybrid key exchange](NITRO_DEPLOYMENT.md#pinatas-api) (`classicalTlsHosts`), whether the attested channel is available and required, archive formats |
| `GET /.well-known/pryv-models` | Display catalog of the models, and older names that still work |
| `POST /.well-known/pryv-sealed-key` | Attested key for the sealed channel. Send 32 random bytes as `application/octet-stream`. `404` outside an enclave. See [Sealed inference](SEALED_INFERENCE.md) |
| `POST /.well-known/pryv-attestation` | Attestation document for the TLS key, also for 32 random bytes. `404` outside a strict release |
| `POST /v3/sealed` | The attested channel itself. `404 SEALED_UNAVAILABLE` outside an enclave |
| `GET /v1/chat/completions/capabilities` | Request fields, redaction types, the active text detector (`pii.textDetector`) and limits of the [public API](PUBLIC_API_README.md) |

`mediaDisabled` and `mediaIsolated` in the health answer: whether pictures, PDFs and videos are refused until a restart, and whether the programs that open them run [in the sandbox](SEALED_INFERENCE.md#media-parsers). In production they must be `false` and `true`.

### Prompts (wallet)

| Route | Action | Takes | Notes |
| --- | --- | --- | --- |
| `POST /pii/preview` | `pii_preview` | [request fields](#request-fields) | **sealed**. Redacts and shows what the model would get. Asks no model |
| `POST /pii/approve` | `pii_approve` | `draftId`, optional `clientDigest` | **sealed**. For older plaintext chats |
| `POST /prompt` | `prompt` | [request fields](#request-fields) | **sealed**. Needs a plan. Answers as a [stream](#the-stream) or `202` |
| `POST /prompt/cancel` | `prompt` | `userId`, and `jobId` or `requestId` | **sealed** |
| `GET /prompt/requests/<requestId>` | `prompt` | `userId` | **sealed**. State of a prompt by the `X-Request-Id` it was sent with |
| `GET /prompt/jobs/<jobId>` | `prompt` | `userId` | **sealed**. `GET /jobs/<jobId>` is the same |
| `GET /jobs` | `prompt` | `userId`, `requestId` | **sealed** |
| `GET /prompt/jobs/<jobId>/stream` | `prompt` | `userId` | **sealed**. Joins a running answer |
| `GET /prompt/metadata` | `prompt` | `userId`, `requestId` | **sealed**. Always `404` today: the server keeps search details of Gemini answers without an owner, so it gives them to nobody. They come in the last line of the stream (`geminiMetadata`) |

### Encrypted chats and account keys (wallet)

| Route | Action | Takes |
| --- | --- | --- |
| `GET /v2/chat` | `chat_read` | `userId`, `chatId`, optional `fresh=1` |
| `PUT /v2/chat` | `chat_write`, body | `userId`, `chatId`, `document`, optional `expectedRevision`, `rollbackToken` |
| `DELETE /v2/chat` | `chat_delete_v2`, body | `userId`, `chatId` |
| `DELETE /v2/chats` | `chats_delete_v2`, body | `userId`, optional `scope`: `all` or `plaintext` |
| `GET /v2/chat-history` | `chat_history_read` | `userId`, optional `fresh=1` |
| `PUT /v2/chat-history` | `chat_history_write`, body | `userId`, `document`, optional `expectedRevision`, `rollbackToken` |
| `GET /v2/chat-export`, `GET /v2/chat/export` | `chat_export` | `userId`, optional `chatId`, or `inventory=indexed` with `limit` (1 to 500) and `cursor` |
| `POST /v2/chat-mode/activate` | `chat_mode_activate`, body | `userId` |
| `GET /v2/account-keys` | `account_keys_read` | `userId`, optional `verifyLegacy=1` |
| `PUT /v2/account-keys` | `account_keys_write`, body | `userId`, `manifest`, `expectedRevision` |
| `POST /v2/storage-epoch` | `storage_epoch_commit`, `_reopen`, `_rollback` or `_retire`, body | `userId`, `transition`, `expectedRevision`, optional `inventory`, `rollbackTokenHash` |

### Older plaintext chats (wallet)

These serve accounts that have not switched to encrypted chats. For the others they answer `409`: reads name the `/v2` route, deletions answer `USE_V2_DELETE`. The two reads accept `legacyMigration=1`, with which a client fetches the old chats to encrypt them. A verified-only release refuses all of them (**sealed**).

| Route | Action | Takes |
| --- | --- | --- |
| `GET /chat` | `chat_read` | `userId`, `chatId` |
| `GET /chat-history` | `chat_history_read` | `userId` |
| `POST /chat/branch` | `chat_branch`, body | `userId`, `sourceChatId`, `branchFromMessageId`, `newChatId` |
| `POST /chat-history/pin` | `chat_history_pin`, body | `userId`, `chatId`. At most 5 pinned chats |
| `POST /chat-history/unpin` | `chat_history_unpin`, body | `userId`, `chatId` |
| `DELETE /chat` | `chat_delete` | `userId`, `chatId`. Answers `204` |
| `DELETE /chats`, `DELETE /chat-history` | `chat_history_delete` | `userId`. Both delete all plaintext chats. Answers `204` |

### Account and plan (wallet)

| Route | Action | Takes |
| --- | --- | --- |
| `GET /user-hash` | `user_hash` | nothing else. Answers `userHash` |
| `GET /user` | `user_read` | `userHash` (not `userId`). Tier, use of the month, `encryptedChatV2Enabled`, `hasLegacyChats` |
| `DELETE /account` | `account_delete` | `userId`, optional `confirm: "DELETE"`. See the [account deletion guide](guides/ACCOUNT_DELETION_GUIDE.md) |
| `GET /subscription-status` | `subscription_status` | `userId`, optional `refresh=live` and `appleEnvironment` |
| `GET /subscription-details` | `subscription_details` | `userId`. Stripe's own record. For a Stripe plan only |
| `GET /stripe/user-data/<userId>` | `stripe_user_data` | nothing else. The stored record of the plan |
| `POST /stripe/create-checkout-session`, `POST /api/subscribe` | `stripe_create_checkout_session` | `userId`, `tier` or `priceId`, optional `successRedirect`, `cancelRedirect` |
| `POST /stripe/create-portal-session` | `stripe_create_portal_session` | `userId`, optional `returnUrl`, `subscriptionId` |
| `POST /apple-iap/verify` | `apple_iap_verify` | `signedTransaction`, optional `userId`, `productId`, `environment`, `appAccountToken`. `503` while Apple purchases are off |
| `GET /api/mobile/subscription-status` | `subscription_status` | `walletAddress` instead of `userId`; otherwise like the route above |
| `POST /api/mobile/subscribe-simple` | `stripe_create_checkout_session` | `walletAddress`, `tier` |
| `POST /api/mobile/create-portal-session` | `stripe_create_portal_session` | `walletAddress`, optional `returnUrl` |

Return addresses must belong to an origin in `PRYV_ALLOWED_REDIRECT_ORIGINS` or use the scheme `pryvapp:` or `pryv:`. Any other is `400`.

### API keys and credits (wallet)

| Route | Action | Takes |
| --- | --- | --- |
| `POST /api/v1/keys` | `create` | optional `name`, `rateLimitRpm`, `rateLimitTpm`, `dailySpendLimitUsd`, `expiresInDays` or `expiresAt` |
| `GET /api/v1/keys` | `list` | nothing else |
| `DELETE /api/v1/keys/<keyId>` | `revoke`, with `keyId=<keyId>` in the signed text | nothing else |
| `POST /api/v1/billing/checkout` | `checkout` | `usdAmount` or `packId`, optional `successRedirect`, `cancelRedirect` |
| `GET /api/v1/billing/balance` | `balance` | nothing else |
| `GET /api/v1/billing/ledger` | `ledger` | optional `yearMonth`, such as `2026-12` |

`GET /api/v1/billing/credit-packs` is open to anyone. The [public API page](PUBLIC_API_README.md) describes keys, credits and the `/v1/*` routes (`GET /v1/models`, `GET /v1/models/<id>`, `POST /v1/chat/completions`, `POST /v1/pii/preview` and `POST /v1/pii/redact`; the three `POST` routes are **sealed**).

### Prices, pages and webhooks

| Route | Who | Notes |
| --- | --- | --- |
| `GET /stripe/prices`, `GET /stripe/price-details` | anyone | Configured price ids, and Stripe's amounts for them. Kept for five minutes |
| `GET /success`, `GET /cancel`, `GET /mobile/success-close` | anyone | Pages after a purchase. `/success` calls a plan active only when Stripe confirms it |
| `GET /api/v1/billing/success`, `GET /api/v1/billing/cancel` | anyone | Pages after buying credits |
| `POST /stripe/webhook` | Stripe | Signature checked with `STRIPE_WEBHOOK_SECRET`. `400` for a wrong signature or an event of the other mode (test or live). 5xx if the event could not be stored, so that Stripe sends it again |
| `POST /apple-iap/notifications` | Apple | `signedPayload`, checked against Apple's certificates |
| `GET /`, `GET /static/<file>` | anyone | A plain page and its files |
| `GET /mint/simulate`, `GET /mint/award-status/<address>` | anyone | Always `410`. The feature is gone |

### Internal

`/internal/mcp/*` (`models`, `capabilities`, `account-status`, `preview`, `chat`, `agent-command`) is only for the [MCP sidecar](MCP_REMOTE_SIDECAR.md), and `/internal/mpp/*` (`models`, `chat/capabilities`, `preview`, `chat`, `issue-key`) only for the [payment gateway](MPP_README.md). The enclave deployment runs neither. Without `MCP_INTERNAL_SHARED_SECRET` or `MPP_INTERNAL_SHARED_SECRET` these routes answer `500` to everybody, and with it `401` to every request that is not signed with the secret. Nothing else keeps outsiders away from them, so block `/internal/` in a proxy that you run yourself.

## Preview and send a prompt

A complete example. It signs with a new wallet, shows what the model would get, and sends the prompt. Start the local server first; it needs no accounts or keys, gives every wallet a plan and answers with an echo:

```bash
.venv/bin/python scripts/dev/sealed_local_server.py --stub-providers
```

```js
// prompt.mjs, for Node 22 or newer after `npm install viem`
import { randomUUID } from 'node:crypto'
import { generatePrivateKey, privateKeyToAccount } from 'viem/accounts'

const API = process.env.PRYV_API ?? 'http://127.0.0.1:8787'
const wallet = privateKeyToAccount(generatePrivateKey())

async function call(method, path, action, body) {
  const message = `Pryv TEE | action=${action} | nonce=${randomUUID()} | ts=${new Date().toISOString()}`
  const response = await fetch(API + path, {
    method,
    headers: {
      'content-type': 'application/json',
      'x-wallet-address': wallet.address,
      'x-pryv-tee-auth-message': message,
      'x-pryv-tee-auth-signature': await wallet.signMessage({ message }),
    },
    body: body && JSON.stringify(body),
  })
  if (!response.ok) throw new Error(`${path}: ${response.status} ${await response.text()}`)
  return response
}

const { userHash } = await (await call('GET', '/user-hash', 'user_hash')).json()
const request = {
  userId: userHash,
  chatId: randomUUID(),
  modelId: 'gpt-6.2-sol',
  message: {
    id: randomUUID(),
    role: 'user',
    content: 'I am Ada Lovelace. Write to ada@example.com',
    createdAt: Date.now(),
  },
  encryptedChatV2: true,
  privacyMode: 'confidential_compute',
  noSave: true,
}

const answer = await call('POST', '/pii/preview', 'pii_preview', request)
const { preview, draftDigest, previewReceipt } = await answer.json()
console.log('The model would get:', preview.cleanPrompt)

// Show `preview` to the user here, and go on only if they agree.
const stream = await call('POST', '/prompt', 'prompt', {
  ...request,
  previewDigest: draftDigest,
  previewReceipt,
})
let rest = ''
for await (const chunk of stream.body.pipeThrough(new TextDecoderStream())) {
  const lines = (rest + chunk).split('\n')
  rest = lines.pop()
  for (const line of lines.filter(Boolean).map((text) => JSON.parse(text))) {
    if (line.error) throw new Error(line.error.code)
    if (line.complete) console.log('Answer:', line.assistantMessage.content)
  }
}
```

It prints:

```text
The model would get: I am <PERSON_1>. Write to <EMAIL_ADDRESS_1>
Answer: Local stub reply (gpt-6.2-sol): I am Ada Lovelace. Write to ada@example.com
```

### Request fields

`/pii/preview` and `/prompt` take the same fields.

| Field | Needed | Meaning |
| --- | --- | --- |
| `userId`, `chatId` | yes | The account id, and an id of the chat with at least 10 characters |
| `modelId` | yes | See [Supported models](SUPPORTED_MODELS.md) |
| `message` | yes | `id` (at least 10 characters), `role` (`user`), `content` (1 to 20,000 characters), `createdAt` (milliseconds) |
| `context` | no | Earlier messages as one text, at most 1,000,000 characters. It is redacted too |
| `reasoning` | no | `{"effort": "low"}` or another level that [the model has](SUPPORTED_MODELS.md#models). Without it the provider decides |
| `tools` | no | Only web search: `["web_search"]` or `[{"type": "web_search"}]`. xAI models then also search X |
| `images` | no | Up to 5 of `{url, detail?}`. `url` is a `data:` address, or an `https://` address on a Pinata gateway. Any other host is refused, today with a plain `500` |
| `pdfs` | no | Up to 3 of `{base64, fileName?}` |
| `csvs` | no | Up to 5 of `{text, fileName?}` |
| `urls` | no | Links that a Gemini model may open. See [Links](TEXT_PII_REDACTION_README.md#links) |
| `piiEntities`, `piiConfig` | no | [What to hide](#what-is-hidden) |
| `chatPiiParameters` | no | Values hidden earlier in this chat, `{"<PERSON_1>": "Ada Lovelace"}`, so that they stay hidden and labels keep their meaning |
| `visible` | no | Texts without anything to hide, as a list: the model's own answers in this chat, with their labels, and values that the user decided to show ([details](TEXT_PII_REDACTION_README.md#names-that-stay-visible)). At most 1,000,000 characters together. Send the same list with the preview and the prompt |
| `privacyMode` | with encrypted chats | `confidential_compute`. `e2ee_private_archive` is refused with `409`, because no server may read such a chat. Without it: `legacy_plaintext` |
| `encryptedChatV2`, `noSave` | with encrypted chats | both `true` |
| `previewDigest`, `previewReceipt` | `/prompt` with encrypted chats | `draftDigest` and `previewReceipt` of the preview, unchanged |
| `piiDraftId`, `piiApprovalToken` | `/prompt` with older chats, optional | `draftId` of the preview and `approvalToken` of `/pii/approve` |
| `resultEncryption` | encrypted chats: required for asynchronous prompts, useful for streamed ones | `{"version": 1, "algorithm": "xchacha20poly1305", "key": "<32 bytes, base64url>"}`, a new key for every request. With it, a finished answer can still be fetched after the connection broke |

`skipPiiRedaction` and `noPiiRedaction` are refused with `400 PII_REDACTION_BYPASS_UNSUPPORTED`, and `attachmentIds` with `400`, because the server cannot look into a file that it only gets the name of.

A video can go only to `/prompt`, as `multipart/form-data` with the JSON in `payload` and the video in `file`, and only for older plaintext chats: it cannot be previewed. At most 100 MiB. Pryv's own apps do not send video.

### What is hidden

The defaults depend on the kind of chat:

- **Encrypted chats and the public API:** [all 29 default types](TEXT_PII_REDACTION_README.md#types), among them names, places, dates and links.
- **Older plaintext chats without `piiEntities`:** a short list of numbers, codes, addresses and credentials. **Names, places, dates and links are sent as they are.** Send the full list to hide them.

`piiEntities` replaces the default list, so a client can hide less. It cannot switch redaction off: every request is searched, and the request fails if that is not possible. The [text](TEXT_PII_REDACTION_README.md), [picture](IMAGE_PII_REDACTION_README.md) and [PDF](PDF_PII_REDACTION_README.md) guides describe the options, the measured accuracy and what is missed.

### The preview

The answer contains `preview.cleanPrompt` (the text the model would get), `preview.contentForModel` (all parts, with pictures, PDFs and tables left out unless `piiConfig.preview.includeRedactedMedia` is `true`), `preview.context`, `preview.urls`, `piiParameters` (each label with the value behind it) and `draftDigest`.

- **Encrypted chats:** nothing is stored. `previewReceipt` proves for 10 minutes that this server made this preview for this user, chat and message. `/prompt` redacts the request again and refuses it if the result differs from the digest (`409 PREVIEW_DIGEST_MISMATCH`).
- **Older chats:** the server keeps a draft for 10 minutes. `/pii/approve` returns a token for it, and `/prompt` then sends exactly the approved draft. Sending without a preview is allowed, unless the request says `confidential_compute` or the server runs with `PRYV_REQUIRE_PREVIEW=true` (`409 PREVIEW_REQUIRED`).

### The stream

`POST /prompt` answers `200` with `application/x-ndjson`: one JSON object per line. Empty lines keep the connection open.

| Line | Meaning |
| --- | --- |
| `{"jobId", "requestId", "assistantMessageId", "piiParameters", "privacyMode"}` | First line |
| `{"w": ["Hello", "there"], "assistantMessageId"}` | Words, to be joined with spaces. Labels in them are not replaced yet |
| `{"status": "stillWorking", ...}` | No word after 10 seconds. The prompt is still running |
| `{"complete": true, "assistantMessage" or "encryptedResult", ...}` | Last line. `assistantMessage.content` is the whole answer with the hidden values put back. `limitReached: true` if the plan's monthly cap ended it |
| `{"canceled": true}` | Last line after `/prompt/cancel` |
| `{"error": {"code", "message"}}` | Last line after a failure: `UPSTREAM_GENERATION_FAILED`, `UPSTREAM_RATE_LIMIT`, `UPSTREAM_TIMEOUT` or `JOB_TIMEOUT`. `STREAM_INCOMPLETE` means that the client read too slowly and lines were lost: read the state of the job |

If the connection breaks, the prompt goes on. Send every prompt with an `X-Request-Id` of your own and ask `GET /prompt/requests/<id>` for its state. Repeating the prompt with the same id starts nothing new: it answers `202` with `duplicate: true`.

**Asynchronous.** With the header `Prefer: respond-async` the answer is `202` with `jobId`, `requestId` and `assistantMessageId`. Then read the state until `status` is `completed`, `failed` or `canceled`. With encrypted chats the finished answer is in `encryptedResult`, encrypted with the key from `resultEncryption`. With older chats it is in the stored chat.

**The plan.** Without a plan the answer is `402 SUBSCRIPTION_REQUIRED`, unless the server gives away some answers (`PRYV_FREE_ANSWERS`, `PRYV_FREE_ASTRA_ANSWERS`, `PRYV_FREE_OLDER_ANSWERS`, `PRYV_FREE_LUNA_ANSWERS`). Then that refusal, the last line of a free answer and `GET /user` say how many are left: `freeAnswersLeft` from GPT 6.2 Sol and Grok 4.3, `freeAstraLeft` from GPT 6.3 Astra, `freeOlderLeft` from GPT 5.6 Sol, 5.1, 4.1 and 4o, `freeDailyLeft` from GPT 6 Luna today. `error` says why a request cannot be free. If the month's cap is used up, it is `200` with `{"limit_reached": true, "timeUntilReset": ..., "daysUntilReset": ...}` and no stream.

## Limits

| What | Limit | Answer |
| --- | --- | --- |
| Message | 20,000 characters, 4,000 for a free answer | `400 MESSAGE_TOO_LONG` with `details.max`, or `402 SUBSCRIPTION_REQUIRED` for a free one |
| Earlier messages (`context`) | 1,000,000 characters (`MAX_CONTEXT_LENGTH`) | `400 CONTEXT_TOO_LONG` |
| Pictures | 5 (`MAX_IMAGES_PER_REQUEST`), 1.5 MiB and 40 megapixels each | `400 TOO_MANY_IMAGES`, `413 IMAGE_TOO_LARGE` |
| PDFs | 3, 20 pages each (`PII_PDF_MAX_PAGES`), 35 MiB together, 15 MiB per file for Gemini models and 32 MiB for Claude models | `400 TOO_MANY_PDFS`, `400 PDF_TOO_MANY_PAGES`, `413 PDFS_TOO_LARGE`, `413 PDF_TOO_LARGE` |
| Tables | 5. Rows beyond 200,000 characters together (`PII_CSV_MAX_CHARS`) are left out, and the preview says so (`sentRowCount`) | `400 TOO_MANY_CSVS` |
| Links | 20 of 2,048 characters. More are left out | |
| Body of a request | 1 MiB. Routes with attachments 105 MiB, `PUT /v2/chat` 17 MiB, `PUT /v2/chat-history` and `POST /v2/storage-epoch` 9 MiB | `413 REQUEST_TOO_LARGE` |
| Speed of an upload | At least 32 KiB/s after 5 seconds, and no pause of 10 seconds | `408 UPLOAD_TOO_SLOW`, or a closed connection over TLS |
| Large uploads at once | 192 MiB per worker | `503 SERVER_BUSY` |
| JSON | 250,000 values, plus one for every 32 bytes | `400` |
| Signed requests of one wallet | 240 a minute, 1,200 in 11 minutes | `429 RATE_LIMITED` with `Retry-After` |
| Time for redaction | 8 seconds per text, 45 per picture, 240 per PDF, 30 for all tables | `503` with `PII_REDACTION_TIMEOUT`, `IMAGE_REDACTION_TIMEOUT` or `PDF_REDACTION_TIMEOUT` |
| Time for an answer | 7 minutes (`PROMPT_JOB_MAX_RUNTIME_MS`) | `JOB_TIMEOUT` in the stream |

[Configuration](CONFIGURATION.md) lists the settings behind these numbers.

## Errors

An error is a JSON object with `error` (a text that can be shown) and, except for simple mistakes in a request, `code` and `details`. An error about a limit names the limit in both. `/prompt` repeats the code in the header `X-Error-Code`. `/v1/*` uses [OpenAI's form](PUBLIC_API_README.md#errors). Unknown addresses and unexpected errors answer with a short HTML page, so check the content type before you parse.

| Status | Codes | What to do |
| --- | --- | --- |
| `400` | `MISSING_PARAMETERS`, `INVALID_PARAMETERS`, `UNSUPPORTED_PII_ENTITY`, `INVALID_REDACTION_THRESHOLD`, ... | Correct the request |
| `401` | none: "Missing wallet auth fields" (`400` from `/user-hash`) | Sign the request |
| `403` | `ACTION_MISMATCH`, `BODY_MISMATCH`, `INVALID_MESSAGE`, `INVALID_NONCE`, `NONCE_REPLAY`, `TS_EXPIRED`, `SIGNATURE_INVALID` | Sign again, with the right action, a new nonce and the current time |
| `403` | `WALLET_AUTH_REQUIRED` | An API key was sent to a route outside `/v1/*` |
| `402` | `SUBSCRIPTION_REQUIRED` | The account has no plan, and this request is no free answer |
| `404`, `410` | `DRAFT_NOT_FOUND`, `DRAFT_EXPIRED` | Preview again |
| `409` | `PREVIEW_REQUIRED`, `PREVIEW_DIGEST_MISMATCH`, `PREVIEW_RECEIPT_INVALID`, `DRAFT_MESSAGE_MISMATCH` | Preview again, and send what was previewed |
| `409` | `ALREADY_SUBSCRIBED`, `APPLE_TRANSACTION_OWNED_BY_OTHER_USER` | Read the state of the plan |
| `409` | `DATA_DELETED` | The chat or account was deleted while the request ran |
| `429` | `RATE_LIMITED` | Wait for `Retry-After`, sign again |
| `500` | `PII_TEXT_REDACTION_FAILED`, `IMAGE_REDACTION_FAILED`, `PDF_REDACTION_FAILED`, `CSV_REDACTION_FAILED`, `METADATA_SCRUB_FAILED` | Redaction failed. Nothing was sent to a model |
| `503` | `STORAGE_UNAVAILABLE` (`storage_unavailable` on `/v1/*`), `STORAGE_BUSY`, `NONCE_STORE_UNAVAILABLE`, `SIGNATURE_VERIFY_ERROR`, `SUBSCRIPTION_CHECK_FAILED`, `SERVER_BUSY`, `MEDIA_UNAVAILABLE` | Try again |

- **Storage.** When storage cannot be read or written, the answer is `503`, never an empty chat, a `404`, "no subscription", an invalid API key or a success. A prompt whose chat could not be read or saved is refused before it reaches a model.
- **Redaction.** When the text, a picture, a PDF or a table cannot be redacted, the request fails. No setting sends the original instead.
- **Refusals and doubt.** A `403` is a real refusal. `429` and `503` are not: sign the request again and repeat it.

## What is stored about a prompt

Encrypted chats V2 store nothing readable: a job record holds ids, times, sizes
and, for a prompt that came with `resultEncryption`, the answer encrypted with that key.
Older plaintext chats are stored as readable JSON, with the original values in
the messages. The job record of such a prompt holds a copy of the answer only
while the chat could not be saved, and loses it once it is. With `noSave: true`
no answer is stored at all; read it from the response stream.

`/pii/preview` keeps a draft for older plaintext chats, with the values it
redacted, in a private file (inside the enclave, that is memory). The draft is
erased once its prompt is accepted, and otherwise within a minute of expiring
(10 minutes after the preview by default). Sending the same text again under a
new request id needs a new preview: `404 DRAFT_NOT_FOUND`.

A worker keeps the labels of a finished prompt and their values in memory for 30
minutes, for clients that connect again. For older plaintext chats it keeps the
answer as well.

Deleting a chat, all chats or the account deletes the matching job records and
drafts and, within a minute, the finished prompts in memory. Job records of
earlier versions can hold the full answer; an operator can list and clean them
with `scripts/ops/clean_prompt_jobs.py` (a dry run unless told otherwise).

## When a plan starts and ends

One record per account holds the customer's plan. Stripe and Apple decide what is
in it, never a client:

- **Access.** `active` and `trialing` (Stripe) and `active`, `grace_period` and
  `billing_retry` (Apple) give access. Every other status ends it at once.
  `billing_retry` means that a renewal is unpaid and Apple still tries to collect
  it, for up to 60 days.
- **The end of an Apple subscription.** It ends as soon as Apple says that it
  expired or was refunded or revoked, in a notification or when asked. The server
  asks if the record is older than 6 hours, once the paid period is over, and
  whenever an ended subscription is looked up. The statement that Apple signed
  last counts, and a live answer always does. An older statement that arrives
  late, the end of an earlier period and a mere request for a refund change
  nothing. If Apple cannot be reached, the last known state stays.
- **Stripe events** can arrive late, twice or out of order, so the server stores
  what Stripe says at that moment. It also asks once the paid period is over.
- **Several subscriptions.** An event about another subscription replaces the
  record only if that one is worth at least as much: running, then running until
  the end of the period, then unpaid, then ended. A TestFlight purchase never
  replaces a real plan.
- **One Apple purchase belongs to one account.** Others get `409
  APPLE_TRANSACTION_OWNED_BY_OTHER_USER`.
- **No second plan.** Creating a checkout session with a running plan is `409
  ALREADY_SUBSCRIBED`, with its `provider`.

An event that could not be stored is answered with 5xx, because Stripe and Apple
send it again only then. The `/success` page says that a plan is active only when
Stripe confirmed it.
