import os
from typing import Literal, TypedDict

# Make environment variables optional for testing and to avoid import-time crashes
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY")
XAI_API_KEY = os.environ.get("XAI_API_KEY")

ModelId = Literal[
    "gpt-5",
    "gpt-4o",
    "gpt-4.1-mini",
    "gpt-4.1-nano",
    "o3",
    "o3-mini",
    "grok-2-1212",
    "grok-3",
    "grok-3-mini",
]

Provider = Literal["openai", "xai"]


class Model(TypedDict):
    id: ModelId
    name: str
    description: str
    provider: Provider
    base_url: str
    api_key: str | None
    input_price: int
    output_price: int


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
    },
    "gpt-4o": {
        "id": "gpt-4o",
        "name": "GPT 4o",
        "description": "OpenAI's flagship model",
        "provider": "openai",
        "base_url": None,
        "api_key": OPENAI_API_KEY,
        "input_price": 2.50,
        "output_price": 10,
    },
    "gpt-4.1-mini": {
        "id": "gpt-4.1-mini",
        "name": "GPT-4.1-mini",
        "description": "Fast model for dev purposes.",
        "provider": "openai",
        "base_url": None,
        "api_key": OPENAI_API_KEY,
        "input_price": 0.40,
        "output_price": 1.60,
    },
    "gpt-4.1-nano": {
        "id": "gpt-4.1-nano",
        "name": "GPT-4.1-nano",
        "description": "Fast model for dev purposes.",
        "provider": "openai",
        "base_url": None,
        "api_key": OPENAI_API_KEY,
        "input_price": 0.10,
        "output_price": 0.40,
    },
    "o3": {
        "id": "o3",
        "name": "o3",
        "description": "Advanced reasoning model",
        "provider": "openai",
        "base_url": None,
        "api_key": OPENAI_API_KEY,
        "input_price": 2.00,
        "output_price": 8.00,
    },
    "o3-mini": {
        "id": "o3-mini",
        "name": "o3 mini",
        "description": "Fast reasoning model",
        "provider": "openai",
        "base_url": None,
        "api_key": OPENAI_API_KEY,
        "input_price": 1.10,
        "output_price": 4.40,
    },
    "grok-2-1212": {
        "id": "grok-2-1212",
        "name": "Grok 2 1212",
        "description": "Title model.",
        "provider": "xai",
        "base_url": "https://api.x.ai/v1",
        "api_key": XAI_API_KEY,
        "input_price": 2,
        "output_price": 10,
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
    },
    "grok-3-mini": {
        "id": "grok-3-mini",
        "name": "Grok 3 mini",
        "description": "Fast model for dev purposes.",
        "provider": "xai",
        "base_url": "https://api.x.ai/v1",
        "api_key": XAI_API_KEY,
        "input_price": 0.30,
        "output_price": 0.50,
    },
}
