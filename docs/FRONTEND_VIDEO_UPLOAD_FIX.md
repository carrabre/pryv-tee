# Fix: MISSING_VIDEO_FILE on /prompt

This error means the frontend sent a **video prompt** but did **not include an actual video file** in the request.

## Root cause
`/prompt` expects **multipart/form-data** when a video is involved. If the request is JSON-only, or the file field is missing/misnamed, the server returns:

```json
{ "error": "Missing video file.", "code": "MISSING_VIDEO_FILE" }
```

## Correct request format
When sending a video, use `multipart/form-data` with:
- **`payload`** (or `json`): JSON string for the normal `/prompt` body
- **`file`** (or `video`): the binary video file

### Browser example
```js
const form = new FormData();
form.append("payload", JSON.stringify({
  userId: "<userHash>",
  chatId: "<chatId>",
  modelId: "gpt-5.2",
  message: {
    id: "<msgId>",
    content: "What is happening in this video?",
    role: "user",
    createdAt: Date.now()
  },
  // Optional tuning
  video: {
    minFrames: 10,
    maxFrames: 100,
    secondsPerFrame: 3
  }
}));
form.append("file", videoFile); // must be a File/Blob

const res = await fetch("https://<host>/prompt", {
  method: "POST",
  headers: {
    "Authorization": "Bearer <api_key>",
    "X-Request-Id": crypto.randomUUID()
  },
  body: form
});
```

### cURL example
```bash
curl -N -X POST https://<host>/prompt \
  -H "Authorization: Bearer <api_key>" \
  -F 'payload={"userId":"<userHash>","chatId":"<chatId>","modelId":"gpt-5.2","message":{"id":"<msgId>","content":"Summarize this video","role":"user","createdAt":1766282400000}}' \
  -F "file=@/path/to/video.mp4"
```

## Common frontend mistakes
- **Sending JSON only** while including a `video` object in the payload.
- **Forgetting the `file` field** or naming it incorrectly.
- **Appending a string** instead of a `File`/`Blob` to `FormData`.
- **Setting `Content-Type` manually** for FormData (let the browser set it).

## Checklist for frontend
- Use `FormData` for any video request.
- Include `payload` as a JSON string.
- Include `file` (or `video`) as the actual upload.
- Ensure the file has a `video/*` MIME type.
