import os
from typing import List, Literal, TypedDict

# Make environment variables optional for testing
OPENAI_API_KEY = os.environ["OPENAI_API_KEY"]
XAI_API_KEY = os.environ["XAI_API_KEY"]

PryvModelId = Literal[
    "grok-3",
    "gpt-4o",
    "o3",
    "o3-mini",
    "grok-2-1212",
    "gpt-4.1-nano",
    "gpt-4.1-mini",
    "grok-3-mini",
]


class PryvChatModel(TypedDict):
    id: PryvModelId
    name: str
    description: str
    provider: str
    base_url: str
    api_key: str


PryvChatModels = List[PryvChatModel]


# Should always be kept in-sync with `models.ts` in `pryv-chat-ui`,
# except for server-side variables.
models: PryvChatModels = [
    {
        "id": "grok-3",
        "name": "Grok 3",
        "description": "Latest model from xAI",
        "provider": "xai",
        "base_url": "https://api.x.ai/v1",
        "api_key": XAI_API_KEY,
    },
    {
        "id": "gpt-4o",
        "name": "GPT 4o",
        "description": "OpenAI's flagship model",
        "provider": "openai",
        "base_url": None,
        "api_key": OPENAI_API_KEY,
    },
    {
        "id": "o3",
        "name": "o3",
        "description": "Advanced reasoning model",
        "provider": "openai",
        "base_url": None,
        "api_key": OPENAI_API_KEY,
    },
    {
        "id": "o3-mini",
        "name": "o3 mini",
        "description": "Fast reasoning model",
        "provider": "openai",
        "base_url": None,
        "api_key": OPENAI_API_KEY,
    },
    {
        "id": "grok-2-1212",
        "name": "Grok 2 1212",
        "description": "Title model.",
        "provider": "xai",
        "base_url": "https://api.x.ai/v1",
        "api_key": XAI_API_KEY,
    },
    {
        "id": "gpt-4.1-nano",
        "name": "GPT-4.1-nano",
        "description": "Fast model for dev purposes.",
        "provider": "openai",
        "base_url": None,
        "api_key": OPENAI_API_KEY,
    },
    {
        "id": "gpt-4.1-mini",
        "name": "GPT-4.1-mini",
        "description": "Fast model for dev purposes.",
        "provider": "openai",
        "base_url": None,
        "api_key": OPENAI_API_KEY,
    },
    {
        "id": "grok-3-mini",
        "name": "Grok 3 mini",
        "description": "Fast model for dev purposes.",
        "provider": "xai",
        "base_url": "https://api.x.ai/v1",
        "api_key": XAI_API_KEY,
    },
]
