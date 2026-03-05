# Supported Models

Source of truth: `models.py` in this repo and `GET /v1/models` at runtime.

Last updated: March 5, 2026.

## Current model IDs

| Model ID | Provider | Web Search |
|---|---|---|
| `gpt-5.2` | OpenAI | ✅ |
| `grok-4-1-fast-reasoning` | xAI | ✅ |
| `claude-sonnet-4-6` | Anthropic | ✅ |
| `claude-opus-4-6` | Anthropic | ✅ |
| `gemini-3.1-pro-preview` | Google | ✅ |

## Notes

- OpenAI model support is currently `gpt-5.2` only.
- Claude support is `claude-sonnet-4-6` and `claude-opus-4-6` only (4.5 variants removed).
- Gemini 2.5 aliases are not supported.
- To avoid hardcoding model IDs on clients, fetch `GET /v1/models`.
