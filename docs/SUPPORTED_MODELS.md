# Supported models

`models.py` is the source of this list. A client should read it from the server: `GET /.well-known/pryv-models` (open to anyone, with names, abilities and older ids) or `GET /v1/models` (for API keys, ids only).

Checked against the code on 22 December 2026.

## Models

Every model reads pictures, PDFs and tables, can search the web, and can describe video on the older `/prompt` route. Tables go to every model as redacted text, and xAI models get PDF pages as pictures.

| Model | Provider | Reasoning levels | Older ids that lead here |
| --- | --- | --- | --- |
| `gpt-6.3-astra` | OpenAI | `low` to `max` | `gpt-5.6`, `gpt-5.6-sol`, `gpt-5.5`, `gpt-5.5-pro` |
| `gpt-6.2-sol` (default) | OpenAI | `low` to `xhigh` | `gpt-5.6-terra`, `gpt-5.4`, `gpt-5.4-pro`, `gpt-5.3`, `gpt-5.2`, `gpt-5.1` |
| `gpt-6.1-terra` | OpenAI | `low` to `xhigh` | |
| `gpt-6-luna` | OpenAI | `low` to `xhigh` | `gpt-5.6-luna`, `gpt-5.4-mini`, `gpt-5.4-nano` |
| `claude-fable-5-2` | Anthropic | `low` to `max` | `claude-fable-5` |
| `claude-opus-5-5` | Anthropic | `low` to `max` | `claude-opus-5`, `claude-opus-4-7`, `claude-opus-4-6`, `claude-opus-4-5` |
| `claude-sonnet-5-5` | Anthropic | `low` to `max` | `claude-sonnet-5`, `claude-sonnet-4-6`, `claude-sonnet-4-5` |
| `claude-haiku-5-5` | Anthropic | `low` to `max` | |
| `gemini-4-carbon` | Google | `low` to `high` | |
| `gemini-4-neon` | Google | `low` to `xhigh` | `gemini-3.1-pro`, `gemini-3.1-pro-preview`, `gemini-3-pro-preview`, `gemini-2.5-pro` |
| `gemini-4-hydrogen` | Google | `low` to `xhigh` | `gemini-3.8-flash`, `gemini-3.5-flash-lite`, `gemini-3-flash-preview`, `gemini-2.5-flash` |
| `grok-4.7` | xAI | `low` to `xhigh` | `grok-4.6`, `grok-4.5` |
| `grok-4.3` | xAI | `low` to `xhigh` | `grok-4`, `grok-4-1-fast-reasoning`, `grok-4-fast-reasoning` |

- **Levels** are `low`, `medium`, `high`, `xhigh` and `max`. `none`, or no value, sends no setting, so the provider's default applies. A level that a model does not have is refused with the list of those it has.
- **An older id can lead to a more expensive model.** `gpt-5.5` becomes `gpt-6.3-astra`. Name the model you want. `gpt-5.4-pro` and `gpt-5.5-pro` also set the level `high`.
- **Which model sees what.** A chat goes only to the model its user chose. Titles are the first 80 characters of the message, and video frames are described by the chosen model, so nothing goes to another provider.
- **Only Gemini models open links** (`urls`).

## Current server pricing

What the server counts for text, in USD per million tokens. The paid API multiplies it by `API_PRICE_MARGIN_MULTIPLIER` (1.25).

| Model | Input | Output |
| --- | ---: | ---: |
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

These are the server's own numbers, not a quote from the providers. The server estimates tokens from the redacted text, so its numbers differ from what a provider counts.
