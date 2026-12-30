# Supported models

`models.py` is the source of this list. A client should read it from the server: `GET /.well-known/pryv-models` (open to anyone, with names, abilities and older ids) or `GET /v1/models` (for API keys, ids only).

Checked against the code and against the providers' own pages ([sources](#sources)) on 22 December 2026, and for the GPT models before 6 on 30 December 2026. No model was called for the first table's levels, limits and prices: they are what the providers document.

## Models

Every model reads pictures, PDFs and tables, can search the web, and can describe video on the older `/prompt` route. Tables go to every model as redacted text, and xAI models get PDF pages as pictures.

| Model | Provider | Input it can hold | Reasoning levels | Level if you name none |
| --- | --- | ---: | --- | --- |
| `gpt-6.3-astra` | OpenAI | 922,000 | `low` to `max` | `medium` |
| `gpt-6.2-sol` (default) | OpenAI | 922,000 | `low` to `max` | `medium` |
| `gpt-6.1-terra` | OpenAI | 922,000 | `low` to `max` | `medium` |
| `gpt-6-luna` | OpenAI | 922,000 | `low` to `max` | `medium` |
| `gpt-5.6-sol` | OpenAI | 922,000 | `low` to `max` | `medium` |
| `gpt-5.6-terra` | OpenAI | 922,000 | `low` to `max` | `medium` |
| `gpt-5.5` | OpenAI | 922,000 | `low` to `xhigh` | `medium` |
| `gpt-5.1` | OpenAI | 272,000 | `low` to `high` | does not think |
| `gpt-4.1` | OpenAI | 1,014,000 | | cannot think |
| `gpt-4o-2024-11-20` | OpenAI | 111,000 | | cannot think |
| `claude-fable-5-2` | Anthropic | 1,000,000 | `low` to `max` | `high` |
| `claude-opus-5-6` | Anthropic | 1,000,000 | `low` to `max` | `medium` |
| `claude-opus-5-5` | Anthropic | 1,000,000 | `low` to `max` | `medium` |
| `claude-sonnet-5-6` | Anthropic | 1,000,000 | `low` to `max` | `medium` |
| `claude-sonnet-5-5` | Anthropic | 1,000,000 | `low` to `max` | `high` |
| `claude-haiku-5-5` | Anthropic | 1,000,000 | `low` to `max` | `medium` |
| `gemini-4-carbon` | Google | 1,048,576 | `low` to `high` | `medium` |
| `gemini-4-neon` | Google | 1,048,576 | `low` to `xhigh` | `high` |
| `gemini-helium` | Google | 1,048,576 | `minimal` to `xhigh` | `high` |
| `gemini-4-hydrogen` | Google | 1,048,576 | `low` to `xhigh` | `high` |
| `gemini-3.5-flash-lite` | Google | 1,048,576 | `minimal` to `high` | `minimal` |
| `grok-4.7` | xAI | 500,000 | `low` to `xhigh` | `high` |
| `grok-4.3` | xAI | 1,000,000 | `low` to `xhigh` | `low` |

All of them are released versions, not previews. The input is in tokens.

- **ChatGPT has dropped the GPT models before 6,** and people still want them: GPT-4o and GPT-4.1 on 13 February 2026, GPT-5.1 on 11 March, GPT-5.5 on 14 October and GPT-5.6 on 23 December. OpenAI switches `gpt-4o-2024-11-20` and `gpt-4.1` off in the API on **14 January 2027** and `gpt-5.1` on **1 April 2027**. Take each out of `models.py` before its day.
- **Levels** are `minimal`, `low`, `medium`, `high`, `xhigh` and `max`. A level that a model does not have is refused with the list of those it has.
- **`none`, or no value, does not turn thinking off.** It sends no setting, and the model uses the level in the last column. Most of these models cannot stop thinking, and those that can (GPT-6.1 Terra, GPT-6 Luna, Claude Haiku 5.5 and Grok 4.3) are not asked to. For a fast answer name `low`, or `minimal` where it exists.
- **`grok-4.3` above `medium`:** xAI's pages disagree. The model's page lists `high` and `xhigh`, the guide on reasoning does not. Pryv follows the model's page, so these two levels may not make it think more.
- **What the server sends** is less than a model can hold: about the last 240,000 tokens of the earlier messages (`CONTEXT_TOKEN_BUDGET`), and the new one. Claude's thinking and answer together get 16,384 tokens, or 64,000 from the level `high` on. Claude can refuse, or think until that limit is reached. Then the request fails: an empty answer never looks like a finished one.
- **Which model sees what.** A chat goes only to the model its user chose. Titles are the first 80 characters of the message, and video frames are described by the chosen model, so nothing goes to another provider.
- **Only Gemini models open links** (`urls`).

## Current server pricing

What the server counts for text, in USD per million tokens. The paid API multiplies it by `API_PRICE_MARGIN_MULTIPLIER` (1.25). These are the providers' standard prices, and `tests/test_model_catalog.py` pins them.

| Model | Input | Output | Long request: input | Output | Long means |
| --- | ---: | ---: | ---: | ---: | --- |
| `gpt-6.3-astra` | 8.00 | 40.00 | 16.00 | 60.00 | over 272,000 tokens |
| `gpt-6.2-sol` | 2.00 | 10.00 | 4.00 | 15.00 | over 272,000 tokens |
| `gpt-6.1-terra` | 1.00 | 5.00 | 2.00 | 7.50 | over 272,000 tokens |
| `gpt-6-luna` | 0.10 | 0.50 | 0.20 | 0.75 | over 272,000 tokens |
| `gpt-5.6-sol` | 5.00 | 30.00 | 10.00 | 45.00 | over 272,000 tokens |
| `gpt-5.6-terra` | 2.00 | 12.00 | 4.00 | 18.00 | over 272,000 tokens |
| `gpt-5.5` | 5.00 | 30.00 | 10.00 | 45.00 | over 272,000 tokens |
| `gpt-5.1` | 1.25 | 10.00 | | | |
| `gpt-4.1` | 2.00 | 8.00 | | | |
| `gpt-4o-2024-11-20` | 2.50 | 10.00 | | | |
| `claude-fable-5-2` | 8.00 | 40.00 | | | |
| `claude-opus-5-6` | 4.00 | 20.00 | | | |
| `claude-opus-5-5` | 4.00 | 20.00 | | | |
| `claude-sonnet-5-6` | 2.00 | 10.00 | | | |
| `claude-sonnet-5-5` | 2.00 | 10.00 | | | |
| `claude-haiku-5-5` | 0.10 | 0.50 | 0.50 | 2.50 | over 100,000 tokens |
| `gemini-4-carbon` | 4.00 | 20.00 | | | |
| `gemini-4-neon` | 3.00 | 15.00 | | | |
| `gemini-helium` | 1.50 | 7.50 | | | |
| `gemini-4-hydrogen` | 1.50 | 7.50 | | | |
| `gemini-3.5-flash-lite` | 0.30 | 2.50 | | | |
| `grok-4.7` | 2.00 | 6.00 | 4.00 | 12.00 | from 200,000 tokens |
| `grok-4.3` | 1.25 | 2.50 | 2.50 | 5.00 | from 200,000 tokens |

- **A long request costs more as a whole,** its input and its answer. That applies to the public API, machine payments and MCP chats. With the usual `CONTEXT_TOKEN_BUDGET` no request to OpenAI gets that long.
- **In the app's own chats the provider counts.** An answer from OpenAI or xAI costs the plan what the provider reports, with thinking, files, searches and earlier messages. Input that OpenAI has read before costs 5 to 50% of the price above, and keeping new input for the next message costs a quarter more from GPT-5.6 on.
- **The paid API estimates** tokens from the redacted text. It does not count pictures, thinking, searches or cached input, which the providers bill.

## Older ids

Saved chats and older clients may name models that Pryv offered before. Such an id leads to a successor. It never leads to a model with a higher output price, and to one with a higher input price only where OpenAI itself names that successor: `gpt-5.2` and `gpt-5.3`.

Prices are input and output, in USD per million tokens. The left ones are what the provider charges for the older id now, or charged last.

| Older id | Its price | Leads to | Price there |
| --- | ---: | --- | ---: |
| `gpt-5.6` | 5.00, 30.00 | `gpt-5.6-sol` | 5.00, 30.00 |
| `gpt-5.5-pro` | 30.00, 180.00 | `gpt-6.3-astra`, level `high` | 8.00, 40.00 |
| `gpt-5.4-pro` | 30.00, 180.00 | `gpt-6.2-sol`, level `high` | 2.00, 10.00 |
| `gpt-5.4` | 2.50, 15.00 | `gpt-6.2-sol` | 2.00, 10.00 |
| `gpt-5.3`, `gpt-5.2` | 1.75, 14.00 | `gpt-6.2-sol` | **2.00**, 10.00 |
| `gpt-4o` | 2.50, 10.00 | `gpt-4o-2024-11-20` | 2.50, 10.00 |
| `gpt-5.4-mini` | 0.75, 4.50 | `gpt-6-luna` | 0.10, 0.50 |
| `gpt-5.6-luna`, `gpt-5.4-nano` | 0.20, 1.20 and 1.25 | `gpt-6-luna` | 0.10, 0.50 |
| `claude-opus-5`, `claude-opus-4-7`, `claude-opus-4-6`, `claude-opus-4-5` | 5.00, 25.00 | `claude-opus-5-5` | 4.00, 20.00 |
| `claude-sonnet-4-6` | 3.00, 15.00 | `claude-sonnet-5-5` | 2.00, 10.00 |
| `claude-sonnet-5` | 2.00, 10.00 | `claude-sonnet-5-5` | 2.00, 10.00 |
| `claude-sonnet-4-5` | 3.00, 15.00 | `claude-sonnet-5-6` | 2.00, 10.00 |
| `claude-fable-5` | 10.00, 50.00 | `claude-fable-5-2` | 8.00, 40.00 |
| `gemini-3.1-pro`, `gemini-3.1-pro-preview`, `gemini-3-pro-preview` | 2.00, 12.00 | `gemini-helium` | 1.50, 7.50 |
| `gemini-3.8-flash`, `gemini-2.5-pro` | 1.50, 7.50 (half until 31 December 2026) | `gemini-helium` | 1.50, 7.50 |
| `gemini-3-flash-preview` | 0.50, 3.00 | `gemini-3.5-flash-lite` | 0.30, 2.50 |
| `gemini-2.5-flash` | 0.30, 2.50 | `gemini-3.5-flash-lite` | 0.30, 2.50 |
| `grok-4.6`, `grok-4.5` | 2.00, 6.00 | `grok-4.7` | 2.00, 6.00 |
| `grok-4`, `grok-4-fast-reasoning`, `grok-4-1-fast-reasoning` | 1.25, 2.50 | `grok-4.3` | 1.25, 2.50 |

- Google itself answers `gemini-2.5-pro` with 3.8 Flash and `gemini-2.5-flash` with 3.5 Flash-Lite, and xAI answers the three older Grok ids with Grok 4.3, at those models' prices.
- Older Opus ids lead to Opus 5.5, not 5.6, because Opus 5.6 [requires 30 days of retention](#what-each-provider-keeps).
- Anthropic retires `claude-opus-4-5` on 22 January 2027. Apart from the three older GPT models above, none of the models in the first table has a retirement date. For the Claude models Anthropic promises at least until September 2027.

## What each provider keeps

Providers get the redacted text, not the user's identity ([metadata](METADATA_PRIVACY.md#what-providers-get)). Every request is made so that they keep as little as a request can ask for. What remains follows from the provider's terms and from the operator's account.

| Provider | What Pryv sends | What the provider still keeps |
| --- | --- | --- |
| OpenAI | `store: false`, so the response is not saved for later use | Logs for abuse checks for up to 30 days, which can hold prompts and answers. An account can apply for zero data retention |
| Anthropic | There is no such setting. Web search uses `web_search_20250305`: later versions filter the results in a container that keeps data for up to 30 days | Up to 30 days under standard retention. **Fable 5.2 and Opus 5.6 require these 30 days.** An account with zero data retention gets an error for them unless Anthropic has approved it, and can use Opus 5.5 and Sonnet 5.6 instead. Flagged chats up to 2 years |
| Google | `store: false`, which overrides the project's logging. Without it, projects created since 26 October 2026 keep every request and answer, for 55 days by default | Prompts and answers for 55 days for abuse checks. With web search also 30 days for search, which cannot be turned off. Gemini 4 models may keep parts of a prompt in a cache on disk for up to 12 hours |
| xAI | `store: false`, and `include: ["reasoning.encrypted_content"]`, without which xAI keeps the model's reasoning | Requests and answers for 30 days for abuse checks, then they are deleted. A team can turn on zero data retention |

- **Training.** All four state that they do not train on what comes through the paid API unless the customer agrees. For Google that holds only for a project with billing: the free tier may be used for training and read by people. `GOOGLE_API_KEY` must belong to a paid project that has not joined the Contributor Tier.
- **Links** in `urls` are opened by Google, so the website sees Google's request.
- **Settings of the account** (zero data retention, project logging, data sharing) are the operator's to check. The server cannot read them.

## Sources

Read on 22 December 2026:

- OpenAI: [models](https://developers.openai.com/api/docs/models), [prices](https://developers.openai.com/api/docs/pricing), [reasoning levels](https://developers.openai.com/api/docs/guides/deployment-checklist), [deprecations](https://developers.openai.com/api/docs/deprecations), [data](https://developers.openai.com/api/docs/guides/your-data)
- Anthropic: [models](https://platform.claude.com/docs/en/models/overview), [prices](https://platform.claude.com/docs/en/about-claude/pricing), [effort](https://platform.claude.com/docs/en/build-with-claude/effort), [deprecations](https://platform.claude.com/docs/en/about-claude/model-deprecations), [data](https://platform.claude.com/docs/en/manage-claude/api-and-data-retention), [web search](https://platform.claude.com/docs/en/agents-and-tools/tool-use/web-search-tool)
- Google: [models](https://aistudio.google.com/docs/models), [prices](https://aistudio.google.com/docs/pricing), [thinking](https://aistudio.google.com/docs/thinking), [deprecations](https://aistudio.google.com/docs/deprecations), [logs](https://aistudio.google.com/docs/logs-datasets), [zero data retention](https://aistudio.google.com/docs/zdr), [abuse checks](https://aistudio.google.com/docs/usage-policies), [terms](https://aistudio.google.com/docs/terms)
- xAI: [models](https://docs.grok.com/developers/models), [prices](https://docs.grok.com/developers/pricing), [reasoning](https://docs.grok.com/developers/model-capabilities/text/reasoning), [older models](https://docs.grok.com/developers/migration/may-15-retirement), [Responses API](https://docs.grok.com/developers/rest-api-reference/inference/responses), [data](https://docs.grok.com/developers/faq/security)
