# Frontend Integration: Claude Opus 4.6

This file shows exactly what the frontend needs to change to support `claude-opus-4-6`.

## 1) Prefer dynamic model loading (recommended)

If your frontend calls `GET /v1/models`, no hardcoded model list is required.
Once backend deploys this change, `claude-opus-4-6` will appear automatically.

```ts
type OpenAIModel = {
  id: string;
  object: "model";
  created: number;
  owned_by: string;
};

type ListModelsResponse = {
  object: "list";
  data: OpenAIModel[];
};

export async function fetchModels(apiBase: string, apiKey: string) {
  const res = await fetch(`${apiBase}/v1/models`, {
    headers: { Authorization: `Bearer ${apiKey}` },
  });
  if (!res.ok) throw new Error(`Failed to fetch models: ${res.status}`);
  const json = (await res.json()) as ListModelsResponse;
  return json.data.map((m) => m.id);
}
```

## 2) If you keep a local model union/list, add Opus 4.6

Update your frontend model types (for example in `models.ts`):

```ts
export type ModelId =
  | "gpt-5.1"
  | "gpt-5.2"
  | "grok-4-1-fast-reasoning"
  | "claude-sonnet-4-5"
  | "claude-opus-4-5"
  | "claude-opus-4-6"
  | "gemini-3-pro-preview";
```

Update your display catalog (if you have one):

```ts
export const MODEL_OPTIONS = [
  { id: "claude-sonnet-4-5", label: "Claude Sonnet 4.5", provider: "anthropic" },
  { id: "claude-opus-4-5", label: "Claude Opus 4.5", provider: "anthropic" },
  { id: "claude-opus-4-6", label: "Claude Opus 4.6", provider: "anthropic" },
];
```

## 3) Prompt request usage

Use `claude-opus-4-6` in the existing `/prompt` payload:

```ts
const body = {
  message: {
    id: crypto.randomUUID(),
    content: "Summarize the trade-offs in this design.",
    role: "user",
    createdAt: Date.now(),
  },
  modelId: "claude-opus-4-6",
  userId,
  chatId,
  tools: [{ type: "web_search" }],
};

await fetch(`${apiBase}/prompt`, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});
```

## 4) Quick verification checklist

- `GET /v1/models` includes `claude-opus-4-6`
- Model appears in frontend selector
- `/prompt` request with `modelId: "claude-opus-4-6"` returns `200`
- Streaming/non-streaming UI paths both work
- Any model allowlist logic includes `claude-opus-4-6`
