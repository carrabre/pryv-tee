# Frontend account and chat guide

This is the canonical frontend guide for account-bound app flows against the current Pryv backend.

Use it for:

- wallet auth
- deriving the hashed Pryv `userId`
- loading chats and chat history
- sending prompts
- reading subscription state
- opening billing management
- deleting an account

For route-by-route schemas, see `docs/PRYV_TEE_API.md`. For multimodal `/prompt` details such as PDFs, images, video, and PII controls, see `docs/api/FRONTEND_API_GUIDE.md`.

## Base URL

Use one canonical backend base URL:

```ts
const API_BASE_URL =
  process.env.EXPO_PUBLIC_TEE_ENCLAVE_URL ??
  process.env.EXPO_PUBLIC_TEE_BASE_URL ??
  process.env.NEXT_PUBLIC_TEE_ENCLAVE_URL ??
  "https://api.pryv.ai";
```

Strip trailing slashes once and reuse the result everywhere.

If you target a local Docker server, set the base URL to the host port your compose stack publishes. The current contract is port-agnostic: `http://127.0.0.1:5001` and `http://127.0.0.1:5002` behave the same when they front the same backend.

## Core rules

1. The wallet address is not the app account id. Always derive and cache the hashed `userId` from `GET /user-hash`.
2. Every protected request needs a fresh signed auth message.
3. Do not reuse nonces or signatures.
4. For `GET` routes, send wallet auth in query params.
5. For `POST` and `DELETE` routes, send wallet auth in the JSON body.
6. Prefer the direct authenticated routes. Treat the `/api/mobile/*` helpers as compatibility wrappers, not the primary integration path.

## Wallet auth contract

The backend verifies the exact signed message format enforced in `wallet_auth.py`:

```text
Pryv TEE | action=<action> | nonce=<uuid> | ts=<iso8601>
```

Requirements:

- `action` must match the endpoint
- `nonce` must be new for every request
- `ts` must be recent
- the wallet must sign the exact string

Protected endpoints usually return:

```json
{
  "error": "Invalid wallet auth",
  "code": "ACTION_MISMATCH"
}
```

`GET /user-hash` is older and still returns:

```json
{
  "error": "Failed to verify."
}
```

## Action mapping

Use these action names when building the signed message:

| Route | Method | Action |
| --- | --- | --- |
| `/user-hash` | `GET` | `user_hash` |
| `/user` | `GET` | `user_read` |
| `/chat-history` | `GET` | `chat_history_read` |
| `/chat-history/pin` | `POST` | `chat_history_write` |
| `/chat-history/unpin` | `POST` | `chat_history_write` |
| `/chat-history` | `DELETE` | `chat_history_delete` |
| `/chat` | `GET` | `chat_read` |
| `/chat` | `DELETE` | `chat_delete` |
| `/prompt` | `POST` | `prompt` |
| `/prompt/cancel` | `POST` | `prompt` |
| `/subscription-status` | `GET` | `subscription_status` |
| `/subscription-details` | `GET` | `subscription_details` |
| `/stripe/create-portal-session` | `POST` | `stripe_create_portal_session` |
| `/apple-iap/verify` | `POST` | `apple_iap_verify` |
| `/account` | `DELETE` | `account_delete` |

`GET /user-hash` still has a legacy `user_read` fallback in server code for older clients. Do not rely on that in new frontend code.

Likewise, use `subscription_status` for `GET /subscription-status`. `subscription_status_read` is stale and should not be used by current clients.

## Reference TypeScript helpers

```ts
export type WalletSigner = (params: {
  walletAddress: string;
  message: string;
}) => Promise<string>;

export function getApiBaseUrl() {
  return API_BASE_URL.replace(/\/+$/, "");
}

export function buildWalletAuthMessage(action: string) {
  const nonce =
    globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random()}`;
  const ts = new Date().toISOString();
  return `Pryv TEE | action=${action} | nonce=${nonce} | ts=${ts}`;
}

export async function signWalletAction(params: {
  walletAddress: string;
  action: string;
  signMessage: WalletSigner;
}) {
  const authMessage = buildWalletAuthMessage(params.action);
  const signature = await params.signMessage({
    walletAddress: params.walletAddress,
    message: authMessage,
  });

  return {
    walletAddress: params.walletAddress,
    authMessage,
    signature,
  };
}

function parseUserId(payload: Record<string, unknown>) {
  const raw = payload.userHash ?? payload.user_hash ?? payload.userId;
  if (typeof raw !== "string" || !/^[a-f0-9]{64}$/i.test(raw)) {
    throw new Error("response did not include a valid hashed user id");
  }
  return raw;
}

export async function authedGet(params: {
  path: string;
  walletAddress: string;
  action: string;
  signMessage: WalletSigner;
  query?: Record<string, string | number | boolean | null | undefined>;
}) {
  const signed = await signWalletAction({
    walletAddress: params.walletAddress,
    action: params.action,
    signMessage: params.signMessage,
  });

  const url = new URL(`${getApiBaseUrl()}${params.path}`);
  for (const [key, value] of Object.entries(params.query ?? {})) {
    if (value !== undefined && value !== null) {
      url.searchParams.set(key, String(value));
    }
  }
  url.searchParams.set("walletAddress", signed.walletAddress);
  url.searchParams.set("message", signed.authMessage);
  url.searchParams.set("signature", signed.signature);

  const response = await fetch(url.toString());
  const json = (await response.json()) as Record<string, unknown>;

  if (!response.ok) {
    throw new Error(`${params.path} failed: ${response.status} ${JSON.stringify(json)}`);
  }

  return json;
}

export async function authedJson(params: {
  path: string;
  method?: "POST" | "DELETE";
  walletAddress: string;
  action: string;
  signMessage: WalletSigner;
  body?: Record<string, unknown>;
}) {
  const signed = await signWalletAction({
    walletAddress: params.walletAddress,
    action: params.action,
    signMessage: params.signMessage,
  });

  const response = await fetch(`${getApiBaseUrl()}${params.path}`, {
    method: params.method ?? "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      ...(params.body ?? {}),
      walletAddress: signed.walletAddress,
      authMessage: signed.authMessage,
      signature: signed.signature,
    }),
  });

  if (response.status === 204) {
    return null;
  }

  const json = (await response.json()) as Record<string, unknown>;
  if (!response.ok) {
    throw new Error(`${params.path} failed: ${response.status} ${JSON.stringify(json)}`);
  }

  return json;
}
```

## Account bootstrap flow

The recommended account bootstrap sequence is:

1. Connect wallet.
2. Call `GET /user-hash`.
3. Cache the hashed `userId`, keyed by normalized wallet address.
4. Load `GET /subscription-status`.
5. Optionally load `GET /user` for tier and spend data.
6. Load `GET /chat-history`.

### Step 1: derive `userId`

```ts
export async function fetchUserId(params: {
  walletAddress: string;
  signMessage: WalletSigner;
}) {
  const payload = await authedGet({
    path: "/user-hash",
    walletAddress: params.walletAddress,
    action: "user_hash",
    signMessage: params.signMessage,
  });

  return parseUserId(payload);
}
```

Cache:

- hashed `userId`

Do not cache:

- signed auth messages
- signatures
- nonces

Clear wallet-scoped caches on disconnect and on account switch.

### Step 2: load account state

Use `GET /subscription-status` as the main entitlement source of truth.

Optional reads:

- `GET /user?userHash=<userId>` for spend and tier summary
- `GET /chat-history?userId=<userId>` for chat list

Example:

```ts
export async function fetchSubscriptionStatus(params: {
  userId: string;
  walletAddress: string;
  signMessage: WalletSigner;
}) {
  return authedGet({
    path: "/subscription-status",
    walletAddress: params.walletAddress,
    action: "subscription_status",
    signMessage: params.signMessage,
    query: { userId: params.userId },
  });
}

export async function fetchUserSummary(params: {
  userId: string;
  walletAddress: string;
  signMessage: WalletSigner;
}) {
  return authedGet({
    path: "/user",
    walletAddress: params.walletAddress,
    action: "user_read",
    signMessage: params.signMessage,
    query: { userHash: params.userId },
  });
}
```

## Chat flows

### List chats

`GET /chat-history?userId=<hashedUserId>`

Recommended usage:

- load on app open
- reload after successful prompt completion
- reload after delete or pin/unpin

### Fetch one chat

`GET /chat?userId=<hashedUserId>&chatId=<chatId>`

Use this to hydrate a thread after selecting it from history or after reconnecting to the app.

### Send a message

`POST /prompt`

Minimum JSON body:

```json
{
  "userId": "<hashedUserId>",
  "chatId": "<chatId>",
  "modelId": "gpt-5.5",
  "message": {
    "id": "<messageId>",
    "content": "Hello",
    "role": "user",
    "createdAt": 1766282400000
  },
  "walletAddress": "0x...",
  "authMessage": "Pryv TEE | action=prompt | nonce=... | ts=...",
  "signature": "0x..."
}
```

Important server behavior:

- `POST /prompt` is subscription-gated
- if the user is not entitled, it returns `402` with `code: "SUBSCRIPTION_REQUIRED"`
- if spend is already exhausted before generation starts, it returns a normal JSON body with `limitReached: true`
- default mode is NDJSON streaming
- async mode is enabled by `Prefer: respond-async`

### Streaming mode

The NDJSON response typically looks like:

```json
{"jobId":"...","assistantMessageId":"...","requestId":"...","piiParameters":{}}
{"w":["Hello","world"]}
{"complete":true,"assistantMessageId":"...","assistantMessage":{"id":"...","content":"Hello world","role":"assistant","createdAt":1766282405000}}
```

Frontend handling rules:

- keep the first line's `jobId`, `requestId`, and `assistantMessageId`
- append every `w` token chunk to the in-flight assistant message
- on the final `complete: true` line, treat the server response as authoritative
- if the stream disconnects after the server has accepted the job, recover with `GET /jobs` or `GET /chat`

### Async mode

If you send:

```http
Prefer: respond-async
```

the server can return:

```json
{
  "accepted": true,
  "requestId": "...",
  "jobId": "...",
  "chatId": "...",
  "assistantMessageId": "..."
}
```

Then poll:

- `GET /jobs?requestId=<requestId>&userId=<userId>`
- or `GET /jobs/<jobId>?userId=<userId>`

If you need to cancel:

- `POST /prompt/cancel`
- body: `{ userId, jobId? or requestId?, walletAddress, authMessage, signature }`
- action: `prompt`

### Pin and unpin chats

Use:

- `POST /chat-history/pin`
- `POST /chat-history/unpin`

Body:

```json
{
  "userId": "<hashedUserId>",
  "chatId": "<chatId>",
  "walletAddress": "0x...",
  "authMessage": "Pryv TEE | action=chat_history_write | nonce=... | ts=...",
  "signature": "0x..."
}
```

The backend enforces a maximum of 5 pinned chats.

### Delete a single chat

Use `DELETE /chat` with action `chat_delete`.

### Clear chat history

Use `DELETE /chat-history` with action `chat_history_delete`.

If you want a full account wipe, use `DELETE /account` instead.

## Subscription and billing flows

### Read entitlement state

Use `GET /subscription-status` for UI gating.

Relevant fields:

- `has_subscription`
- `status`
- `tier`
- `ui_state`
- `provider`
- `expires_at`
- `cancel_at_period_end`
- `appleIapContext`

Branch on this response, not on local assumptions.

On a correctly configured local or deployed server with Apple IAP enabled, even a free user can receive `appleIapContext` with the stable `appAccountToken` and backend-approved `productIds`.

### Web checkout

Use `POST /stripe/create-checkout-session` to start a Stripe subscription.

Body:

```json
{
  "userId": "<hashedUserId>",
  "tier": "basic"
}
```

or:

```json
{
  "userId": "<hashedUserId>",
  "priceId": "price_..."
}
```

This endpoint is not wallet-auth protected in current code. The frontend still needs the hashed `userId`.

### Stripe billing management

Use `POST /stripe/create-portal-session` with wallet auth action `stripe_create_portal_session`.

Body:

```json
{
  "userId": "<hashedUserId>",
  "returnUrl": "https://app.pryv.ai/settings/billing",
  "walletAddress": "0x...",
  "authMessage": "Pryv TEE | action=stripe_create_portal_session | nonce=... | ts=...",
  "signature": "0x..."
}
```

### Apple IAP verification

Use `POST /apple-iap/verify` after a purchase or restore.

Body:

```json
{
  "userId": "<hashedUserId>",
  "walletAddress": "0x...",
  "authMessage": "Pryv TEE | action=apple_iap_verify | nonce=... | ts=...",
  "signature": "0x...",
  "signedTransaction": "eyJhbGciOi...",
  "productId": "pryv.pro",
  "environment": "Sandbox"
}
```

If the server returns `409`, refresh `GET /subscription-status` and route the user according to the returned provider state.

For strict local-server testing, use real Apple Sandbox or TestFlight transactions. This backend path does not support Xcode StoreKit local-testing receipts.

## Account deletion

Use `DELETE /account` with action `account_delete`.

Body:

```json
{
  "userId": "<hashedUserId>",
  "confirm": "DELETE",
  "walletAddress": "0x...",
  "authMessage": "Pryv TEE | action=account_delete | nonce=... | ts=...",
  "signature": "0x..."
}
```

On success, clear:

- cached `userId`
- cached chat history
- cached subscription state
- any wallet-scoped local storage

## Response-shape compatibility

Current server handlers are not perfectly uniform:

- some routes return snake_case
- some `@proper_casings` routes camelize JSON
- some responses contain a mix, such as `appleIapContext` inside otherwise snake_case subscription payloads

The safest frontend approach is:

- send camelCase in JSON bodies
- accept both snake_case and camelCase in responses
- normalize to one app-internal shape after parsing

Examples:

- `userHash` or `user_hash`
- `appleIapContext` or `apple_iap_context`
- `createdAt` or `created_at`

## Troubleshooting

### `server_auth_not_ready`

This is a frontend-side state or fallback. It is not a backend error string.

When you see it, inspect the actual network call and response status first.

### `403 Invalid wallet auth`

Most common causes:

- wrong `action`
- reused nonce
- expired timestamp
- signature for a different message
- using raw wallet address where the route expects hashed `userId`

### Network request failed before auth

That is usually not an auth-contract problem. Check:

- base URL
- DNS
- TLS certificate
- CORS
- device connectivity

### Subscription UI is wrong

Do not infer subscription state from local purchase state. Refresh `GET /subscription-status` and branch on:

- `has_subscription`
- `provider`
- `ui_state`

## Related docs

- `docs/PRYV_TEE_API.md`
- `docs/guides/TEMPO_WALLET_SETUP.md`
- `docs/api/FRONTEND_API_GUIDE.md`
- `docs/guides/EXPO_MOBILE_AUTH_GUIDE.md`
- `docs/guides/EXPO_REACT_NATIVE_SUBSCRIPTIONS.md`
- `docs/guides/ACCOUNT_DELETION_GUIDE.md`
- `docs/STRIPE_BILLING_FRONTEND.md`
