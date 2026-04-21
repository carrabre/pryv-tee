from __future__ import annotations

from typing import Literal, TypedDict

from models import ModelId
from utils import MIN_USER_ID_LENGTH, MIN_UUID_LENGTH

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


class Chat(TypedDict, total=False):
    messages: list[ChatMessage]
    pii_parameters: dict[str, str]
    parent_chat_id: str
    branched_from_message_id: str


class ChatHistoryItemRequiredFields(TypedDict):
    id: str
    title: str
    created_at: int
    updated_at: int


class ChatHistoryItem(ChatHistoryItemRequiredFields, total=False):
    is_pinned: bool
    pinned_at: int | None
    parent_chat_id: str
    branched_from_message_id: str


ChatHistory = list[ChatHistoryItem]


class EncryptedValueEnvelope(TypedDict, total=False):
    algorithm: str
    nonce: str
    ciphertext: str
    aad: str
    digest: str


class EncryptedChatKeyEnvelope(TypedDict, total=False):
    algorithm: str
    nonce: str
    wrapped_key: str
    aad: str
    salt: str
    info: str
    key_id: str


class EncryptedChatMessage(TypedDict, total=False):
    id: str
    role: str
    created_at: int
    model_id: ModelId
    content: EncryptedValueEnvelope
    summary: EncryptedValueEnvelope


class EncryptedChatDocument(TypedDict, total=False):
    version: int | str
    chat_id: str
    revision: int
    created_at: int
    updated_at: int
    encryption: EncryptedChatKeyEnvelope
    messages: list[EncryptedChatMessage]
    pii_parameters: EncryptedValueEnvelope
    parent_chat_id: str
    branched_from_message_id: str


class EncryptedChatHistoryItem(TypedDict, total=False):
    id: str
    created_at: int
    updated_at: int
    is_pinned: bool
    pinned_at: int | None
    title: EncryptedValueEnvelope
    parent_chat_id: str
    branched_from_message_id: str


class EncryptedChatHistoryDocument(TypedDict, total=False):
    version: int | str
    revision: int
    created_at: int
    updated_at: int
    encryption: EncryptedChatKeyEnvelope
    items: list[EncryptedChatHistoryItem]


###############################################################################
# region User Structures
###############################################################################


UserTier = Literal["free", "basic", "pro"]


class UserRequiredFields(TypedDict):
    tier: UserTier
    usd_spent_in_period: float
    period_begin_time: int
    spent_on_model: dict[ModelId, float]
    requests_by_model: dict[ModelId, int]


class User(UserRequiredFields, total=False):
    apple_app_account_token: str
    encrypted_chat_v2_enabled: bool
    encrypted_chat_v2_enabled_at: int | None

###############################################################################
# region Public API Key + Billing Structures
###############################################################################


class ApiAccount(TypedDict):
    # Hashed wallet user id (same format as existing user_id)
    user_id: str
    # Prepaid credit balance in micro-USD (1e-6 USD). Must be >= 0.
    balance_microusd: int
    created_at: int
    updated_at: int


CreditLedgerEntryType = Literal["credit", "debit", "adjustment"]
CreditLedgerReason = Literal["purchase", "usage", "preview", "refund", "admin_adjust"]


class CreditLedgerEntry(TypedDict):
    id: str
    user_id: str
    type: CreditLedgerEntryType
    reason: CreditLedgerReason
    amount_microusd: int  # positive for credit, negative for debit/adjustment
    balance_after_microusd: int
    timestamp_ms: int

    # Correlation / metadata (optional)
    stripe_event_id: str | None
    stripe_payment_intent: str | None
    request_id: str | None
    key_id: str | None
    model_id: ModelId | None
    payment_method: str | None
    payment_reference: str | None
    payment_challenge_id: str | None
    payment_payer_source: str | None


DirectPaidUsageKind = Literal["chat", "preview"]


class DirectPaidUsageEvent(TypedDict):
    id: str
    principal_id: str
    kind: DirectPaidUsageKind
    route: str
    amount_microusd: int
    timestamp_ms: int
    request_id: str | None
    model_id: ModelId | None
    payment_method: str | None
    payment_reference: str | None
    payment_challenge_id: str | None
    payment_payer_source: str | None
    prompt_tokens: int | None
    completion_tokens: int | None
    total_tokens: int | None
    metadata: dict


class ApiKey(TypedDict):
    key_id: str
    key_index_hash: str
    key_bcrypt_hash: str | None
    # Owner of the key (hashed wallet id)
    account_user_id: str
    name: str
    created_at: int
    last_used_at: int | None
    expires_at: int | None
    rate_limit_rpm: int
    rate_limit_tpm: int
    daily_spend_limit_usd: float | None
    is_active: bool
    metadata: dict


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


def validate_microusd(value: int):
    if not isinstance(value, int) or value < 0:
        raise ValueError("Invalid microusd amount.")
