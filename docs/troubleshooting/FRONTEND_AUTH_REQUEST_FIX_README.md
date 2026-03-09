# Frontend Auth Request Fix

Use this when the frontend is failing to restore old chats or is producing wallet-auth `403` and `/user-hash` method/action mistakes.

## Root issue

Most failures come from one of four mistakes:

- calling `/user-hash` with the wrong action
- calling `POST /user-hash` instead of `GET`
- reusing one signed message across multiple endpoints
- sending the raw wallet address as `userId` to chat endpoints

## Correct fast path

### Step 1: resolve hashed user ID once

- call `GET /user-hash`
- sign with `action=user_hash`
- cache the returned hash by normalized wallet address
- dedupe concurrent lookups

### Step 2: load chat history

- call `GET /chat-history`
- sign with `action=chat_history_read`
- send the cached hashed `userId`

### Step 3: load individual chats

- call `GET /chat`
- sign with `action=chat_read`
- send the cached hashed `userId`

### Step 4: send prompts

- call `POST /prompt`
- sign with `action=prompt`
- send `authMessage` and `signature` in the JSON body

## Rules that should not be broken

- `/user-hash` is `GET` only
- `/user-hash` should use `action=user_hash`
- never call `/user-hash` inside chat-history or prompt handlers as a hidden extra hop
- every protected request gets a fresh nonce and timestamp
- never cache signatures or auth messages
- only cache the hashed `userId`

## Performance guidance

To keep chat restore fast:

- keep a memory cache of hashed user IDs
- back it with persistent storage if useful
- dedupe in-flight hash lookups
- load chat list and chat detail independently
- prefetch a small number of top chats after the list renders
- clear wallet-scoped caches on account switch

## Proxy rule

If you proxy `/api/tee/*` through your frontend:

- forward auth fields exactly as provided by the caller
- do not re-call `/user-hash` from inside other request paths
- treat `/user-hash` as its own one-time lookup step

## Production verification

- no `POST /user-hash`
- no `/user-hash` requests using `chat_history_read` or `prompt`
- no raw wallet addresses used as `userId` for chat endpoints
- returning users see old chats quickly after the first valid hash lookup

## Related docs

- `docs/troubleshooting/MOBILE_AUTH_PROPER_FIX_README.md`
- `docs/guides/chat-retrieval-guide.md`
- `docs/FRONTEND_WALLET_AUTH_WEB_TS.md`
