# Supported Models

Source of truth: `models.py` in this repo and `GET /v1/models` at runtime.

Last updated: December 15, 2026.

## Current model IDs

| Model ID | Provider | Web Search | CSV Native |
|---|---|---|---|
| `gpt-6.3-astra` | OpenAI | ✅ | — |
| `gpt-6.2-sol` | OpenAI (Default) | ✅ | — |
| `gpt-6.1-terra` | OpenAI | ✅ | — |
| `gpt-6-luna` | OpenAI | ✅ | — |
| `claude-fable-5-2` | Anthropic | ✅ | — |
| `claude-opus-5-5` | Anthropic | ✅ | — |
| `claude-sonnet-5-5` | Anthropic | ✅ | — |
| `claude-haiku-5-5` | Anthropic | ✅ | — |
| `gemini-4-carbon` | Google | ✅ | ✅ |
| `gemini-4-neon` | Google | ✅ | ✅ |
| `gemini-4-hydrogen` | Google | ✅ | ✅ |
| `grok-4.7` | xAI | ✅ | ✅ |
| `grok-4.3` | xAI | ✅ | ✅ |

## Current server pricing

These are the prices currently configured in the server for text-token billing, in USD per 1M tokens.

| Model ID | Input | Output |
|---|---:|---:|
| `gpt-6.3-astra` | 8.00 | 40.00 |
| `gpt-6.2-sol` | 2.00 | 10.00 |
| `gpt-6.1-terra` | 1.00 | 5.00 |
| `gpt-6-luna` | 0.10 | 0.50 |
| `claude-fable-5-2` | 8.00 | 40.00 |
| `claude-opus-5-5` | 4.00 | 20.00 |
| `claude-sonnet-5-5` | 2.00 | 10.00 |
| `claude-haiku-5-5` | 0.10 | 0.50 |
| `gemini-4-carbon` | 4.00 | 20.00 |
| `gemini-4-neon` | 3.00 | 15.00 |
| `gemini-4-hydrogen` | 1.50 | 7.50 |
| `grok-4.7` | 2.00 | 6.00 |
| `grok-4.3` | 1.25 | 2.50 |

## Notes

- Default chat model is `gpt-6.2-sol`. Title and summary generation use `gpt-6-luna`; video summary generation uses `gpt-6.1-terra`.
- OpenAI models: `gpt-6.3-astra` (`low`..`max`, client `none` omits reasoning), `gpt-6.2-sol`, `gpt-6.1-terra`, `gpt-6-luna` (`none` | `low` | `medium` | `high` | `xhigh`).
- Anthropic models (`claude-fable-5-2`, `claude-opus-5-5`, `claude-sonnet-5-5`, `claude-haiku-5-5`) use adaptive thinking + `output_config` effort (`none`..`max`) and native web search.
- Google models (`gemini-4-carbon`, `gemini-4-neon`, `gemini-4-hydrogen`) and xAI models (`grok-4.7`, `grok-4.3`) support vision, PDF, native CSV, web search, and video.
- Legacy aliases (`gpt-5.6*`, `gpt-5.5*`, `gpt-5.4*`, `gpt-5.3`, `gpt-5.2`, `gpt-5.1`, `claude-opus-4-*`, `claude-sonnet-4-*`, `gemini-3*`, `gemini-2.5*`, `grok-4*`) are automatically normalized to their December 2026 equivalents.
- To avoid hardcoding model IDs on clients, fetch `GET /v1/models`.
- The server currently prices only text tokens. It does not separately account for provider-specific image, audio, long-context, or web-search surcharges.
