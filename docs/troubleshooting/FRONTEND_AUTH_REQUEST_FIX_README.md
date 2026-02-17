# Frontend Fast Path: Load Previous Chats Quickly and Reliably

Use this as the implementation handoff for frontend teams.

Goal:

- Restore old chats for returning users.
- Avoid wallet-auth `403` and `/user-hash` `405` errors.
- Minimize time-to-first-chat-list render.

## Backend behavior to design around (verified February 14, 2026)

Bad patterns seen in logs:

- `GET /user-hash` with `action=chat_history_read` -> `403`
- `GET /user-hash` with `action=prompt` -> `403`
- `POST /user-hash` -> `405`
- Reusing one signed message across endpoints -> can fail (nonce/action mismatch)

Good patterns seen in logs:

- `GET /user-hash` with `action=user_hash` (or legacy `action=user_read`) -> `200`
- `GET /chat-history` with `action=chat_history_read` -> `200`
- `GET /chat` with `action=chat_read` -> `200`

## Non-negotiable contract

1. Call `/user-hash` only with `GET`.
2. Call `/user-hash` only with `action=user_hash` (preferred) or `action=user_read` (legacy fallback).
3. Never call `/user-hash` inside `/chat-history`, `/chat`, or `/prompt` request paths.
4. Generate a fresh auth message and signature for every request.
5. Use the hashed ID from `/user-hash` as `userId` for all chat endpoints.
6. For `GET` endpoints, send wallet auth in query params: `walletAddress`, `message`, `signature`.
7. For `POST /prompt`, send wallet auth in JSON fields: `authMessage`, `signature`.

Auth message format (exact):

```text
Pryv TEE | action=<action> | nonce=<uuid> | ts=<iso8601>
```

- `nonce`: unique per request.
- `ts`: current timestamp (target within about 5 minutes).

## Fast retrieval architecture

### 1) Cache hashed user IDs per wallet

Cache key: normalized wallet address (`toLowerCase()`).

Store in:

- Memory cache (fast path in-app).
- Persistent storage (`localStorage`/IndexedDB) for reloads.

Do not cache:

- Auth messages.
- Signatures.
- Nonces.

### 2) Dedupe in-flight `/user-hash` calls

If multiple components request the hashed user ID at once, return the same promise. This removes duplicate wallet signature prompts and avoids extra RTT.

### 3) Keep chat list and chat details independent

- Render chat list as soon as `/chat-history` returns.
- Load selected chat (`/chat`) separately.
- Background prefetch first 1-3 chat details after list render.

### 4) Retry policy (tight and safe)

- On `403` for `/chat-history` or `/chat`: re-sign with fresh nonce/ts and retry once.
- On `404`/invalid-user style failures (if observed): refresh `userId` through `/user-hash`, then retry once.
- Avoid unbounded retries.

### 5) Abort stale requests

If wallet/account changes, cancel in-flight history/detail requests and clear wallet-scoped caches to prevent mixed-user UI.

## Exact request flow (fast path)

### Step 1: Resolve hashed user ID once per wallet/session

Sign:

```text
Pryv TEE | action=user_hash | nonce=<uuid> | ts=<iso8601>
```

Request:

```http
GET /user-hash?walletAddress=<0x...>&message=<signed_message>&signature=<0x...>
```

Read response in this order:

1. `userHash`
2. `user_hash`
3. `userId`

Use this value as `userId` for all chat endpoints.

### Step 2: Load old chat list

Sign:

```text
Pryv TEE | action=chat_history_read | nonce=<uuid> | ts=<iso8601>
```

Request:

```http
GET /chat-history?userId=<hashed_user_id>&walletAddress=<0x...>&message=<signed_message>&signature=<0x...>
```

Important:

- Do not call `/user-hash` in this path.
- Do not send raw wallet address as `userId`.

### Step 3: Load a selected old chat

Sign:

```text
Pryv TEE | action=chat_read | nonce=<uuid> | ts=<iso8601>
```

Request:

```http
GET /chat?userId=<hashed_user_id>&chatId=<chat_id>&walletAddress=<0x...>&message=<signed_message>&signature=<0x...>
```

### Step 4: Send prompt without breaking old-chat flow

Sign:

```text
Pryv TEE | action=prompt | nonce=<uuid> | ts=<iso8601>
```

Request:

```http
POST /prompt
Content-Type: application/json

{
  "walletAddress": "0x...",
  "authMessage": "Pryv TEE | action=prompt | nonce=<uuid> | ts=<iso8601>",
  "signature": "0x...",
  "userId": "<hashed_user_id>",
  "chatId": "<chat_id>",
  "modelId": "<model_id>",
  "message": {
    "id": "<message_id>",
    "content": "Hello",
    "role": "user",
    "createdAt": 1766282400000
  }
}
```

## Reference TypeScript (drop-in pattern)

```ts
type UserHashResponse = {
  userHash?: string;
  user_hash?: string;
  userId?: string;
};

const API_BASE = "/api/tee";
const HASH_TTL_MS = 24 * 60 * 60 * 1000;

const userHashMem = new Map<string, { userId: string; expiresAt: number }>();
const userHashInflight = new Map<string, Promise<string>>();

function walletKey(walletAddress: string): string {
  return walletAddress.toLowerCase();
}

function buildAuthMessage(action: string): string {
  return `Pryv TEE | action=${action} | nonce=${crypto.randomUUID()} | ts=${new Date().toISOString()}`;
}

async function personalSign(message: string, walletAddress: string): Promise<string> {
  const provider = (window as any).ethereum;
  if (!provider) throw new Error("No wallet provider");
  return provider.request({
    method: "personal_sign",
    params: [message, walletAddress]
  });
}

async function signForAction(walletAddress: string, action: string) {
  const authMessage = buildAuthMessage(action);
  const signature = await personalSign(authMessage, walletAddress);
  return { authMessage, signature };
}

function readStoredHash(walletAddress: string): string | null {
  const key = `tee:user-hash:${walletKey(walletAddress)}`;
  const raw = localStorage.getItem(key);
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw) as { userId: string; expiresAt: number };
    if (Date.now() > parsed.expiresAt) {
      localStorage.removeItem(key);
      return null;
    }
    return parsed.userId;
  } catch {
    localStorage.removeItem(key);
    return null;
  }
}

function writeStoredHash(walletAddress: string, userId: string) {
  const key = `tee:user-hash:${walletKey(walletAddress)}`;
  const expiresAt = Date.now() + HASH_TTL_MS;
  userHashMem.set(walletKey(walletAddress), { userId, expiresAt });
  localStorage.setItem(key, JSON.stringify({ userId, expiresAt }));
}

async function fetchUserHash(walletAddress: string): Promise<string> {
  const { authMessage, signature } = await signForAction(walletAddress, "user_hash");
  const url = new URL(`${API_BASE}/user-hash`, window.location.origin);
  url.searchParams.set("walletAddress", walletAddress);
  url.searchParams.set("message", authMessage);
  url.searchParams.set("signature", signature);

  const res = await fetch(url.toString(), { method: "GET" });
  if (!res.ok) throw new Error(`user-hash failed (${res.status})`);

  const data = (await res.json()) as UserHashResponse;
  const userId = data.userHash ?? data.user_hash ?? data.userId;
  if (!userId) throw new Error("user-hash missing userId");
  return userId;
}

export async function ensureHashedUserId(walletAddress: string): Promise<string> {
  const key = walletKey(walletAddress);

  const mem = userHashMem.get(key);
  if (mem && Date.now() < mem.expiresAt) return mem.userId;

  const stored = readStoredHash(walletAddress);
  if (stored) {
    userHashMem.set(key, { userId: stored, expiresAt: Date.now() + HASH_TTL_MS });
    return stored;
  }

  const inflight = userHashInflight.get(key);
  if (inflight) return inflight;

  const request = (async () => {
    try {
      const userId = await fetchUserHash(walletAddress);
      writeStoredHash(walletAddress, userId);
      return userId;
    } finally {
      userHashInflight.delete(key);
    }
  })();

  userHashInflight.set(key, request);
  return request;
}

export async function fetchChatHistoryFast(walletAddress: string) {
  const userId = await ensureHashedUserId(walletAddress);
  const { authMessage, signature } = await signForAction(walletAddress, "chat_history_read");

  const url = new URL(`${API_BASE}/chat-history`, window.location.origin);
  url.searchParams.set("userId", userId);
  url.searchParams.set("walletAddress", walletAddress);
  url.searchParams.set("message", authMessage);
  url.searchParams.set("signature", signature);

  const res = await fetch(url.toString(), { method: "GET" });
  if (!res.ok) throw new Error(`chat-history failed (${res.status})`);
  return res.json();
}

export async function fetchChatById(walletAddress: string, chatId: string) {
  const userId = await ensureHashedUserId(walletAddress);
  const { authMessage, signature } = await signForAction(walletAddress, "chat_read");

  const url = new URL(`${API_BASE}/chat`, window.location.origin);
  url.searchParams.set("userId", userId);
  url.searchParams.set("chatId", chatId);
  url.searchParams.set("walletAddress", walletAddress);
  url.searchParams.set("message", authMessage);
  url.searchParams.set("signature", signature);

  const res = await fetch(url.toString(), { method: "GET" });
  if (!res.ok) throw new Error(`chat failed (${res.status})`);
  return res.json();
}
```

## Required proxy behavior (`/api/tee/*`)

If your Next.js API route or edge proxy currently:

1. Receives `/api/tee/chat-history` or `/api/tee/prompt`
2. Internally re-calls `/user-hash` with the same signed payload
3. Produces `403`

Change it to:

1. Forward request directly to upstream endpoint.
2. Preserve the caller auth fields exactly as provided.
3. Use frontend-resolved cached hashed `userId`.
4. Call `/user-hash` only when cache is missing, expired, or wallet changed.

## Performance checklist (what makes it fast)

- [ ] `ensureHashedUserId(walletAddress)` exists with memory + persistent cache.
- [ ] In-flight dedupe for `/user-hash` is implemented.
- [ ] Chat list request starts immediately once hashed ID is available.
- [ ] Chat detail loads are independent from list rendering.
- [ ] Background prefetch for top chats (bounded concurrency) is enabled.
- [ ] Wallet switch clears wallet-scoped caches and aborts stale requests.
- [ ] No duplicate `/user-hash` calls per route.

## Correctness checklist (what prevents 403/405)

- [ ] No `POST /user-hash`.
- [ ] No `/user-hash` with `action=prompt` or `action=chat_history_read`.
- [ ] Fresh nonce/timestamp/signature for each endpoint call.
- [ ] `/chat-history` uses `action=chat_history_read`.
- [ ] `/chat` uses `action=chat_read`.
- [ ] `/prompt` sends `authMessage` and `signature` in JSON body.
- [ ] All chat endpoints use hashed `userId`, never raw wallet as `userId`.

## Quick production verification

- [ ] Backend logs no longer show `/user-hash` with non-user actions.
- [ ] Backend logs no longer show `POST /user-hash`.
- [ ] Returning wallet users see historical chat list without manual refresh.
- [ ] Selecting an old chat loads messages correctly.
- [ ] Request latency drops after first successful hash lookup (cache hit path).

## Related docs

- `docs/FRONTEND_WALLET_AUTH_WEB_TS.md`
- `docs/guides/chat-retrieval-guide.md`
- `docs/PRYV_TEE_API.md`
