## Frontend Anthropic Integration Guide (Claude Sonnet 4.5)

Use the existing `POST /prompt` endpoint. You do not need to send `provider` — the server selects the provider based on `modelId`. Web search and image input are supported by including `tools: [{ type: "web_search" }]` and `images: [...]`. The streaming format (NDJSON) and event shapes are unchanged from the existing integration.

- **Endpoint**: `POST /prompt`
- **Content-Type**: `application/json`
- **Frontend casing**: camelCase (server normalizes internally)
- **Required fields**: `message`, `modelId`, `userId`, `chatId`
- **Anthropic model**: `claude-sonnet-4-5` (ensure it exists in `models.py`)

---

### Request shape
```json
{
  "message": { "id": "uuid", "content": "string", "role": "user", "createdAt": 1730000000000 },
  "modelId": "claude-sonnet-4-5",
  "userId": "user-hash-or-eth",
  "chatId": "chat-uuid",
  "context": "optional-string",
  "tools": [{ "type": "web_search" }],
  "images": [{ "url": "data:image/jpeg;base64,....", "detail": "auto" }],
  "noSave": false,
  "noPiiRedaction": false
}
```

---

### NDJSON stream events (unchanged)
- First line: `{ "piiParameters": { ... }, "assistantMessageId": "uuid", "requestId": "uuid" }`
- Text chunk: `{ "w": ["partial", "words"], "requestId": "uuid" }`
- Budget stop: `{ "limitReached": true, "requestId": "uuid" }`
- Still working: `{ "status": "stillWorking", "ttftMs": 10234, "requestId": "uuid" }`
- Completion: `{ "complete": true, "assistantMessage": { ... }, "limitReached": false, "requestId": "uuid" }`
- Error: `{ "error": { "code": "OPENAI_STREAM_ERROR" | "UPSTREAM_TIMEOUT" | "OPENAI_RATE_LIMIT", "message": "..." }, "requestId": "uuid" }`

---

### Minimal TypeScript stream helper
```ts
type StreamEvent =
  | { piiParameters: Record<string, string>; assistantMessageId: string; requestId: string }
  | { w: string[]; requestId: string }
  | { limitReached: true; requestId: string }
  | { status: 'stillWorking'; ttftMs: number; requestId: string }
  | { complete: true; assistantMessage: any; limitReached?: boolean; requestId: string }
  | { error: { code: string; message: string }; requestId: string };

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
        if ('error' in evt) throw new Error(`${evt.error.code}: ${evt.error.message}`);
      }
    }
  } finally {
    reader.releaseLock();
  }
}
```

---

### Quick-start examples

#### 1) Text-only (Anthropic)
```ts
await streamPrompt(BASE_URL, {
  message: { id: crypto.randomUUID(), content: 'Explain Transformers in 1 paragraph', role: 'user', createdAt: Date.now() },
  modelId: 'claude-sonnet-4-5',
  userId,
  chatId
}, chunk => appendToUI(chunk));
```

```bash
curl -N -H 'Content-Type: application/json' -X POST \
  http://localhost:8000/prompt \
  -d '{
    "message": {"id":"123","content":"Explain Transformers in 1 paragraph","role":"user","createdAt":1730000000000},
    "modelId": "claude-sonnet-4-5",
    "userId": "user-abc12345",
    "chatId": "chat-abc12345"
  }'
```

#### 2) With web search
```ts
await streamPrompt(BASE_URL, {
  message: { id: crypto.randomUUID(), content: 'Summarize today\'s top AI news with citations', role: 'user', createdAt: Date.now() },
  modelId: 'claude-sonnet-4-5',
  userId,
  chatId,
  tools: [{ type: 'web_search' }]
}, chunk => appendToUI(chunk));
```

```bash
curl -N -H 'Content-Type: application/json' -X POST \
  http://localhost:8000/prompt \
  -d '{
    "message": {"id":"123","content":"Summarize today'\''s top AI news with citations","role":"user","createdAt":1730000000000},
    "modelId": "claude-sonnet-4-5",
    "userId": "user-abc12345",
    "chatId": "chat-abc12345",
    "tools": [{ "type": "web_search" }]
  }'
```

#### 3) With images (vision)
Image input should be a data URL (`data:image/*;base64,...`) or an `https:` URL. Prefer small data URLs for quick tests.

Helper to convert a `File` to data URL:
```ts
export async function fileToDataUrl(file: File): Promise<string> {
  const buf = await file.arrayBuffer();
  const b64 = btoa(String.fromCharCode(...new Uint8Array(buf)));
  return `${file.type ? `data:${file.type}` : 'data:application/octet-stream'};base64,${b64}`;
}
```

Send with an image:
```ts
const dataUrl = await fileToDataUrl(myFile);
await streamPrompt(BASE_URL, {
  message: { id: crypto.randomUUID(), content: 'Describe this image', role: 'user', createdAt: Date.now() },
  modelId: 'claude-sonnet-4-5',
  userId,
  chatId,
  images: [{ url: dataUrl, detail: 'auto' }]
}, chunk => appendToUI(chunk));
```

```bash
# Example with a small inline data URL (truncated)
curl -N -H 'Content-Type: application/json' -X POST \
  http://localhost:8000/prompt \
  -d '{
    "message": {"id":"123","content":"Describe this image","role":"user","createdAt":1730000000000},
    "modelId": "claude-3-5-sonnet-latest",
    "userId": "user-abc12345",
    "chatId": "chat-abc12345",
    "images": [{ "url": "data:image/jpeg;base64,/9j/4AAQSkZJRgABAQ..."}]
  }'
```

#### 4) Combined: web search + images
```ts
await streamPrompt(BASE_URL, {
  message: { id: crypto.randomUUID(), content: 'What is in this image and what’s new about it today?', role: 'user', createdAt: Date.now() },
  modelId: 'claude-3-5-sonnet-latest',
  userId,
  chatId,
  tools: [{ type: 'web_search' }],
  images: [{ url: 'data:image/jpeg;base64,...', detail: 'auto' }]
}, chunk => appendToUI(chunk));
```

---

### Model guidance
- Use `modelId: "claude-sonnet-4-5"` for Anthropic web search and images.
- Ensure the chosen `modelId` exists in backend `models.py` and is marked as supporting tools/vision where applicable.
- For a general overview of all providers and endpoints, see `FRONTEND_INTEGRATION.md`.

### Image constraints and tips
- Up to 5 images per request.
- Allowed schemes: `data:` or `https:`.
- `detail`: `low` | `high` | `auto`.
- Keep data URLs reasonably small (≈1–1.5 MiB decoded) for local testing; large payloads may be rejected.

### CORS (local dev)
If your frontend runs on `http://localhost:8743`, the server allows it. Ensure you send requests to `http://127.0.0.1:8000` (or `http://localhost:8000`).

### Error handling in UI
- 400: invalid parameters (e.g., model doesn’t support tools/vision).
- Mid-stream budget stop: a line `{ "limitReached": true }` will arrive—stop reading and show what you have.
- Transient issues: handle `status: "stillWorking"` line and `UPSTREAM_TIMEOUT` or `OPENAI_RATE_LIMIT` errors.

### Smoke tests
- Text-only Anthropic request completes with streamed chunks and final line.
- Web search request returns an answer; verify citations in text if prompted.
- Image request returns a description.
- Combined web search + image request completes.
- Verify the first NDJSON line contains `piiParameters` and that streamed chunks do not contain raw PII.

### Security notes
- Do not log API keys or raw user PII.
- Prefer `https:` image URLs or small `data:` URIs; avoid third-party trackers in URLs.
- Respect rate limits and show user-visible backoff messages on errors.


