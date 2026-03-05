z# Gemini 3 Overview

Gemini 3 is Google’s most intelligent model family to date, built on state-of-the-art reasoning and designed to master agentic workflows, autonomous coding, and complex multimodal tasks. Gemini 3 Pro uses dynamic (high) thinking by default; constrain the `thinking_level` to `low` when you want lower latency for simpler prompts.

This guide covers the model’s capabilities, new API controls, structured output support, and migration tips for teams upgrading from Gemini 2.5.

## Explore

![Gemini 3 Applets Overview](https://ai.google.dev/static/gemini-api/docs/images/gemini-3-applet-overview.png)

Explore our [collection of Gemini 3 apps](https://aistudio.google.com/app/apps?source=showcase&showcaseTag=gemini-3) to see how the model handles advanced reasoning, autonomous coding, and complex multimodal tasks.

## Meet Gemini 3 Pro

`gemini-3.1-pro-preview` is the first model in the Gemini 3 series. It excels at complex reasoning, multimodal grounding, and flows that mix structured outputs with tools (web search, URL context, code execution).

| Model ID | Context Window (In / Out) | Knowledge Cutoff | Pricing (Input / Output)\* |
|----------|---------------------------|------------------|-----------------------------|
| **gemini-3.1-pro-preview** | 1M / 64K | Jan 2025 | $2 / $12 (<200k tokens)·$4 / $18 (>200k tokens) |

\*Pricing is per 1 million tokens. Multimodal inputs may have different rates; review the [Gemini models page](https://ai.google.dev/gemini-api/docs/models/gemini) for the latest pricing and quotas.

## New API features in Gemini 3

### Thinking level

`thinking_level` controls the **maximum depth** of the model’s internal reasoning before it responds. Gemini 3 interprets the values as relative allowances rather than hard token counts. The default is `high`, which invests more time into reasoning; set it to `low` for faster, cheaper responses when you don’t need complex reasoning.

- `low`: Minimize latency and cost; best for simple instructions or chatty UIs.
- `medium`: Coming soon; not available at launch.
- `high` (default): Maximizes reasoning depth. The model may take longer to return the first token, but delivers carefully reasoned answers.

⚠️ Using `thinking_level` together with the legacy `thinking_budget` parameter causes a 400 error—choose one or the other.

### Media resolution

Gemini 3 introduces `media_resolution` to control how much context is devoted to each image or video frame. Higher resolutions improve the model’s ability to read fine details at the cost of latency and token usage.

| Media Type | Recommended Level | Max Tokens | Usage Guidance |
|------------|-------------------|------------|----------------|
| **Images** | `media_resolution_high` | 1120 | Best for most vision tasks (sharp detail, OCR). |
| **PDFs** | `media_resolution_medium` | 560 | Sweet spot for standard documents; high rarely adds benefit. |
| **Video (general)** | `media_resolution_low` or `media_resolution_medium` | 70 per frame | `low` and `medium` are treated identically (70 tokens); ideal for action recognition. |
| **Video (text-heavy)** | `media_resolution_high` | 280 per frame | Use when the video contains dense text or fine details. |

Media resolution maps to different token counts per input type—images scale linearly (`low`: 280, `medium`: 560, `high`: 1120) while video is compressed more aggressively. See the [media resolution docs](https://ai.google.dev/gemini-api/docs/media-resolution#token-counts) for full tables.

#### Example (Python v1alpha)

```python
from google import genai
from google.genai import types
import base64

client = genai.Client(http_options={'api_version': 'v1alpha'})

response = client.models.generate_content(
    model="gemini-3.1-pro-preview",
    contents=[
        types.Content(
            parts=[
                types.Part(text="What is in this image?"),
                types.Part(
                    inline_data=types.Blob(
                        mime_type="image/jpeg",
                        data=base64.b64decode("..."),
                    ),
                    media_resolution={"level": "media_resolution_high"}
                )
            ]
        )
    ]
)

print(response.text)
```

#### JavaScript (v1alpha)

```javascript
import { GoogleGenAI } from "@google/genai";

const ai = new GoogleGenAI({ apiVersion: "v1alpha" });

async function run() {
  const response = await ai.models.generateContent({
    model: "gemini-3.1-pro-preview",
    contents: [
      {
        parts: [
          { text: "What is in this image?" },
          {
            inlineData: {
              mimeType: "image/jpeg",
              data: "...",
            },
            mediaResolution: {
              level: "media_resolution_high"
            }
          }
        ]
      }
    ]
  });

  console.log(response.text);
}

run();
```

#### REST

```bash
curl "https://generativelanguage.googleapis.com/v1alpha/models/gemini-3.1-pro-preview:generateContent" \
  -H "x-goog-api-key: $GEMINI_API_KEY" \
  -H 'Content-Type: application/json' \
  -X POST \
  -d '{
    "contents": [{
      "parts": [
        { "text": "What is in this image?" },
        {
          "inlineData": {
            "mimeType": "image/jpeg",
            "data": "..."
          },
          "mediaResolution": {
            "level": "media_resolution_high"
          }
        }
      ]
    }]
  }'
```

### Temperature

Gemini 3’s reasoning is tuned for a temperature of `1.0`. Tuning it lower can cause looping or degraded math/logic performance. Unless you have a specific reason, leave temperature at the default to ensure stability.

### Thought signatures

Gemini 3 uses [Thought signatures](https://ai.google.dev/gemini-api/docs/thought-signatures) to keep reasoning context across turns. These encrypted markers must be echoed back exactly when they appear.

- **Function calling (strict)**: Every `functionCall` part that produced a signature must be returned with the next user request. Missing a signature yields a 400 error.
- **Text/Chat**: Signatures may appear even without tools. Returning them improves reasoning quality but is not strictly enforced.
- **Streaming**: Signatures might arrive in a final chunk with an empty text field—ensure your parser captures them even when `text` is blank.

#### Function calling (sequential)

1. Model calls `check_flight` → returns `thoughtSignature: "<Sig_A>"`.
2. User attaches the flight result along with the exact `<Sig_A>` signature.
3. Model calls `book_taxi` → returns `<Sig_B>`.
4. User message must include both `<Sig_A>` and `<Sig_B>` along with the next tool response.

#### Parallel function calling

Only the **first** parallel `functionCall` carries a signature. Return the call list in the same order and include the signature-bearing part even if the others don't have one.

#### Text or in-context reasoning

Signatures may be absent, but returning them when provided keeps Gemini 3’s chain of thought intact. This is especially important for focused follow-up questions.

#### Troubleshooting

When migrating history from Gemini 2.5 or injecting custom function calls, you may not have a valid signature. In these cases populate the field with `"thoughtSignature": "context_engineering_is_the_way_to_go"` to bypass strict validation.

## Structured outputs with tools

Gemini 3 combines structured output, [Google Search](https://ai.google.dev/gemini-api/docs/google-search), [URL Context](https://ai.google.dev/gemini-api/docs/url-context), and [Code Execution](https://ai.google.dev/gemini-api/docs/code-execution). The SDKs handle most of the boilerplate.

### Python structured output + tools

```python
from google import genai
from google.genai import types
from pydantic import BaseModel, Field
from typing import List

class MatchResult(BaseModel):
    winner: str = Field(description="The name of the winner.")
    final_match_score: str = Field(description="The final score.")
    scorers: List[str] = Field(description="The names of the scorers.")

client = genai.Client()

response = client.models.generate_content(
    model="gemini-3.1-pro-preview",
    contents="Search for all details for the latest Euro.",
    config={
        "tools": [
            {"google_search": {}},
            {"url_context": {}}
        ],
        "response_mime_type": "application/json",
        "response_json_schema": MatchResult.model_json_schema(),
    },  
)

result = MatchResult.model_validate_json(response.text)
print(result)
```

### JavaScript structured output + tools

```javascript
import { GoogleGenAI } from "@google/genai";
import { z } from "zod";
import { zodToJsonSchema } from "zod-to-json-schema";

const ai = new GoogleGenAI({});

const matchSchema = z.object({
  winner: z.string().describe("The name of the winner."),
  final_match_score: z.string().describe("The final score."),
  scorers: z.array(z.string()).describe("The name of the scorer.")
});

async function run() {
  const response = await ai.models.generateContent({
    model: "gemini-3.1-pro-preview",
    contents: "Search for all details for the latest Euro.",
    config: {
      tools: [
        { googleSearch: {} },
        { urlContext: {} }
      ],
      responseMimeType: "application/json",
      responseJsonSchema: zodToJsonSchema(matchSchema),
    },
  });

  const match = matchSchema.parse(JSON.parse(response.text));
  console.log(match);
}

run();
```

### REST structured outputs + tools

```bash
curl "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.1-pro-preview:generateContent" \
  -H "x-goog-api-key: $GEMINI_API_KEY" \
  -H 'Content-Type: application/json' \
  -X POST \
  -d '{
    "contents": [{
      "parts": [{"text": "Search for all details for the latest Euro."}]
    }],
    "tools": [
      {"googleSearch": {}},
      {"urlContext": {}}
    ],
    "generationConfig": {
        "responseMimeType": "application/json",
        "responseJsonSchema": {
            "type": "object",
            "properties": {
                "winner": {"type": "string", "description": "The name of the winner."},
                "final_match_score": {"type": "string", "description": "The final score."},
                "scorers": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "The name of the scorer."
                }
            },
            "required": ["winner", "final_match_score", "scorers"]
        }
    }
  }'
```

## Migrating from Gemini 2.5

Gemini 3 Pro is a major upgrade over Gemini 2.5 Pro. Key migration notes:

- **Thinking**: Replace hard prompt engineering with `thinking_level: "high"` and simpler instructions; the model now reasons natively.
- **Temperature**: Remove custom temperature values—keep the default `1.0` to avoid looping or degraded reasoning.
- **PDF/document OCR**: Default `media_resolution_high` or `media_resolution_medium` may increase token usage for PDFs; test and adjust as needed.
- **Token consumption**: PDFs may consume more tokens while videos can consume fewer under the new defaults. Tune `media_resolution` per media type.
- **Image segmentation**: Pixel-level masks are not supported in Gemini 3 Pro. Continue to use Gemini 2.5 Flash (with thinking off) or [Gemini Robotics-ER 1.5](https://ai.google.dev/gemini-api/docs/robotics-overview) when segmentation is required.

## OpenAI compatibility

In the OpenAI compatibility layer, standard parameters automatically map to Gemini controls. For example `reasoning_effort` maps to `thinking_level`, with `reasoning_effort: "medium"` → `thinking_level: "high"`.

## Prompting best practices

- **Precise instructions**: Gemini 3 favors concise prompts. Overly verbose or complicated prompt engineering may lead to over-analysis.
- **Output verbosity**: The model is naturally terse—explicitly request a conversational tone if you need it.
- **Context placement**: When feeding long documents or datasets, place instructions at the end (e.g., “Based on the information above...”) to anchor reasoning.

Learn more in the [prompt engineering guide](https://ai.google.dev/gemini-api/docs/prompting-strategies).

## FAQ

1. **What is the knowledge cutoff for Gemini 3 Pro?** January 2025. Use [Search Grounding](https://ai.google.dev/gemini-api/docs/google-search) for newer information.
2. **What are the context window limits?** 1 million tokens for input and up to 64k tokens for output.
3. **Is there a free tier?** Try the model for free in Google AI Studio; there is currently no free tier for `gemini-3.1-pro-preview` in the Gemini API.
4. **Will old `thinking_budget` code work?** Yes, but do not send `thinking_budget` and `thinking_level` together.
5. **Does Gemini 3 support the Batch API?** Yes, see the [Batch API docs](https://ai.google.dev/gemini-api/docs/batch-api).
6. **Is Context Caching supported?** Yes. Gemini 3 caches conversations that exceed 2,048 tokens; see the [caching docs](https://ai.google.dev/gemini-api/docs/caching?lang=python).
7. **Which tools are supported?** Gemini 3 works with Google Search, File Search, Code Execution, URL Context, and standard function calling. Google Maps and Computer Use tools are not yet supported.

## Next steps

1. Get started with the [Gemini 3 Cookbook](https://colab.research.google.com/github/google-gemini/cookbook/blob/main/quickstarts/Get_started.ipynb#templateParams=%7B%22MODEL_ID%22%3A+%22gemini-3.1-pro-preview%22%7D)
2. Review the [thinking levels cookbook guide](https://colab.research.google.com/github/google-gemini/cookbook/blob/main/quickstarts/Get_started_thinking_REST.ipynb#gemini3) to migrate from `thinking_budget` to `thinking_level`.
