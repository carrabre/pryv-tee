# Supported Models

Source of truth: `models.py` in this repo and `GET /v1/models` at runtime.

Last updated: April 25, 2026.

## Current model IDs

| Model ID | Provider | Web Search |
|---|---|---|
| `gpt-5.5` | OpenAI | ✅ |
| `gpt-5.4` | OpenAI | ✅ |
| `grok-4-1-fast-reasoning` | xAI | ✅ |
| `claude-sonnet-4-6` | Anthropic | ✅ |
| `claude-opus-4-7` | Anthropic | ✅ |
| `gemini-3.1-pro-preview` | Google | ✅ |

## Current server pricing

These are the prices currently configured in the server for text-token billing, in USD per 1M tokens.

| Model ID | Input | Output |
|---|---:|---:|
| `gpt-5.5` | 5.00 | 30.00 |
| `gpt-5.4` | 2.50 | 15.00 |
| `grok-4-1-fast-reasoning` | 0.20 | 0.50 |
| `claude-sonnet-4-6` | 3.00 | 15.00 |
| `claude-opus-4-7` | 5.00 | 25.00 |
| `gemini-3.1-pro-preview` | 2.00 | 12.00 |

## Notes

- OpenAI model support is `gpt-5.5` and `gpt-5.4`.
- GPT-5.5 is the default OpenAI model.
- GPT-5.5 and GPT-5.4 accept `reasoning: { "effort": "none" | "low" | "medium" | "high" | "xhigh" }`.
- Default GPT reasoning effort is `none` when the client does not send one.
- Legacy requests using `gpt-5.4-pro` are still accepted and normalized to `gpt-5.4` with `reasoning.effort = "high"`.
- Claude support is `claude-sonnet-4-6` and `claude-opus-4-7` only (4.5 variants removed).
- Gemini 2.5 aliases are not supported.
- To avoid hardcoding model IDs on clients, fetch `GET /v1/models`.
- The server currently prices only text tokens. It does not separately account for provider-specific image, audio, long-context, or web-search surcharges.
