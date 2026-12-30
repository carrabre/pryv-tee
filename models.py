from __future__ import annotations

import os
from typing import Literal, NotRequired, TypedDict, cast

# Make environment variables optional for testing and to avoid import-time crashes
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY")
XAI_API_KEY = os.environ.get("XAI_API_KEY")
CLAUDE_API_KEY = os.environ.get("CLAUDE_API_KEY")
GOOGLE_API_KEY = os.environ.get("GOOGLE_API_KEY")

# Provider endpoints are measured with the image and never read from the environment; the provider
# clients reach only these hosts (secure_openai_client.check_egress).
OPENAI_BASE_URL = "https://api.openai.com/v1"
ANTHROPIC_BASE_URL = "https://api.anthropic.com"
GOOGLE_BASE_URL = "https://generativelanguage.googleapis.com"
XAI_BASE_URL = "https://api.x.ai/v1"
PROVIDER_BASE_URLS = frozenset({OPENAI_BASE_URL, ANTHROPIC_BASE_URL, GOOGLE_BASE_URL, XAI_BASE_URL})

ModelId = Literal[
    # OpenAI flagship & reasoning models (December 2026)
    "gpt-6.3-astra",
    "gpt-6.2-sol",
    "gpt-6.1-terra",
    "gpt-6-luna",
    # Models that ChatGPT has dropped and OpenAI's API still has
    "gpt-5.6-sol",
    "gpt-5.6-terra",
    "gpt-5.5",
    "gpt-5.1",
    "gpt-4.1",
    "gpt-4o-2024-11-20",
    # Anthropic Claude 5.x identifiers
    "claude-fable-5-2",
    "claude-opus-5-6",
    "claude-opus-5-5",
    "claude-sonnet-5-6",
    "claude-sonnet-5-5",
    "claude-haiku-5-5",
    # Google Gemini identifiers
    "gemini-4-carbon",
    "gemini-4-neon",
    "gemini-helium",
    "gemini-4-hydrogen",
    "gemini-3.5-flash-lite",
    # xAI Grok identifiers
    "grok-4.7",
    "grok-4.3",
]

Provider = Literal["openai", "xai", "anthropic", "google"]
ReasoningEffort = Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"]
Gpt54ReasoningEffort = ReasoningEffort


class ReasoningConfig(TypedDict):
    effort: ReasoningEffort


class LongContext(TypedDict):
    """Prices of a whole request whose input is longer than `over_tokens`."""

    over_tokens: int
    input_price: float
    output_price: float


class Model(TypedDict):
    id: ModelId
    name: str
    description: str
    provider: Provider
    base_url: str
    api_key: str | None
    input_price: float
    # What OpenAI charges for input it has read before, such as the earlier messages of a chat.
    cached_input_price: NotRequired[float]
    output_price: float
    long_context: LongContext | None
    supports_web_search: bool
    supports_vision: bool
    supports_pdf: bool
    supports_csv: bool
    supports_video: bool
    supports_reasoning: bool
    # The levels to choose from, as the provider has them. A client may also send "none". It means no
    # setting, and the provider then uses default_reasoning_effort: most models cannot stop thinking.
    reasoning_efforts: list[str]
    default_reasoning_effort: ReasoningEffort


# Client applications should derive their visible model catalog from this
# service rather than maintaining a private, duplicated source of truth.
#
# Prices are USD per million tokens. They feed billing: tests/test_model_catalog.py pins them, the
# levels and the defaults to the providers' own pages, with the date of the last check.
models: dict[ModelId, Model] = {
    "gpt-6.3-astra": {
        "id": "gpt-6.3-astra",
        "name": "GPT 6.3 Astra",
        "description": "OpenAI flagship model for deep reasoning and complex tasks",
        "provider": "openai",
        "base_url": OPENAI_BASE_URL,
        "api_key": OPENAI_API_KEY,
        "input_price": 8.0,
        "cached_input_price": 0.40,
        "output_price": 40.0,
        "long_context": {"over_tokens": 272_000, "input_price": 16.0, "output_price": 60.0},
        "supports_web_search": True,
        "supports_vision": True,
        "supports_pdf": True,
        "supports_csv": False,
        "supports_video": True,
        "supports_reasoning": True,
        "reasoning_efforts": ["low", "medium", "high", "xhigh", "max"],
        "default_reasoning_effort": "medium",
    },
    "gpt-6.2-sol": {
        "id": "gpt-6.2-sol",
        "name": "GPT 6.2 Sol",
        "description": "OpenAI balanced default model for general chat and reasoning",
        "provider": "openai",
        "base_url": OPENAI_BASE_URL,
        "api_key": OPENAI_API_KEY,
        "input_price": 2.0,
        "cached_input_price": 0.10,
        "output_price": 10.0,
        "long_context": {"over_tokens": 272_000, "input_price": 4.0, "output_price": 15.0},
        "supports_web_search": True,
        "supports_vision": True,
        "supports_pdf": True,
        "supports_csv": False,
        "supports_video": True,
        "supports_reasoning": True,
        "reasoning_efforts": ["low", "medium", "high", "xhigh", "max"],
        "default_reasoning_effort": "medium",
    },
    "gpt-6.1-terra": {
        "id": "gpt-6.1-terra",
        "name": "GPT 6.1 Terra",
        "description": "OpenAI high-throughput mid-tier model",
        "provider": "openai",
        "base_url": OPENAI_BASE_URL,
        "api_key": OPENAI_API_KEY,
        "input_price": 1.0,
        "cached_input_price": 0.05,
        "output_price": 5.0,
        "long_context": {"over_tokens": 272_000, "input_price": 2.0, "output_price": 7.50},
        "supports_web_search": True,
        "supports_vision": True,
        "supports_pdf": True,
        "supports_csv": False,
        "supports_video": True,
        "supports_reasoning": True,
        "reasoning_efforts": ["low", "medium", "high", "xhigh", "max"],
        "default_reasoning_effort": "medium",
    },
    "gpt-6-luna": {
        "id": "gpt-6-luna",
        "name": "GPT 6 Luna",
        "description": "OpenAI ultra-fast model for titles, summaries, and lightweight tasks",
        "provider": "openai",
        "base_url": OPENAI_BASE_URL,
        "api_key": OPENAI_API_KEY,
        "input_price": 0.10,
        "cached_input_price": 0.01,
        "output_price": 0.50,
        "long_context": {"over_tokens": 272_000, "input_price": 0.20, "output_price": 0.75},
        "supports_web_search": True,
        "supports_vision": True,
        "supports_pdf": True,
        "supports_csv": False,
        "supports_video": True,
        "supports_reasoning": True,
        "reasoning_efforts": ["low", "medium", "high", "xhigh", "max"],
        "default_reasoning_effort": "medium",
    },
    # ChatGPT dropped these: GPT-4o and GPT-4.1 on 13 February 2026, GPT-5.1 on 11 March, GPT-5.5 on
    # 14 October and GPT-5.6 on 23 December. OpenAI switches GPT-4o and GPT-4.1 off here, too, on
    # 14 January 2027, and GPT-5.1 on 1 April 2027. The others have no such date.
    "gpt-5.6-sol": {
        "id": "gpt-5.6-sol",
        "name": "GPT 5.6 Sol",
        "description": "In ChatGPT until December 23, 2026",
        "provider": "openai",
        "base_url": OPENAI_BASE_URL,
        "api_key": OPENAI_API_KEY,
        "input_price": 5.0,
        "cached_input_price": 0.50,
        "output_price": 30.0,
        "long_context": {"over_tokens": 272_000, "input_price": 10.0, "output_price": 45.0},
        "supports_web_search": True,
        "supports_vision": True,
        "supports_pdf": True,
        "supports_csv": False,
        "supports_video": True,
        "supports_reasoning": True,
        "reasoning_efforts": ["low", "medium", "high", "xhigh", "max"],
        "default_reasoning_effort": "medium",
    },
    "gpt-5.6-terra": {
        "id": "gpt-5.6-terra",
        "name": "GPT 5.6 Terra",
        "description": "In ChatGPT Work until December 23, 2026",
        "provider": "openai",
        "base_url": OPENAI_BASE_URL,
        "api_key": OPENAI_API_KEY,
        "input_price": 2.0,
        "cached_input_price": 0.20,
        "output_price": 12.0,
        "long_context": {"over_tokens": 272_000, "input_price": 4.0, "output_price": 18.0},
        "supports_web_search": True,
        "supports_vision": True,
        "supports_pdf": True,
        "supports_csv": False,
        "supports_video": True,
        "supports_reasoning": True,
        "reasoning_efforts": ["low", "medium", "high", "xhigh", "max"],
        "default_reasoning_effort": "medium",
    },
    "gpt-5.5": {
        "id": "gpt-5.5",
        "name": "GPT 5.5",
        "description": "In ChatGPT until October 14, 2026",
        "provider": "openai",
        "base_url": OPENAI_BASE_URL,
        "api_key": OPENAI_API_KEY,
        "input_price": 5.0,
        "cached_input_price": 0.50,
        "output_price": 30.0,
        "long_context": {"over_tokens": 272_000, "input_price": 10.0, "output_price": 45.0},
        "supports_web_search": True,
        "supports_vision": True,
        "supports_pdf": True,
        "supports_csv": False,
        "supports_video": True,
        "supports_reasoning": True,
        "reasoning_efforts": ["low", "medium", "high", "xhigh"],
        "default_reasoning_effort": "medium",
    },
    "gpt-5.1": {
        "id": "gpt-5.1",
        "name": "GPT 5.1",
        "description": "In ChatGPT until March 11, 2026",
        "provider": "openai",
        "base_url": OPENAI_BASE_URL,
        "api_key": OPENAI_API_KEY,
        "input_price": 1.25,
        "cached_input_price": 0.125,
        "output_price": 10.0,
        "long_context": None,
        "supports_web_search": True,
        "supports_vision": True,
        "supports_pdf": True,
        "supports_csv": False,
        "supports_video": True,
        "supports_reasoning": True,
        "reasoning_efforts": ["low", "medium", "high"],
        "default_reasoning_effort": "none",
    },
    "gpt-4.1": {
        "id": "gpt-4.1",
        "name": "GPT 4.1",
        "description": "In ChatGPT until February 13, 2026",
        "provider": "openai",
        "base_url": OPENAI_BASE_URL,
        "api_key": OPENAI_API_KEY,
        "input_price": 2.0,
        "cached_input_price": 0.50,
        "output_price": 8.0,
        "long_context": None,
        "supports_web_search": True,
        "supports_vision": True,
        "supports_pdf": True,
        "supports_csv": False,
        "supports_video": True,
        "supports_reasoning": False,
        "reasoning_efforts": [],
        "default_reasoning_effort": "none",
    },
    "gpt-4o-2024-11-20": {
        "id": "gpt-4o-2024-11-20",
        "name": "GPT 4o",
        "description": "In ChatGPT until February 13, 2026",
        "provider": "openai",
        "base_url": OPENAI_BASE_URL,
        "api_key": OPENAI_API_KEY,
        "input_price": 2.50,
        "cached_input_price": 1.25,
        "output_price": 10.0,
        "long_context": None,
        "supports_web_search": True,
        "supports_vision": True,
        "supports_pdf": True,
        "supports_csv": False,
        "supports_video": True,
        "supports_reasoning": False,
        "reasoning_efforts": [],
        "default_reasoning_effort": "none",
    },
    "claude-fable-5-2": {
        "id": "claude-fable-5-2",
        "name": "Claude Fable 5.2",
        "description": "Anthropic premier model for deep synthesis, coding, and agentic work",
        "provider": "anthropic",
        "base_url": ANTHROPIC_BASE_URL,
        "api_key": CLAUDE_API_KEY,
        "input_price": 8.0,
        "output_price": 40.0,
        "long_context": None,
        "supports_web_search": True,
        "supports_vision": True,
        "supports_pdf": True,
        "supports_csv": False,
        "supports_video": True,
        "supports_reasoning": True,
        "reasoning_efforts": ["low", "medium", "high", "xhigh", "max"],
        "default_reasoning_effort": "high",
    },
    "claude-opus-5-6": {
        "id": "claude-opus-5-6",
        "name": "Claude Opus 5.6",
        "description": "Anthropic Opus 5.6 for long and demanding work",
        "provider": "anthropic",
        "base_url": ANTHROPIC_BASE_URL,
        "api_key": CLAUDE_API_KEY,
        "input_price": 4.0,
        "output_price": 20.0,
        "long_context": None,
        "supports_web_search": True,
        "supports_vision": True,
        "supports_pdf": True,
        "supports_csv": False,
        "supports_video": True,
        "supports_reasoning": True,
        "reasoning_efforts": ["low", "medium", "high", "xhigh", "max"],
        "default_reasoning_effort": "medium",
    },
    "claude-opus-5-5": {
        "id": "claude-opus-5-5",
        "name": "Claude Opus 5.5",
        "description": "Anthropic Opus 5.5, the previous Opus",
        "provider": "anthropic",
        "base_url": ANTHROPIC_BASE_URL,
        "api_key": CLAUDE_API_KEY,
        "input_price": 4.0,
        "output_price": 20.0,
        "long_context": None,
        "supports_web_search": True,
        "supports_vision": True,
        "supports_pdf": True,
        "supports_csv": False,
        "supports_video": True,
        "supports_reasoning": True,
        "reasoning_efforts": ["low", "medium", "high", "xhigh", "max"],
        "default_reasoning_effort": "medium",
    },
    "claude-sonnet-5-6": {
        "id": "claude-sonnet-5-6",
        "name": "Claude Sonnet 5.6",
        "description": "Anthropic Sonnet 5.6 balanced speed and intelligence model",
        "provider": "anthropic",
        "base_url": ANTHROPIC_BASE_URL,
        "api_key": CLAUDE_API_KEY,
        "input_price": 2.0,
        "output_price": 10.0,
        "long_context": None,
        "supports_web_search": True,
        "supports_vision": True,
        "supports_pdf": True,
        "supports_csv": False,
        "supports_video": True,
        "supports_reasoning": True,
        "reasoning_efforts": ["low", "medium", "high", "xhigh", "max"],
        "default_reasoning_effort": "medium",
    },
    "claude-sonnet-5-5": {
        "id": "claude-sonnet-5-5",
        "name": "Claude Sonnet 5.5",
        "description": "Anthropic Sonnet 5.5, the previous Sonnet",
        "provider": "anthropic",
        "base_url": ANTHROPIC_BASE_URL,
        "api_key": CLAUDE_API_KEY,
        "input_price": 2.0,
        "output_price": 10.0,
        "long_context": None,
        "supports_web_search": True,
        "supports_vision": True,
        "supports_pdf": True,
        "supports_csv": False,
        "supports_video": True,
        "supports_reasoning": True,
        "reasoning_efforts": ["low", "medium", "high", "xhigh", "max"],
        "default_reasoning_effort": "high",
    },
    "claude-haiku-5-5": {
        "id": "claude-haiku-5-5",
        "name": "Claude Haiku 5.5",
        "description": "Anthropic Haiku 5.5 fast lightweight reasoning model",
        "provider": "anthropic",
        "base_url": ANTHROPIC_BASE_URL,
        "api_key": CLAUDE_API_KEY,
        "input_price": 0.10,
        "output_price": 0.50,
        "long_context": {"over_tokens": 100_000, "input_price": 0.50, "output_price": 2.50},
        "supports_web_search": True,
        "supports_vision": True,
        "supports_pdf": True,
        "supports_csv": False,
        "supports_video": True,
        "supports_reasoning": True,
        "reasoning_efforts": ["low", "medium", "high", "xhigh", "max"],
        "default_reasoning_effort": "medium",
    },
    "gemini-4-carbon": {
        "id": "gemini-4-carbon",
        "name": "Gemini 4 Carbon",
        "description": "Google Gemini 4 flagship multimodal reasoning model",
        "provider": "google",
        "base_url": GOOGLE_BASE_URL,
        "api_key": GOOGLE_API_KEY,
        "input_price": 4.0,
        "output_price": 20.0,
        "long_context": None,
        "supports_web_search": True,
        "supports_vision": True,
        "supports_pdf": True,
        "supports_csv": True,
        "supports_video": True,
        "supports_reasoning": True,
        "reasoning_efforts": ["low", "medium", "high"],
        "default_reasoning_effort": "medium",
    },
    "gemini-4-neon": {
        "id": "gemini-4-neon",
        "name": "Gemini 4 Neon",
        "description": "Google Gemini 4 balanced multimodal reasoning model",
        "provider": "google",
        "base_url": GOOGLE_BASE_URL,
        "api_key": GOOGLE_API_KEY,
        "input_price": 3.0,
        "output_price": 15.0,
        "long_context": None,
        "supports_web_search": True,
        "supports_vision": True,
        "supports_pdf": True,
        "supports_csv": True,
        "supports_video": True,
        "supports_reasoning": True,
        "reasoning_efforts": ["low", "medium", "high", "xhigh"],
        "default_reasoning_effort": "high",
    },
    "gemini-helium": {
        "id": "gemini-helium",
        "name": "Gemini Helium",
        "description": "Google Gemini Helium fast multimodal reasoning model",
        "provider": "google",
        "base_url": GOOGLE_BASE_URL,
        "api_key": GOOGLE_API_KEY,
        "input_price": 1.50,
        "output_price": 7.50,
        "long_context": None,
        "supports_web_search": True,
        "supports_vision": True,
        "supports_pdf": True,
        "supports_csv": True,
        "supports_video": True,
        "supports_reasoning": True,
        "reasoning_efforts": ["minimal", "low", "medium", "high", "xhigh"],
        "default_reasoning_effort": "high",
    },
    "gemini-4-hydrogen": {
        "id": "gemini-4-hydrogen",
        "name": "Gemini 4 Hydrogen",
        "description": "Google Gemini 4 Hydrogen, the previous fast model",
        "provider": "google",
        "base_url": GOOGLE_BASE_URL,
        "api_key": GOOGLE_API_KEY,
        "input_price": 1.50,
        "output_price": 7.50,
        "long_context": None,
        "supports_web_search": True,
        "supports_vision": True,
        "supports_pdf": True,
        "supports_csv": True,
        "supports_video": True,
        "supports_reasoning": True,
        "reasoning_efforts": ["low", "medium", "high", "xhigh"],
        "default_reasoning_effort": "high",
    },
    "gemini-3.5-flash-lite": {
        "id": "gemini-3.5-flash-lite",
        "name": "Gemini 3.5 Flash-Lite",
        "description": "Google Gemini 3.5 Flash-Lite lowest-cost multimodal model",
        "provider": "google",
        "base_url": GOOGLE_BASE_URL,
        "api_key": GOOGLE_API_KEY,
        "input_price": 0.30,
        "output_price": 2.50,
        "long_context": None,
        "supports_web_search": True,
        "supports_vision": True,
        "supports_pdf": True,
        "supports_csv": True,
        "supports_video": True,
        "supports_reasoning": True,
        "reasoning_efforts": ["minimal", "low", "medium", "high"],
        "default_reasoning_effort": "minimal",
    },
    "grok-4.7": {
        "id": "grok-4.7",
        "name": "Grok 4.7",
        "description": "xAI Grok 4.7 frontier reasoning and real-time search model",
        "provider": "xai",
        "base_url": XAI_BASE_URL,
        "api_key": XAI_API_KEY,
        "input_price": 2.0,
        "output_price": 6.0,
        "long_context": {"over_tokens": 199_999, "input_price": 4.0, "output_price": 12.0},
        "supports_web_search": True,
        "supports_vision": True,
        "supports_pdf": True,
        "supports_csv": True,
        "supports_video": True,
        "supports_reasoning": True,
        "reasoning_efforts": ["low", "medium", "high", "xhigh"],
        "default_reasoning_effort": "high",
    },
    "grok-4.3": {
        "id": "grok-4.3",
        "name": "Grok 4.3",
        "description": "xAI Grok 4.3 fast reasoning and real-time search model",
        "provider": "xai",
        "base_url": XAI_BASE_URL,
        "api_key": XAI_API_KEY,
        "input_price": 1.25,
        "output_price": 2.50,
        "long_context": {"over_tokens": 199_999, "input_price": 2.50, "output_price": 5.0},
        "supports_web_search": True,
        "supports_vision": True,
        "supports_pdf": True,
        "supports_csv": True,
        "supports_video": True,
        "supports_reasoning": True,
        "reasoning_efforts": ["low", "medium", "high", "xhigh"],
        "default_reasoning_effort": "low",
    },
}

# Providers whose account cannot serve customers: without credit, or on terms that let it keep prompts.
for _model_id in [m for m, spec in models.items() if spec["provider"] in os.environ.get("PRYV_CLOSED_PROVIDERS", "").split(",")]:
    del models[_model_id]

DEFAULT_MODEL_ID: ModelId = "gpt-6.2-sol"

GPT_6_3_ASTRA_MODEL_ID: ModelId = "gpt-6.3-astra"
GPT_6_2_SOL_MODEL_ID: ModelId = "gpt-6.2-sol"
GPT_6_1_TERRA_MODEL_ID: ModelId = "gpt-6.1-terra"
GPT_6_LUNA_MODEL_ID: ModelId = "gpt-6-luna"

# Backwards-compatible aliases kept for internal callers/tests.
GPT_5_5_MODEL_ID: ModelId = GPT_6_3_ASTRA_MODEL_ID
GPT_5_4_MODEL_ID: ModelId = GPT_6_2_SOL_MODEL_ID
LEGACY_GPT_5_4_PRO_MODEL_ID = "gpt-5.4-pro"
LEGACY_GPT_5_5_PRO_MODEL_ID = "gpt-5.5-pro"

ALL_REASONING_EFFORTS = {"none", "minimal", "low", "medium", "high", "xhigh", "max"}
GPT_5_4_REASONING_EFFORTS = {"none", "low", "medium", "high", "xhigh"}
# People choose these for the way they write (utils.system_prompt).
OLDER_GPT_MODEL_IDS = {model_id for model_id in models if model_id.startswith(("gpt-4", "gpt-5"))}
GPT_REASONING_MODEL_IDS = {model_id for model_id, spec in models.items() if spec["reasoning_efforts"]}

# Ids that Pryv offered before. An older id must not lead to a model that costs more than it did, unless
# the provider itself has named that successor (tests/test_model_catalog.py, docs/SUPPORTED_MODELS.md).
# Older Opus ids stay on Opus 5.5: Anthropic requires 30 days of retention for Opus 5.6.
LEGACY_MODEL_ALIASES: dict[str, ModelId] = {
    "gpt-5.6": "gpt-5.6-sol",
    "gpt-5.5-pro": "gpt-6.3-astra",
    "gpt-5.4": "gpt-6.2-sol",
    "gpt-5.3": "gpt-6.2-sol",
    "gpt-5.2": "gpt-6.2-sol",
    "gpt-5.4-pro": "gpt-6.2-sol",
    "gpt-5.6-luna": "gpt-6-luna",
    "gpt-5.4-mini": "gpt-6-luna",
    "gpt-5.4-nano": "gpt-6-luna",
    "gpt-4o": "gpt-4o-2024-11-20",
    "claude-opus-5": "claude-opus-5-5",
    "claude-opus-4-7": "claude-opus-5-5",
    "claude-opus-4-6": "claude-opus-5-5",
    "claude-opus-4-5": "claude-opus-5-5",
    "claude-sonnet-5": "claude-sonnet-5-5",
    "claude-sonnet-4-6": "claude-sonnet-5-5",
    "claude-sonnet-4-5": "claude-sonnet-5-6",
    "claude-fable-5": "claude-fable-5-2",
    "gemini-3.1-pro-preview": "gemini-helium",
    "gemini-3.1-pro": "gemini-helium",
    "gemini-3-pro-preview": "gemini-helium",
    "gemini-2.5-pro": "gemini-helium",
    "gemini-3.8-flash": "gemini-helium",
    "gemini-3-flash-preview": "gemini-3.5-flash-lite",
    "gemini-2.5-flash": "gemini-3.5-flash-lite",
    "grok-4.6": "grok-4.7",
    "grok-4.5": "grok-4.7",
    "grok-4-1-fast-reasoning": "grok-4.3",
    "grok-4-fast-reasoning": "grok-4.3",
    "grok-4": "grok-4.3",
}

LEGACY_PRO_DEFAULT_EFFORTS: dict[str, ReasoningEffort] = {
    LEGACY_GPT_5_5_PRO_MODEL_ID: "high",
    LEGACY_GPT_5_4_PRO_MODEL_ID: "high",
}


def public_model_catalog() -> dict:
    """Export a versioned allowlist only. Internal specs contain API keys."""
    return {
        "version": 1,
        "models": [
            {
                "id": spec["id"],
                "name": spec["name"],
                "provider": spec["provider"],
                "supportsVision": spec["supports_vision"],
                "supportsPdf": spec["supports_pdf"],
                "supportsCsvNative": spec["supports_csv"],
                "supportsWebSearch": spec["supports_web_search"],
                "supportsVideo": spec["supports_video"],
                "reasoningEfforts": list(spec["reasoning_efforts"]),
                "defaultReasoningEffort": spec["default_reasoning_effort"],
            }
            for spec in models.values()
        ],
        "aliases": {old: new for old, new in LEGACY_MODEL_ALIASES.items() if new in models},
    }


def normalize_model_id(model_id: str) -> str:
    if not isinstance(model_id, str):
        return model_id
    return LEGACY_MODEL_ALIASES.get(model_id, model_id)


def is_supported_model_id(model_id: str) -> bool:
    return isinstance(model_id, str) and normalize_model_id(model_id) in models


def get_supported_reasoning_efforts(model_id: str | None = None) -> list[str]:
    """Return sorted accepted reasoning effort strings (including client-side 'none')."""
    if isinstance(model_id, str) and model_id:
        normalized_model_id = normalize_model_id(model_id)
        spec = models.get(cast(ModelId, normalized_model_id))
        if spec is not None:
            accepted = set(spec["reasoning_efforts"])
            accepted.add("none")
            return sorted(accepted)
    return sorted(ALL_REASONING_EFFORTS)


def normalize_reasoning_for_request(
    model_id: str,
    reasoning: object | None,
) -> tuple[ReasoningConfig | None, bool]:
    normalized_model_id = normalize_model_id(model_id)
    if normalized_model_id not in models:
        return None, False

    if model_id in LEGACY_PRO_DEFAULT_EFFORTS and reasoning is None:
        return {"effort": LEGACY_PRO_DEFAULT_EFFORTS[model_id]}, False

    if reasoning is None:
        return None, False
    if not isinstance(reasoning, dict):
        return None, True

    effort = reasoning.get("effort")
    accepted_efforts = set(get_supported_reasoning_efforts(normalized_model_id))
    if not isinstance(effort, str) or effort not in accepted_efforts:
        return None, True
    if effort == "none":
        return None, False
    return {"effort": cast(ReasoningEffort, effort)}, False
