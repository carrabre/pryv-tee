from typing import TypedDict, Literal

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


class Chat(TypedDict):
    messages: list[ChatMessage]
    pii_parameters: dict[str, str]


class ChatHistoryItem(TypedDict):
    id: str
    title: str
    created_at: int
    updated_at: int


ChatHistory = list[ChatHistoryItem]
