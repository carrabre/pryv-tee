import os
from typing import Literal, TypedDict

# Make environment variables optional for testing and to avoid import-time crashes
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY")
XAI_API_KEY = os.environ.get("XAI_API_KEY")
CLAUDE_API_KEY = os.environ.get("CLAUDE_API_KEY")
GOOGLE_API_KEY = os.environ.get("GOOGLE_API_KEY")

ModelId = Literal[
    "gpt-5",
    "gpt-5-pro",
    "gpt-5.1",
    "grok-3",
    "grok-4",
    "grok-4-fast-reasoning",
    # Anthropic identifiers
    "claude-sonnet-4-5",
    "claude-opus-4-5",
    # Google Gemini models
    "gemini-2.5-pro",
    "gemini-2.5-flash",
    "gemini-3-pro-preview",
]

Provider = Literal["openai", "xai", "anthropic", "google"]


class Model(TypedDict):
    id: ModelId
    name: str
    description: str
    provider: Provider
    base_url: str
    api_key: str | None
    input_price: int
    output_price: int
    supports_web_search: bool


# Should always be kept in-sync with `models.ts` in `pryv-chat-ui`,
# except for server-side variables.
models: dict[ModelId, Model] = {
    "gpt-5": {
        "id": "gpt-5",
        "name": "GPT 5",
        "description": "OpenAI's flagship model",
        "provider": "openai",
        "base_url": None,
        "api_key": OPENAI_API_KEY,
        "input_price": 1.25,
        "output_price": 10,
        "supports_web_search": True,
    },
    "gpt-5.1": {
        "id": "gpt-5.1",
        "name": "GPT 5.1",
        "description": "OpenAI's GPT 5.1 model",
        "provider": "openai",
        "base_url": None,
        "api_key": OPENAI_API_KEY,
        "input_price": 1.25,
        "output_price": 10,
        "supports_web_search": True,
    },
    "gpt-5-pro": {
        "id": "gpt-5-pro",
        "name": "GPT 5 Pro",
        "description": "OpenAI's flagship pro model",
        "provider": "openai",
        "base_url": None,
        "api_key": OPENAI_API_KEY,
        "input_price": 5.00,
        "output_price": 15.00,
        "supports_web_search": True,
    },
    "grok-3": {
        "id": "grok-3",
        "name": "Grok 3",
        "description": "Latest model from xAI",
        "provider": "xai",
        "base_url": "https://api.x.ai/v1",
        "api_key": XAI_API_KEY,
        "input_price": 3,
        "output_price": 15,
        # NOTE: grok-3 does not support Responses API search tools
        # Only reasoning models (grok-4, grok-4-fast-reasoning) support search tools
        "supports_web_search": False,
    },
    "grok-4": {
        "id": "grok-4",
        "name": "Grok 4",
        "description": "Reasoning model from xAI",
        "provider": "xai",
        "base_url": "https://api.x.ai/v1",
        "api_key": XAI_API_KEY,
        "input_price": 3,
        "output_price": 15,
        # Search tools enabled via Responses API: [{"type": "web_search"}, {"type": "x_search"}]
        "supports_web_search": True,
    },
    "grok-4-fast-reasoning": {
        "id": "grok-4-fast-reasoning",
        "name": "Grok 4 Fast Reasoning",
        "description": "Fast reasoning model from xAI",
        "provider": "xai",
        "base_url": "https://api.x.ai/v1",
        "api_key": XAI_API_KEY,
        "input_price": 3,
        "output_price": 15,
        # Search tools enabled via Responses API: [{"type": "web_search"}, {"type": "x_search"}]
        "supports_web_search": True,
    },
    "claude-sonnet-4-5": {
        # Use the Anthropic API name directly (no version suffix)
        "id": "claude-sonnet-4-5",
        "name": "Claude Sonnet 4.5",
        "description": "Anthropic Sonnet 4.5 (web search + vision)",
        "provider": "anthropic",
        "base_url": None,
        "api_key": CLAUDE_API_KEY,
        "input_price": 3,   # $3 per 1M input tokens
        "output_price": 15, # $15 per 1M output tokens
        "supports_web_search": True,
    },
    "claude-opus-4-5": {
        # Use the Anthropic API name directly (no version suffix)
        "id": "claude-opus-4-5",
        "name": "Claude Opus 4.5",
        "description": "Anthropic Opus 4.5 (premium reasoning, web search + vision)",
        "provider": "anthropic",
        "base_url": None,
        "api_key": CLAUDE_API_KEY,
        "input_price": 15,  # $15 per 1M input tokens (parity with prior Opus)
        "output_price": 75, # $75 per 1M output tokens
        "supports_web_search": True,
    },
    # Google Gemini models (prices are per 1M tokens; adjust to your plan)
    "gemini-2.5-pro": {
        "id": "gemini-2.5-pro",
        "name": "Gemini 2.5 Pro",
        "description": "Google Gemini 2.5 Pro (grounding + URL Context)",
        "provider": "google",
        "base_url": "https://generativelanguage.googleapis.com",
        "api_key": GOOGLE_API_KEY,
        "input_price": 2,   # placeholder; update per Google pricing
        "output_price": 10, # placeholder; update per Google pricing
        "supports_web_search": True,
    },
    "gemini-2.5-flash": {
        "id": "gemini-2.5-flash",
        "name": "Gemini 2.5 Flash",
        "description": "Google Gemini 2.5 Flash (fast)",
        "provider": "google",
        "base_url": "https://generativelanguage.googleapis.com",
        "api_key": GOOGLE_API_KEY,
        "input_price": 1,   # placeholder; update per Google pricing
        "output_price": 5,  # placeholder; update per Google pricing
        "supports_web_search": True,
    },
    "gemini-3-pro-preview": {
        "id": "gemini-3-pro-preview",
        "name": "Gemini 3 Pro (Preview)",
        "description": "Google Gemini 3 Pro (preview) – high-reasoning multimodal model",
        "provider": "google",
        "base_url": "https://generativelanguage.googleapis.com",
        "api_key": GOOGLE_API_KEY,
        "input_price": 2,   # placeholder; update per Google pricing
        "output_price": 12, # placeholder; update per Google pricing
        "supports_web_search": True,
    },
}
