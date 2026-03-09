# Mobile Wallet Auth: Current Contract

This is the current mobile integration contract for wallet-auth sign-in and old-chat retrieval.

## What still matters

The backend still expects wallet auth on `GET` routes as query parameters and on `POST /prompt` in the JSON body.

For protected `GET` requests, send:

- `walletAddress`
- `message`
- `signature`

For `POST /prompt`, send:

- `walletAddress`
- `authMessage`
- `signature`
- hashed `userId`

## Required request pattern

1. Call `GET /user-hash` first.
2. Use the returned hashed user ID for chat routes.
3. Generate a fresh signed message per endpoint call.
4. Use endpoint-specific actions in the signed message.

Message format:

```text
Pryv TEE | action=<action> | nonce=<uuid> | ts=<iso8601>
```

## Correct action mapping

- `/user-hash` -> `user_hash`
- `/chat-history` -> `chat_history_read`
- `/chat` -> `chat_read`
- `/prompt` -> `prompt`

Do not reuse one signature across multiple endpoints.

## Implementation rules

- always include query auth on protected mobile `GET` routes
- never call `POST /user-hash`
- never send the raw wallet address as `userId` to chat endpoints
- cache the hashed user ID by normalized wallet address
- dedupe concurrent `/user-hash` lookups
- clear wallet-scoped caches on disconnect or account switch

## Response parsing

When reading `/user-hash`, accept:

1. `userHash`
2. `user_hash`
3. `userId`

Then validate before caching.

## Known security mismatch

The runtime currently still exposes `GET /api/mobile/subscription-status` with weaker auth than the test suite expects. Do not treat that as proof that the rest of the mobile auth contract can be relaxed.

The main chat and user flows should still follow the stricter wallet-auth rules above.

## Quick checklist

- no `POST /user-hash`
- no reuse of nonce/signature across endpoints
- `/chat-history` and `/chat` use query auth
- `/prompt` uses body auth plus hashed `userId`
- returning users can load old chats without a second sign-in dance

## Related docs

- `docs/troubleshooting/FRONTEND_AUTH_REQUEST_FIX_README.md`
- `docs/guides/chat-retrieval-guide.md`
- `docs/FRONTEND_WALLET_AUTH_WEB_TS.md`
