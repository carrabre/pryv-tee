# Frontend: /prompt Request Auth (Fix for 401)

This note explains the correct way to call `/prompt` so the server accepts the request.

## Why you are seeing 401 on `/prompt`
`/prompt` accepts a JSON body that includes a `message` object (the chat content). Wallet auth also needs a signed **auth message**. If you send wallet auth via query params while also sending a JSON body, the server will read the JSON `message` object first (which is not a string) and return `401 Missing wallet auth fields`.

**Fix:** Use a dedicated `authMessage` field for wallet auth (string). The backend now prefers `authMessage` / `auth_message` over the chat `message` object.

## Recommended: API-key auth (works with JSON)

### 1) Get a `userId` (user hash)
You still use wallet signature for `/user-hash`:

```bash
curl -i "https://<host>/user-hash?walletAddress=0x...&message=Sign%20in%20to%20Pryv&signature=0x..."
```

### 2) Call `/prompt` with API key
Send `Authorization: Bearer <api_key>` and a JSON body:

```bash
curl -N -X POST https://<host>/prompt \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <api_key>" \
  -H "X-Request-Id: <uuid>" \
  -d '{
    "userId": "<userHash>",
    "chatId": "<chatId>",
    "modelId": "gpt-5.2",
    "message": {
      "id": "<msgId>",
      "content": "Hello",
      "role": "user",
      "createdAt": 1766282400000
    }
  }'
```

### Browser fetch example
```js
const res = await fetch("https://<host>/prompt", {
  method: "POST",
  headers: {
    "Content-Type": "application/json",
    "Authorization": "Bearer <api_key>",
    "X-Request-Id": crypto.randomUUID()
  },
  body: JSON.stringify({
    userId: "<userHash>",
    chatId: "<chatId>",
    modelId: "gpt-5.2",
    message: {
      id: "<msgId>",
      content: "Hello",
      role: "user",
      createdAt: Date.now()
    }
  })
});
```

## Wallet auth for `/prompt` (now supported in JSON)
Send wallet auth in the JSON body using `authMessage` and `signature`:

```json
{
  "walletAddress": "0x...",
  "authMessage": "Pryv TEE | action=prompt | nonce=<uuid> | ts=<iso8601>",
  "signature": "0x...",
  "userId": "<userHash>",
  "chatId": "<chatId>",
  "modelId": "gpt-5.2",
  "message": {
    "id": "<msgId>",
    "content": "Hello",
    "role": "user",
    "createdAt": 1766282400000
  }
}
```

## Wallet auth message format
When a route expects wallet auth, the signed message **must** include:

```
Pryv TEE | action=<action> | nonce=<uuid> | ts=<iso8601>
```

For `/prompt`, the required action is `prompt`.

Notes:
- `nonce` must be unique (replay protection).
- `ts` must be ISO-8601 and within ~5 minutes of the server time.
- Signature is EIP-191 `personal_sign` on the exact string.

## If you must use wallet auth with `/prompt`
Use the `authMessage` field (string) plus `signature` in the JSON body. Do **not** reuse the chat `message` object for auth.

## Troubleshooting
- `401 Missing wallet auth fields`: You sent wallet auth in the wrong place. Use `authMessage` + `signature` in the JSON body.
- `403 Invalid wallet auth` with codes like `ACTION_MISMATCH`, `TS_EXPIRED`, `NONCE_REPLAY`, or `SIGNATURE_INVALID`: The signed message is malformed or too old, or the signature does not match the wallet address.
