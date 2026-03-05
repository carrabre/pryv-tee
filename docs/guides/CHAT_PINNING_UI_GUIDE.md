# Chat Pinning UI Integration Guide

This guide explains how mobile and web clients can pin/unpin chats using the server as the source of truth.

## What the backend now does

- Stores pin state in chat history items:
  - `is_pinned: boolean`
  - `pinned_at: number | null` (Unix ms)
- Enforces a hard limit of **5 pinned chats per user** (`MAX_PINNED_CHATS = 5`).
- Returns `GET /chat-history` already sorted server-side:
  1. Pinned chats first (newest `pinned_at` first)
  2. Unpinned chats after that (newest `updated_at` first)

## API endpoints

### 1) Pin a chat

`POST /chat-history/pin`

Request JSON:

```json
{
  "userId": "<hashed_user_id_or_wallet>",
  "chatId": "<chat_id>",
  "walletAddress": "0x...",
  "authMessage": "action=chat_history_write|nonce=<uuid>|ts=<iso8601>",
  "signature": "0x..."
}
```

Success response (`200`):

```json
{
  "chatId": "<chat_id>",
  "isPinned": true,
  "pinnedAt": 1767480000000,
  "pinnedCount": 3,
  "maxPinnedChats": 5
}
```

Limit reached (`400`):

```json
{
  "error": "You can pin at most 5 chats.",
  "code": "MAX_PINNED_CHATS_REACHED",
  "maxPinnedChats": 5
}
```

### 2) Unpin a chat

`POST /chat-history/unpin`

Request JSON:

```json
{
  "userId": "<hashed_user_id_or_wallet>",
  "chatId": "<chat_id>",
  "walletAddress": "0x...",
  "authMessage": "action=chat_history_write|nonce=<uuid>|ts=<iso8601>",
  "signature": "0x..."
}
```

Success response (`200`) returns updated state with `isPinned: false`.

### 3) Read chat list (already ordered)

`GET /chat-history?userId=<user_id>`

Each item now includes pin fields:

```json
{
  "id": "<chat_id>",
  "title": "Trip planning",
  "created_at": 1767470000000,
  "updated_at": 1767479000000,
  "is_pinned": true,
  "pinned_at": 1767479500000
}
```

## Recommended UI flow (mobile + web)

1. Load chats from `GET /chat-history`.
2. Render a pin toggle per row (`is_pinned` controls icon state).
3. On toggle ON, call `POST /chat-history/pin`.
4. On toggle OFF, call `POST /chat-history/unpin`.
5. After success, refresh `GET /chat-history` (or optimistic update + background refresh).
6. If `MAX_PINNED_CHATS_REACHED`, show: `You can pin up to 5 chats`.

## TypeScript client example

```ts
type PinResult = {
  chatId: string;
  isPinned: boolean;
  pinnedAt: number | null;
  pinnedCount: number;
  maxPinnedChats: number;
};

async function setChatPinned(params: {
  baseUrl: string;
  userId: string;
  chatId: string;
  pinned: boolean;
  walletAddress?: string;
  authMessage?: string;
  signature?: string;
  apiKey?: string;
}): Promise<PinResult> {
  const path = params.pinned ? "/chat-history/pin" : "/chat-history/unpin";

  const res = await fetch(`${params.baseUrl}${path}`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...(params.apiKey ? { Authorization: `Bearer ${params.apiKey}` } : {}),
    },
    body: JSON.stringify({
      userId: params.userId,
      chatId: params.chatId,
      walletAddress: params.walletAddress,
      authMessage: params.authMessage,
      signature: params.signature,
    }),
  });

  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(data?.error || "Failed to update pin state");
    (err as any).code = data?.code;
    throw err;
  }

  return data as PinResult;
}
```

## Notes

- Use the same auth behavior on mobile and web so pinning is consistent across devices.
- Keep `GET /chat-history` as the display source; do not maintain independent local ordering rules.
- For wallet-auth requests, `authMessage` must include `action=chat_history_write`.
