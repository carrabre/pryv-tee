## Vision/Image Prompts: Frontend Guide

Audience: Frontend teams integrating with Pryv server (no backend access required).

### Supported models
- Use `gpt-5`, `gpt-5.1`, or `gpt-5-pro` for prompts that include images.
- Do not send images with xAI models (`grok-4`, `grok-4-fast-reasoning`, `grok-4-1-fast-reasoning`); the server will reject with `400 { code: "MODEL_NOT_VISION_CAPABLE" }`.

### Request shape (POST /prompt)
Send camelCase JSON. The server normalizes it.

```json
{
  "message": {"id": "uuid", "content": "Describe this", "role": "user", "createdAt": 1730000000000},
  "modelId": "gpt-5",
  "userId": "user-hash",
  "chatId": "chat-uuid",
  "images": [
    { "url": "data:image/png;base64,....", "detail": "auto" }
  ]
}
```

### Image rules
- Up to 5 images per request.
- URL schemes allowed: `data:` or `https:` only.
- detail: `low` | `high` | `auto`.
- Max data URI size: ~1.5 MiB decoded per image (overall request must be < 2 MiB).
- Max HTTPS URL length: 8192 characters.

### Choosing a model
```ts
const wantsVision = (body.images?.length ?? 0) > 0;
const modelId = wantsVision ? 'gpt-5.1' : 'grok-4-fast-reasoning';
await streamPrompt(baseUrl, { ...body, modelId });
```

### Stream events (NDJSON)
Your parser should handle these line by line:

- First line:
  - `{ "piiParameters": {...}, "assistantMessageId": "uuid", "requestId": "uuid" }`
- Text chunks:
  - `{ "w": ["partial", "words"], "requestId": "uuid" }`
- Budget limit mid-stream:
  - `{ "limitReached": true, "requestId": "uuid" }`
- Still working (no TTFT yet, emitted at ~10s max once):
  - `{ "status": "stillWorking", "ttftMs": 10234, "requestId": "uuid" }`
- Completion:
  - `{ "complete": true, "assistantMessage": {...}, "limitReached": false, "requestId": "uuid" }`
- Error (stream ended due to provider/network):
  - `{ "error": {"code": "OPENAI_STREAM_ERROR", "message": "..."}, "requestId": "uuid" }`

### Error codes you may see
- Validation
  - `MODEL_NOT_VISION_CAPABLE`: Use `gpt-5`, `gpt-5.1`, or `gpt-5-pro` for images.
  - `TOO_MANY_IMAGES`: Max 5 images.
  - `MISSING_IMAGE_URL`, `INVALID_IMAGE_ITEM`, `INVALID_IMAGE_DETAIL`.
  - `UNSUPPORTED_IMAGE_URL_SCHEME`: Only `data:` or `https:`.
  - `IMAGE_TOO_LARGE` (413): Reduce data URI size; aim < 1.5 MiB decoded.
  - `IMAGE_URL_TOO_LONG`: Shorten the `https:` URL.
- Streaming
  - `OPENAI_RATE_LIMIT` (429 semantics): Backoff and retry.
  - `UPSTREAM_TIMEOUT`: Offer retry.
  - `OPENAI_STREAM_ERROR`: Generic upstream error.

### Client UX guidance
- Present server error messages verbatim; add friendly guidance (switch model, shrink image, etc.).
- If stream ends without `complete` and without an `error` line, treat as failure and offer retry.
- Use a local watchdog: if no first chunk in 15–20s, show a spinner or “still working…”. If no result by 60s, let users cancel/retry.

### TypeScript helpers
```ts
export function estimateDataUriBytes(dataUri: string): number {
  if (!dataUri.startsWith('data:')) return 0;
  const i = dataUri.indexOf(',');
  if (i < 0) return 0;
  const header = dataUri.slice(5, i).toLowerCase();
  const payload = dataUri.slice(i + 1);
  if (header.includes(';base64')) {
    const b64 = payload.replace(/\s+/g, '');
    const pad = b64.endsWith('==') ? 2 : b64.endsWith('=') ? 1 : 0;
    return Math.max(0, Math.floor((b64.length * 3) / 4) - pad);
  }
  try {
    return new TextEncoder().encode(decodeURIComponent(payload)).length;
  } catch {
    return new TextEncoder().encode(payload).length;
  }
}

export function pickModelId(images?: Array<{ url: string }>): string {
  const hasImages = !!images && images.length > 0;
  return hasImages ? 'gpt-5.1' : 'grok-4-fast-reasoning';
}
```

### Curl examples
```bash
curl -N -H 'Content-Type: application/json' -X POST \
  "$BASE_URL/prompt" \
  -d '{
    "message": {"id": "123", "content": "Describe this", "role": "user", "createdAt": 1730000000000},
    "modelId": "gpt-5",
    "userId": "user-abc12345",
    "chatId": "chat-abc12345",
    "images": [{"url": "data:image/png;base64,AAAA..."}]
  }'
```
