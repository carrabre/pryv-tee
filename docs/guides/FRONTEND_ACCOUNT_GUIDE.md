# Account, billing and chat in a client

For developers of a web or mobile client that signs in with a wallet: the account id, the plan, checkout, prompts, chats and deletion. The [API reference](../PRYV_TEE_API.md) lists every route, field, limit and error.

The code blocks of this page form one TypeScript module without dependencies. It runs in browsers and in Node 22.18 or newer.

## Rules

1. **The account id is not the wallet address.** Get it once with `GET /user-hash`, keep it per address, and send it as `userId`.
2. **Sign every request anew.** Each signature belongs to one action, one nonce and about five minutes. Never store or reuse one.
3. **Send the signature in headers.** In an address it would end up in proxy logs.
4. **Some routes also sign the body:** writes to chats and history, branch, pin and unpin, activation, account keys, storage epochs and the `/v2` deletions. The helper below knows them.
5. **The server decides about the plan.** Read `/subscription-status`; never derive it from a purchase on the device.
6. **`429` and `503` are not refusals.** Sign again and repeat. `403` is one.

## Helpers

```ts
export type SignMessage = (message: string) => Promise<string>

export type Session = {
  /** The server's address, for example https://api.example.com */
  api: string
  walletAddress: string
  /** personal_sign (EIP-191) of the text with the wallet, as 0x... */
  signMessage: SignMessage
}

const SIGNS_BODY = new Set([
  'chat_write', 'chat_history_write', 'chat_mode_activate', 'chat_branch', 'chat_history_pin', 'chat_history_unpin',
  'account_keys_write', 'chat_delete_v2', 'chats_delete_v2',
  'storage_epoch_commit', 'storage_epoch_reopen', 'storage_epoch_rollback', 'storage_epoch_retire',
])

export class ApiError extends Error {
  readonly status: number
  readonly code?: string

  constructor(status: number, code: string | undefined, message: string) {
    super(message)
    this.status = status
    this.code = code
  }
}

async function sha256Hex(text: string) {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text))
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, '0')).join('')
}

/** Sends one signed request. `data` is the query of a GET and the JSON body of everything else. */
export async function call(session: Session, method: string, path: string, action: string, data: Record<string, unknown> = {}) {
  const url = new URL(path, session.api)
  let body: string | undefined
  if (method === 'GET') {
    for (const [name, value] of Object.entries(data)) if (value != null) url.searchParams.set(name, String(value))
  } else {
    body = JSON.stringify(data)
  }
  let message = `Pryv TEE | action=${action} | nonce=${crypto.randomUUID()} | ts=${new Date().toISOString()}`
  if (body && SIGNS_BODY.has(action)) message += ` | body=${await sha256Hex(body)}`

  const response = await fetch(url, {
    method,
    headers: {
      ...(body ? { 'content-type': 'application/json' } : {}),
      'x-wallet-address': session.walletAddress,
      'x-pryv-tee-auth-message': message,
      'x-pryv-tee-auth-signature': await session.signMessage(message),
    },
    body,
  })
  if (response.ok) return response
  const error = await response.json().catch(() => ({}))
  throw new ApiError(response.status, error.code, error.error ?? `HTTP ${response.status}`)
}
```

React Native has no `crypto.randomUUID` and no `crypto.subtle` of its own. Take `randomUUID` and `digestStringAsync` from `expo-crypto`. A nonce made from `Math.random()` contains a dot and is refused with `403 INVALID_NONCE`.

## Sign in

```ts
export async function fetchUserId(session: Session): Promise<string> {
  const { userHash } = await (await call(session, 'GET', '/user-hash', 'user_hash')).json()
  if (!/^[a-f0-9]{64}$/.test(userHash)) throw new Error('No account id in the answer')
  return userHash
}

/** Tier and use of the month. This route takes `userHash`, not `userId`. */
export async function fetchUser(session: Session, userId: string) {
  return (await (await call(session, 'GET', '/user', 'user_read', { userHash: userId })).json()).user
}
```

Keep the id per wallet address, and forget it when the wallet is disconnected or changed. A success of `/user-hash` means "signed in": load the rest afterwards.

`encryptedChatV2Enabled` in the user says which chat routes to use. New clients use encrypted chats only ([Encrypted chat V2](../ENCRYPTED_CHAT_V2.md)). `hasLegacyChats` says that older plaintext chats have to be converted first.

## The plan

```ts
export async function fetchPlan(session: Session, userId: string) {
  return (await call(session, 'GET', '/subscription-status', 'subscription_status', { userId })).json()
}
```

| Field | Meaning |
| --- | --- |
| `has_subscription` | `true` gives access |
| `provider` | `stripe`, `apple` or `null`: where the customer manages the plan |
| `tier`, `status`, `ui_state` | `basic` or `pro`; the provider's status; a summary for the screen |
| `expires_at`, `cancel_at_period_end` | End of the paid period (milliseconds), and whether it is the last one |
| `appleIapContext` | Only while Apple purchases are on: `appAccountToken` and `productIds` for a purchase |

Add `refresh: 'live'` after a purchase to ask Stripe or Apple instead of the stored record.

## Buy and manage with Stripe

```ts
export async function startCheckout(session: Session, userId: string, tier: 'basic' | 'pro'): Promise<string> {
  const answer = await call(session, 'POST', '/stripe/create-checkout-session', 'stripe_create_checkout_session', { userId, tier })
  return (await answer.json()).url
}

export async function openBillingPortal(session: Session, userId: string, returnUrl?: string): Promise<string> {
  const answer = await call(session, 'POST', '/stripe/create-portal-session', 'stripe_create_portal_session', { userId, returnUrl })
  return (await answer.json()).url
}
```

Send the browser to the returned address. A second plan is refused with `409 ALREADY_SUBSCRIBED`: open the management of the first one instead. `returnUrl`, `successRedirect` and `cancelRedirect` must belong to an allowed origin. Prices are open to everybody at `/stripe/price-details`. [Stripe billing](../STRIPE_BILLING_FRONTEND.md) has the details, and [mobile subscriptions](EXPO_REACT_NATIVE_SUBSCRIPTIONS.md) the Apple side.

## Prompts

Preview first, show the result, then send. The [API reference](../PRYV_TEE_API.md#preview-and-send-a-prompt) has a complete script, the request fields and the lines of the stream.

- Send your own `X-Request-Id`. If the connection breaks, the prompt goes on: ask `GET /prompt/requests/<id>` for its state, and do not send it again under another id.
- `402 SUBSCRIPTION_REQUIRED`: no plan. `200` with `limit_reached: true` instead of a stream: the month's cap is used up. `limitReached: true` in the last line: the cap ended this answer.
- `409 PREVIEW_DIGEST_MISMATCH` or `PREVIEW_RECEIPT_INVALID`: something changed, or 10 minutes have passed. Preview again.

## Older plaintext chats

Only for accounts that have not switched yet. For the others these routes answer `409`.

```ts
export async function listChats(session: Session, userId: string) {
  return (await call(session, 'GET', '/chat-history', 'chat_history_read', { userId })).json()
}

export async function readChat(session: Session, userId: string, chatId: string) {
  return (await call(session, 'GET', '/chat', 'chat_read', { userId, chatId })).json()
}

export async function pinChat(session: Session, userId: string, chatId: string, pinned: boolean) {
  const verb = pinned ? 'pin' : 'unpin'
  return (await call(session, 'POST', `/chat-history/${verb}`, `chat_history_${verb}`, { userId, chatId })).json()
}

export async function deleteChat(session: Session, userId: string, chatId: string) {
  await call(session, 'DELETE', '/chat', 'chat_delete', { userId, chatId })
}

export async function deleteAllChats(session: Session, userId: string) {
  await call(session, 'DELETE', '/chats', 'chat_history_delete', { userId })
}
```

An account can pin five chats.

## Delete the account

`DELETE /account` with action `account_delete`. It does not cancel a subscription, and its answer says what remains. The [account deletion guide](ACCOUNT_DELETION_GUIDE.md) has the function and what to tell the user.

## Names in answers

Send camelCase. Answers are camelCase from most routes, and snake_case from `/subscription-status`, `/stripe/*`, `/chat`, `/chat-history` and `/api/v1/*`. Turn them into one form where you read them.

## If something fails

| What you see | Usual reason |
| --- | --- |
| `401 Missing wallet auth fields` | The headers are missing, or a proxy removed them |
| `403 ACTION_MISMATCH` | The action does not belong to the route. `subscription_status_read` and, for pins, `chat_history_write` are old names |
| `403 BODY_MISMATCH` | The route signs its body, and the text lacks the hash or the body was serialized again after signing |
| `403 INVALID_MESSAGE` | The signed text has another form: other separators, extra fields or line breaks |
| `403 TS_EXPIRED`, `NONCE_REPLAY` | The clock is wrong, or a signature was used twice |
| `403 Unauthorized` | `userId` belongs to another wallet |
| `500` from `/user` | `userId` was sent instead of `userHash` |
| A failed request without a status | Address, DNS, certificate or CORS: the page's origin has to be in `PRYV_ALLOWED_CORS_ORIGINS` |
