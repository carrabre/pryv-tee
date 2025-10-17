## TypeScript Frontend Integration Guide

This guide shows how a TypeScript/React frontend should call this server to:
- Send and receive streamed chat responses
- Enable web search tools where supported
- Attach images (vision input)

It also explains privacy implications for text, images, and tool usage.


### Models
Use one of the `modelId` values from the server's `models.py`:

- `gpt-5`, `gpt-5-pro` (OpenAI)
- `grok-3`, `grok-4`, `grok-4-fast-reasoning` (xAI)
- `claude-sonnet-4-5` (Anthropic)

Some models support `tools` (web search). Vision input is supported by models that accept multimodal content; this server forwards images as content parts when you provide `images` in the request.

---

## Streaming Chat: POST /prompt (NDJSON)

Request shape (camelCase in the frontend; server normalizes to snake_case):

```json
{
  "message": {
    "id": "uuid",
    "content": "string",
    "role": "user",
    "createdAt": 1730000000000
  },
  "modelId": "gpt-5",
  "userId": "user-hash-or-eth",
  "chatId": "chat-uuid",
  "context": "optional-string",
  "tools": [ { "type": "web_search" } ],
  "images": [
    { "url": "data:image/png;base64,....", "detail": "auto" }
  ],
  "noSave": false,
  "noPiiRedaction": false
}
```

Note on CORS during local development:
- Allowed origins: `http://localhost:8743`, `http://127.0.0.1:8743`.
- Use `http://127.0.0.1:8000` or `http://localhost:8000` as your `baseUrl`.

Response is NDJSON (one JSON object per line). Possible events:

```json
{"piiParameters": {"<EMAIL_ADDRESS_1>": "alice@example.com"}, "assistantMessageId": "uuid"}
{"w": ["partial", "words"]}
{"limitReached": true}
{"complete": true, "assistantMessage": {"id": "...", "content": "final text", ...}, "limitReached": false}
```

Notes:
- Text chunks arrive as `{"w": string[]}`. Concatenate with spaces to build the assistant message.
- On budget exhaustion mid-stream, a line `{"limitReached": true}` is sent and streaming stops.
- The first line includes `piiParameters` mapping placeholders back to originals, used by the server to reinsert PII before saving the final message.

### TypeScript fetch example (NDJSON parser)

```ts
type StreamEvent =
  | { piiParameters: Record<string, string>; assistantMessageId: string }
  | { w: string[] }
  | { limitReached: true }
  | { complete: true; assistantMessage: any; limitReached?: boolean };

export async function streamPrompt(baseUrl: string, body: any, onChunk: (text: string) => void) {
  const res = await fetch(`${baseUrl}/prompt`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`);

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  try {
    // Read stream and split by newlines for NDJSON
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let idx;
      while ((idx = buffer.indexOf('\n')) >= 0) {
        const line = buffer.slice(0, idx).trim();
        buffer = buffer.slice(idx + 1);
        if (!line) continue;
        const evt = JSON.parse(line) as StreamEvent;
        if ('w' in evt) onChunk(evt.w.join(' '));
        if ('limitReached' in evt) return;
        if ('complete' in evt) return;
      }
    }
  } finally {
    reader.releaseLock();
  }
}
```

### Sending with web search

```ts
await streamPrompt('http://localhost:8000', {
  message: {
    id: crypto.randomUUID(),
    content: 'Summarize today\'s top AI news with citations',
    role: 'user',
    createdAt: Date.now(),
  },
  modelId: 'gpt-5',
  userId: userId,
  chatId: chatId,
  tools: [{ type: 'web_search' }],
});
```

This server passes `tools` through to OpenAI Responses API for models that have `supports_web_search: true` in `models.py`. If the selected model does not support tools, the server will reject the request with a 400.

### Sending with image input

Provide one or more images:

```ts
await streamPrompt('http://localhost:8000', {
  message: {
    id: crypto.randomUUID(),
    content: 'Describe this image',
    role: 'user',
    createdAt: Date.now(),
  },
  modelId: 'gpt-5',
  userId,
  chatId,
  images: [
    { url: 'data:image/png;base64,....', detail: 'auto' },
  ],
});
```

The backend will convert `images` into multimodal content parts for supported models. If a model does not support vision, the server will reject the request.

For Anthropic-specific tips and examples, see `FRONTEND_ANTHROPIC_README.md`.

---

## User/account endpoints

- `GET /user-hash?walletAddress=0x...&message=...&signature=...` ⇒ `{ userHash }`
- `GET /user?userId=...` ⇒ returns plan and budget data for UI limits
- `GET /chat?userId=...&chatId=...` ⇒ get chat document
- `DELETE /chat` body: `{ userId, chatId }` ⇒ 204
- `GET /chat-history?userId=...` ⇒ list of chats
- `DELETE /chat-history` body: `{ userId }` ⇒ 204

Stripe endpoints are also available for subscriptions (see server `README.md`).

---

## Privacy and data handling

High-level behavior per server code (`app.py`, `ai_functions.py`):

- PII redaction: User text goes through Presidio redaction. Detected PII substrings are replaced with placeholders (e.g., `<EMAIL_ADDRESS_1>`) before being sent to AI providers. After streaming completes, the server reinserts original values into the saved assistant message and computes summaries on the clean text server-side.
- Storage: Unless `noSave` is set, user messages and assistant responses are saved to Pinata/IPFS, along with chat history metadata. Budget usage is tracked per user.
- Limits: Budget enforcement occurs preflight and during streaming to prevent overspend.

### What is sent where

- Text prompts: Redacted text (placeholders) is sent to the model provider. Originals remain only on the server and in IPFS if saving is enabled; placeholders may be visible to the provider.
- Images: Image URLs/data provided by the client are forwarded to the model provider when using vision. If the URL is a `data:` URL, the encoded data is transferred to the provider. Images are not run through Presidio; avoid embedding personal data in images unless necessary.
- Tools (web search): Tool requests are initiated by the model provider as part of Responses API tools. Query text for the search may be derived from your prompt and intermediate reasoning and can reach external search providers via OpenAI tooling.

### Privacy comparison

- Text only
  - Sent to provider: redacted text (placeholders).
  - Stored by server: original user text (unless `noSave`), assistant text with PII reinserted, summaries, and usage counters on IPFS.
  - Notes: You can set `noPiiRedaction: true` for debugging; not recommended for production.

- Web search enabled
  - Sent to provider: redacted text + tool invocation metadata; provider may perform outbound web requests. Portions of your query may appear in third-party logs via provider tooling.
  - Stored by server: same as text, plus any tool usage metadata included in the final assistant message.

- Image input
  - Sent to provider: the image content (by URL or data URI) along with your redacted text. Images are not redacted by this server.
  - Stored by server: only message records; images themselves are not stored by this server unless you explicitly upload/store them elsewhere.

### Practical guidance

- Avoid placing PII inside images. If necessary, blur or crop client-side before sending.
- Prefer remote URLs protected by your own CDN/storage with short-lived, signed links. Data URIs inline the entire image in the request payload.
- Use `noSave: true` for highly sensitive chats (trade-off: no history/search later).
- Consider tier gating web search and warn users that queries may reach third-party search providers via OpenAI tools.

### Quick smoke test to verify Presidio

Use curl to confirm the PII redaction mapping and streaming behavior. The first NDJSON line should contain `piiParameters`, and subsequent `{"w": ...}` chunks should not include the raw PII.

```bash
curl -N -H 'Content-Type: application/json' -X POST \
  http://localhost:8000/prompt \
  -d '{
    "message": {"id": "123", "content": "My email is alice@example.com", "role": "user", "createdAt": 1730000000000},
    "modelId": "gpt-5",
    "userId": "user-abc12345",
    "chatId": "chat-abc12345"
  }'
```

Expected:
- First line includes something like: `{"piiParameters": {"<EMAIL_ADDRESS_1>": "alice@example.com"}, ...}`.
- Streamed word arrays (`{"w": ["..."]}`) should not contain the raw email address.

---

## Minimal client helpers

```ts
export function buildPromptBody(params: {
  content: string;
  modelId: string;
  userId: string;
  chatId: string;
  context?: string;
  webSearch?: boolean;
  images?: Array<{ url: string; detail?: 'low' | 'high' | 'auto' }>;
}) {
  return {
    message: {
      id: crypto.randomUUID(),
      content: params.content,
      role: 'user' as const,
      createdAt: Date.now(),
    },
    modelId: params.modelId,
    userId: params.userId,
    chatId: params.chatId,
    context: params.context,
    tools: params.webSearch ? [{ type: 'web_search' }] : undefined,
    images: params.images && params.images.length > 0 ? params.images : undefined,
  };
}
```

---

## Error cases to handle in UI

- 400 invalid parameters (e.g., unsupported model for tools/vision)
- 200 with `{ "limitReached": true }` mid-stream
- Network interruptions during NDJSON; partial text may already be displayed

---

## Versioning & Compatibility

The `/prompt` format is backward compatible: `tools` and `images` are optional. Older frontends (without these fields) continue to work.


