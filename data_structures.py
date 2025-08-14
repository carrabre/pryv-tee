from typing import Literal, TypedDict

from models import ModelId
from utils import MIN_USER_ID_LENGTH, MIN_UUID_LENGTH, now

###############################################################################
# region Chat Structures
###############################################################################


class ChatMessageRequiredFields(TypedDict):
    id: str
    content: str
    role: str
    created_at: int


class ChatMessage(ChatMessageRequiredFields, total=False):
    summary: str
    model_id: ModelId


class Chat(TypedDict):
    messages: list[ChatMessage]
    pii_parameters: dict[str, str]


class ChatHistoryItem(TypedDict):
    id: str
    title: str
    created_at: int
    updated_at: int


ChatHistory = list[ChatHistoryItem]


###############################################################################
# region User Structures
###############################################################################


UserTier = Literal["free", "basic", "pro"]


class User(TypedDict):
    tier: UserTier
    usd_spent_in_period: int
    period_begin_time: int


def create_new_user() -> User:
    return {"tier": "free", "usd_spent_in_period": 0, "period_begin_time": now()}


###############################################################################
# region Validation
###############################################################################


def validate_user_id(user_id: str):
    if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
        raise ValueError("Invalid user_id.")


def validate_chat_id(chat_id: str):
    if not isinstance(chat_id, str) or len(chat_id) < MIN_UUID_LENGTH:
        raise ValueError("Invalid chat_id.")


def validate_user(user: User):
    if (
        not user.get("tier") in ("free", "basic", "pro")
        or not isinstance(user.get("usd_spent_in_period"), (int, float))
        or not isinstance(user.get("period_begin_time"), int)
    ):
        raise ValueError("Invalid User structure.")
