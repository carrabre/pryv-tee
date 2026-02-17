# Mobile Sign-In: Proper Fix Only

This README describes the permanent fix for mobile wallet sign-in and old-chat retrieval.
It intentionally excludes temporary workarounds.

## Scope

Applies to the mobile app (`expo-starter`) calling the Pryv TEE API.

## Root Cause

The backend expects wallet auth fields on `GET` endpoints as query parameters:

- `walletAddress`
- `message`
- `signature`

In the current mobile code, those query params are conditionally included behind `EXPO_PUBLIC_ALLOW_LEGACY_AUTH_QUERY`.
When that flag is `false` (default), `GET` requests can miss required auth fields and fail auth.

## Non-Negotiable Contract

1. `GET /user-hash` only.
2. `/user-hash` action must be `user_hash` (or `user_read` only as legacy fallback).
3. Never call `/user-hash` from `/chat-history`, `/chat`, or `/prompt` paths.
4. Fresh auth message + signature for every request.
5. Use hashed user ID from `/user-hash` as `userId` for chat endpoints.
6. For `GET` endpoints, send auth in query params: `walletAddress`, `message`, `signature`.
7. For `POST /prompt`, send auth in JSON body: `authMessage`, `signature`.

Auth message format:

```text
Pryv TEE | action=<action> | nonce=<uuid> | ts=<iso8601>
```

## Proper Fix Implementation

### 1) Always include query auth on protected `GET` endpoints

Update mobile code to set query params unconditionally for:

- `/user-hash`
- `/user`
- `/chat-history`
- `/chat`

Do not gate this behavior by `EXPO_PUBLIC_ALLOW_LEGACY_AUTH_QUERY`.

Target files in mobile app repo:

- `providers/AccountProvider.tsx`
- `hooks/useChatHistory.ts`

### 2) Keep `/prompt` auth in JSON body

`POST /prompt` must continue sending:

- `walletAddress`
- `authMessage`
- `signature`
- `userId` (hashed)

Target file in mobile app repo:

- `hooks/useChat.ts`

### 3) Parse `/user-hash` response defensively

Accept response keys in this order:

1. `userHash`
2. `user_hash`
3. `userId`

Then validate hash format (64 hex chars) before caching/using it.

Target file in mobile app repo:

- `providers/AccountProvider.tsx`

### 4) Enforce action-per-endpoint correctness

- `/user-hash` -> `action=user_hash`
- `/chat-history` -> `action=chat_history_read`
- `/chat` -> `action=chat_read`
- `/prompt` -> `action=prompt`

Never reuse one signed message across different endpoints.

### 5) Keep hash caching and in-flight dedupe

For `userId` lookup:

- Cache per normalized wallet address.
- Dedupe concurrent `/user-hash` requests.
- Clear wallet-scoped cache on account switch/disconnect.

This prevents duplicate signatures and improves cold-start latency.

## Reference Helper (mobile)

```ts
function attachWalletQueryAuth(
  url: URL,
  walletAddress: string,
  authMessage: string,
  signature: string
) {
  url.searchParams.set("walletAddress", walletAddress);
  url.searchParams.set("message", authMessage);
  url.searchParams.set("signature", signature);
}
```

Use this helper for all protected `GET` requests above.

## What Not To Do

- Do not rely on `EXPO_PUBLIC_ALLOW_LEGACY_AUTH_QUERY` for core TEE auth paths.
- Do not send `POST /user-hash`.
- Do not call `/user-hash` with `action=prompt` or `action=chat_history_read`.
- Do not pass raw wallet address as `userId` to chat endpoints.
- Do not reuse nonce/signature across endpoints.

## Verification Checklist

- Backend shows no `POST /user-hash`.
- Backend shows no `/user-hash` calls with non-user actions.
- Sign-in produces valid hashed user ID.
- Returning users load chat history without manual refresh.
- `GET /chat-history` and `GET /chat` succeed with fresh per-request signatures.
