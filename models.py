from __future__ import annotations

import os
from typing import Literal, TypedDict, cast

# Make environment variables optional for testing and to avoid import-time crashes
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY")
XAI_API_KEY = os.environ.get("XAI_API_KEY")
CLAUDE_API_KEY = os.environ.get("CLAUDE_API_KEY")
GOOGLE_API_KEY = os.environ.get("GOOGLE_API_KEY")

ModelId = Literal[
    "gpt-5.5",
    "gpt-5.4",
    "grok-4-1-fast-reasoning",
    # Anthropic identifiers
    "claude-sonnet-4-6",
    "claude-opus-4-7",
    # Google Gemini models
    "gemini-3.1-pro-preview",
]

Provider = Literal["openai", "xai", "anthropic", "google"]
Gpt54ReasoningEffort = Literal["none", "low", "medium", "high", "xhigh"]


class ReasoningConfig(TypedDict):
    effort: Gpt54ReasoningEffort


class Model(TypedDict):
    id: ModelId
    name: str
    description: str
    provider: Provider
    base_url: str | None
    api_key: str | None
    input_price: float
    output_price: float
    supports_web_search: bool


# Client applications should derive their visible model catalog from this
# service rather than maintaining a private, duplicated source of truth.
models: dict[ModelId, Model] = {
    "gpt-5.5": {
        "id": "gpt-5.5",
        "name": "GPT 5.5",
        "description": "OpenAI's GPT 5.5 flagship model",
        "provider": "openai",
        "base_url": None,
        "api_key": OPENAI_API_KEY,
        "input_price": 5.0,
        "output_price": 30.0,
        "supports_web_search": True,
    },
    "gpt-5.4": {
        "id": "gpt-5.4",
        "name": "GPT 5.4",
        "description": "OpenAI's GPT 5.4 model",
        "provider": "openai",
        "base_url": None,
        "api_key": OPENAI_API_KEY,
        "input_price": 2.5,
        "output_price": 15,
        "supports_web_search": True,
    },
    "grok-4-1-fast-reasoning": {
        "id": "grok-4-1-fast-reasoning",
        "name": "Grok 4.1 Fast Reasoning",
        "description": "Latest reasoning model from xAI (Grok 4.1)",
        "provider": "xai",
        "base_url": "https://api.x.ai/v1",
        "api_key": XAI_API_KEY,
        # Official xAI pricing is $0.20 / 1M input tokens and
        # $0.50 / 1M output tokens for the fast reasoning tier.
        "input_price": 0.20,
        "output_price": 0.50,
        # Supports web + X search tools via Responses API
        "supports_web_search": True,
    },
    "claude-sonnet-4-6": {
        # Use the Anthropic API name directly (no version suffix)
        "id": "claude-sonnet-4-6",
        "name": "Claude Sonnet 4.6",
        "description": "Anthropic Sonnet 4.6 (vision)",
        "provider": "anthropic",
        "base_url": None,
        "api_key": CLAUDE_API_KEY,
        "input_price": 3,   # $3 per 1M input tokens
        "output_price": 15, # $15 per 1M output tokens
        "supports_web_search": False,
    },
    "claude-opus-4-7": {
        # Use the Anthropic API name directly (no version suffix)
        "id": "claude-opus-4-7",
        "name": "Claude Opus 4.7",
        "description": "Anthropic Opus 4.7 (premium reasoning + vision)",
        "provider": "anthropic",
        "base_url": None,
        "api_key": CLAUDE_API_KEY,
        "input_price": 5,   # $5 per 1M input tokens
        "output_price": 25, # $25 per 1M output tokens
        "supports_web_search": False,
    },
    # Google Gemini text-token pricing is per 1M tokens.
    "gemini-3.1-pro-preview": {
        "id": "gemini-3.1-pro-preview",
        "name": "Gemini 3.1 Pro (Preview)",
        "description": "Google Gemini 3.1 Pro (preview) – improved Gemini 3 generation",
        "provider": "google",
        "base_url": "https://generativelanguage.googleapis.com",
        "api_key": GOOGLE_API_KEY,
        "input_price": 2,
        "output_price": 12,
        "supports_web_search": True,
    },
}

GPT_5_5_MODEL_ID = "gpt-5.5"
GPT_5_4_MODEL_ID = "gpt-5.4"
LEGACY_GPT_5_4_PRO_MODEL_ID = "gpt-5.4-pro"
GPT_5_4_REASONING_EFFORTS = {"none", "low", "medium", "high", "xhigh"}
GPT_REASONING_MODEL_IDS = {GPT_5_5_MODEL_ID, GPT_5_4_MODEL_ID}


def normalize_model_id(model_id: str) -> str:
    if model_id == LEGACY_GPT_5_4_PRO_MODEL_ID:
        return GPT_5_4_MODEL_ID
    return model_id


def is_supported_model_id(model_id: str) -> bool:
    return normalize_model_id(model_id) in models


def normalize_reasoning_for_request(
    model_id: str,
    reasoning: object | None,
) -> tuple[ReasoningConfig | None, bool]:
    normalized_model_id = normalize_model_id(model_id)
    if model_id == LEGACY_GPT_5_4_PRO_MODEL_ID:
        return {"effort": "high"}, False
    if normalized_model_id not in GPT_REASONING_MODEL_IDS:
        return None, False
    if reasoning is None:
        return None, False
    if not isinstance(reasoning, dict):
        return None, True
    effort = reasoning.get("effort")
    if not isinstance(effort, str) or effort not in GPT_5_4_REASONING_EFFORTS:
        return None, True
    if effort == "none":
        return None, False
    return {"effort": cast(Gpt54ReasoningEffort, effort)}, False
