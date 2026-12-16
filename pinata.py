from __future__ import annotations

import base64
import io
import json
import os
import time
import functools
import random
import copy

from flask import current_app, has_request_context, request
import time

from ai_functions import generate_title
from crypto_functions import salt_wallet_address
from data_structures import (
    ApiAccount,
    ApiKey,
    Chat,
    ChatHistory,
    CreditLedgerEntry,
    DirectPaidUsageEvent,
    EncryptedChatDocument,
    EncryptedChatHistoryDocument,
    User,
    validate_chat_id,
    validate_microusd,
    validate_user,
    validate_user_id,
)
from plans import get_plan_by_id, plans
from secure_openai_client import SecureHTTPXClient
from user_functions import create_new_user
from utils import (
    MIN_CID_LENGTH,
    MIN_CREATION_TIME,
    MIN_USER_ID_LENGTH,
    MIN_UUID_LENGTH,
    compact_id,
    dbg,
    dbg_stripe,
    generate_uuid,
    now,
    runtime_log,
    sanitize_for_logging,
)
from typing import Any, Optional
import threading
from collections import OrderedDict, defaultdict, deque
import hmac
import hashlib


# =============================================================================
# TTL / LRU Cache & Bounded Lock Maps for Pinata API responses
# =============================================================================
class TTLCache:
    """Thread-safe O(1) LRU + TTL cache to reduce Pinata API calls."""

    def __init__(self, ttl_seconds: int = 10, max_size: int = 500):
        self._cache: OrderedDict[str, tuple[float, any]] = OrderedDict()
        self._ttl = ttl_seconds
        self._max_size = max(1, int(max_size))
        self._lock = threading.Lock()

    def get(self, key: str):
        with self._lock:
            entry = self._cache.get(key)
            if entry is not None:
                expires_at, value = entry
                if time.time() < expires_at:
                    self._cache.move_to_end(key)
                    return value
                del self._cache[key]
            return None

    def set(self, key: str, value: any):
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
            self._cache[key] = (time.time() + self._ttl, value)
            while len(self._cache) > self._max_size:
                self._cache.popitem(last=False)

    def invalidate(self, key: str):
        with self._lock:
            self._cache.pop(key, None)

    def invalidate_prefix(self, prefix: str):
        """Invalidate all keys starting with prefix."""
        with self._lock:
            keys_to_delete = [k for k in self._cache.keys() if k.startswith(prefix)]
            for k in keys_to_delete:
                del self._cache[k]


class _BoundedLockMap:
    """Bounded per-key lock table that evicts oldest idle locks when over capacity."""

    def __init__(self, max_size: int = 4096):
        self._locks: OrderedDict[str, threading.Lock] = OrderedDict()
        self._guard = threading.Lock()
        self._max_size = max(16, int(max_size))

    def __getitem__(self, key: str) -> threading.Lock:
        with self._guard:
            lock = self._locks.get(key)
            if lock is not None:
                self._locks.move_to_end(key)
                return lock
            lock = threading.Lock()
            self._locks[key] = lock
            if len(self._locks) > self._max_size:
                for candidate_key in list(self._locks.keys()):
                    if len(self._locks) <= self._max_size:
                        break
                    candidate_lock = self._locks[candidate_key]
                    if candidate_key != key and not candidate_lock.locked():
                        self._locks.pop(candidate_key, None)
            return lock


# Global caches for different Pinata endpoints
_subscription_cache = TTLCache(ttl_seconds=10, max_size=200)
_user_cache = TTLCache(ttl_seconds=10, max_size=200)
_chat_history_cache = TTLCache(ttl_seconds=5, max_size=100)
_api_account_cache = TTLCache(ttl_seconds=5, max_size=500)
_api_ledger_cache = TTLCache(ttl_seconds=5, max_size=500)
_api_keys_cache = TTLCache(ttl_seconds=10, max_size=500)
_mpp_usage_cache = TTLCache(ttl_seconds=5, max_size=500)
_prompt_job_cache = TTLCache(ttl_seconds=3, max_size=1000)
_chat_file_cache = TTLCache(ttl_seconds=15, max_size=1000)
_chat_payload_cache = TTLCache(ttl_seconds=30, max_size=1000)
_encrypted_chat_file_cache = TTLCache(ttl_seconds=15, max_size=1000)
_encrypted_chat_payload_cache = TTLCache(ttl_seconds=30, max_size=1000)
_encrypted_chat_history_cache = TTLCache(ttl_seconds=15, max_size=1000)
_cid_download_link_cache = TTLCache(ttl_seconds=900, max_size=3000)
_cid_json_cache = TTLCache(ttl_seconds=3600, max_size=2048)
_chat_inflight_events: dict[str, threading.Event] = {}
_chat_inflight_lock = threading.Lock()
_chat_history_write_locks = _BoundedLockMap(max_size=4096)
_mpp_usage_write_locks = _BoundedLockMap(max_size=4096)

MAX_PINNED_CHATS = 5


class ChatHistoryNotFoundError(Exception):
    pass


class ChatHistoryItemNotFoundError(Exception):
    pass


class MaxPinnedChatsReachedError(Exception):
    pass


def _deep_copy_json(value: any):
    try:
        return copy.deepcopy(value)
    except Exception:
        try:
            return json.loads(json.dumps(value))
        except Exception:
            return value


def _is_truthy(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _sandbox_storage_enabled() -> bool:
    return _is_truthy(os.environ.get("PNT_SANDBOX_STORAGE_ENABLED"))


def _configured_sandbox_hosts() -> set[str]:
    raw_hosts = os.environ.get(
        "PNT_SANDBOX_HOSTS",
        "dev.pryv.ai,test.pryv.ai,api-sandbox.pryv.ai",
    )
    return {
        host.strip().lower()
        for host in raw_hosts.split(",")
        if host.strip()
    }


def active_pinata_storage_environment() -> str:
    if not _sandbox_storage_enabled() or not has_request_context():
        return "production"

    # Never allow untrusted query parameters to steer production vs sandbox storage.
    # Header overrides are opt-in via PNT_ALLOW_CLIENT_SANDBOX_HEADER=1 only.
    if _is_truthy(os.environ.get("PNT_ALLOW_CLIENT_SANDBOX_HEADER")):
        requested_environment = (
            request.headers.get("X-Pryv-Storage-Environment")
            or request.headers.get("X-Pryv-Environment")
        )
        if str(requested_environment or "").strip().lower() in {"sandbox", "test", "staging"}:
            return "sandbox"

    host = (request.host or "").split(":", 1)[0].strip().lower()
    if host in _configured_sandbox_hosts() or host.startswith("api-sandbox."):
        return "sandbox"

    return "production"


def _cache_scope() -> str:
    return active_pinata_storage_environment()


def _scoped_cache_key(prefix: str, *parts: object) -> str:
    return ":".join([prefix, _cache_scope(), *(str(part) for part in parts)])


def _sandbox_config_key(config_key: str) -> str:
    return f"PNT_SANDBOX_{config_key.removeprefix('PNT_')}"


def _sandbox_group_name(group_name: str) -> str:
    prefix = os.environ.get("PNT_SANDBOX_GROUP_PREFIX", "sandbox_").strip()
    return f"{prefix}{group_name}" if prefix else f"sandbox_{group_name}"


def get_pinata_group_id(config_key: str) -> str | None:
    if active_pinata_storage_environment() != "sandbox":
        return current_app.config.get(config_key)

    sandbox_key = _sandbox_config_key(config_key)
    group_id = current_app.config.get(sandbox_key)
    if group_id:
        return group_id

    setup_pinata()
    return current_app.config.get(sandbox_key)


def _chat_file_cache_key(user_id: str, chat_id: str) -> str:
    return _scoped_cache_key("chat_file", user_id, chat_id)


def _chat_payload_cache_key(user_id: str, chat_id: str) -> str:
    return _scoped_cache_key("chat_payload", user_id, chat_id)


def _chat_inflight_key(user_id: str, chat_id: str) -> str:
    return _scoped_cache_key("chat_inflight", user_id, chat_id)


def _invalidate_chat_read_caches(user_id: str, chat_id: str):
    _chat_file_cache.invalidate(_chat_file_cache_key(user_id, chat_id))
    _chat_payload_cache.invalidate(_chat_payload_cache_key(user_id, chat_id))


def _encrypted_chat_file_cache_key(user_id: str, chat_id: str) -> str:
    return _scoped_cache_key("encrypted_chat_file", user_id, chat_id)


def _encrypted_chat_payload_cache_key(user_id: str, chat_id: str) -> str:
    return _scoped_cache_key("encrypted_chat_payload", user_id, chat_id)


def _invalidate_encrypted_chat_read_caches(user_id: str, chat_id: str):
    _encrypted_chat_file_cache.invalidate(_encrypted_chat_file_cache_key(user_id, chat_id))
    _encrypted_chat_payload_cache.invalidate(_encrypted_chat_payload_cache_key(user_id, chat_id))


def _normalize_user_hash(user_id: str) -> str:
    """
    Normalize any user identifier to the stored user hash.
    
    Accepts either a raw wallet address (0x...) or an already-salted user hash.
    Wallet addresses are salted once; pre-hashed values are returned unchanged.
    """
    try:
        if isinstance(user_id, str) and user_id.startswith("0x") and len(user_id) == 42:
            return salt_wallet_address(user_id.lower())
    except Exception:
        pass
    return user_id


def _subscription_status_has_entitlement(provider: str, status: str | None) -> bool:
    normalized_status = str(status or "").lower()
    if provider == "apple":
        return normalized_status in {"active", "grace_period", "billing_retry"}
    return normalized_status in {"active", "trialing"}


def _normalize_apple_environment_name(value: object) -> str | None:
    normalized = str(value or "").strip().lower()
    if normalized == "sandbox":
        return "Sandbox"
    if normalized == "production":
        return "Production"
    return None


def _apple_subscription_environment(record: dict | None) -> str | None:
    if not isinstance(record, dict):
        return None
    apple_metadata = record.get("apple")
    if not isinstance(apple_metadata, dict):
        apple_metadata = {}
    return _normalize_apple_environment_name(
        record.get("environment") or apple_metadata.get("environment")
    )


def _default_apple_subscription_environment() -> str | None:
    try:
        from apple_iap import APPLE_ENV_DEFAULT
    except Exception:
        return None
    return _normalize_apple_environment_name(APPLE_ENV_DEFAULT)


def _sync_user_tier_with_subscription(user_id: str, subscription_result: dict):
    """Keep the user document tier aligned with the latest subscription entitlement."""
    try:
        user_hash = _normalize_user_hash(user_id)
        (user, old_user_file_id) = get_user(user_hash)

        has_subscription = bool(subscription_result.get("has_subscription"))
        desired_tier = subscription_result.get("tier") if has_subscription else "free"
        desired_tier = desired_tier or "free"

        if has_subscription:
            if user.get("tier") != desired_tier:
                user["tier"] = desired_tier
                # Ensure period tracking exists; keep existing usage to avoid erasing history
                if not user.get("period_begin_time"):
                    user["period_begin_time"] = now()
                save_user(user, user_hash, old_user_file_id)
        else:
            if user.get("tier") != "free":
                defaults = create_new_user()
                user.update(
                    {
                        "tier": "free",
                        "usd_spent_in_period": defaults["usd_spent_in_period"],
                        "period_begin_time": defaults["period_begin_time"],
                        "spent_on_model": defaults["spent_on_model"],
                        "requests_by_model": defaults["requests_by_model"],
                    }
                )
                save_user(user, user_hash, old_user_file_id)
    except Exception as e:
        dbg_stripe(f"⚠️ Failed to sync user tier with subscription: {e}")


def retry_with_backoff(max_retries: int = 3, base_delay: float = 0.5, max_delay: float = 5.0):
    """
    Decorator for retrying functions with exponential backoff.
    Useful for handling Pinata rate limits.
    """
    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            last_exception = None
            for attempt in range(max_retries):
                try:
                    return func(*args, **kwargs)
                except Exception as e:
                    last_exception = e
                    error_str = str(e).lower()
                    # Only retry on rate limits or transient errors
                    if 'rate' in error_str or '429' in error_str or 'timeout' in error_str or 'connection' in error_str:
                        delay = min(base_delay * (2 ** attempt) + random.uniform(0, 0.5), max_delay)
                        dbg(f"⏳ Retry {attempt + 1}/{max_retries} for {func.__name__} after {delay:.2f}s: {e}")
                        time.sleep(delay)
                    else:
                        # Non-retryable error, raise immediately
                        raise
            # All retries exhausted
            dbg(f"❌ All {max_retries} retries exhausted for {func.__name__}")
            raise last_exception
        return wrapper
    return decorator


def safe_pinata_response(res, context: str = ""):
    """
    Safely parse Pinata API response, handling rate limits and errors gracefully.
    Returns (files_list, error_message) tuple.
    """
    try:
        data = res.json()
        
        # Check for error response
        if "error" in data:
            error_msg = data.get("error", {}).get("message", str(data["error"]))
            dbg(f"⚠️ Pinata API error ({context}): {error_msg}")
            return None, error_msg
        
        # Check for rate limit (429)
        if res.status_code == 429:
            dbg(f"⚠️ Pinata rate limited ({context})")
            return None, "rate_limited"
        
        # Normal response
        if "data" in data and "files" in data["data"]:
            return data["data"]["files"], None
        
        # Unexpected response structure
        dbg(f"⚠️ Unexpected Pinata response structure ({context}): {list(data.keys())}")
        return None, "unexpected_response"
        
    except Exception as e:
        dbg(f"❌ Failed to parse Pinata response ({context}): {e}")
        return None, str(e)

# In-process guards for write serialization and idempotency
_subscription_write_locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
# Track recent processed events or saves to avoid duplicates (in-memory TTL)
_recent_subscription_events: dict[str, deque[tuple[int, str]]] = defaultdict(deque)  # key: user_id, value: deque of (ts_ms, event_key)
_RECENT_EVENT_TTL_MS = 5 * 60 * 1000  # 5 minutes
_MAX_RECENT_EVENTS = 200


def _make_event_key(subscription_id: str | None, status: str | None, current_period_end: int | None, event_id: str | None) -> str:
    try:
        sub = subscription_id or ""
        st = status or ""
        cpe = str(current_period_end or "")
        evid = event_id or ""
        return "|".join([sub, st, cpe, evid])
    except Exception:
        return f"{subscription_id}|{status}|{current_period_end}|{event_id}"


def _recent_event_seen(user_id: str, event_key: str, now_ms: int) -> bool:
    dq = _recent_subscription_events[user_id]
    # purge old
    while dq and (now_ms - dq[0][0]) > _RECENT_EVENT_TTL_MS:
        dq.popleft()
    # check
    for (_, ek) in dq:
        if ek == event_key:
            return True
    # append
    dq.append((now_ms, event_key))
    # cap size
    while len(dq) > _MAX_RECENT_EVENTS:
        dq.popleft()
    return False


def _coerce_optional_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
    return None


def _coerce_epoch_ms(value: Any) -> int | None:
    """Normalize provider epoch timestamps to milliseconds.

    Stripe subscription objects use seconds. Apple JWS payloads are expected in
    milliseconds, but historical records and some decoded values have appeared
    as microseconds. Keep the storage layer tolerant so one provider-specific
    unit assumption cannot corrupt another provider's record.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
    try:
        epoch = int(value)
    except (TypeError, ValueError):
        return None

    magnitude = abs(epoch)
    if magnitude >= 10_000_000_000_000_000:
        return epoch // 1_000_000
    if magnitude >= 10_000_000_000_000:
        return epoch // 1_000
    if magnitude < 10_000_000_000:
        return epoch * 1000
    return epoch


def _subscription_record_period_end(record: dict | None) -> int | None:
    if not isinstance(record, dict):
        return None
    candidates = []
    for field_name in ("expires_at", "current_period_end", "cancel_at"):
        normalized = _coerce_epoch_ms(record.get(field_name))
        if normalized is not None:
            candidates.append(normalized)
    return max(candidates) if candidates else None


def _normalize_subscription_epoch_fields(record: dict, field_names: tuple[str, ...]) -> None:
    for field_name in field_names:
        if field_name not in record or record.get(field_name) is None:
            continue
        normalized = _coerce_epoch_ms(record.get(field_name))
        if normalized is not None:
            record[field_name] = normalized


def _apply_apple_subscription_flags(record: dict) -> None:
    auto_renew_status = _coerce_optional_bool(record.get("auto_renew_status"))
    if auto_renew_status is not None:
        record["auto_renew_status"] = auto_renew_status
        record["will_auto_renew"] = auto_renew_status
        record["cancel_at_period_end"] = not auto_renew_status

    if record.get("cancel_at_period_end") and not record.get("cancel_at"):
        record["cancel_at"] = record.get("expires_at") or record.get("current_period_end")


PNT_BASE_URL = "https://api.pinata.cloud/v3"
PNT_UPLOADS_BASE_URL = "https://uploads.pinata.cloud/v3"
PNT_GATEWAY_HOST = os.environ.get("PNT_GATEWAY_HOST")
PNT_JWT = os.environ.get("PNT_JWT")
PNT_NETWORK = "private"  # "private" or "public"
PNT_CHAT_FILE_NAME = "chat.json"
PNT_CHAT_HISTORY_FILE_NAME = "chat-history.json"
PNT_ENCRYPTED_CHAT_FILE_NAME = "chat-encrypted-v2.json"
PNT_ENCRYPTED_CHAT_HISTORY_FILE_NAME = "chat-history-encrypted-v2.json"
PNT_STRIPE_SUB_FILE_NAME = "stripe-subscription.json"
PNT_USER_FILE_NAME = "user.json"
PNT_ERROR_LOG_FILE_NAME = "error-log.json"
PNT_API_KEYS_FILE_NAME = "api-keys.json"
PNT_API_ACCOUNT_FILE_NAME = "api-account.json"
PNT_APPLE_IAP_EVENT_FILE_NAME = "apple-iap-event.json"

# Stripe configuration
STRIPE_API_BASE = "https://api.stripe.com/v1"
STRIPE_SECRET_KEY = os.environ.get("STRIPE_SECRET_KEY")
STRIPE_WEBHOOK_SECRET = os.environ.get("STRIPE_WEBHOOK_SECRET")
STRIPE_PRICE_ID_BASIC = os.environ.get("STRIPE_PRICE_ID_BASIC")
STRIPE_PRICE_ID_PRO = os.environ.get("STRIPE_PRICE_ID_PRO")
STRIPE_SANDBOX_SECRET_KEY = os.environ.get("STRIPE_SANDBOX_SECRET_KEY") or os.environ.get(
    "STRIPE_TEST_SECRET_KEY"
)
STRIPE_SANDBOX_WEBHOOK_SECRET = os.environ.get("STRIPE_SANDBOX_WEBHOOK_SECRET") or os.environ.get(
    "STRIPE_TEST_WEBHOOK_SECRET"
)
STRIPE_SANDBOX_PRICE_ID_BASIC = os.environ.get("STRIPE_SANDBOX_PRICE_ID_BASIC") or os.environ.get(
    "STRIPE_TEST_PRICE_ID_BASIC"
)
STRIPE_SANDBOX_PRICE_ID_PRO = os.environ.get("STRIPE_SANDBOX_PRICE_ID_PRO") or os.environ.get(
    "STRIPE_TEST_PRICE_ID_PRO"
)

# Validate Stripe configuration
if not STRIPE_SECRET_KEY:
    dbg(
        "STRIPE_SECRET_KEY not configured - Stripe functionality will be disabled"
    )
if not STRIPE_PRICE_ID_BASIC:
    dbg(
        "STRIPE_PRICE_ID_BASIC not configured - Basic pricing will be unavailable"
    )
if not STRIPE_PRICE_ID_PRO:
    dbg(
        "STRIPE_PRICE_ID_PRO not configured - Pro pricing will be unavailable"
    )

pinata_httpx = SecureHTTPXClient(
    timeout=30.0,
    verify=True,  # Always verify SSL certificates
    follow_redirects=False,  # Don't follow redirects automatically
    http2=False,
    retries=3,
    backoff_factor=0.25,
)

if PNT_JWT:
    pinata_httpx.headers.update({"Authorization": f"Bearer {PNT_JWT}"})
else:
    dbg("PNT_JWT not set - Pinata features will be limited")

def _build_stripe_httpx(secret_key: str | None) -> SecureHTTPXClient:
    client = SecureHTTPXClient(
        timeout=30.0,
        verify=True,
        follow_redirects=False,
        http2=False,
        retries=3,
        backoff_factor=0.25,
    )
    if secret_key:
        client.headers.update(
            {
                "Authorization": f"Bearer {secret_key}",
                "Content-Type": "application/x-www-form-urlencoded",
            }
        )
    return client


# Separate Stripe HTTP clients. Sandbox hosts never fall back to the live key.
stripe_httpx = _build_stripe_httpx(STRIPE_SECRET_KEY)
stripe_sandbox_httpx = _build_stripe_httpx(STRIPE_SANDBOX_SECRET_KEY)


def _using_sandbox_integrations() -> bool:
    return active_pinata_storage_environment() == "sandbox"


def get_active_stripe_secret_key() -> str | None:
    if _using_sandbox_integrations():
        return STRIPE_SANDBOX_SECRET_KEY
    return STRIPE_SECRET_KEY


def get_active_stripe_webhook_secret() -> str | None:
    if _using_sandbox_integrations():
        return STRIPE_SANDBOX_WEBHOOK_SECRET
    return STRIPE_WEBHOOK_SECRET


def get_active_stripe_httpx() -> SecureHTTPXClient:
    if _using_sandbox_integrations():
        if not STRIPE_SANDBOX_SECRET_KEY:
            raise RuntimeError("Stripe sandbox is not configured. Set STRIPE_SANDBOX_SECRET_KEY.")
        return stripe_sandbox_httpx
    return stripe_httpx


def get_active_stripe_environment() -> str:
    return "sandbox" if _using_sandbox_integrations() else "production"


PINATA_GROUP_SPECS = {
    "PNT_CHATS_GROUP_ID": ["chat_msgs", "chats"],
    "PNT_CHAT_HISTORIES_GROUP_ID": "chat_histories",
    "PNT_ENCRYPTED_CHATS_GROUP_ID": "chat_encrypted_v2",
    "PNT_ENCRYPTED_CHAT_HISTORIES_GROUP_ID": "chat_histories_encrypted_v2",
    "PNT_PROMPT_JOBS_GROUP_ID": "prompt_jobs",
    "PNT_USER_SUBSCRIPTIONS_GROUP_ID": "user_subscriptions",
    "PNT_APPLE_IAP_EVENTS_GROUP_ID": "apple_iap_events",
    "PNT_USERS": "users",
    "PNT_ERROR_LOGS": "error_logs",
    # Public API surface (API keys + prepaid billing)
    "PNT_API_KEYS_GROUP_ID": "api_keys",
    "PNT_API_BILLING_GROUP_ID": "api_billing",
    "PNT_API_KEY_USAGE_GROUP_ID": "api_key_usage",
}


def _pinata_group_targets() -> dict[str, str | list[str]]:
    targets: dict[str, str | list[str]] = dict(PINATA_GROUP_SPECS)
    if not _sandbox_storage_enabled():
        return targets

    for config_key, group_name_spec in PINATA_GROUP_SPECS.items():
        sandbox_config_key = _sandbox_config_key(config_key)
        if isinstance(group_name_spec, str):
            targets[sandbox_config_key] = _sandbox_group_name(group_name_spec)
        else:
            targets[sandbox_config_key] = [_sandbox_group_name(name) for name in group_name_spec]
    return targets


def _list_pinata_groups() -> list[dict] | None:
    groups: list[dict] = []
    page_token: str | None = None
    seen_tokens: set[str] = set()

    while True:
        params = {"pageToken": page_token} if page_token else None
        res = pinata_httpx.get(f"{PNT_BASE_URL}/groups/{PNT_NETWORK}", params=params)
        if res.status_code != 200:
            dbg(
                "Failed to fetch Pinata groups. Are PNT_BASE_URL and PNT_NETWORK properly set?"
            )
            return None

        data = res.json().get("data") or {}
        page_groups = data.get("groups")
        if isinstance(page_groups, list):
            groups.extend(group for group in page_groups if isinstance(group, dict))

        next_page_token = data.get("next_page_token")
        if not isinstance(next_page_token, str) or not next_page_token:
            break
        if next_page_token in seen_tokens:
            dbg("Pinata groups pagination returned a repeated page token; stopping early.")
            break
        seen_tokens.add(next_page_token)
        page_token = next_page_token

    return groups


def setup_pinata():
    groups_to_ensure = _pinata_group_targets()

    try:
        groups = _list_pinata_groups()
        if groups is None:
            return
    except Exception as e:
        dbg(f"Failed to connect to Pinata: {e}")
        dbg("Server will continue without Pinata setup. Pinata features may be limited.")
        return

    try:
        for var, group_name_spec in groups_to_ensure.items():
            group_names = (
                [group_name_spec]
                if isinstance(group_name_spec, str)
                else [name for name in group_name_spec if isinstance(name, str) and name]
            )
            if not group_names:
                continue
            create_group_name = group_names[0]
            group_id = None
            matched_group_name = None
            for group in groups:
                if group["name"] in group_names:
                    group_id = group["id"]
                    matched_group_name = group["name"]
                    break

            # Create the necessary group
            if group_id is None:
                create_res = pinata_httpx.post(
                    f"{PNT_BASE_URL}/groups/{PNT_NETWORK}", json={"name": create_group_name}
                )
                if 200 <= create_res.status_code < 300:
                    dbg(f"Created a new group on IPFS: {create_group_name}")
                    group_id = create_res.json()["data"]["id"]
                    matched_group_name = create_group_name
                else:
                    dbg(
                        "Failed to create Pinata group",
                        {
                            "group_name": create_group_name,
                            "status_code": create_res.status_code,
                        },
                    )

            # Save group IDs in global variables
            if group_id is None:
                dbg(f"FAILED TO FIND OR CREATE GROUP {create_group_name} ON IPFS")
            else:
                current_app.config[var] = group_id
                current_app.config[f"{var}_NAME"] = matched_group_name or create_group_name
    except Exception as e:
        dbg(f"Error setting up Pinata groups: {e}")
        dbg("Server will continue with limited Pinata functionality.")


def _ensure_groups_initialized(required: list[str], label: str) -> bool:
    try:
        missing = [k for k in required if not get_pinata_group_id(k)]
        if not missing:
            return True
        dbg(f"{label} groups missing: {missing}; attempting setup")
        setup_pinata()
        missing_after = [k for k in required if not get_pinata_group_id(k)]
        return len(missing_after) == 0
    except Exception as e:
        dbg(f"{label} group initialization failed", e)
        return False


def ensure_pinata_groups_initialized() -> bool:
    return _ensure_groups_initialized(
        [
            "PNT_CHATS_GROUP_ID",
            "PNT_CHAT_HISTORIES_GROUP_ID",
            "PNT_ENCRYPTED_CHATS_GROUP_ID",
            "PNT_ENCRYPTED_CHAT_HISTORIES_GROUP_ID",
            "PNT_PROMPT_JOBS_GROUP_ID",
            "PNT_USER_SUBSCRIPTIONS_GROUP_ID",
            "PNT_APPLE_IAP_EVENTS_GROUP_ID",
            "PNT_USERS",
            "PNT_ERROR_LOGS",
        ],
        "Pinata",
    )


def ensure_public_api_groups_initialized() -> bool:
    """
    Ensure Pinata groups required for the public API (/v1/* and /api/v1/*) exist.
    This is separate from ensure_pinata_groups_initialized() so the existing UI
    endpoints don't hard-fail if billing groups are not configured yet.
    """
    return _ensure_groups_initialized(
        [
            "PNT_API_KEYS_GROUP_ID",
            "PNT_API_BILLING_GROUP_ID",
            "PNT_API_KEY_USAGE_GROUP_ID",
        ],
        "Public API",
    )


def ensure_public_api_key_groups_initialized() -> bool:
    return _ensure_groups_initialized(["PNT_API_KEYS_GROUP_ID"], "Public API key")


def ensure_public_api_billing_groups_initialized() -> bool:
    return _ensure_groups_initialized(["PNT_API_BILLING_GROUP_ID"], "Public API billing")


def ensure_chat_groups_initialized() -> bool:
    return _ensure_groups_initialized(["PNT_CHATS_GROUP_ID"], "Chat persistence")


def ensure_chat_history_groups_initialized() -> bool:
    return _ensure_groups_initialized(["PNT_CHAT_HISTORIES_GROUP_ID"], "Chat history")


def ensure_encrypted_chat_groups_initialized() -> bool:
    return _ensure_groups_initialized(
        ["PNT_ENCRYPTED_CHATS_GROUP_ID", "PNT_ENCRYPTED_CHAT_HISTORIES_GROUP_ID"],
        "Encrypted chat persistence",
    )


# ============================================================================
# region Public API Billing (prepaid credits)
# ============================================================================

_api_billing_write_locks = _BoundedLockMap(max_size=4096)


def _utc_year_month(ts_ms: int) -> str:
    try:
        return time.strftime("%Y-%m", time.gmtime(int(ts_ms) / 1000.0))
    except Exception:
        return "1970-01"


def get_api_account_file(user_id: str, bypass_cache: bool = False):
    validate_user_id(user_id)
    user_id = _normalize_user_hash(user_id)

    cache_key = _scoped_cache_key("api_account", user_id)
    if not bypass_cache:
        cached = _api_account_cache.get(cache_key)
        if cached is not None:
            return cached if cached != "__NONE__" else None

    if not get_pinata_group_id("PNT_API_BILLING_GROUP_ID"):
        if not ensure_public_api_billing_groups_initialized():
            return None

    res = pinata_httpx.get(
        f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
        params={
            "group": get_pinata_group_id("PNT_API_BILLING_GROUP_ID"),
            "keyvalues[user_id]": user_id,
            "keyvalues[type]": "api_account",
            "order": "DESC",
        },
    )
    files, error = safe_pinata_response(res, f"get_api_account_file({user_id})")
    if error:
        return None

    if len(files) == 0:
        _api_account_cache.set(cache_key, "__NONE__")
        return None

    file = files[0]
    _api_account_cache.set(cache_key, file)
    return file


def get_api_account(user_id: str, *, bypass_cache: bool = False) -> tuple[ApiAccount, str | None]:
    validate_user_id(user_id)
    user_id = _normalize_user_hash(user_id)

    f = get_api_account_file(user_id, bypass_cache=bypass_cache)
    if f is None:
        ts = now()
        return (
            {
                "user_id": user_id,
                "balance_microusd": 0,
                "created_at": ts,
                "updated_at": ts,
            },
            None,
        )
    account: ApiAccount = get_json_from_cid(f["cid"])
    return (account, f.get("id"))


def save_api_account(account: ApiAccount, user_id: str, old_file_id: str | None = None):
    validate_user_id(user_id)
    user_id = _normalize_user_hash(user_id)
    validate_microusd(account.get("balance_microusd", 0))  # type: ignore[arg-type]

    if not get_pinata_group_id("PNT_API_BILLING_GROUP_ID"):
        if not ensure_public_api_billing_groups_initialized():
            raise RuntimeError("Pinata public API groups not configured")

    form_data = {
        "network": PNT_NETWORK,
        "group_id": get_pinata_group_id("PNT_API_BILLING_GROUP_ID"),
        "keyvalues": json.dumps({"user_id": user_id, "type": "api_account"}),
        "name": PNT_API_ACCOUNT_FILE_NAME,
    }
    if replace_json is _DEFAULT_REPLACE_JSON:
        result = replace_json(
            json_data=account,
            form_data=form_data,
            old_file_id=old_file_id,
            raise_on_error=True,
        )
    else:
        result = replace_json(
            json_data=account,
            form_data=form_data,
            old_file_id=old_file_id,
        )
    _api_account_cache.invalidate(_scoped_cache_key("api_account", user_id))
    return result


def get_api_ledger_file(user_id: str, year_month: str, bypass_cache: bool = False):
    validate_user_id(user_id)
    user_id = _normalize_user_hash(user_id)

    cache_key = _scoped_cache_key("api_ledger", user_id, year_month)
    if not bypass_cache:
        cached = _api_ledger_cache.get(cache_key)
        if cached is not None:
            return cached if cached != "__NONE__" else None

    if not get_pinata_group_id("PNT_API_BILLING_GROUP_ID"):
        if not ensure_public_api_billing_groups_initialized():
            return None

    res = pinata_httpx.get(
        f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
        params={
            "group": get_pinata_group_id("PNT_API_BILLING_GROUP_ID"),
            "keyvalues[user_id]": user_id,
            "keyvalues[type]": "api_ledger",
            "keyvalues[ym]": year_month,
            "order": "DESC",
        },
    )
    files, error = safe_pinata_response(res, f"get_api_ledger_file({user_id},{year_month})")
    if error:
        return None

    if len(files) == 0:
        _api_ledger_cache.set(cache_key, "__NONE__")
        return None

    file = files[0]
    _api_ledger_cache.set(cache_key, file)
    return file


def get_api_ledger(
    user_id: str,
    year_month: str,
    *,
    bypass_cache: bool = False,
) -> tuple[list[CreditLedgerEntry], str | None]:
    validate_user_id(user_id)
    user_id = _normalize_user_hash(user_id)

    f = get_api_ledger_file(user_id, year_month, bypass_cache=bypass_cache)
    if f is None:
        return ([], None)
    entries = get_json_from_cid(f["cid"])
    if not isinstance(entries, list):
        entries = []
    return (entries, f.get("id"))


def save_api_ledger(entries: list[CreditLedgerEntry], user_id: str, year_month: str, old_file_id: str | None = None):
    validate_user_id(user_id)
    user_id = _normalize_user_hash(user_id)

    if not get_pinata_group_id("PNT_API_BILLING_GROUP_ID"):
        if not ensure_public_api_billing_groups_initialized():
            raise RuntimeError("Pinata public API groups not configured")

    name = f"api-ledger-{year_month}.json"
    form_data = {
        "network": PNT_NETWORK,
        "group_id": get_pinata_group_id("PNT_API_BILLING_GROUP_ID"),
        "keyvalues": json.dumps({"user_id": user_id, "type": "api_ledger", "ym": year_month}),
        "name": name,
    }
    if replace_json is _DEFAULT_REPLACE_JSON:
        result = replace_json(
            json_data=entries,
            form_data=form_data,
            old_file_id=old_file_id,
            raise_on_error=True,
        )
    else:
        result = replace_json(
            json_data=entries,
            form_data=form_data,
            old_file_id=old_file_id,
        )
    _api_ledger_cache.invalidate(_scoped_cache_key("api_ledger", user_id, year_month))
    return result


def get_direct_paid_usage_file(principal_id: str, year_month: str, bypass_cache: bool = False):
    validate_user_id(principal_id)
    principal_id = _normalize_user_hash(principal_id)

    cache_key = _scoped_cache_key("mpp_usage", principal_id, year_month)
    if not bypass_cache:
        cached = _mpp_usage_cache.get(cache_key)
        if cached is not None:
            return cached if cached != "__NONE__" else None

    if not get_pinata_group_id("PNT_API_BILLING_GROUP_ID"):
        if not ensure_public_api_billing_groups_initialized():
            return None

    res = pinata_httpx.get(
        f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
        params={
            "group": get_pinata_group_id("PNT_API_BILLING_GROUP_ID"),
            "keyvalues[principal_id]": principal_id,
            "keyvalues[type]": "mpp_usage",
            "keyvalues[ym]": year_month,
            "order": "DESC",
        },
    )
    files, error = safe_pinata_response(res, f"get_direct_paid_usage_file({principal_id},{year_month})")
    if error:
        return None

    if len(files) == 0:
        _mpp_usage_cache.set(cache_key, "__NONE__")
        return None

    file = files[0]
    _mpp_usage_cache.set(cache_key, file)
    return file


def get_direct_paid_usage_events(principal_id: str, year_month: str) -> tuple[list[DirectPaidUsageEvent], str | None]:
    validate_user_id(principal_id)
    principal_id = _normalize_user_hash(principal_id)

    f = get_direct_paid_usage_file(principal_id, year_month)
    if f is None:
        return ([], None)
    entries = get_json_from_cid(f["cid"])
    if not isinstance(entries, list):
        entries = []
    return (entries, f.get("id"))


def save_direct_paid_usage_events(
    entries: list[DirectPaidUsageEvent],
    principal_id: str,
    year_month: str,
    old_file_id: str | None = None,
):
    validate_user_id(principal_id)
    principal_id = _normalize_user_hash(principal_id)

    if not get_pinata_group_id("PNT_API_BILLING_GROUP_ID"):
        if not ensure_public_api_billing_groups_initialized():
            raise RuntimeError("Pinata public API groups not configured")

    name = f"mpp-usage-{year_month}.json"
    result = replace_json(
        json_data=entries,
        form_data={
            "network": PNT_NETWORK,
            "group_id": get_pinata_group_id("PNT_API_BILLING_GROUP_ID"),
            "keyvalues": json.dumps({"principal_id": principal_id, "type": "mpp_usage", "ym": year_month}),
            "name": name,
        },
        old_file_id=old_file_id,
    )
    _mpp_usage_cache.invalidate(_scoped_cache_key("mpp_usage", principal_id, year_month))
    return result


def append_direct_paid_usage_event(
    *,
    principal_id: str,
    kind: str,
    route: str,
    amount_microusd: int,
    request_id: str | None = None,
    model_id: str | None = None,
    payment_method: str | None = None,
    payment_reference: str | None = None,
    payment_challenge_id: str | None = None,
    payment_payer_source: str | None = None,
    prompt_tokens: int | None = None,
    completion_tokens: int | None = None,
    total_tokens: int | None = None,
    metadata: dict[str, Any] | None = None,
) -> DirectPaidUsageEvent:
    validate_user_id(principal_id)
    if not isinstance(amount_microusd, int):
        raise ValueError("amount_microusd must be int")

    principal_id = _normalize_user_hash(principal_id)
    ts = now()
    ym = _utc_year_month(ts)

    lock = _mpp_usage_write_locks[principal_id]
    with lock:
        entries, file_id = get_direct_paid_usage_events(principal_id, ym)
        event: DirectPaidUsageEvent = {
            "id": generate_uuid(),
            "principal_id": principal_id,
            "kind": kind,  # type: ignore[assignment]
            "route": route,
            "amount_microusd": int(amount_microusd),
            "timestamp_ms": ts,
            "request_id": request_id,
            "model_id": model_id,
            "payment_method": payment_method,
            "payment_reference": payment_reference,
            "payment_challenge_id": payment_challenge_id,
            "payment_payer_source": payment_payer_source,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
            "metadata": metadata or {},
        }
        entries.append(event)
        save_direct_paid_usage_events(entries, principal_id, ym, file_id)
        _mpp_usage_cache.invalidate(_scoped_cache_key("mpp_usage", principal_id, ym))
        return event


def apply_api_balance_delta(
    *,
    user_id: str,
    delta_microusd: int,
    reason: str,
    request_id: str | None = None,
    key_id: str | None = None,
    model_id: str | None = None,
    stripe_event_id: str | None = None,
    stripe_payment_intent: str | None = None,
    payment_method: str | None = None,
    payment_reference: str | None = None,
    payment_challenge_id: str | None = None,
    payment_payer_source: str | None = None,
) -> tuple[ApiAccount, CreditLedgerEntry]:
    """
    Apply a balance delta (credit/debit) and append a ledger entry.

    - Enforces balance never goes below 0.
    - Uses per-user locks to reduce lost updates.
    """
    validate_user_id(user_id)
    if not isinstance(delta_microusd, int):
        raise ValueError("delta_microusd must be int")

    user_id = _normalize_user_hash(user_id)
    ts = now()
    ym = _utc_year_month(ts)

    lock = _api_billing_write_locks[user_id]
    with lock:
        (account, account_file_id) = get_api_account(user_id, bypass_cache=True)
        old_balance = int(account.get("balance_microusd") or 0)
        new_balance = old_balance + int(delta_microusd)
        if new_balance < 0:
            raise ValueError("INSUFFICIENT_CREDITS")

        account["balance_microusd"] = new_balance
        account["updated_at"] = ts
        if not account.get("created_at"):
            account["created_at"] = ts
        save_api_account(account, user_id, account_file_id)

        (entries, ledger_file_id) = get_api_ledger(user_id, ym, bypass_cache=True)
        entry_type = "adjustment"
        if delta_microusd > 0:
            entry_type = "credit"
        elif delta_microusd < 0:
            entry_type = "debit"

        entry: CreditLedgerEntry = {
            "id": generate_uuid(),
            "user_id": user_id,
            "type": entry_type,  # type: ignore[assignment]
            "reason": reason,  # type: ignore[assignment]
            "amount_microusd": int(delta_microusd),
            "balance_after_microusd": int(new_balance),
            "timestamp_ms": ts,
            "stripe_event_id": stripe_event_id,
            "stripe_payment_intent": stripe_payment_intent,
            "request_id": request_id,
            "key_id": key_id,
            "model_id": model_id,  # type: ignore[assignment]
            "payment_method": payment_method,
            "payment_reference": payment_reference,
            "payment_challenge_id": payment_challenge_id,
            "payment_payer_source": payment_payer_source,
        }

        entries.append(entry)
        save_api_ledger(entries, user_id, ym, ledger_file_id)

        # Invalidate caches (balance might be read separately)
        _api_account_cache.invalidate(_scoped_cache_key("api_account", user_id))
        _api_ledger_cache.invalidate(_scoped_cache_key("api_ledger", user_id, ym))

        return (account, entry)


# ============================================================================
# region Public API Keys (API-key auth)
# ============================================================================


def get_api_key_file_by_index_hash(key_index_hash: str, bypass_cache: bool = False):
    if not isinstance(key_index_hash, str) or len(key_index_hash) < 10:
        raise ValueError("Invalid key_index_hash")

    cache_key = _scoped_cache_key("api_key", key_index_hash)
    if not bypass_cache:
        cached = _api_keys_cache.get(cache_key)
        if cached is not None:
            return cached if cached != "__NONE__" else None

    if not get_pinata_group_id("PNT_API_KEYS_GROUP_ID"):
        if not ensure_public_api_key_groups_initialized():
            return None

    res = pinata_httpx.get(
        f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
        params={
            "group": get_pinata_group_id("PNT_API_KEYS_GROUP_ID"),
            "keyvalues[type]": "api_key",
            "keyvalues[key_index_hash]": key_index_hash,
            "order": "DESC",
        },
    )
    files, error = safe_pinata_response(res, f"get_api_key_file_by_index_hash({key_index_hash[:10]}...)")
    if error:
        return None
    if len(files) == 0:
        _api_keys_cache.set(cache_key, "__NONE__")
        return None

    f = files[0]
    _api_keys_cache.set(cache_key, f)
    return f


def get_api_key_by_index_hash(key_index_hash: str) -> tuple[ApiKey | None, str | None]:
    f = get_api_key_file_by_index_hash(key_index_hash)
    if f is None:
        return (None, None)
    rec = get_json_from_cid(f["cid"])
    if not isinstance(rec, dict):
        return (None, None)
    return (rec, f.get("id"))


def save_api_key(api_key: ApiKey, old_file_id: str | None = None):
    user_id = api_key.get("account_user_id")
    if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
        raise ValueError("Invalid account_user_id on api_key")

    user_id = _normalize_user_hash(user_id)

    if not get_pinata_group_id("PNT_API_KEYS_GROUP_ID"):
        if not ensure_public_api_key_groups_initialized():
            raise RuntimeError("Pinata public API groups not configured")

    result = replace_json(
        json_data=api_key,
        form_data={
            "network": PNT_NETWORK,
            "group_id": get_pinata_group_id("PNT_API_KEYS_GROUP_ID"),
            "keyvalues": json.dumps(
                {
                    "type": "api_key",
                    "user_id": user_id,
                    "key_id": api_key.get("key_id"),
                    "key_index_hash": api_key.get("key_index_hash"),
                }
            ),
            "name": PNT_API_KEYS_FILE_NAME,
        },
        old_file_id=old_file_id,
    )

    # Invalidate caches
    try:
        kih = api_key.get("key_index_hash")
        if isinstance(kih, str) and kih:
            _api_keys_cache.invalidate(_scoped_cache_key("api_key", kih))
        import api_auth  # lazy import to avoid module cycle

        api_auth.invalidate_api_key_cache(
            key_index_hash=kih if isinstance(kih, str) else None,
            key_id=str(api_key.get("key_id") or "") or None,
        )
    except Exception:
        pass
    return result


def get_api_keys_by_user(user_id: str) -> list[ApiKey]:
    validate_user_id(user_id)
    user_id = _normalize_user_hash(user_id)

    if not get_pinata_group_id("PNT_API_KEYS_GROUP_ID"):
        if not ensure_public_api_key_groups_initialized():
            return []

    res = pinata_httpx.get(
        f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
        params={
            "group": get_pinata_group_id("PNT_API_KEYS_GROUP_ID"),
            "keyvalues[type]": "api_key",
            "keyvalues[user_id]": user_id,
            "order": "DESC",
            "limit": 999,
        },
    )
    files, error = safe_pinata_response(res, f"get_api_keys_by_user({user_id})")
    if error or not files:
        return []

    keys: list[ApiKey] = []
    for f in files:
        try:
            cid = f.get("cid")
            if not cid:
                continue
            rec = get_json_from_cid(cid)
            if isinstance(rec, dict):
                keys.append(rec)
        except Exception:
            continue
    return keys


def get_api_key_file_by_key_id(user_id: str, key_id: str):
    validate_user_id(user_id)
    user_id = _normalize_user_hash(user_id)
    if not isinstance(key_id, str) or len(key_id) < 6:
        raise ValueError("Invalid key_id")

    if not get_pinata_group_id("PNT_API_KEYS_GROUP_ID"):
        if not ensure_public_api_key_groups_initialized():
            return None

    res = pinata_httpx.get(
        f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
        params={
            "group": get_pinata_group_id("PNT_API_KEYS_GROUP_ID"),
            "keyvalues[type]": "api_key",
            "keyvalues[user_id]": user_id,
            "keyvalues[key_id]": key_id,
            "order": "DESC",
        },
    )
    files, error = safe_pinata_response(res, f"get_api_key_file_by_key_id({user_id},{key_id})")
    if error or not files:
        return None
    return files[0]


def revoke_api_key(user_id: str, key_id: str) -> bool:
    f = get_api_key_file_by_key_id(user_id, key_id)
    if f is None:
        return False
    rec = get_json_from_cid(f["cid"])
    if not isinstance(rec, dict):
        return False
    rec["is_active"] = False
    rec["last_used_at"] = rec.get("last_used_at")
    save_api_key(rec, old_file_id=f.get("id"))
    return True


def touch_api_key_last_used(api_key: ApiKey) -> None:
    """
    Best-effort update of last_used_at for a key.
    """
    try:
        kih = api_key.get("key_index_hash")
        if not isinstance(kih, str) or not kih:
            return
        f = get_api_key_file_by_index_hash(kih, bypass_cache=True)
        if f is None:
            return
        api_key["last_used_at"] = now()
        save_api_key(api_key, old_file_id=f.get("id"))
    except Exception:
        return

# ============================================================================
# region Chat
# ============================================================================


def save_chat(chat: Chat, user_id: str, chat_id: str, old_file_id: str = None):
    if (
        not isinstance(user_id, str)
        or not isinstance(chat_id, str)
        or len(user_id) < MIN_USER_ID_LENGTH
        or len(chat_id) < MIN_UUID_LENGTH
    ):
        raise ValueError("Invalid parameters.")

    if "messages" not in chat or "pii_parameters" not in chat:
        raise ValueError("Invalid chat structure.")

    for message in chat["messages"]:
        if (
            not isinstance(message, dict)
            or "id" not in message
            or "content" not in message
            or "role" not in message
            or "created_at" not in message
        ):
            raise ValueError("Invalid chat structure.")

    if not get_pinata_group_id("PNT_CHATS_GROUP_ID"):
        if not ensure_chat_groups_initialized():
            dbg("Pinata not configured; skipping save_chat")
            return old_file_id

    message_count = len(chat.get("messages", []))
    dbg(f"Replacing chat (has {message_count} messages) file on IPFS")

    result_file_id = replace_json(
        json_data=chat,
        form_data={
            "network": PNT_NETWORK,
            "group_id": get_pinata_group_id("PNT_CHATS_GROUP_ID"),
            "keyvalues": json.dumps({"user_id": user_id, "chat_id": chat_id}),
            "name": PNT_CHAT_FILE_NAME,
        },
        old_file_id=old_file_id,
    )
    # Keep read caches coherent after writes.
    _chat_file_cache.invalidate(_chat_file_cache_key(user_id, chat_id))
    if isinstance(result_file_id, str) and result_file_id:
        _chat_payload_cache.set(
            _chat_payload_cache_key(user_id, chat_id),
            {
                "chat": _deep_copy_json(chat),
                "file_id": result_file_id,
            },
        )
    else:
        _chat_payload_cache.invalidate(_chat_payload_cache_key(user_id, chat_id))

    return result_file_id


def get_chat_file(user_id: str, chat_id: str, bypass_cache: bool = False):
    if (
        not isinstance(user_id, str)
        or not isinstance(chat_id, str)
        or len(user_id) < MIN_USER_ID_LENGTH
        or len(chat_id) < MIN_UUID_LENGTH
    ):
        raise ValueError("Invalid parameters.")

    cache_key = _chat_file_cache_key(user_id, chat_id)
    if not bypass_cache:
        cached = _chat_file_cache.get(cache_key)
        if cached is not None:
            return cached if cached != "__NONE__" else None

    if not get_pinata_group_id("PNT_CHATS_GROUP_ID"):
        if not ensure_chat_groups_initialized():
            dbg("Pinata not configured; returning no chat file from get_chat_file")
            return None

    res = pinata_httpx.get(
        f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
        params={
            "group": get_pinata_group_id("PNT_CHATS_GROUP_ID"),
            "keyvalues[user_id]": user_id,
            "keyvalues[chat_id]": chat_id,
            "order": "DESC",
        },
    )

    files, error = safe_pinata_response(res, f"get_chat_file({user_id}, {chat_id})")
    if error:
        dbg(f"❌ get_chat_file error: {error}")
        return None

    dbg(f"💬 get_chat_file: Found {len(files)} files for user_id={user_id}, chat_id={chat_id}")

    if len(files) == 0:
        _chat_file_cache.set(cache_key, "__NONE__")
        return None

    if len(files) > 1:
        dbg(
            f"⚠️ Found more than 1 file for single chat ({len(files)} files); user_id={user_id}, chat_id={chat_id}"
        )

    file = next(
        (
            candidate
            for candidate in files
            if isinstance(candidate, dict) and candidate.get("name") == PNT_CHAT_FILE_NAME
        ),
        files[0],
    )
    _chat_file_cache.set(cache_key, file)
    return file


def get_chat(user_id: str, chat_id: str) -> tuple[Chat, str | None]:
    if (
        not isinstance(user_id, str)
        or not isinstance(chat_id, str)
        or len(user_id) < MIN_USER_ID_LENGTH
        or len(chat_id) < MIN_UUID_LENGTH
    ):
        raise ValueError("Invalid parameters.")

    dbg(f"💬 get_chat: Looking up chat for user_id={user_id}, chat_id={chat_id}")

    # Ensure Pinata group configuration is present before making the request
    if not get_pinata_group_id("PNT_CHATS_GROUP_ID"):
        if not ensure_chat_groups_initialized():
            dbg("Pinata not configured; returning empty chat from get_chat")
            return ({"messages": [], "pii_parameters": {}}, None)

    payload_cache_key = _chat_payload_cache_key(user_id, chat_id)
    cached_payload = _chat_payload_cache.get(payload_cache_key)
    if isinstance(cached_payload, dict) and isinstance(cached_payload.get("chat"), dict):
        chat = _deep_copy_json(cached_payload["chat"])
        file_id = cached_payload.get("file_id")
        message_count = len(chat.get("messages", [])) if isinstance(chat, dict) else 0
        dbg(
            f"💬 get_chat: Payload cache hit with {message_count} messages for user_id={user_id}, chat_id={chat_id}"
        )
        return (chat, file_id if isinstance(file_id, str) else None)

    inflight_key = _chat_inflight_key(user_id, chat_id)
    is_leader = False
    wait_event: threading.Event | None = None
    with _chat_inflight_lock:
        existing_event = _chat_inflight_events.get(inflight_key)
        if existing_event is None:
            event = threading.Event()
            _chat_inflight_events[inflight_key] = event
            is_leader = True
        else:
            wait_event = existing_event

    if (not is_leader) and wait_event is not None:
        wait_event.wait(timeout=2.0)
        cached_payload = _chat_payload_cache.get(payload_cache_key)
        if isinstance(cached_payload, dict) and isinstance(cached_payload.get("chat"), dict):
            chat = _deep_copy_json(cached_payload["chat"])
            file_id = cached_payload.get("file_id")
            message_count = len(chat.get("messages", [])) if isinstance(chat, dict) else 0
            dbg(
                f"💬 get_chat: Payload cache hit after wait with {message_count} messages for user_id={user_id}, chat_id={chat_id}"
            )
            return (chat, file_id if isinstance(file_id, str) else None)

    try:
        file = get_chat_file(user_id, chat_id)
        if not isinstance(file, dict):
            dbg(f"📭 Did not find chat messages; user_id={user_id}, chat_id={chat_id}")
            empty_chat = {"messages": [], "pii_parameters": {}}
            _chat_payload_cache.set(
                payload_cache_key,
                {
                    "chat": _deep_copy_json(empty_chat),
                    "file_id": None,
                },
            )
            return (empty_chat, None)

        chat: Chat = get_json_from_cid(file["cid"])
        message_count = len(chat.get("messages", [])) if isinstance(chat, dict) else 0
        dbg(f"💬 get_chat: Retrieved chat with {message_count} messages for user_id={user_id}, chat_id={chat_id}")
        _chat_payload_cache.set(
            payload_cache_key,
            {
                "chat": _deep_copy_json(chat),
                "file_id": file.get("id"),
            },
        )
        return (chat, file.get("id"))
    finally:
        if is_leader:
            with _chat_inflight_lock:
                event = _chat_inflight_events.pop(inflight_key, None)
                if event is not None:
                    event.set()


def branch_chat(
    *,
    user_id: str,
    source_chat_id: str,
    branch_from_message_id: str,
    new_chat_id: str,
) -> tuple[Chat, str | None]:
    validate_user_id(user_id)
    validate_chat_id(source_chat_id)
    validate_chat_id(new_chat_id)
    validate_chat_id(branch_from_message_id)

    if source_chat_id == new_chat_id:
        raise ValueError("new_chat_id must differ from source_chat_id")

    source_chat, _source_file_id = get_chat(user_id, source_chat_id)
    source_messages = source_chat.get("messages") if isinstance(source_chat, dict) else None
    if not isinstance(source_messages, list) or len(source_messages) == 0:
        raise ValueError("Source chat has no messages.")

    fork_index = next(
        (
            index
            for index, message in enumerate(source_messages)
            if isinstance(message, dict) and message.get("id") == branch_from_message_id
        ),
        -1,
    )
    if fork_index < 0:
        raise ValueError("Branch message not found.")

    branch_anchor = source_messages[fork_index]
    if not isinstance(branch_anchor, dict) or branch_anchor.get("role") != "user":
        raise ValueError("Branching is only supported from user messages.")

    existing_chat, existing_file_id = get_chat(user_id, new_chat_id)
    existing_messages = existing_chat.get("messages") if isinstance(existing_chat, dict) else None
    if existing_file_id or (isinstance(existing_messages, list) and len(existing_messages) > 0):
        raise ValueError("Destination chat already exists.")

    branched_chat: Chat = {
        "messages": _deep_copy_json(source_messages[: fork_index + 1]),
        "pii_parameters": _deep_copy_json(source_chat.get("pii_parameters") or {}),
        "parent_chat_id": source_chat_id,
        "branched_from_message_id": branch_from_message_id,
    }

    new_chat_file_id = save_chat(branched_chat, user_id, new_chat_id, existing_file_id)

    anchor_content = branch_anchor.get("content")
    if not isinstance(anchor_content, str) or not anchor_content.strip():
        anchor_content = "Branched chat"

    update_chat_history(
        user_id,
        new_chat_id,
        clean_context=anchor_content,
        pii_parameters=branched_chat.get("pii_parameters") or {},
        parent_chat_id=source_chat_id,
        branched_from_message_id=branch_from_message_id,
    )

    return branched_chat, new_chat_file_id


def _decode_base64url(raw_value: str, *, nested_field_name: str) -> bytes:
    if not isinstance(raw_value, str) or not raw_value.strip():
        raise ValueError(f"{nested_field_name} is required")
    try:
        padding = "=" * ((4 - (len(raw_value) % 4)) % 4)
        decoded = base64.urlsafe_b64decode((raw_value + padding).encode("ascii"))
    except Exception as exc:
        raise ValueError(f"{nested_field_name} must be valid base64url") from exc
    if len(decoded) == 0:
        raise ValueError(f"{nested_field_name} must not decode to empty bytes")
    return decoded


def _validate_base64url_field(
    raw_value: Any,
    *,
    field_name: str,
    expected_length: int | None = None,
    min_length: int | None = None,
) -> None:
    decoded = _decode_base64url(raw_value, nested_field_name=field_name)
    if expected_length is not None and len(decoded) != expected_length:
        raise ValueError(f"{field_name} must decode to {expected_length} bytes")
    if min_length is not None and len(decoded) < min_length:
        raise ValueError(f"{field_name} must decode to at least {min_length} bytes")


def _validate_encrypted_value_envelope(value: Any, *, field_name: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{field_name} must be an encrypted envelope object")

    algorithm = value.get("algorithm")
    nonce = value.get("nonce")
    ciphertext = value.get("ciphertext")
    aad = value.get("aad")
    if algorithm != "xchacha20poly1305":
        raise ValueError(f"{field_name}.algorithm must be xchacha20poly1305")
    _validate_base64url_field(nonce, field_name=f"{field_name}.nonce", expected_length=24)
    _validate_base64url_field(ciphertext, field_name=f"{field_name}.ciphertext", min_length=16)
    _validate_base64url_field(aad, field_name=f"{field_name}.aad", min_length=1)
    return value


def _validate_encrypted_key_envelope(value: Any, *, field_name: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{field_name} must be an encrypted key envelope object")

    algorithm = value.get("algorithm")
    nonce = value.get("nonce")
    wrapped_key = value.get("wrapped_key")
    aad = value.get("aad")
    if algorithm != "xchacha20poly1305":
        raise ValueError(f"{field_name}.algorithm must be xchacha20poly1305")
    _validate_base64url_field(nonce, field_name=f"{field_name}.nonce", expected_length=24)
    _validate_base64url_field(wrapped_key, field_name=f"{field_name}.wrapped_key", expected_length=48)
    _validate_base64url_field(aad, field_name=f"{field_name}.aad", min_length=1)
    return value


_ENCRYPTED_DOCUMENT_PLAINTEXT_FIELD_NAMES = {
    "attachmentbase64",
    "attachmenttext",
    "body",
    "cleanprompt",
    "contenttext",
    "context",
    "message",
    "messagecontent",
    "plain",
    "plaincontent",
    "plaintext",
    "prompt",
    "rawcontent",
    "summarytext",
    "text",
    "titletext",
}


def _normalize_encrypted_document_field_name(value: Any) -> str:
    return "".join(ch for ch in str(value or "").lower() if ch.isalnum())


def _reject_plaintext_looking_encrypted_fields(value: Any, *, field_name: str) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            normalized_key = _normalize_encrypted_document_field_name(key)
            if normalized_key in _ENCRYPTED_DOCUMENT_PLAINTEXT_FIELD_NAMES:
                raise ValueError(f"{field_name}.{key} must not be present in encrypted v2 documents")
            _reject_plaintext_looking_encrypted_fields(child, field_name=f"{field_name}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _reject_plaintext_looking_encrypted_fields(child, field_name=f"{field_name}[{index}]")


def validate_encrypted_chat_document(document: EncryptedChatDocument, *, expected_chat_id: str | None = None) -> None:
    if not isinstance(document, dict):
        raise ValueError("Encrypted chat document must be an object")
    _reject_plaintext_looking_encrypted_fields(document, field_name="document")

    version = document.get("version")
    if version not in (2, "2", "v2"):
        raise ValueError("Encrypted chat document version must be 2")

    chat_id = document.get("chat_id")
    if not isinstance(chat_id, str) or len(chat_id) < MIN_UUID_LENGTH:
        raise ValueError("Encrypted chat document chat_id is invalid")
    if isinstance(expected_chat_id, str) and chat_id != expected_chat_id:
        raise ValueError("Encrypted chat document chat_id does not match request")

    _validate_encrypted_key_envelope(document.get("encryption"), field_name="encryption")

    messages = document.get("messages")
    if not isinstance(messages, list):
        raise ValueError("Encrypted chat document messages must be an array")
    for index, message in enumerate(messages):
        if not isinstance(message, dict):
            raise ValueError(f"messages[{index}] must be an object")
        message_id = message.get("id")
        role = message.get("role")
        created_at = message.get("created_at")
        if not isinstance(message_id, str) or len(message_id) < MIN_UUID_LENGTH:
            raise ValueError(f"messages[{index}].id is invalid")
        if not isinstance(role, str) or role not in ("user", "assistant"):
            raise ValueError(f"messages[{index}].role is invalid")
        if not isinstance(created_at, int) or created_at < MIN_CREATION_TIME:
            raise ValueError(f"messages[{index}].created_at is invalid")
        _validate_encrypted_value_envelope(message.get("content"), field_name=f"messages[{index}].content")
        summary = message.get("summary")
        if summary is not None:
            _validate_encrypted_value_envelope(summary, field_name=f"messages[{index}].summary")

    pii_parameters = document.get("pii_parameters")
    if pii_parameters is not None:
        _validate_encrypted_value_envelope(pii_parameters, field_name="pii_parameters")


def validate_encrypted_chat_history_document(document: EncryptedChatHistoryDocument) -> None:
    if not isinstance(document, dict):
        raise ValueError("Encrypted chat history document must be an object")
    _reject_plaintext_looking_encrypted_fields(document, field_name="document")

    version = document.get("version")
    if version not in (2, "2", "v2"):
        raise ValueError("Encrypted chat history document version must be 2")

    _validate_encrypted_key_envelope(document.get("encryption"), field_name="encryption")

    items = document.get("items")
    if not isinstance(items, list):
        raise ValueError("Encrypted chat history items must be an array")
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"items[{index}] must be an object")
        chat_id = item.get("id")
        created_at = item.get("created_at")
        updated_at = item.get("updated_at")
        if not isinstance(chat_id, str) or len(chat_id) < MIN_UUID_LENGTH:
            raise ValueError(f"items[{index}].id is invalid")
        if not isinstance(created_at, int) or created_at < MIN_CREATION_TIME:
            raise ValueError(f"items[{index}].created_at is invalid")
        if not isinstance(updated_at, int) or updated_at < MIN_CREATION_TIME:
            raise ValueError(f"items[{index}].updated_at is invalid")
        _validate_encrypted_value_envelope(item.get("title"), field_name=f"items[{index}].title")


def save_encrypted_chat_document(
    document: EncryptedChatDocument,
    user_id: str,
    chat_id: str,
    old_file_id: str | None = None,
):
    validate_user_id(user_id)
    validate_chat_id(chat_id)
    validate_encrypted_chat_document(document, expected_chat_id=chat_id)
    user_id = _normalize_user_hash(user_id)

    if not get_pinata_group_id("PNT_ENCRYPTED_CHATS_GROUP_ID"):
        if not ensure_encrypted_chat_groups_initialized():
            dbg("Pinata not configured; skipping save_encrypted_chat_document")
            return old_file_id

    result_file_id = replace_json(
        json_data=document,
        form_data={
            "network": PNT_NETWORK,
            "group_id": get_pinata_group_id("PNT_ENCRYPTED_CHATS_GROUP_ID"),
            "keyvalues": json.dumps(
                {
                    "type": "encrypted_chat_v2",
                    "user_id": user_id,
                    "chat_id": chat_id,
                }
            ),
            "name": PNT_ENCRYPTED_CHAT_FILE_NAME,
        },
        old_file_id=old_file_id,
    )
    _invalidate_encrypted_chat_read_caches(user_id, chat_id)
    if isinstance(result_file_id, str) and result_file_id:
        _encrypted_chat_payload_cache.set(
            _encrypted_chat_payload_cache_key(user_id, chat_id),
            {
                "document": _deep_copy_json(document),
                "file_id": result_file_id,
            },
        )
    return result_file_id


def get_encrypted_chat_file(user_id: str, chat_id: str, bypass_cache: bool = False):
    validate_user_id(user_id)
    validate_chat_id(chat_id)
    user_id = _normalize_user_hash(user_id)

    cache_key = _encrypted_chat_file_cache_key(user_id, chat_id)
    if not bypass_cache:
        cached = _encrypted_chat_file_cache.get(cache_key)
        if cached is not None:
            return cached if cached != "__NONE__" else None

    if not get_pinata_group_id("PNT_ENCRYPTED_CHATS_GROUP_ID"):
        if not ensure_encrypted_chat_groups_initialized():
            return None

    res = pinata_httpx.get(
        f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
        params={
            "group": get_pinata_group_id("PNT_ENCRYPTED_CHATS_GROUP_ID"),
            "keyvalues[type]": "encrypted_chat_v2",
            "keyvalues[user_id]": user_id,
            "keyvalues[chat_id]": chat_id,
            "order": "DESC",
        },
    )
    files, error = safe_pinata_response(res, f"get_encrypted_chat_file({user_id}, {chat_id})")
    if error:
        return None
    if len(files) == 0:
        _encrypted_chat_file_cache.set(cache_key, "__NONE__")
        return None

    file = files[0]
    _encrypted_chat_file_cache.set(cache_key, file)
    return file


def get_encrypted_chat_document(user_id: str, chat_id: str) -> tuple[EncryptedChatDocument | None, str | None]:
    validate_user_id(user_id)
    validate_chat_id(chat_id)
    user_id = _normalize_user_hash(user_id)

    payload_cache_key = _encrypted_chat_payload_cache_key(user_id, chat_id)
    cached_payload = _encrypted_chat_payload_cache.get(payload_cache_key)
    if isinstance(cached_payload, dict) and isinstance(cached_payload.get("document"), dict):
        document = _deep_copy_json(cached_payload["document"])
        file_id = cached_payload.get("file_id")
        return document, file_id if isinstance(file_id, str) else None

    file = get_encrypted_chat_file(user_id, chat_id)
    if file is None:
        return None, None

    document = get_json_from_cid(file["cid"])
    if not isinstance(document, dict):
        return None, None

    _encrypted_chat_payload_cache.set(
        payload_cache_key,
        {
            "document": _deep_copy_json(document),
            "file_id": file.get("id"),
        },
    )
    return document, file.get("id")


def delete_encrypted_chat_document(user_id: str, chat_id: str) -> None:
    validate_user_id(user_id)
    validate_chat_id(chat_id)
    user_id = _normalize_user_hash(user_id)

    if not get_pinata_group_id("PNT_ENCRYPTED_CHATS_GROUP_ID"):
        if not ensure_encrypted_chat_groups_initialized():
            _invalidate_encrypted_chat_read_caches(user_id, chat_id)
            return

    get_res = pinata_httpx.get(
        f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
        params={
            "group": get_pinata_group_id("PNT_ENCRYPTED_CHATS_GROUP_ID"),
            "keyvalues[user_id]": user_id,
            "keyvalues[chat_id]": chat_id,
            "order": "DESC",
        },
    )
    files, error = safe_pinata_response(get_res, f"delete_encrypted_chat_document({user_id}, {chat_id})")
    if error:
        _invalidate_encrypted_chat_read_caches(user_id, chat_id)
        return

    for file in files:
        file_id = file.get("id")
        if isinstance(file_id, str) and file_id:
            pinata_httpx.delete(f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{file_id}")

    _invalidate_encrypted_chat_read_caches(user_id, chat_id)


def save_encrypted_chat_history_document(
    document: EncryptedChatHistoryDocument,
    user_id: str,
    old_file_id: str | None = None,
):
    validate_user_id(user_id)
    validate_encrypted_chat_history_document(document)
    user_id = _normalize_user_hash(user_id)

    if not get_pinata_group_id("PNT_ENCRYPTED_CHAT_HISTORIES_GROUP_ID"):
        if not ensure_encrypted_chat_groups_initialized():
            dbg("Pinata not configured; skipping save_encrypted_chat_history_document")
            return old_file_id

    result_file_id = replace_json(
        json_data=document,
        form_data={
            "network": PNT_NETWORK,
            "group_id": get_pinata_group_id("PNT_ENCRYPTED_CHAT_HISTORIES_GROUP_ID"),
            "keyvalues": json.dumps(
                {
                    "type": "encrypted_chat_history_v2",
                    "user_id": user_id,
                }
            ),
            "name": PNT_ENCRYPTED_CHAT_HISTORY_FILE_NAME,
        },
        old_file_id=old_file_id,
    )
    _encrypted_chat_history_cache.invalidate(_scoped_cache_key("encrypted_chat_history", user_id))
    return result_file_id


def get_encrypted_chat_history_file(user_id: str, bypass_cache: bool = False):
    validate_user_id(user_id)
    user_id = _normalize_user_hash(user_id)

    cache_key = _scoped_cache_key("encrypted_chat_history", user_id)
    if not bypass_cache:
        cached = _encrypted_chat_history_cache.get(cache_key)
        if cached is not None:
            return cached if cached != "__NONE__" else None

    if not get_pinata_group_id("PNT_ENCRYPTED_CHAT_HISTORIES_GROUP_ID"):
        if not ensure_encrypted_chat_groups_initialized():
            return None

    res = pinata_httpx.get(
        f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
        params={
            "group": get_pinata_group_id("PNT_ENCRYPTED_CHAT_HISTORIES_GROUP_ID"),
            "keyvalues[type]": "encrypted_chat_history_v2",
            "keyvalues[user_id]": user_id,
            "order": "DESC",
        },
    )
    files, error = safe_pinata_response(res, f"get_encrypted_chat_history_file({user_id})")
    if error:
        return None
    if len(files) == 0:
        _encrypted_chat_history_cache.set(cache_key, "__NONE__")
        return None

    file = files[0]
    _encrypted_chat_history_cache.set(cache_key, file)
    return file


def get_encrypted_chat_history_document(user_id: str) -> tuple[EncryptedChatHistoryDocument | None, str | None]:
    file = get_encrypted_chat_history_file(user_id)
    if file is None:
        return None, None
    document = get_json_from_cid(file["cid"])
    if not isinstance(document, dict):
        return None, None
    return document, file.get("id")


class ArchiveInventoryError(ValueError):
    """A complete inventory of the indexed V2 ciphertext could not be read."""


def get_indexed_encrypted_chat_export(user_id: str) -> dict:
    """Collect immutable CID references, then check the live index again before returning."""
    def reference(file):
        if not isinstance(file, dict) or not all(
            isinstance(file.get(key), str) and file[key] for key in ("id", "cid")
        ):
            raise ArchiveInventoryError("An indexed archive object is unavailable.")
        return {"file_id": file["id"], "cid": file["cid"]}

    def history_reference():
        return reference(get_encrypted_chat_history_file(user_id, bypass_cache=True))

    def chat_reference(chat_id):
        return reference(get_encrypted_chat_file(user_id, chat_id, bypass_cache=True))

    history_ref = history_reference()
    history = get_json_from_cid(history_ref["cid"])
    try:
        validate_encrypted_chat_history_document(history)
    except ValueError as exc:
        raise ArchiveInventoryError("Invalid encrypted history.") from exc
    chat_ids = [item["id"] for item in history["items"]]
    if len(chat_ids) != len(set(chat_ids)):
        raise ArchiveInventoryError("Duplicate chat ID in encrypted history.")

    references = {chat_id: chat_reference(chat_id) for chat_id in chat_ids}
    chats = []
    for chat_id, ref in references.items():
        document = get_json_from_cid(ref["cid"])
        try:
            validate_encrypted_chat_document(document, expected_chat_id=chat_id)
        except ValueError as exc:
            raise ArchiveInventoryError("Invalid encrypted chat.") from exc
        chats.append({"chat_id": chat_id, **ref, "document": document})

    chat_changed = any(chat_reference(chat_id) != ref for chat_id, ref in references.items())
    if chat_changed or history_reference() != history_ref:
        raise ArchiveInventoryError("Archive changed during export.")
    return {
        "format": "pryv.indexed_encrypted_chat_export.v1",
        "user_id": user_id,
        "version": 1,
        "encrypted": True,
        "history": {**history_ref, "document": history},
        "chats": chats,
        "missing_chat_ids": [],
    }


def delete_encrypted_chat_history_document(user_id: str) -> None:
    validate_user_id(user_id)
    user_id = _normalize_user_hash(user_id)

    file = get_encrypted_chat_history_file(user_id, bypass_cache=True)
    if file is None:
        _encrypted_chat_history_cache.invalidate(_scoped_cache_key("encrypted_chat_history", user_id))
        return

    file_id = file.get("id")
    if isinstance(file_id, str) and file_id:
        pinata_httpx.delete(f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{file_id}")
    _encrypted_chat_history_cache.invalidate(_scoped_cache_key("encrypted_chat_history", user_id))


def delete_chat(user_id: str, chat_id: str, *, include_encrypted: bool = True):
    if (
        not isinstance(user_id, str)
        or not isinstance(chat_id, str)
        or len(user_id) < MIN_USER_ID_LENGTH
        or len(chat_id) < MIN_UUID_LENGTH
    ):
        raise ValueError("Invalid parameters.")

    if not get_pinata_group_id("PNT_CHATS_GROUP_ID"):
        if not ensure_pinata_groups_initialized():
            dbg("Pinata not configured; skipping delete_chat")
            _invalidate_chat_read_caches(user_id, chat_id)
            if include_encrypted:
                delete_encrypted_chat_document(user_id, chat_id)
            return

    # Get all files associated with chat
    get_res = pinata_httpx.get(
        f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
        params={
            "group": get_pinata_group_id("PNT_CHATS_GROUP_ID"),
            "keyvalues[chat_id]": chat_id,
            "keyvalues[user_id]": user_id,
            "order": "DESC",
        },
    )
    
    # Use safe response parsing
    files, error = safe_pinata_response(get_res, f"delete_chat({user_id}, {chat_id})")
    if error:
        dbg(f"❌ delete_chat error: {error}")
        _invalidate_chat_read_caches(user_id, chat_id)
        return

    dbg(f"Found {len(files)} chat message files for deletion.")

    # Delete all files associated with chat
    for file in files:
        file_id = file["id"]
        res = pinata_httpx.delete(f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{file_id}")
        dbg("File deletion", res.status_code)

    _invalidate_chat_read_caches(user_id, chat_id)
    if include_encrypted:
        delete_encrypted_chat_document(user_id, chat_id)


def delete_all_chats(user_id: str, *, include_encrypted: bool = True) -> int:
    """Delete all chat files for a user and return number of deleted files."""
    if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
        raise ValueError("Invalid parameters.")

    if not get_pinata_group_id("PNT_CHATS_GROUP_ID"):
        if not ensure_pinata_groups_initialized():
            dbg("Pinata not configured; skipping delete_all_chats")
            _chat_file_cache.invalidate_prefix(f"chat_file:{user_id}:")
            _chat_payload_cache.invalidate_prefix(f"chat_payload:{user_id}:")
            if include_encrypted and (
                get_pinata_group_id("PNT_ENCRYPTED_CHATS_GROUP_ID")
                or ensure_encrypted_chat_groups_initialized()
            ):
                _encrypted_chat_file_cache.invalidate_prefix(f"encrypted_chat_file:{user_id}:")
                _encrypted_chat_payload_cache.invalidate_prefix(f"encrypted_chat_payload:{user_id}:")
            return 0

    get_res = pinata_httpx.get(
        f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
        params={
            "group": get_pinata_group_id("PNT_CHATS_GROUP_ID"),
            "keyvalues[user_id]": user_id,
            "limit": 999,
            "order": "DESC",
        },
    )
    files, error = safe_pinata_response(get_res, f"delete_all_chats({user_id})")
    if error:
        dbg(f"❌ delete_all_chats error: {error}")
        _chat_file_cache.invalidate_prefix(f"chat_file:{user_id}:")
        _chat_payload_cache.invalidate_prefix(f"chat_payload:{user_id}:")
        return 0

    deleted_file_count = 0
    deleted_chat_ids: set[str] = set()
    touched_chat_ids: set[str] = set()
    dbg(f"Found {len(files)} chat files for user-wide deletion.")

    for file in files:
        file_id = file.get("id")
        if not isinstance(file_id, str) or not file_id:
            continue
        res = pinata_httpx.delete(f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{file_id}")
        dbg("File deletion", res.status_code)
        if res.status_code in (200, 204):
            deleted_file_count += 1

        kv = file.get("keyvalues") or {}
        if isinstance(kv, dict):
            chat_id = kv.get("chat_id")
            if isinstance(chat_id, str) and len(chat_id) >= MIN_UUID_LENGTH:
                touched_chat_ids.add(chat_id)
                if res.status_code in (200, 204):
                    deleted_chat_ids.add(chat_id)

    for chat_id in touched_chat_ids:
        _invalidate_chat_read_caches(user_id, chat_id)
    _chat_file_cache.invalidate_prefix(f"chat_file:{user_id}:")
    _chat_payload_cache.invalidate_prefix(f"chat_payload:{user_id}:")
    if deleted_chat_ids:
        deleted_count = len(deleted_chat_ids)
    else:
        deleted_count = deleted_file_count

    encrypted_deleted = 0
    if include_encrypted and (
        get_pinata_group_id("PNT_ENCRYPTED_CHATS_GROUP_ID") or ensure_encrypted_chat_groups_initialized()
    ):
        get_res = pinata_httpx.get(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
            params={
                "group": get_pinata_group_id("PNT_ENCRYPTED_CHATS_GROUP_ID"),
                "keyvalues[user_id]": user_id,
                "limit": 999,
                "order": "DESC",
            },
        )
        files, error = safe_pinata_response(get_res, f"delete_all_encrypted_chats({user_id})")
        if not error:
            touched_ids: set[str] = set()
            deleted_ids: set[str] = set()
            for file in files:
                file_id = file.get("id")
                if not isinstance(file_id, str) or not file_id:
                    continue
                res = pinata_httpx.delete(f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{file_id}")
                kv = file.get("keyvalues") or {}
                chat_id = kv.get("chat_id") if isinstance(kv, dict) else None
                if isinstance(chat_id, str) and len(chat_id) >= MIN_UUID_LENGTH:
                    touched_ids.add(chat_id)
                    if res.status_code in (200, 204):
                        deleted_ids.add(chat_id)
                if res.status_code in (200, 204):
                    encrypted_deleted += 1
            for chat_id in touched_ids:
                _invalidate_encrypted_chat_read_caches(user_id, chat_id)
            _encrypted_chat_file_cache.invalidate_prefix(f"encrypted_chat_file:{user_id}:")
            _encrypted_chat_payload_cache.invalidate_prefix(f"encrypted_chat_payload:{user_id}:")
            if deleted_ids:
                deleted_count += len(deleted_ids)

    return deleted_count if deleted_count > 0 else encrypted_deleted


def _coerce_int(value: Any, default: int) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return int(value)
    return default


def _normalize_chat_history_item(item: Any, *, default_time: int) -> dict | None:
    if not isinstance(item, dict):
        return None

    chat_id = item.get("id")
    if not isinstance(chat_id, str) or len(chat_id) < MIN_UUID_LENGTH:
        return None

    title = item.get("title")
    if not isinstance(title, str):
        title = ""

    created_at = _coerce_int(item.get("created_at"), default_time)
    updated_at = _coerce_int(item.get("updated_at"), created_at)

    is_pinned = bool(item.get("is_pinned", False))
    pinned_at: int | None = None
    if is_pinned:
        pinned_at = _coerce_int(item.get("pinned_at"), updated_at)

    return {
        "id": chat_id,
        "title": title,
        "created_at": created_at,
        "updated_at": updated_at,
        "is_pinned": is_pinned,
        "pinned_at": pinned_at,
        "parent_chat_id": item.get("parent_chat_id")
        if isinstance(item.get("parent_chat_id"), str) and len(item.get("parent_chat_id")) >= MIN_UUID_LENGTH
        else None,
        "branched_from_message_id": item.get("branched_from_message_id")
        if isinstance(item.get("branched_from_message_id"), str)
        and len(item.get("branched_from_message_id")) >= MIN_UUID_LENGTH
        else None,
    }


def _normalize_chat_history(chat_history: Any) -> ChatHistory:
    default_time = now()
    if not isinstance(chat_history, list):
        return []

    normalized: ChatHistory = []
    for item in chat_history:
        normalized_item = _normalize_chat_history_item(item, default_time=default_time)
        if isinstance(normalized_item, dict):
            normalized.append(normalized_item)
    return normalized


def _sort_chat_history(chat_history: ChatHistory) -> ChatHistory:
    def _sort_key(item: dict):
        is_pinned = bool(item.get("is_pinned", False))
        pinned_at = _coerce_int(item.get("pinned_at"), 0) if is_pinned else 0
        updated_at = _coerce_int(item.get("updated_at"), 0)
        created_at = _coerce_int(item.get("created_at"), 0)
        return (
            0 if is_pinned else 1,
            -pinned_at,
            -updated_at,
            -created_at,
        )

    return sorted(chat_history, key=_sort_key)


def update_chat_history(
    user_id: str,
    chat_id: str,
    clean_context: str = None,
    pii_parameters: dict[str, str] = None,
    parent_chat_id: str | None = None,
    branched_from_message_id: str | None = None,
):
    if (
        not isinstance(user_id, str)
        or not isinstance(chat_id, str)
        or not isinstance(clean_context, str)
        or len(user_id) < MIN_USER_ID_LENGTH
        or len(chat_id) < MIN_UUID_LENGTH
        or not clean_context
    ):
        raise ValueError("Invalid parameters.")

    if not get_pinata_group_id("PNT_CHAT_HISTORIES_GROUP_ID"):
        if not ensure_chat_history_groups_initialized():
            dbg("Pinata not configured; skipping update_chat_history")
            return

    dbg(f"📝 update_chat_history: Updating history for user_id={user_id}, chat_id={chat_id}")

    current_time = now()
    lineage_fields = {}
    if isinstance(parent_chat_id, str) and len(parent_chat_id) >= MIN_UUID_LENGTH:
        lineage_fields["parent_chat_id"] = parent_chat_id
    if (
        isinstance(branched_from_message_id, str)
        and len(branched_from_message_id) >= MIN_UUID_LENGTH
    ):
        lineage_fields["branched_from_message_id"] = branched_from_message_id

    form_data = {
        "network": PNT_NETWORK,
        "group_id": get_pinata_group_id("PNT_CHAT_HISTORIES_GROUP_ID"),
        "keyvalues": json.dumps({"user_id": user_id}),
        "name": PNT_CHAT_HISTORY_FILE_NAME,
    }

    with _chat_history_write_locks[user_id]:
        # Get existing history
        file = get_chat_history_file(user_id, bypass_cache=True)

        if file is None:
            # Create a new chat history
            chat_history_item = {
                "id": chat_id,
                "title": generate_title(clean_context, pii_parameters),
                "created_at": current_time,
                "updated_at": current_time,
                "is_pinned": False,
                "pinned_at": None,
                **lineage_fields,
            }

            save_res = save_json(
                [chat_history_item],
                form_data=form_data,
            )
            _chat_history_cache.invalidate(_scoped_cache_key("chat_history", user_id))
            dbg(
                "✨ update_chat_history: Created new chat history for "
                f"user_id={user_id} with 1 chat, status={save_res.status_code}"
            )
            return

        # Get complete chat history from existing file
        chat_history: ChatHistory = _normalize_chat_history(get_json_from_cid(file["cid"]))
        existing_count = len(chat_history)

        # Look if entry already exists
        chat_history_item = next(
            (item for item in chat_history if item["id"] == chat_id), None
        )

        if chat_history_item:
            chat_history_item["updated_at"] = current_time
            for key, value in lineage_fields.items():
                chat_history_item[key] = value
            action = "updated"
        else:
            chat_history_item = {
                "id": chat_id,
                "title": generate_title(clean_context, pii_parameters),
                "created_at": current_time,
                "updated_at": current_time,
                "is_pinned": False,
                "pinned_at": None,
                **lineage_fields,
            }
            chat_history.append(chat_history_item)
            action = "added"

        replace_json(
            _sort_chat_history(chat_history),
            form_data=form_data,
            old_file_id=file["id"],
        )
        # Invalidate chat history cache after update
        _chat_history_cache.invalidate(_scoped_cache_key("chat_history", user_id))
        if action == "updated":
            dbg(
                "🔄 update_chat_history: Updated existing chat in history for "
                f"user_id={user_id}, total chats={existing_count}"
            )
        else:
            dbg(
                "➕ update_chat_history: Added new chat to history for "
                f"user_id={user_id}, total chats now={existing_count + 1}"
            )


def set_chat_history_pin_state(user_id: str, chat_id: str, *, is_pinned: bool):
    validate_user_id(user_id)
    validate_chat_id(chat_id)

    if not isinstance(is_pinned, bool):
        raise ValueError("is_pinned must be a boolean.")

    if not get_pinata_group_id("PNT_CHAT_HISTORIES_GROUP_ID"):
        if not ensure_chat_history_groups_initialized():
            dbg("Pinata not configured; skipping set_chat_history_pin_state")
            raise ChatHistoryNotFoundError("Chat history not found.")

    form_data = {
        "network": PNT_NETWORK,
        "group_id": get_pinata_group_id("PNT_CHAT_HISTORIES_GROUP_ID"),
        "keyvalues": json.dumps({"user_id": user_id}),
        "name": PNT_CHAT_HISTORY_FILE_NAME,
    }

    with _chat_history_write_locks[user_id]:
        file = get_chat_history_file(user_id, bypass_cache=True)
        if file is None:
            raise ChatHistoryNotFoundError("Chat history not found.")

        chat_history: ChatHistory = _normalize_chat_history(get_json_from_cid(file["cid"]))
        chat_history_item = next((item for item in chat_history if item["id"] == chat_id), None)
        if chat_history_item is None:
            raise ChatHistoryItemNotFoundError("Chat not found in history.")

        pinned_count = sum(1 for item in chat_history if item.get("is_pinned"))
        current_time = now()

        if is_pinned and not chat_history_item.get("is_pinned"):
            if pinned_count >= MAX_PINNED_CHATS:
                raise MaxPinnedChatsReachedError(
                    f"You can pin at most {MAX_PINNED_CHATS} chats."
                )
            chat_history_item["is_pinned"] = True
            chat_history_item["pinned_at"] = current_time
        elif (not is_pinned) and (
            chat_history_item.get("is_pinned") or chat_history_item.get("pinned_at") is not None
        ):
            chat_history_item["is_pinned"] = False
            chat_history_item["pinned_at"] = None

        sorted_history = _sort_chat_history(chat_history)
        replace_json(
            sorted_history,
            form_data=form_data,
            old_file_id=file["id"],
        )
        _chat_history_cache.invalidate(_scoped_cache_key("chat_history", user_id))

        pinned_count_after = sum(1 for item in sorted_history if item.get("is_pinned"))
        return {
            "chat_id": chat_id,
            "is_pinned": bool(chat_history_item.get("is_pinned")),
            "pinned_at": chat_history_item.get("pinned_at"),
            "pinned_count": pinned_count_after,
            "max_pinned_chats": MAX_PINNED_CHATS,
        }


def get_chat_history(user_id: str):
    validate_user_id(user_id)
    
    dbg(f"📚 get_chat_history: Looking up history for user_id={user_id}")

    file = get_chat_history_file(user_id)

    if file is None:
        dbg(f"📚 get_chat_history: No chat history file found for user_id={user_id}, returning empty.")
        return []

    chat_history: ChatHistory = _sort_chat_history(
        _normalize_chat_history(get_json_from_cid(file["cid"]))
    )
    chat_count = len(chat_history)
    dbg(f"📚 get_chat_history: Found {chat_count} chats for user_id={user_id}")

    return chat_history


def get_chat_history_file(user_id: str, bypass_cache: bool = False):
    validate_user_id(user_id)
    
    # Check cache first
    cache_key = _scoped_cache_key("chat_history", user_id)
    if not bypass_cache:
        cached = _chat_history_cache.get(cache_key)
        if cached is not None:
            dbg(f"📁 get_chat_history_file: Cache hit for user_id={user_id}")
            return cached if cached != "__NONE__" else None
    
    dbg(f"📁 get_chat_history_file: Querying IPFS for user_id={user_id}")

    if not get_pinata_group_id("PNT_CHAT_HISTORIES_GROUP_ID"):
        if not ensure_chat_history_groups_initialized():
            dbg("Pinata not configured; returning no chat history file from get_chat_history_file")
            return None

    try:
        res = pinata_httpx.get(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
            params={
                "group": get_pinata_group_id("PNT_CHAT_HISTORIES_GROUP_ID"),
                "keyvalues[user_id]": user_id,
                "order": "DESC",
            },
        )
    except Exception as e:
        dbg(f"❌ get_chat_history_file transport error for user_id={user_id}: {e}")
        return None

    # Use safe response parsing
    files, error = safe_pinata_response(res, f"get_chat_history_file({user_id})")
    if error:
        dbg(f"❌ get_chat_history_file error for user_id={user_id}: {error}")
        return None
    
    dbg(f"📁 get_chat_history_file: Found {len(files)} files for user_id={user_id}")

    if len(files) == 0:
        legacy_group_file = _get_chat_history_file_from_legacy_chat_group(user_id)
        if legacy_group_file is None:
            _chat_history_cache.set(cache_key, "__NONE__")
            return None
        _chat_history_cache.set(cache_key, legacy_group_file)
        return legacy_group_file

    if len(files) > 1:
        dbg(
            f"⚠️ There should not be more than one file for chat history, found {len(files)} for user_id={user_id}"
        )

    file = next(
        (
            candidate
            for candidate in files
            if isinstance(candidate, dict) and candidate.get("name") == PNT_CHAT_HISTORY_FILE_NAME
        ),
        files[0],
    )
    _chat_history_cache.set(cache_key, file)
    return file


def _get_chat_history_file_from_legacy_chat_group(user_id: str):
    if not get_pinata_group_id("PNT_CHATS_GROUP_ID"):
        if not ensure_chat_groups_initialized():
            return None

    try:
        res = pinata_httpx.get(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
            params={
                "group": get_pinata_group_id("PNT_CHATS_GROUP_ID"),
                "keyvalues[user_id]": user_id,
                "limit": 999,
                "order": "DESC",
            },
        )
    except Exception as e:
        dbg(f"❌ legacy chat group history lookup transport error for user_id={user_id}: {e}")
        return None

    files, error = safe_pinata_response(res, f"legacy_chat_group_history({user_id})")
    if error or not files:
        return None

    history_file = next(
        (
            candidate
            for candidate in files
            if isinstance(candidate, dict) and candidate.get("name") == PNT_CHAT_HISTORY_FILE_NAME
        ),
        None,
    )
    if history_file is not None:
        dbg(f"📚 get_chat_history_file: Recovered legacy-group history file for user_id={user_id}")
    return history_file


def remove_from_chat_history(user_id: str, chat_id: str):
    """Removes a chat ID from user's chat history."""
    if (
        not isinstance(user_id, str)
        or not isinstance(chat_id, str)
        or len(user_id) < MIN_USER_ID_LENGTH
        or len(chat_id) < MIN_UUID_LENGTH
    ):
        raise ValueError("Invalid parameters.")

    with _chat_history_write_locks[user_id]:
        file = get_chat_history_file(user_id, bypass_cache=True)
        if file is None:
            return

        chat_history: ChatHistory = _normalize_chat_history(get_json_from_cid(file["cid"]))
        filtered_history = [item for item in chat_history if item["id"] != chat_id]

        replace_json(
            _sort_chat_history(filtered_history),
            form_data={
                "network": PNT_NETWORK,
                "group_id": get_pinata_group_id("PNT_CHAT_HISTORIES_GROUP_ID"),
                "keyvalues": json.dumps({"user_id": user_id}),
                "name": PNT_CHAT_HISTORY_FILE_NAME,
            },
            old_file_id=file["id"],
        )

        # Invalidate chat history cache after removal
        _chat_history_cache.invalidate(_scoped_cache_key("chat_history", user_id))


def delete_chat_history(user_id: str, *, include_encrypted: bool = True):
    """Delete all chats for a user and remove the chat history file."""
    if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
        raise ValueError("Invalid parameters.")

    deleted_chat_files = delete_all_chats(user_id, include_encrypted=include_encrypted)
    file = get_chat_history_file(user_id, bypass_cache=True)

    if file is None:
        _chat_history_cache.invalidate(_scoped_cache_key("chat_history", user_id))
        if include_encrypted:
            delete_encrypted_chat_history_document(user_id)
        return deleted_chat_files

    # Delete the chat history file
    delete_res = pinata_httpx.delete(
        f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{file['id']}"
    )
    dbg("Delete chat history", delete_res.status_code)
    
    # Invalidate chat history cache after deletion
    _chat_history_cache.invalidate(_scoped_cache_key("chat_history", user_id))
    if include_encrypted:
        delete_encrypted_chat_history_document(user_id)
    return deleted_chat_files


# ============================================================================
# region Stripe
# ============================================================================


def find_user_id_by_subscription_id(subscription_id: str) -> Optional[str]:
    """Try to locate the userId for a given Stripe subscription by scanning the subscription files group.
    This is a fallback in case a webhook lacks metadata.user_id.
    """
    try:
        res = pinata_httpx.get(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
            params={
                "limit": 999,
                "group": get_pinata_group_id("PNT_USER_SUBSCRIPTIONS_GROUP_ID"),
                "order": "DESC",
            },
        )
        files = res.json().get("data", {}).get("files", [])
    except Exception:
        files = []

    for file in files:
        try:
            cid = file.get("cid")
            if not cid:
                continue
            data = get_json_from_cid(cid)
            if isinstance(data, dict) and data.get("subscription_id") == subscription_id:
                # user_id is stored in keyvalues on the file
                kv = file.get("keyvalues") or {}
                uid = kv.get("user_id")
                if uid and isinstance(uid, str) and len(uid) >= MIN_USER_ID_LENGTH:
                    return uid
        except Exception:
            continue
    return None


def find_user_id_by_original_transaction_id(original_transaction_id: str) -> Optional[str]:
    """Locate the userId for an Apple subscription by original_transaction_id via metadata query."""
    if not isinstance(original_transaction_id, str) or not original_transaction_id.strip():
        return None
    normalized_tx_id = original_transaction_id.strip()
    try:
        res = pinata_httpx.get(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
            params={
                "limit": 10,
                "group": get_pinata_group_id("PNT_USER_SUBSCRIPTIONS_GROUP_ID"),
                "keyvalues[original_transaction_id]": normalized_tx_id,
                "order": "DESC",
            },
        )
        files = res.json().get("data", {}).get("files", [])
    except Exception:
        files = []

    for file in files:
        try:
            kv = file.get("keyvalues") or {}
            uid = kv.get("user_id")
            cid = file.get("cid")
            if cid:
                data = get_json_from_cid(cid)
                if isinstance(data, dict) and data.get("original_transaction_id") != normalized_tx_id:
                    continue
            if uid and isinstance(uid, str) and len(uid) >= MIN_USER_ID_LENGTH:
                return uid
        except Exception:
            continue
    return None


def find_user_id_by_app_account_token(app_account_token: str) -> Optional[str]:
    """Try to locate the userId for an Apple subscription by app_account_token.
    Used by ASSN webhooks to map notifications back to users.
    """
    if not isinstance(app_account_token, str) or len(app_account_token) < MIN_UUID_LENGTH:
        return None

    try:
        res = pinata_httpx.get(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
            params={
                "limit": 1,
                "group": get_pinata_group_id("PNT_USERS"),
                "keyvalues[apple_app_account_token]": app_account_token,
                "order": "DESC",
            },
        )
        files = res.json().get("data", {}).get("files", [])
    except Exception:
        files = []

    for file in files:
        try:
            kv = file.get("keyvalues") or {}
            uid = kv.get("user_id")
            if uid and isinstance(uid, str) and len(uid) >= MIN_USER_ID_LENGTH:
                return uid
        except Exception:
            continue

    try:
        res = pinata_httpx.get(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
            params={
                "limit": 999,
                "group": get_pinata_group_id("PNT_USER_SUBSCRIPTIONS_GROUP_ID"),
                "order": "DESC",
            },
        )
        files = res.json().get("data", {}).get("files", [])
    except Exception:
        files = []

    for file in files:
        try:
            cid = file.get("cid")
            if not cid:
                continue
            data = get_json_from_cid(cid)
            if isinstance(data, dict):
                apple_data = data.get("apple") or {}
                if apple_data.get("app_account_token") == app_account_token:
                    kv = file.get("keyvalues") or {}
                    uid = kv.get("user_id")
                    if uid and isinstance(uid, str) and len(uid) >= MIN_USER_ID_LENGTH:
                        return uid
        except Exception:
            continue
    return None


def _apple_iap_event_keyvalues(event: dict) -> dict[str, str]:
    keyvalues: dict[str, str] = {}
    for key in (
        "notification_uuid",
        "original_transaction_id",
        "transaction_id",
        "notification_type",
        "processing_state",
        "event_source",
        "user_id",
        "app_account_token",
    ):
        value = event.get(key)
        if isinstance(value, str) and value:
            keyvalues[key] = value
    return keyvalues


def _list_apple_iap_event_files() -> list[dict]:
    if not get_pinata_group_id("PNT_APPLE_IAP_EVENTS_GROUP_ID"):
        if not ensure_pinata_groups_initialized():
            return []
    try:
        res = pinata_httpx.get(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
            params={
                "limit": 999,
                "group": get_pinata_group_id("PNT_APPLE_IAP_EVENTS_GROUP_ID"),
                "order": "DESC",
            },
        )
        files = res.json().get("data", {}).get("files", [])
        if isinstance(files, list):
            return files
    except Exception:
        pass
    return []


def find_apple_iap_event_by_notification_uuid(notification_uuid: str) -> Optional[dict]:
    if not isinstance(notification_uuid, str) or not notification_uuid:
        return None
    for file in _list_apple_iap_event_files():
        try:
            kv = file.get("keyvalues") or {}
            if kv.get("notification_uuid") != notification_uuid:
                continue
            cid = file.get("cid")
            if not cid:
                continue
            data = get_json_from_cid(cid)
            if isinstance(data, dict):
                data["_file_id"] = file.get("id")
                data["_cid"] = cid
                return data
        except Exception:
            continue
    return None


def save_apple_iap_event(event: dict) -> dict:
    if not isinstance(event, dict):
        raise ValueError("Apple IAP event payload must be a dict")
    if not get_pinata_group_id("PNT_APPLE_IAP_EVENTS_GROUP_ID"):
        if not ensure_pinata_groups_initialized():
            raise ValueError("Pinata not configured for Apple IAP events")

    event_record = dict(event)
    now_ms = now()
    event_record.setdefault("created_at", now_ms)
    event_record["updated_at"] = now_ms

    existing = None
    notification_uuid = event_record.get("notification_uuid")
    if isinstance(notification_uuid, str) and notification_uuid:
        existing = find_apple_iap_event_by_notification_uuid(notification_uuid)
        if existing:
            existing_file_id = existing.get("_file_id")
            merged = dict(existing)
            merged.pop("_file_id", None)
            merged.pop("_cid", None)
            merged.update(event_record)
            event_record = merged
            result = replace_json(
                event_record,
                form_data={
                    "network": PNT_NETWORK,
                    "group_id": get_pinata_group_id("PNT_APPLE_IAP_EVENTS_GROUP_ID"),
                    "keyvalues": json.dumps(_apple_iap_event_keyvalues(event_record)),
                    "name": PNT_APPLE_IAP_EVENT_FILE_NAME,
                },
                old_file_id=existing_file_id,
            )
            event_record["_file_id"] = result
            return event_record

    response = save_json(
        event_record,
        form_data={
            "network": PNT_NETWORK,
            "group_id": get_pinata_group_id("PNT_APPLE_IAP_EVENTS_GROUP_ID"),
            "keyvalues": json.dumps(_apple_iap_event_keyvalues(event_record)),
            "name": PNT_APPLE_IAP_EVENT_FILE_NAME,
        },
    )
    try:
        event_record["_file_id"] = response.json()["data"]["id"]
    except Exception:
        pass
    return event_record


def mark_apple_iap_event_processing_state(
    event: dict,
    *,
    processing_state: str,
    user_id: str | None = None,
    error: str | None = None,
) -> dict:
    updated = dict(event or {})
    updated.pop("_cid", None)
    updated["processing_state"] = processing_state
    updated["updated_at"] = now()
    if user_id:
        updated["user_id"] = user_id
    if processing_state == "processed":
        updated["processed_at"] = now()
        updated.pop("last_error", None)
    elif error:
        updated["last_error"] = error
    return save_apple_iap_event(updated)


def get_pending_apple_iap_events(
    *,
    original_transaction_id: str | None = None,
    app_account_token: str | None = None,
) -> list[dict]:
    pending_states = {"unresolved", "pending_reconcile", "pending_user_resolution"}
    matched: list[dict] = []
    for file in _list_apple_iap_event_files():
        try:
            cid = file.get("cid")
            if not cid:
                continue
            data = get_json_from_cid(cid)
            if not isinstance(data, dict):
                continue
            state = str(data.get("processing_state") or "").lower()
            if state not in pending_states:
                continue
            if original_transaction_id and data.get("original_transaction_id") == original_transaction_id:
                data["_file_id"] = file.get("id")
                matched.append(data)
                continue
            if app_account_token and data.get("app_account_token") == app_account_token:
                data["_file_id"] = file.get("id")
                matched.append(data)
        except Exception:
            continue
    matched.sort(key=lambda item: int(item.get("created_at") or 0))
    return matched


def save_user_subscription(
    user_id: str,
    subscription_id: str,
    status: str,
    webhook_data: dict | None = None,
    provider: str = "stripe",
    original_transaction_id: str | None = None,
    tier: str | None = None,
    plan_id: str | None = None,
):
    """Save/update user subscription mapping on IPFS with per-user locking and idempotency.
    
    Supports both Stripe and Apple subscriptions:
    - provider: "stripe" (default) or "apple"
    - original_transaction_id: Apple's stable subscription identifier
    - tier: Subscription tier (basic/pro) - used when plan_id lookup isn't available
    - plan_id: Product/price ID from the payment provider
    """
    if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
        raise ValueError("Invalid user_id")

    # Normalize wallet addresses to the stored user hash to avoid double-salting
    user_id = _normalize_user_hash(user_id)

    # Validate subscription_id based on provider
    if provider == "stripe":
        if not isinstance(subscription_id, str) or not subscription_id.startswith("sub_"):
            raise ValueError("Invalid subscription_id for Stripe")
    elif provider == "apple":
        if not isinstance(subscription_id, str) or len(subscription_id) < 1:
            raise ValueError("Invalid subscription_id for Apple")
    else:
        raise ValueError(f"Invalid provider: {provider}")

    now_ms = now()

    # Build idempotency key from webhook_data details or minimal tuple
    event_id = None
    current_period_end = None
    try:
        if isinstance(webhook_data, dict):
            # Prefer true Stripe event id if provided by webhook handler.
            # For backfill calls (direct subscription object), don't set event_id so the write isn't deduped.
            # Detect backfill: subscription objects have id like 'sub_...' while webhook events have 'evt_...'.
            raw_id = webhook_data.get("event_id") or webhook_data.get("id") or webhook_data.get("eventId")
            if isinstance(raw_id, str) and raw_id.startswith("evt_"):
                event_id = raw_id
            else:
                event_id = None  # allow backfill writes to proceed
            cpe = webhook_data.get("current_period_end")
            # Convert to ms for the key so it de-dupes correctly against stored ms.
            current_period_end = _coerce_epoch_ms(cpe)
    except Exception:
        pass
    idem_key = _make_event_key(subscription_id, status, current_period_end, event_id)

    # Take lock, then dedupe to ensure first write is not skipped
    lock = _subscription_write_locks[user_id]
    with lock:
        if _recent_event_seen(user_id, idem_key, now_ms):
            dbg_stripe(f"⏭️ Skipping duplicate (inside lock) for {user_id}: {idem_key}")
            return get_user_subscription(user_id) or {
                "subscription_id": subscription_id,
                "status": status,
            }

        # Load existing subscription record first (so we can merge instead of dropping fields)
        existing_file = get_user_subscription_file(user_id)
        existing_data = (
            get_json_from_cid(existing_file["cid"]) if existing_file else None
        )

        if provider == "apple" and isinstance(existing_data, dict):
            existing_provider = existing_data.get("provider") or "stripe"
            existing_environment = _apple_subscription_environment(existing_data)
            incoming_environment = _normalize_apple_environment_name(
                webhook_data.get("environment") if isinstance(webhook_data, dict) else None
            )
            if (
                existing_provider == "apple"
                and existing_environment
                and incoming_environment
                and existing_environment != incoming_environment
            ):
                existing_has_entitlement = _subscription_status_has_entitlement(
                    "apple",
                    existing_data.get("status"),
                )
                incoming_has_entitlement = _subscription_status_has_entitlement(
                    "apple",
                    status,
                )
                if existing_has_entitlement and (
                    not incoming_has_entitlement
                    or (existing_environment == "Production" and incoming_environment == "Sandbox")
                ):
                    runtime_log(
                        "subscription.save.apple_environment_skip",
                        {
                            "uid_ref": compact_id(user_id),
                            "existing_environment": existing_environment,
                            "incoming_environment": incoming_environment,
                            "existing_status": existing_data.get("status"),
                            "incoming_status": status,
                            "existing_sub_ref": compact_id(existing_data.get("subscription_id"), 10, 4),
                            "incoming_sub_ref": compact_id(subscription_id, 10, 4),
                        },
                        level="WARNING",
                    )
                    return existing_data

            if existing_provider == "apple":
                existing_has_entitlement = _subscription_status_has_entitlement(
                    "apple",
                    existing_data.get("status"),
                )
                incoming_has_entitlement = _subscription_status_has_entitlement(
                    "apple",
                    status,
                )
                existing_period_end = _subscription_record_period_end(existing_data)
                incoming_period_end = _subscription_record_period_end(
                    webhook_data if isinstance(webhook_data, dict) else None
                )
                if existing_has_entitlement and not incoming_has_entitlement and (
                    incoming_period_end is None
                    or existing_period_end is None
                    or incoming_period_end <= existing_period_end
                ):
                    runtime_log(
                        "subscription.save.apple_stale_inactive_skip",
                        {
                            "uid_ref": compact_id(user_id),
                            "existing_environment": existing_environment,
                            "incoming_environment": incoming_environment,
                            "existing_status": existing_data.get("status"),
                            "incoming_status": status,
                            "existing_period_end": existing_period_end,
                            "incoming_period_end": incoming_period_end,
                            "existing_sub_ref": compact_id(existing_data.get("subscription_id"), 10, 4),
                            "incoming_sub_ref": compact_id(subscription_id, 10, 4),
                        },
                        level="WARNING",
                    )
                    return existing_data

        # Start from previous data to avoid zeroing-out fields when webhook omits them
        subscription_record = dict(existing_data or {})
        subscription_record.update(
            {
                "subscription_id": subscription_id,
                "status": status,
                "updated_at": now_ms,
                "provider": provider,
            }
        )
        
        # Add Apple-specific fields
        if provider == "apple":
            subscription_record["latest_transaction_id"] = subscription_id
            if original_transaction_id:
                subscription_record["original_transaction_id"] = original_transaction_id
            if tier:
                subscription_record["tier"] = tier
            if plan_id:
                subscription_record["plan_id"] = plan_id

        user_hash = _normalize_user_hash(user_id)
        (user, old_user_file_id) = get_user(user_hash)

        # Add webhook data if provided
        if webhook_data:
            # For Stripe, extract plan_id from nested structure
            # For Apple, plan_id is passed directly as parameter
            extracted_plan_id = None
            if provider == "stripe":
                extracted_plan_id = (
                    webhook_data.get("items", {})
                    .get("data", [{}])[0]
                    .get("price", {})
                    .get("id")
                    if webhook_data.get("items", {}).get("data")
                    else None
                )
            elif provider == "apple":
                # For Apple, use the plan_id passed as parameter
                extracted_plan_id = plan_id

            # Prefer top-level period fields from provider payloads.
            has_cps = "current_period_start" in webhook_data
            has_cpe = "current_period_end" in webhook_data
            current_period_start: int | None = webhook_data.get("current_period_start")
            current_period_end: int | None = webhook_data.get("current_period_end")

            # Cancellation / pending flags (seconds where applicable)
            has_cap = "cancel_at_period_end" in webhook_data
            cancel_at_period_end: bool = bool(webhook_data.get("cancel_at_period_end"))
            has_ca = "cancel_at" in webhook_data
            cancel_at: int | None = webhook_data.get("cancel_at")
            has_canceled = "canceled_at" in webhook_data
            canceled_at: int | None = webhook_data.get("canceled_at")
            has_pause = "pause_collection" in webhook_data
            pause_collection = webhook_data.get("pause_collection")
            has_pending = "pending_update" in webhook_data
            pending_update = webhook_data.get("pending_update")

            # Customer id (useful for portal and reconciliation)
            customer_id = webhook_data.get("customer")
            
            # Wallet address for token minting (stored for renewal webhooks)
            wallet_address = webhook_data.get("wallet_address")

            # Transform times to milliseconds (only if present)
            if has_cps:
                current_period_start = _coerce_epoch_ms(current_period_start)
            if has_cpe:
                current_period_end = _coerce_epoch_ms(current_period_end)
            if has_ca:
                cancel_at = _coerce_epoch_ms(cancel_at)
            if has_canceled:
                canceled_at = _coerce_epoch_ms(canceled_at)

            dbg("current_period_start", current_period_start if has_cps else "<unchanged>")
            dbg("current_period_end", current_period_end if has_cpe else "<unchanged>")

            # Determine current tier from plan_id, and detect plan changes
            # For Stripe, look up plan by ID; for Apple, use the tier passed as parameter
            current_plan = get_plan_by_id(extracted_plan_id) if extracted_plan_id else None
            current_tier = None
            if current_plan:
                current_tier = current_plan["tier"]
            elif provider == "apple" and tier:
                # For Apple subscriptions, use the tier passed directly
                current_tier = tier
            
            previous_plan_id = (existing_data or {}).get("plan_id")
            previous_plan = get_plan_by_id(previous_plan_id) if previous_plan_id else None
            previous_tier = (existing_data or {}).get("tier")

            if current_tier:
                # Always include current tier for UI convenience
                subscription_record["tier"] = current_tier

            # Detect plan change (upgrade/downgrade) and record metadata
            if extracted_plan_id and previous_plan_id and extracted_plan_id != previous_plan_id:
                tier_rank = {"free": 0, "basic": 1, "pro": 2}
                prev_tier = (previous_plan or {}).get("tier") or previous_tier
                curr_tier = current_tier
                change_type = None
                if prev_tier and curr_tier:
                    if tier_rank.get(curr_tier, -1) > tier_rank.get(prev_tier, -1):
                        change_type = "upgrade"
                    elif tier_rank.get(curr_tier, -1) < tier_rank.get(prev_tier, -1):
                        change_type = "downgrade"

                # Use the Stripe event timestamp if provided, convert to ms
                event_created = webhook_data.get("event_created")
                plan_changed_at_ms = None
                if event_created is not None:
                    plan_changed_at_ms = _coerce_epoch_ms(event_created)
                else:
                    plan_changed_at_ms = now_ms

                subscription_record.update(
                    {
                        "previous_plan_id": previous_plan_id,
                        "previous_tier": prev_tier,
                        "plan_change": change_type,
                        "plan_changed_at": plan_changed_at_ms,
                    }
                )

            # Merge fields, only overwriting when webhook provided the value
            if extracted_plan_id:
                subscription_record["plan_id"] = extracted_plan_id
            if has_cps:
                subscription_record["current_period_start"] = current_period_start
            if has_cpe:
                subscription_record["current_period_end"] = current_period_end
            if has_cap:
                subscription_record["cancel_at_period_end"] = cancel_at_period_end
            if has_ca:
                subscription_record["cancel_at"] = cancel_at
            if has_canceled:
                subscription_record["canceled_at"] = canceled_at
            if has_pause:
                subscription_record["pause_collection"] = pause_collection
            if has_pending:
                subscription_record["pending_update"] = pending_update
            if customer_id:
                subscription_record["customer_id"] = customer_id
            
            # Store wallet address for minting on renewals
            if wallet_address:
                subscription_record["wallet_address"] = wallet_address
            
            # Handle Apple-specific metadata
            if provider == "apple":
                apple_top_level_fields = {
                    "environment": webhook_data.get("environment"),
                    "app_account_token": webhook_data.get("app_account_token"),
                    "latest_transaction_id": webhook_data.get("latest_transaction_id") or subscription_id,
                    "subscription_group_identifier": webhook_data.get("subscription_group_identifier"),
                    "apple_status": webhook_data.get("apple_status"),
                    "expires_at": _coerce_epoch_ms(webhook_data.get("expires_at")),
                    "grace_period_expires_at": _coerce_epoch_ms(webhook_data.get("grace_period_expires_at")),
                    "auto_renew_status": webhook_data.get("auto_renew_status"),
                    "last_seen_at": _coerce_epoch_ms(webhook_data.get("last_seen_at")),
                    "raw_last_transaction_jws": webhook_data.get("raw_last_transaction_jws") or webhook_data.get("last_signed_transaction"),
                    "raw_last_notification_jws": webhook_data.get("raw_last_notification_jws"),
                    "last_notification_uuid": webhook_data.get("last_notification_uuid"),
                    "last_notification_type": webhook_data.get("last_notification_type") or webhook_data.get("recent_notification_type"),
                    "last_reconciled_at": _coerce_epoch_ms(webhook_data.get("last_reconciled_at")),
                }
                for field_name, field_value in apple_top_level_fields.items():
                    if field_value is not None:
                        subscription_record[field_name] = field_value

                # If the client passed an invalid original_transaction_id, try to recover it
                if (not original_transaction_id or original_transaction_id == "0") and webhook_data.get("last_signed_transaction"):
                    try:
                        from apple_iap import extract_transaction_id_from_jws
                        recovered_tx_id = extract_transaction_id_from_jws(webhook_data["last_signed_transaction"])
                        if recovered_tx_id:
                            original_transaction_id = recovered_tx_id
                            subscription_record["original_transaction_id"] = recovered_tx_id
                    except Exception:
                        pass

                # If we have a signed transaction, re-derive product/tier from the payload to avoid client mismatch
                if webhook_data.get("last_signed_transaction"):
                    try:
                        from apple_iap import normalize_from_signed_transaction
                        normalized = normalize_from_signed_transaction(
                            webhook_data["last_signed_transaction"],
                            product_id=plan_id or extracted_plan_id or tier or "",
                            environment=webhook_data.get("environment", "Production"),
                        )
                        # Trust payload for product/tier
                        subscription_record["plan_id"] = normalized.product_id
                        subscription_record["tier"] = normalized.tier
                        subscription_record["subscription_id"] = normalized.subscription_id
                        subscription_record["latest_transaction_id"] = normalized.latest_transaction_id
                        subscription_record["original_transaction_id"] = normalized.original_transaction_id
                        subscription_record["expires_at"] = normalized.expires_at_ms
                        subscription_record["app_account_token"] = normalized.app_account_token
                        subscription_record["subscription_group_identifier"] = normalized.subscription_group_identifier
                        subscription_record["auto_renew_status"] = normalized.auto_renew_status
                        subscription_record["grace_period_expires_at"] = normalized.grace_period_expires_at_ms
                        subscription_record["last_seen_at"] = normalized.last_seen_at_ms
                        subscription_record["raw_last_transaction_jws"] = normalized.raw_signed_transaction
                        extracted_plan_id = normalized.product_id
                        current_tier = normalized.tier
                        # Update period bounds if missing
                        if not subscription_record.get("current_period_start"):
                            subscription_record["current_period_start"] = normalized.current_period_start_ms
                        if not subscription_record.get("current_period_end"):
                            subscription_record["current_period_end"] = normalized.current_period_end_ms
                    except Exception as e:
                        dbg_stripe(f"⚠️ Failed to re-normalize Apple transaction: {e}")

                apple_metadata = {
                    "environment": subscription_record.get("environment"),
                    "recent_notification_type": webhook_data.get("recent_notification_type"),
                    "last_signed_transaction": subscription_record.get("raw_last_transaction_jws") or webhook_data.get("last_signed_transaction"),
                    "app_account_token": subscription_record.get("app_account_token"),
                    "normalized_status": status,
                    "auto_renew_status": subscription_record.get("auto_renew_status"),
                    "grace_period_expires_at": subscription_record.get("grace_period_expires_at"),
                }
                # Only store non-None values
                apple_metadata = {k: v for k, v in apple_metadata.items() if v is not None}
                if apple_metadata:
                    subscription_record["apple"] = apple_metadata

                _apply_apple_subscription_flags(subscription_record)

            # Update user tier
            effective_tier = current_tier
            if current_plan:
                effective_tier = current_plan["tier"]
            
            has_entitlement = _subscription_status_has_entitlement(provider, status)

            if effective_tier and has_entitlement:
                # Update tier only; preserve monthly usage so prior consumption counts post-upgrade
                user["tier"] = effective_tier
                # Preserve existing period start; if missing, initialize from period start when available
                if not user.get("period_begin_time") and subscription_record.get("current_period_start"):
                    user["period_begin_time"] = subscription_record.get("current_period_start")  # type: ignore
                dbg_stripe(
                    "Saving updated user (plan change, preserving usage)",
                    {
                        "tier": user.get("tier"),
                        "has_period_begin_time": bool(user.get("period_begin_time")),
                    },
                )

                save_user(user, user_hash, old_user_file_id)
            elif not has_entitlement and user.get("tier") != "free":
                defaults = create_new_user()
                user.update(
                    {
                        "tier": "free",
                        "usd_spent_in_period": defaults["usd_spent_in_period"],
                        "period_begin_time": defaults["period_begin_time"],
                        "spent_on_model": defaults["spent_on_model"],
                        "requests_by_model": defaults["requests_by_model"],
                    }
                )
                dbg_stripe(
                    "Saving updated user (inactive subscription, resetting tier)",
                    {
                        "status": status,
                        "provider": provider,
                    },
                )
                save_user(user, user_hash, old_user_file_id)
            else:
                if extracted_plan_id and not effective_tier:
                    dbg_stripe(f"[ERROR] Did not find plan with plan_id: {extracted_plan_id}")

        # Fallback: if critical timeline fields are missing, fetch fresh from Stripe once
        # Only applies to Stripe subscriptions
        if provider == "stripe":
            try:
                need_periods = not subscription_record.get("current_period_end") or not subscription_record.get("current_period_start")
                need_tier = not subscription_record.get("plan_id") and not subscription_record.get("tier")
                if (need_periods or need_tier) and get_active_stripe_secret_key():
                    fresh = get_subscription_from_stripe(subscription_id)
                    if isinstance(fresh, dict):
                        # Re-run minimal merge with fresh data without clobbering existing
                        fresh_items = (fresh.get("items") or {}).get("data") or []
                        fresh_plan_id = None
                        if fresh_items:
                            fresh_plan_id = ((fresh_items[0] or {}).get("price") or {}).get("id")
                        if fresh_plan_id and not subscription_record.get("plan_id"):
                            subscription_record["plan_id"] = fresh_plan_id
                            fresh_plan = get_plan_by_id(fresh_plan_id)
                            if fresh_plan:
                                subscription_record["tier"] = fresh_plan["tier"]
                        if not subscription_record.get("current_period_start") and fresh.get("current_period_start"):
                            subscription_record["current_period_start"] = _coerce_epoch_ms(fresh["current_period_start"])
                        if not subscription_record.get("current_period_end") and fresh.get("current_period_end"):
                            subscription_record["current_period_end"] = _coerce_epoch_ms(fresh["current_period_end"])
            except Exception as _:
                pass

        _normalize_subscription_epoch_fields(
            subscription_record,
            (
                "current_period_start",
                "current_period_end",
                "cancel_at",
                "canceled_at",
                "plan_changed_at",
                "expires_at",
                "grace_period_expires_at",
                "last_seen_at",
                "last_reconciled_at",
            ),
        )

        # If no meaningful changes vs existing_data, skip write
        try:
            def _meaningful(d: dict | None) -> dict:
                d = d or {}
                return {
                    k: d.get(k)
                    for k in [
                        "subscription_id",
                        "status",
                        "plan_id",
                        "current_period_start",
                        "current_period_end",
                        "cancel_at_period_end",
                        "cancel_at",
                        "canceled_at",
                        "pause_collection",
                        "pending_update",
                        "tier",
                        "customer_id",
                        "provider",
                        "original_transaction_id",
                        "latest_transaction_id",
                        "environment",
                        "app_account_token",
                        "subscription_group_identifier",
                        "apple_status",
                        "expires_at",
                        "grace_period_expires_at",
                        "auto_renew_status",
                        "last_seen_at",
                        "raw_last_transaction_jws",
                        "raw_last_notification_jws",
                        "last_notification_uuid",
                        "last_notification_type",
                        "last_reconciled_at",
                        "wallet_address",  # For minting on renewals
                    ]
                }

            if _meaningful(existing_data) == _meaningful(subscription_record):
                dbg_stripe(f"🛑 No changes detected for {user_id}, skipping save")
                # Still perform cleanup to reduce duplicates if any
                if existing_file:
                    remove_older_subscription_files(user_id, keep_file_id=existing_file.get("id"))
                return subscription_record
        except Exception:
            pass

        dbg_stripe(
            "Saving user subscription",
            {"user_id": user_id, "subscription_id": subscription_id},
        )

        subscription_keyvalues = {"user_id": user_id}
        if provider == "apple":
            if isinstance(subscription_record.get("original_transaction_id"), str):
                subscription_keyvalues["original_transaction_id"] = subscription_record.get("original_transaction_id")
            if isinstance(subscription_record.get("app_account_token"), str):
                subscription_keyvalues["app_account_token"] = subscription_record.get("app_account_token")

        saved_file_id = None
        try:
            if existing_file:
                # Update existing record
                dbg_stripe(f"📝 Updating existing subscription file: {existing_file['id']}")
                saved_file_id = replace_json(
                    subscription_record,
                    form_data={
                        "network": PNT_NETWORK,
                        "group_id": get_pinata_group_id("PNT_USER_SUBSCRIPTIONS_GROUP_ID"),
                        "keyvalues": json.dumps(subscription_keyvalues),
                        "name": PNT_STRIPE_SUB_FILE_NAME,
                    },
                    old_file_id=existing_file["id"],
                )
                dbg_stripe(f"✅ Subscription updated successfully: file_id={saved_file_id}")
            else:
                # Create new record
                dbg_stripe(f"📝 Creating new subscription file")
                res_id = save_json(
                    subscription_record,
                    form_data={
                        "network": PNT_NETWORK,
                        "group_id": get_pinata_group_id("PNT_USER_SUBSCRIPTIONS_GROUP_ID"),
                        "keyvalues": json.dumps(subscription_keyvalues),
                        "name": PNT_STRIPE_SUB_FILE_NAME,
                    },
                )
                try:
                    # save_json returns response; extract id if possible for cleanup
                    saved_file_id = res_id.json()["data"]["id"]
                    dbg_stripe(f"✅ Subscription created successfully: file_id={saved_file_id}")
                except Exception as e:
                    dbg_stripe(f"⚠️ Could not extract file_id from save response: {e}")
                    saved_file_id = None

            # Best-effort cleanup of older duplicates
            try:
                remove_older_subscription_files(user_id, keep_file_id=saved_file_id)
            except Exception as e:
                dbg_stripe(f"⚠️ Failed to clean up old subscription files: {e}")

            # Invalidate cache after successful save
            _subscription_cache.invalidate(_scoped_cache_key("subscription", user_id))
            dbg_stripe(f"✅ Subscription saved and cache invalidated for user: {user_id[:16]}...")
            
        except Exception as e:
            dbg_stripe(f"❌ CRITICAL: Failed to save subscription to IPFS: {e}")
            dbg_stripe(f"   User: {user_id[:16]}..., Status: {status}")
            # Re-raise to let caller handle the error
            raise
        
        return subscription_record


def get_user_subscription(user_id: str):
    """Get user's subscription from IPFS."""
    dbg_stripe(f"🔍 get_user_subscription called for user: {str(user_id)[:16]}...")
    runtime_log(
        "subscription.lookup.start",
        {
            "uid_ref": compact_id(user_id),
        },
    )

    if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
        dbg_stripe(f"❌ Invalid user_id in get_user_subscription")
        runtime_log(
            "subscription.lookup.reject",
            {
                "uid_ref": compact_id(user_id),
                "reason": "INVALID_USER_ID",
            },
            level="WARNING",
        )
        raise ValueError("Invalid user_id")

    dbg_stripe(f"📁 Looking for subscription file...")
    file = get_user_subscription_file(user_id)
    dbg_stripe(f"📁 get_user_subscription_file returned: {bool(file)}")

    if file is None:
        dbg_stripe(f"📭 No subscription file found")
        runtime_log(
            "subscription.lookup.empty",
            {
                "uid_ref": compact_id(user_id),
            },
        )
        return None

    dbg_stripe(f"📋 Fetching JSON from CID: {file.get('cid')}")
    runtime_log(
        "subscription.lookup.file",
        {
            "uid_ref": compact_id(user_id),
            "file_id_ref": compact_id(file.get("id"), 10, 4),
            "cid_ref": compact_id(file.get("cid"), 12, 6),
        },
    )
    try:
        subscription_data = get_json_from_cid(file["cid"])
    except Exception as exc:
        runtime_log(
            "subscription.lookup.error",
            {
                "uid_ref": compact_id(user_id),
                "file_id_ref": compact_id(file.get("id"), 10, 4),
                "cid_ref": compact_id(file.get("cid"), 12, 6),
                "error": str(exc),
            },
            level="ERROR",
        )
        raise
    dbg_stripe("📋 Subscription data loaded from IPFS")
    runtime_log(
        "subscription.lookup.ok",
        {
            "uid_ref": compact_id(user_id),
            "provider": subscription_data.get("provider") if isinstance(subscription_data, dict) else None,
            "status": subscription_data.get("status") if isinstance(subscription_data, dict) else None,
            "tier": subscription_data.get("tier") if isinstance(subscription_data, dict) else None,
            "sub_ref": compact_id(subscription_data.get("subscription_id"), 10, 4) if isinstance(subscription_data, dict) else None,
        },
    )
    return subscription_data


def get_user_subscription_file(user_id: str, bypass_cache: bool = False):
    """Get the IPFS file containing user's subscription."""
    if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
        raise ValueError("Invalid user_id")

    runtime_log(
        "subscription.file_lookup.start",
        {
            "uid_ref": compact_id(user_id),
            "bypass_cache": bool(bypass_cache),
            "group_present": bool(get_pinata_group_id("PNT_USER_SUBSCRIPTIONS_GROUP_ID")),
        },
    )

    # Check cache first
    cache_key = _scoped_cache_key("subscription", user_id)
    if not bypass_cache:
        cached = _subscription_cache.get(cache_key)
        if cached is not None:
            dbg_stripe(f"📦 Subscription cache hit for {user_id}")
            runtime_log(
                "subscription.file_lookup.cache",
                {
                    "uid_ref": compact_id(user_id),
                    "hit": True,
                    "empty": cached == "__NONE__",
                },
            )
            return cached if cached != "__NONE__" else None

    try:
        res = pinata_httpx.get(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
            params={
                "group": get_pinata_group_id("PNT_USER_SUBSCRIPTIONS_GROUP_ID"),
                "keyvalues[user_id]": user_id,
                "order": "DESC",
            },
        )
    except Exception as e:
        dbg_stripe(f"❌ get_user_subscription_file transport error: {e}")
        runtime_log(
            "subscription.file_lookup.transport_error",
            {
                "uid_ref": compact_id(user_id),
                "error": str(e),
            },
            level="ERROR",
        )
        return None

    runtime_log(
        "subscription.file_lookup.response",
        {
            "uid_ref": compact_id(user_id),
            "http_status": getattr(res, "status_code", None),
        },
    )

    # Use safe response parsing
    files, error = safe_pinata_response(res, f"get_user_subscription_file({user_id})")
    if error:
        dbg_stripe(f"❌ get_user_subscription_file error for {str(user_id)[:16]}...: {error}")
        runtime_log(
            "subscription.file_lookup.error",
            {
                "uid_ref": compact_id(user_id),
                "http_status": getattr(res, "status_code", None),
                "error": error,
            },
            level="ERROR",
        )
        return None

    if len(files) == 0:
        _subscription_cache.set(cache_key, "__NONE__")
        runtime_log(
            "subscription.file_lookup.empty",
            {
                "uid_ref": compact_id(user_id),
                "http_status": getattr(res, "status_code", None),
            },
        )
        return None

    if len(files) > 1:
        dbg_stripe(
            f"Multiple subscription files found for user {user_id}, using latest"
        )
        runtime_log(
            "subscription.file_lookup.multiple",
            {
                "uid_ref": compact_id(user_id),
                "count": len(files),
            },
            level="WARNING",
        )

    result = files[0]  # Most recent
    _subscription_cache.set(cache_key, result)
    runtime_log(
        "subscription.file_lookup.ok",
        {
            "uid_ref": compact_id(user_id),
            "file_id_ref": compact_id(result.get("id"), 10, 4),
            "cid_ref": compact_id(result.get("cid"), 12, 6),
        },
    )
    return result


def get_subscription_from_stripe(subscription_id: str):
    """Lookup subscription details from Stripe API."""
    if not isinstance(subscription_id, str) or not subscription_id.startswith("sub_"):
        raise ValueError("Invalid subscription_id")

    runtime_log(
        "subscription.stripe.fetch.start",
        {
            "sub_ref": compact_id(subscription_id, 10, 4),
            "stripe_env": get_active_stripe_environment(),
        },
    )
    response = get_active_stripe_httpx().get(f"{STRIPE_API_BASE}/subscriptions/{subscription_id}")

    if response.status_code == 200:
        runtime_log(
            "subscription.stripe.fetch.ok",
            {
                "sub_ref": compact_id(subscription_id, 10, 4),
                "http_status": response.status_code,
            },
        )
        return response.json()
    else:
        runtime_log(
            "subscription.stripe.fetch.error",
            {
                "sub_ref": compact_id(subscription_id, 10, 4),
                "http_status": response.status_code,
                "body": response.text[:256],
            },
            level="ERROR",
        )
        response.raise_for_status()


def check_user_has_active_subscription(
    user_id: str,
    *,
    allow_live_refresh: bool = True,
    apple_environment: str | None = None,
):
    """Check if user has an active subscription.
    
    Supports both Stripe and Apple subscriptions. Returns provider-specific
    metadata and refreshes stale Apple subscriptions from App Store Server API.
    """

    # Normalize wallet inputs to stored hash format to keep lookups consistent
    raw_user_id = user_id
    user_id = _normalize_user_hash(user_id)
    requested_apple_environment = (
        _normalize_apple_environment_name(apple_environment)
        or _default_apple_subscription_environment()
    )
    runtime_log(
        "subscription.check.start",
        {
            "uid_ref": compact_id(user_id),
            "raw_uid_ref": compact_id(raw_user_id),
            "allow_live_refresh": allow_live_refresh,
            "apple_environment": requested_apple_environment,
        },
    )

    if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
        dbg_stripe(f"❌ Invalid user_id validation failed")
        runtime_log(
            "subscription.check.reject",
            {"reason": "INVALID_USER_ID", "uid_ref": compact_id(user_id)},
            level="WARNING",
        )
        raise ValueError("Invalid user_id")

    user_subscription = get_user_subscription(user_id)
    dbg_stripe(f"📋 get_user_subscription returned: {bool(user_subscription)}")

    if not user_subscription:
        dbg_stripe(f"📭 No subscription found, returning false")
        runtime_log(
            "subscription.check.empty",
            {"uid_ref": compact_id(user_id)},
        )
        return {"has_subscription": False, "status": None, "tier": "free", "ui_state": "free", "provider": None}

    # Determine provider (default to stripe for backwards compatibility)
    provider = user_subscription.get("provider") or "stripe"
    dbg_stripe(f"📱 Provider: {provider}")
    stored_apple_environment = (
        _apple_subscription_environment(user_subscription)
        if provider == "apple"
        else None
    )
    if (
        provider == "apple"
        and requested_apple_environment
        and stored_apple_environment
        and stored_apple_environment != requested_apple_environment
    ):
        runtime_log(
            "subscription.check.apple_environment_mismatch",
            {
                "uid_ref": compact_id(user_id),
                "requested_environment": requested_apple_environment,
                "stored_environment": stored_apple_environment,
                "stored_status": user_subscription.get("status"),
                "stored_tier": user_subscription.get("tier"),
                "sub_ref": compact_id(user_subscription.get("subscription_id"), 10, 4),
            },
            level="WARNING",
        )
        return {
            "has_subscription": False,
            "status": None,
            "tier": "free",
            "ui_state": "free",
            "provider": None,
            "apple_environment_mismatch": True,
            "requested_apple_environment": requested_apple_environment,
            "stored_apple_environment": stored_apple_environment,
        }

    runtime_log(
        "subscription.check.record",
        {
            "uid_ref": compact_id(user_id),
            "provider": provider,
            "status": user_subscription.get("status"),
            "tier": user_subscription.get("tier"),
            "plan": user_subscription.get("plan_id"),
            "sub_ref": compact_id(user_subscription.get("subscription_id"), 10, 4),
            "updated_at": user_subscription.get("updated_at"),
            "cancel_at_period_end": user_subscription.get("cancel_at_period_end"),
            "cancel_at": user_subscription.get("cancel_at"),
            "current_period_end": user_subscription.get("current_period_end"),
            "expires_at": user_subscription.get("expires_at"),
            "will_auto_renew": user_subscription.get("will_auto_renew"),
            "auto_renew_status": user_subscription.get("auto_renew_status"),
            "allow_live_refresh": allow_live_refresh,
            "apple_environment": stored_apple_environment,
            "requested_apple_environment": requested_apple_environment,
        },
    )

    # Backfill/refresh period fields based on provider.
    # UI read paths can opt out so they return cached entitlement state quickly.
    if allow_live_refresh:
        try:
            need_periods = not user_subscription.get("current_period_end") or not user_subscription.get("current_period_start")
            subscription_id = user_subscription.get("subscription_id")

            # Attempt to recover a missing/invalid Apple original_transaction_id from stored JWS
            if provider == "apple":
                original_transaction_id = user_subscription.get("original_transaction_id")
                if (not original_transaction_id) or original_transaction_id == "0" or len(str(original_transaction_id)) < 10:
                    try:
                        stored_apple = user_subscription.get("apple") or {}
                        last_signed_tx = stored_apple.get("last_signed_transaction")
                        if last_signed_tx:
                            from apple_iap import extract_transaction_id_from_jws, normalize_from_signed_transaction
                            recovered = extract_transaction_id_from_jws(last_signed_tx)
                            if recovered:
                                dbg_stripe(f"🔧 Recovered original_transaction_id from stored JWS: {recovered}")
                                environment = stored_apple.get("environment", "Production")
                                normalized = normalize_from_signed_transaction(last_signed_tx, product_id=user_subscription.get("plan_id") or "", environment=environment)
                                from apple_iap import subscription_update_from_entitlement
                                # Persist recovered identifiers and normalized tier/plan
                                save_user_subscription(
                                    user_id=user_id,
                                    subscription_id=normalized.subscription_id or subscription_id or "apple",
                                    status=normalized.status,
                                    webhook_data=subscription_update_from_entitlement(
                                        normalized,
                                        notification_type="RECOVERED",
                                    )
                                    | {
                                        "app_account_token": stored_apple.get("app_account_token")
                                        or normalized.app_account_token,
                                        "wallet_address": user_subscription.get("wallet_address"),
                                    },
                                    provider="apple",
                                    original_transaction_id=recovered,
                                    tier=normalized.tier,
                                    plan_id=normalized.product_id,
                                )
                                # Reload to use the repaired record
                                user_subscription = get_user_subscription(user_id) or user_subscription
                                subscription_id = user_subscription.get("subscription_id")
                    except Exception as e:
                        dbg_stripe(f"⚠️ Failed to recover Apple transaction id from stored JWS: {e}")

            # Check if Apple subscription data is stale (>6 hours old)
            is_stale = False
            is_inactive_apple_record = False
            if provider == "apple":
                is_inactive_apple_record = not _subscription_status_has_entitlement(
                    provider,
                    user_subscription.get("status"),
                )
                current_period_end = user_subscription.get("current_period_end")
                updated_at = user_subscription.get("updated_at")
                now_ms = now()
                six_hours_ms = 6 * 60 * 60 * 1000
                if updated_at and (now_ms - updated_at) > six_hours_ms:
                    is_stale = True
                    dbg_stripe(f"🔄 Apple subscription data is stale (>6h old)")

            if provider == "stripe" and need_periods and subscription_id and get_active_stripe_secret_key():
                runtime_log(
                    "subscription.check.refresh",
                    {
                        "uid_ref": compact_id(user_id),
                        "provider": provider,
                        "reason": "missing_period_bounds",
                        "sub_ref": compact_id(subscription_id, 10, 4),
                    },
                )
                fresh = get_subscription_from_stripe(subscription_id)
                # Persist enriched data (conversion to ms handled inside save_user_subscription)
                save_user_subscription(
                    user_id=user_id,
                    subscription_id=subscription_id,
                    status=fresh.get("status"),
                    webhook_data=fresh,
                    provider="stripe",
                )
                # Reload to reflect updated fields
                user_subscription = get_user_subscription(user_id) or user_subscription
            elif provider == "apple" and (need_periods or is_stale or is_inactive_apple_record):
                runtime_log(
                    "subscription.check.refresh",
                    {
                        "uid_ref": compact_id(user_id),
                        "provider": provider,
                        "reason": (
                            "missing_period_bounds"
                            if need_periods
                            else "inactive_record"
                            if is_inactive_apple_record
                            else "stale_record"
                        ),
                        "sub_ref": compact_id(subscription_id, 10, 4),
                        "original_tx_ref": compact_id(user_subscription.get("original_transaction_id"), 10, 4),
                    },
                )
                # Refresh Apple subscription from App Store Server API
                original_transaction_id = user_subscription.get("original_transaction_id")
                apple_metadata = user_subscription.get("apple") or {}
                environment = apple_metadata.get("environment", "Production")

                # If stored transaction ID is invalid (e.g., "0"), try to extract from stored JWS
                if not original_transaction_id or original_transaction_id == "0":
                    last_signed_tx = apple_metadata.get("last_signed_transaction")
                    if last_signed_tx:
                        try:
                            from apple_iap import extract_transaction_id_from_jws
                            extracted_id = extract_transaction_id_from_jws(last_signed_tx)
                            if extracted_id and extracted_id != "0":
                                dbg_stripe(f"🔧 Extracted valid transaction ID from stored JWS: {extracted_id}")
                                original_transaction_id = extracted_id
                            else:
                                dbg_stripe(f"⚠️ Cannot refresh: stored transaction ID is invalid and couldn't extract from JWS")
                        except Exception as e:
                            dbg_stripe(f"⚠️ Failed to extract transaction ID from stored JWS: {e}")

                # Only attempt refresh if we have a valid transaction ID
                if original_transaction_id and original_transaction_id != "0" and len(original_transaction_id) >= 10:
                    try:
                        from apple_iap import fetch_latest_apple_entitlement, subscription_update_from_entitlement

                        dbg_stripe("🍎 Refreshing Apple subscription")
                        entitlement = fetch_latest_apple_entitlement(original_transaction_id, environment)

                        if entitlement:
                            dbg_stripe(f"🍎 Got fresh entitlement: status={entitlement.status}, tier={entitlement.tier}")

                            # Preserve important fields from existing subscription
                            existing_apple_metadata = user_subscription.get("apple") or {}
                            existing_wallet_address = user_subscription.get("wallet_address")
                            existing_app_account_token = existing_apple_metadata.get("app_account_token")

                            save_user_subscription(
                                user_id=user_id,
                                subscription_id=entitlement.subscription_id,
                                status=entitlement.status,
                                webhook_data=subscription_update_from_entitlement(
                                    entitlement,
                                    notification_type="REFRESH",
                                    last_reconciled_at_ms=now(),
                                )
                                | {
                                    "app_account_token": existing_app_account_token
                                    or entitlement.app_account_token,
                                    "wallet_address": existing_wallet_address,
                                },
                                provider="apple",
                                original_transaction_id=entitlement.original_transaction_id,
                                tier=entitlement.tier,
                                plan_id=entitlement.product_id,
                            )
                            dbg_stripe(f"✅ Subscription refreshed and saved with preserved wallet_address: {existing_wallet_address is not None}")
                            runtime_log(
                                "subscription.check.refresh.ok",
                                {
                                    "uid_ref": compact_id(user_id),
                                    "provider": provider,
                                    "status": entitlement.status,
                                    "tier": entitlement.tier,
                                    "apple_environment": entitlement.environment,
                                    "sub_ref": compact_id(entitlement.subscription_id, 10, 4),
                                    "original_tx_ref": compact_id(entitlement.original_transaction_id, 10, 4),
                                },
                            )
                            # Reload to reflect updated fields
                            user_subscription = get_user_subscription(user_id) or user_subscription
                    except ImportError:
                        dbg_stripe("⚠️ apple_iap module not available for refresh")
                    except Exception as e:
                        dbg_stripe(f"⚠️ Apple subscription refresh failed: {e}")
                        runtime_log(
                            "subscription.check.refresh.error",
                            {
                                "uid_ref": compact_id(user_id),
                                "provider": provider,
                                "sub_ref": compact_id(subscription_id, 10, 4),
                                "original_tx_ref": compact_id(original_transaction_id, 10, 4),
                                "error": str(e),
                            },
                            level="ERROR",
                        )
        except Exception as e:
            dbg_stripe(f"⚠️ Backfill of period fields failed: {e}")
            runtime_log(
                "subscription.check.backfill.error",
                {
                    "uid_ref": compact_id(user_id),
                    "provider": provider,
                    "error": str(e),
                },
                level="ERROR",
            )
    else:
        runtime_log(
            "subscription.check.refresh_skipped",
            {
                "uid_ref": compact_id(user_id),
                "provider": provider,
                "allow_live_refresh": allow_live_refresh,
                "requested_apple_environment": requested_apple_environment,
            },
        )

    # Check if status indicates active subscription
    status = user_subscription.get("status")
    is_active = _subscription_status_has_entitlement(provider, status)

    # Derive tier and UI state
    plan_id = user_subscription.get("plan_id")
    plan = get_plan_by_id(plan_id) if plan_id else None
    tier = (plan or {}).get("tier") or user_subscription.get("tier")

    cancel_at_period_end = bool(user_subscription.get("cancel_at_period_end"))
    current_period_end = user_subscription.get("current_period_end")
    cancel_at_val = user_subscription.get("cancel_at")
    auto_renew_status = _coerce_optional_bool(user_subscription.get("auto_renew_status"))
    will_auto_renew = _coerce_optional_bool(
        user_subscription.get("will_auto_renew")
    )

    if provider == "apple" and auto_renew_status is not None:
        will_auto_renew = auto_renew_status
        cancel_at_period_end = not auto_renew_status

    if cancel_at_period_end and not cancel_at_val:
        cancel_at_val = (
            user_subscription.get("expires_at") or current_period_end
        )

    # Compute expires_at: prefer cancel_at when cancellation at period end is scheduled
    expires_at = None
    if cancel_at_period_end and cancel_at_val:
        expires_at = cancel_at_val
    elif provider == "apple" and user_subscription.get("expires_at"):
        expires_at = user_subscription.get("expires_at")
    elif current_period_end:
        expires_at = current_period_end

    plan_change = user_subscription.get("plan_change")
    plan_changed_at = user_subscription.get("plan_changed_at")

    if not is_active:
        ui_state = "free"
    else:
        if cancel_at_period_end:
            ui_state = "cancelled_ending_soon"
        elif plan_change == "upgrade":
            ui_state = "upgraded"
        elif plan_change == "downgrade":
            ui_state = "downgraded"
        elif tier == "pro":
            ui_state = "subscribed_pro"
        elif tier == "basic":
            ui_state = "subscribed_basic"
        else:
            ui_state = "subscribed"

    result = {
        "has_subscription": is_active,
        "status": status,
        "subscription_id": user_subscription.get("subscription_id"),
        "expires_at": expires_at,
        "plan_id": plan_id,
        "tier": tier,
        "cancel_at_period_end": cancel_at_period_end,
        "cancel_at": cancel_at_val,
        "has_pending_update": bool(user_subscription.get("pending_update")),
        "ui_state": ui_state,
        "previous_plan_id": user_subscription.get("previous_plan_id"),
        "previous_tier": user_subscription.get("previous_tier"),
        "plan_change": plan_change,
        "plan_changed_at": plan_changed_at,
        "current_period_end": current_period_end,
        "current_period_start": user_subscription.get("current_period_start"),
        "provider": provider,
        "updated_at": user_subscription.get("updated_at"),  # Timestamp when subscription was last updated
        "will_auto_renew": will_auto_renew,
        "auto_renew_status": auto_renew_status,
    }
    
    # Include Apple-specific metadata if present
    if provider == "apple":
        apple_metadata = user_subscription.get("apple") or {}
        result["apple"] = {
            "environment": apple_metadata.get("environment"),
            "original_transaction_id": user_subscription.get("original_transaction_id"),
        }

    dbg_stripe(
        "✅ Final subscription check result",
        {
            "has_subscription": result.get("has_subscription"),
            "status": result.get("status"),
            "tier": result.get("tier"),
            "provider": result.get("provider"),
            "ui_state": result.get("ui_state"),
        },
    )
    runtime_log(
        "subscription.check.result",
        {
            "uid_ref": compact_id(user_id),
            "provider": provider,
            "has_subscription": result.get("has_subscription"),
            "status": result.get("status"),
            "tier": result.get("tier"),
            "ui_state": result.get("ui_state"),
            "plan": result.get("plan_id"),
            "sub_ref": compact_id(result.get("subscription_id"), 10, 4),
            "cancel_at_period_end": result.get("cancel_at_period_end"),
            "cancel_at": result.get("cancel_at"),
            "current_period_end": result.get("current_period_end"),
            "expires_at": result.get("expires_at"),
            "will_auto_renew": result.get("will_auto_renew"),
            "auto_renew_status": result.get("auto_renew_status"),
            "allow_live_refresh": allow_live_refresh,
            "apple_environment": stored_apple_environment,
            "requested_apple_environment": requested_apple_environment,
        },
    )

    # Keep user.tier aligned with subscription entitlement to avoid client mismatches
    _sync_user_tier_with_subscription(user_id, result)

    return result


def get_available_price_ids():
    """Get the configured price IDs."""
    prices = {}

    if _using_sandbox_integrations():
        if STRIPE_SANDBOX_PRICE_ID_BASIC:
            prices["basic"] = STRIPE_SANDBOX_PRICE_ID_BASIC
        if STRIPE_SANDBOX_PRICE_ID_PRO:
            prices["pro"] = STRIPE_SANDBOX_PRICE_ID_PRO
        return prices

    for plan in plans.values():
        if plan["plan_id"]:
            prices[plan["tier"]] = plan["plan_id"]

    return prices


def remove_user_subscription(user_id: str):
    """Remove user subscription record (when cancelled/expired)."""
    if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
        raise ValueError("Invalid user_id")

    # Normalize wallet input to stored hash format
    user_id = _normalize_user_hash(user_id)

    file = get_user_subscription_file(user_id)

    if file:
        delete_res = pinata_httpx.delete(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{file['id']}"
        )
        dbg_stripe("Removed user subscription record", delete_res.status_code)

    # Update user data
    #
    user_hash = _normalize_user_hash(user_id)
    (user, old_user_file_id) = get_user(user_hash)

    user_defaults = create_new_user()
    user["tier"] = user_defaults["tier"]
    user["period_begin_time"] = user_defaults["period_begin_time"]
    user["usd_spent_in_period"] = user_defaults["usd_spent_in_period"]
    user["spent_on_model"] = user_defaults["spent_on_model"]
    user["requests_by_model"] = user_defaults["requests_by_model"]

    dbg_stripe(
        "Saving updated user (stripping subscription)",
        {
            "tier": user.get("tier"),
            "has_period_begin_time": bool(user.get("period_begin_time")),
        },
    )
    save_user(user, user_hash, old_user_file_id)


def purge_all_user_subscriptions() -> dict:
    """Purge all subscription files in Pinata and reset associated users.

    Returns a summary dict with counts of affected users and orphan files deleted.
    """
    try:
        res = pinata_httpx.get(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
            params={
                "limit": 999,
                "group": get_pinata_group_id("PNT_USER_SUBSCRIPTIONS_GROUP_ID"),
                "order": "DESC",
            },
        )
        files = res.json().get("data", {}).get("files", [])
    except Exception as e:
        dbg_stripe(f"❌ Failed to list subscription files: {e}")
        raise

    seen_user_ids: set[str] = set()
    orphan_deleted = 0

    # First, gather unique user_ids from file keyvalues
    for file in files:
        keyvalues = file.get("keyvalues") or {}
        user_id = keyvalues.get("user_id")
        if user_id and isinstance(user_id, str) and len(user_id) >= MIN_USER_ID_LENGTH:
            seen_user_ids.add(user_id)

    # Reset each user's subscription (also deletes the subscription file if present)
    for user_id in seen_user_ids:
        try:
            remove_user_subscription(user_id)
        except Exception as e:
            dbg_stripe(f"⚠️ Failed to remove subscription for {user_id}: {e}")

    # Delete any remaining files (e.g., without keyvalues or duplicates)
    try:
        res = pinata_httpx.get(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
            params={
                "limit": 999,
                "group": get_pinata_group_id("PNT_USER_SUBSCRIPTIONS_GROUP_ID"),
                "order": "DESC",
            },
        )
        remaining_files = res.json().get("data", {}).get("files", [])
    except Exception as e:
        dbg_stripe(f"❌ Failed to re-list subscription files: {e}")
        remaining_files = []

    for file in remaining_files:
        try:
            delete_res = pinata_httpx.delete(
                f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{file['id']}"
            )
            dbg_stripe("Deleted orphan subscription file", delete_res.status_code)
            orphan_deleted += 1
        except Exception as e:
            dbg_stripe(f"⚠️ Failed to delete orphan file {file.get('id')}: {e}")

    summary = {
        "users_reset": len(seen_user_ids),
        "orphan_files_deleted": orphan_deleted,
    }
    dbg_stripe("✅ Purge subscriptions summary", summary)
    return summary


def verify_webhook_signature(payload: bytes | str, signature: str) -> bool:
    """Verify Stripe webhook signature.

    - Accepts raw request body as bytes or str.
    - Supports multiple secrets in STRIPE_WEBHOOK_SECRET (comma-separated) to ease
      rotation and local CLI vs. production differences.
    - Returns False (rather than raising) when misconfigured, so callers can
      handle uniformly and log appropriately.
    """
    webhook_secret_env = get_active_stripe_webhook_secret()
    if not webhook_secret_env:
        dbg_stripe("⚠️ STRIPE_WEBHOOK_SECRET not configured; verification will fail")
        return False

    # Normalize payload to both raw bytes and text (Stripe helper expects str)
    try:
        if isinstance(payload, (bytes, bytearray)):
            payload_bytes = bytes(payload)
            payload_text = payload_bytes.decode("utf-8")
        else:
            payload_text = str(payload)
            payload_bytes = payload_text.encode("utf-8")
    except Exception:
        payload_bytes = b""
        payload_text = ""

    # Allow multiple comma-separated secrets (e.g., rotating or separate dev/prod).
    secrets: list[str] = [s.strip() for s in str(webhook_secret_env).split(",") if s.strip()]

    import stripe

    for secret in secrets:
        try:
            stripe.Webhook.construct_event(payload_text, signature, secret)
            return True
        except stripe.error.SignatureVerificationError as e:
            try:
                parts = dict(p.split("=", 1) for p in signature.split(",") if "=" in p)
                t = parts.get("t", "")
                payload_sha = hashlib.sha256(payload_bytes).hexdigest()
                dbg_stripe(
                    "🔴 Signature verification failed for a provided secret",
                    {
                        "reason": str(e),
                        "timestamp": t,
                        "has_signature_header": bool(signature),
                        "payload_len": len(payload_bytes),
                        "payload_sha256_prefix": payload_sha[:12],
                    },
                )
            except Exception:
                dbg_stripe("🔴 Signature verification failed (diagnostics error)")
            continue
        except ValueError as e:
            dbg_stripe("🔴 Signature verification value error", str(e))
            continue

    return False


# =============================================================================
# region User
# =============================================================================


def get_user(user_id: str) -> tuple[User, str | None]:
    validate_user_id(user_id)
    runtime_log(
        "user.lookup.start",
        {
            "uid_ref": compact_id(user_id),
        },
    )

    file = get_user_file(user_id)

    if file is None:
        dbg("No previous user data found, returning new user.")
        runtime_log(
            "user.lookup.empty",
            {
                "uid_ref": compact_id(user_id),
            },
        )
        return (create_new_user(), None)

    try:
        user: User = get_json_from_cid(file["cid"])
    except Exception as e:
        dbg(f"get_user transport error: {e}")
        # Gracefully fall back to a new user to avoid 500s on transient errors
        runtime_log(
            "user.lookup.error",
            {
                "uid_ref": compact_id(user_id),
                "file_id_ref": compact_id(file.get("id"), 10, 4),
                "cid_ref": compact_id(file.get("cid"), 12, 6),
                "error": str(e),
            },
            level="ERROR",
        )
        return (create_new_user(), None)

    runtime_log(
        "user.lookup.ok",
        {
            "uid_ref": compact_id(user_id),
            "file_id_ref": compact_id(file.get("id"), 10, 4),
            "cid_ref": compact_id(file.get("cid"), 12, 6),
            "tier": user.get("tier") if isinstance(user, dict) else None,
        },
    )
    return (user, file["id"])


def get_user_file(user_id: str, bypass_cache: bool = False):
    validate_user_id(user_id)
    runtime_log(
        "user.file_lookup.start",
        {
            "uid_ref": compact_id(user_id),
            "bypass_cache": bool(bypass_cache),
            "group_present": bool(get_pinata_group_id("PNT_USERS")),
        },
    )

    # Check cache first
    cache_key = _scoped_cache_key("user", user_id)
    if not bypass_cache:
        cached = _user_cache.get(cache_key)
        if cached is not None:
            dbg(f"📦 User cache hit for {user_id}")
            runtime_log(
                "user.file_lookup.cache",
                {
                    "uid_ref": compact_id(user_id),
                    "hit": True,
                    "empty": cached == "__NONE__",
                },
            )
            return cached if cached != "__NONE__" else None

    try:
        res = pinata_httpx.get(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
            params={
                "group": get_pinata_group_id("PNT_USERS"),
                "keyvalues[user_id]": user_id,
                "order": "DESC",
            },
        )
    except Exception as e:
        dbg(f"get_user_file transport error: {e}")
        runtime_log(
            "user.file_lookup.transport_error",
            {
                "uid_ref": compact_id(user_id),
                "error": str(e),
            },
            level="ERROR",
        )
        return None

    runtime_log(
        "user.file_lookup.response",
        {
            "uid_ref": compact_id(user_id),
            "http_status": getattr(res, "status_code", None),
        },
    )

    # Use safe response parsing
    files, error = safe_pinata_response(res, f"get_user_file({user_id})")
    if error:
        dbg(f"❌ get_user_file error for {user_id}: {error}")
        runtime_log(
            "user.file_lookup.error",
            {
                "uid_ref": compact_id(user_id),
                "http_status": getattr(res, "status_code", None),
                "error": error,
            },
            level="ERROR",
        )
        return None

    if len(files) == 0:
        _user_cache.set(cache_key, "__NONE__")
        runtime_log(
            "user.file_lookup.empty",
            {
                "uid_ref": compact_id(user_id),
                "http_status": getattr(res, "status_code", None),
            },
        )
        return None

    if len(files) > 1:
        dbg(f"There should not be more than one file for user, found {len(files)}")
        runtime_log(
            "user.file_lookup.multiple",
            {
                "uid_ref": compact_id(user_id),
                "count": len(files),
            },
            level="WARNING",
        )

    file = files[0]
    _user_cache.set(cache_key, file)
    runtime_log(
        "user.file_lookup.ok",
        {
            "uid_ref": compact_id(user_id),
            "file_id_ref": compact_id(file.get("id"), 10, 4),
            "cid_ref": compact_id(file.get("cid"), 12, 6),
        },
    )
    return file


def save_user(user: User, user_id: str, old_file_id: str = None):
    validate_user(user)
    validate_user_id(user_id)

    if not get_pinata_group_id("PNT_USERS"):
        if not ensure_pinata_groups_initialized():
            dbg("Pinata not configured; skipping save_user")
            return old_file_id

    dbg(f"Replacing user file on IPFS")

    keyvalues = {"user_id": user_id}
    apple_app_account_token = user.get("apple_app_account_token")
    if isinstance(apple_app_account_token, str) and len(apple_app_account_token) >= MIN_UUID_LENGTH:
        keyvalues["apple_app_account_token"] = apple_app_account_token

    result = replace_json(
        json_data=user,
        form_data={
            "network": PNT_NETWORK,
            "group_id": get_pinata_group_id("PNT_USERS"),
            "keyvalues": json.dumps(keyvalues),
            "name": PNT_USER_FILE_NAME,
        },
        old_file_id=old_file_id,
    )
    
    # Invalidate user cache after successful save
    _user_cache.invalidate(_scoped_cache_key("user", user_id))
    
    return result


def is_user_encrypted_chat_v2_enabled(user_id: str) -> bool:
    validate_user_id(user_id)
    user_id = _normalize_user_hash(user_id)
    user, _old_user_file_id = get_user(user_id)
    return bool(user.get("encrypted_chat_v2_enabled"))


def set_user_encrypted_chat_v2_enabled(
    user_id: str,
    *,
    enabled: bool = True,
    enabled_at: int | None = None,
) -> User:
    validate_user_id(user_id)
    user_id = _normalize_user_hash(user_id)
    user, old_user_file_id = get_user(user_id)

    next_enabled = bool(enabled)
    changed = bool(user.get("encrypted_chat_v2_enabled")) != next_enabled
    if changed:
        user["encrypted_chat_v2_enabled"] = next_enabled

    if next_enabled:
        timestamp = enabled_at if isinstance(enabled_at, int) and enabled_at > 0 else now()
        if not isinstance(user.get("encrypted_chat_v2_enabled_at"), int):
            user["encrypted_chat_v2_enabled_at"] = timestamp
            changed = True
    elif "encrypted_chat_v2_enabled_at" in user:
        user["encrypted_chat_v2_enabled_at"] = None
        changed = True

    if changed:
        save_user(user, user_id, old_user_file_id)
    return user


def get_or_create_user_apple_app_account_token(user_id: str) -> str:
    validate_user_id(user_id)
    user_id = _normalize_user_hash(user_id)
    user, old_user_file_id = get_user(user_id)
    existing = user.get("apple_app_account_token")
    if isinstance(existing, str) and len(existing) >= MIN_UUID_LENGTH:
        return existing
    new_token = generate_uuid()
    user["apple_app_account_token"] = new_token
    save_user(user, user_id, old_user_file_id)
    return new_token


def get_user_apple_app_account_token(user_id: str) -> str | None:
    validate_user_id(user_id)
    user_id = _normalize_user_hash(user_id)
    user, _old_user_file_id = get_user(user_id)
    existing = user.get("apple_app_account_token")
    if isinstance(existing, str) and len(existing) >= MIN_UUID_LENGTH:
        return existing
    return None


def set_user_apple_app_account_token(user_id: str, token: str) -> str:
    validate_user_id(user_id)
    user_id = _normalize_user_hash(user_id)
    normalized_token = token.strip() if isinstance(token, str) else ""
    if len(normalized_token) < MIN_UUID_LENGTH:
        raise ValueError("Invalid app_account_token")

    user, old_user_file_id = get_user(user_id)
    existing = user.get("apple_app_account_token")
    if isinstance(existing, str) and existing == normalized_token:
        return existing

    user["apple_app_account_token"] = normalized_token
    save_user(user, user_id, old_user_file_id)
    return normalized_token


def delete_user(user_id: str):
    validate_user_id(user_id)

    file = get_user_file(user_id)

    if file is None:
        return

    delete_res = pinata_httpx.delete(f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{file['id']}")
    dbg("Delete user", delete_res.status_code)
    
    # Invalidate user cache after deletion
    _user_cache.invalidate(_scoped_cache_key("user", user_id))


def delete_user_account(user_id: str) -> dict:
    """
    Completely delete a user account and all associated data.
    
    This function performs a comprehensive deletion of:
    - All chat messages and conversations
    - Chat history file
    - User subscription records
    - User profile/account data
    - All related caches
    
    Args:
        user_id: The user ID to delete (must be hashed user ID, not raw wallet)
        
    Returns:
        dict with deletion summary:
        {
            "success": bool,
            "deleted": {
                "chats": int,
                "chat_history": bool,
                "subscription": bool,
                "user": bool
            },
            "errors": list[str]
        }
        
    Raises:
        ValueError: If user_id is invalid
    """
    validate_user_id(user_id)
    
    dbg(f"🗑️ Starting complete account deletion for user_id={user_id[:16]}...")
    
    result = {
        "success": True,
        "deleted": {
            "chats": 0,
            "chat_history": False,
            "subscription": False,
            "user": False
        },
        "errors": []
    }
    
    # Step 1: Delete all chats and chat history
    try:
        result["deleted"]["chats"] = delete_all_chats(user_id)
    except Exception as e:
        error_msg = f"Error deleting chats: {e}"
        dbg(f"❌ {error_msg}")
        result["errors"].append(error_msg)
        result["success"] = False

    try:
        file = get_chat_history_file(user_id, bypass_cache=True)
        if file:
            try:
                delete_res = pinata_httpx.delete(
                    f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{file['id']}"
                )
                if delete_res.status_code in (200, 204):
                    result["deleted"]["chat_history"] = True
                    dbg(f"✅ Deleted chat history file for user_id={user_id[:16]}...")
                else:
                    error_msg = f"Chat history deletion returned {delete_res.status_code}"
                    dbg(f"⚠️ {error_msg}")
                    result["errors"].append(error_msg)
                    result["success"] = False
            except Exception as e:
                error_msg = f"Failed to delete chat history file: {e}"
                dbg(f"⚠️ {error_msg}")
                result["errors"].append(error_msg)
                result["success"] = False
        else:
            dbg(f"ℹ️ No chat history file found for user_id={user_id[:16]}...")
            result["deleted"]["chat_history"] = True  # Already deleted/non-existent
    except Exception as e:
        error_msg = f"Error during chat history deletion: {e}"
        dbg(f"❌ {error_msg}")
        result["errors"].append(error_msg)
        result["success"] = False
    
    # Step 2: Delete subscription
    try:
        subscription_file = get_user_subscription_file(user_id, bypass_cache=True)
        if subscription_file:
            try:
                delete_res = pinata_httpx.delete(
                    f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{subscription_file['id']}"
                )
                if delete_res.status_code in (200, 204):
                    result["deleted"]["subscription"] = True
                    dbg(f"✅ Deleted subscription for user_id={user_id[:16]}...")
                else:
                    error_msg = f"Subscription deletion returned {delete_res.status_code}"
                    dbg(f"⚠️ {error_msg}")
                    result["errors"].append(error_msg)
                    result["success"] = False
            except Exception as e:
                error_msg = f"Failed to delete subscription: {e}"
                dbg(f"⚠️ {error_msg}")
                result["errors"].append(error_msg)
                result["success"] = False
        else:
            dbg(f"ℹ️ No subscription found for user_id={user_id[:16]}...")
            result["deleted"]["subscription"] = True  # Already deleted/non-existent
    except Exception as e:
        error_msg = f"Error during subscription deletion: {e}"
        dbg(f"❌ {error_msg}")
        result["errors"].append(error_msg)
        result["success"] = False
    
    # Step 3: Delete user profile/account
    try:
        user_file = get_user_file(user_id, bypass_cache=True)
        if user_file:
            try:
                delete_res = pinata_httpx.delete(
                    f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{user_file['id']}"
                )
                if delete_res.status_code in (200, 204):
                    result["deleted"]["user"] = True
                    dbg(f"✅ Deleted user profile for user_id={user_id[:16]}...")
                else:
                    error_msg = f"User deletion returned {delete_res.status_code}"
                    dbg(f"⚠️ {error_msg}")
                    result["errors"].append(error_msg)
                    result["success"] = False
            except Exception as e:
                error_msg = f"Failed to delete user profile: {e}"
                dbg(f"⚠️ {error_msg}")
                result["errors"].append(error_msg)
                result["success"] = False
        else:
            dbg(f"ℹ️ No user profile found for user_id={user_id[:16]}...")
            result["deleted"]["user"] = True  # Already deleted/non-existent
    except Exception as e:
        error_msg = f"Error during user profile deletion: {e}"
        dbg(f"❌ {error_msg}")
        result["errors"].append(error_msg)
        result["success"] = False
    
    # Step 4: Invalidate all caches
    try:
        _chat_history_cache.invalidate(_scoped_cache_key("chat_history", user_id))
        _subscription_cache.invalidate(_scoped_cache_key("subscription", user_id))
        _user_cache.invalidate(_scoped_cache_key("user", user_id))
        # Also invalidate by prefix in case there are other cached entries
        _chat_history_cache.invalidate_prefix(_scoped_cache_key("chat_history", user_id))
        _subscription_cache.invalidate_prefix(_scoped_cache_key("subscription", user_id))
        _user_cache.invalidate_prefix(_scoped_cache_key("user", user_id))
        dbg(f"✅ Invalidated all caches for user_id={user_id[:16]}...")
    except Exception as e:
        error_msg = f"Error invalidating caches: {e}"
        dbg(f"⚠️ {error_msg}")
        result["errors"].append(error_msg)
        # Don't mark as failed for cache issues
    
    if result["success"]:
        dbg(f"✅ Complete account deletion successful for user_id={user_id[:16]}...")
    else:
        dbg(f"⚠️ Account deletion completed with errors for user_id={user_id[:16]}...")
    
    return result


# =============================================================================
# region Logs
# =============================================================================


def elog_on_pinata(
    endpoint: str,
    data: dict[str, any],
    keyvalues: dict[str, str] = None,
):
    data = data or {}
    keyvalues = keyvalues or {}
    safe_data = sanitize_for_logging(data | {"endpoint": endpoint})
    safe_keyvalues = sanitize_for_logging(keyvalues | {"endpoint": endpoint})
    try:
        group_id = get_pinata_group_id("PNT_ERROR_LOGS")
        if not group_id:
            dbg("Skipping elog_on_pinata: PNT_ERROR_LOGS not set", safe_data)
            return
        save_json(
            safe_data,
            form_data={
                "network": PNT_NETWORK,
                "group_id": group_id,
                "keyvalues": json.dumps(safe_keyvalues),
                "name": PNT_ERROR_LOG_FILE_NAME,
            },
        )
    except Exception as e:
        dbg("elog_on_pinata failed", e)


# =============================================================================
# region Prompt jobs (durable job records for /prompt)
# =============================================================================


def get_prompt_job_file(job_id: str, bypass_cache: bool = False):
    if not isinstance(job_id, str) or len(job_id) < MIN_UUID_LENGTH:
        raise ValueError("Invalid job_id")

    cache_key = _scoped_cache_key("prompt_job", job_id)
    if not bypass_cache:
        cached = _prompt_job_cache.get(cache_key)
        if cached is not None:
            return cached if cached != "__NONE__" else None

    if not get_pinata_group_id("PNT_PROMPT_JOBS_GROUP_ID"):
        if not ensure_pinata_groups_initialized():
            return None

    res = pinata_httpx.get(
        f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
        params={
            "group": get_pinata_group_id("PNT_PROMPT_JOBS_GROUP_ID"),
            "keyvalues[type]": "prompt_job",
            "keyvalues[job_id]": job_id,
            "order": "DESC",
        },
    )
    files, error = safe_pinata_response(res, f"get_prompt_job_file({job_id})")
    if error:
        return None
    if len(files) == 0:
        _prompt_job_cache.set(cache_key, "__NONE__")
        return None

    f = files[0]
    _prompt_job_cache.set(cache_key, f)
    return f


def get_prompt_job(job_id: str) -> tuple[dict | None, str | None]:
    f = get_prompt_job_file(job_id)
    if f is None:
        return (None, None)
    rec = get_json_from_cid(f["cid"])
    if not isinstance(rec, dict):
        return (None, None)
    return (rec, f.get("id"))


def get_prompt_job_file_by_request_id(request_id: str, bypass_cache: bool = False):
    if not isinstance(request_id, str) or len(request_id) < 8:
        raise ValueError("Invalid request_id")

    cache_key = _scoped_cache_key("prompt_job_by_request", request_id)
    if not bypass_cache:
        cached = _prompt_job_cache.get(cache_key)
        if cached is not None:
            return cached if cached != "__NONE__" else None

    if not get_pinata_group_id("PNT_PROMPT_JOBS_GROUP_ID"):
        if not ensure_pinata_groups_initialized():
            return None

    res = pinata_httpx.get(
        f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
        params={
            "group": get_pinata_group_id("PNT_PROMPT_JOBS_GROUP_ID"),
            "keyvalues[type]": "prompt_job",
            "keyvalues[request_id]": request_id,
            "order": "DESC",
        },
    )
    files, error = safe_pinata_response(res, f"get_prompt_job_file_by_request_id({request_id})")
    if error:
        return None
    if len(files) == 0:
        _prompt_job_cache.set(cache_key, "__NONE__")
        return None

    f = files[0]
    _prompt_job_cache.set(cache_key, f)
    return f


def get_prompt_job_by_request_id(request_id: str) -> tuple[dict | None, str | None]:
    f = get_prompt_job_file_by_request_id(request_id)
    if f is None:
        return (None, None)
    rec = get_json_from_cid(f["cid"])
    if not isinstance(rec, dict):
        return (None, None)
    return (rec, f.get("id"))


def save_prompt_job(
    job: dict,
    *,
    job_id: str,
    user_id: str,
    chat_id: str,
    request_id: str | None = None,
    old_file_id: str | None = None,
) -> str | None:
    """
    Persist a prompt job record to Pinata/IPFS.

    This is used to make /prompt streaming disconnect-safe in production:
    the job record becomes a durable source of truth for job metadata/status.
    """
    if not isinstance(job_id, str) or len(job_id) < MIN_UUID_LENGTH:
        raise ValueError("Invalid job_id")
    validate_user_id(user_id)
    validate_chat_id(chat_id)
    user_id = _normalize_user_hash(user_id)

    if not get_pinata_group_id("PNT_PROMPT_JOBS_GROUP_ID"):
        if not ensure_pinata_groups_initialized():
            return old_file_id

    try:
        name = f"prompt-job-{job_id}.json"
        kv = {
            "type": "prompt_job",
            "job_id": job_id,
            "user_id": user_id,
            "chat_id": chat_id,
        }
        if isinstance(request_id, str) and request_id:
            kv["request_id"] = request_id

        result = replace_json(
            json_data=job,
            form_data={
                "network": PNT_NETWORK,
                "group_id": get_pinata_group_id("PNT_PROMPT_JOBS_GROUP_ID"),
                "keyvalues": json.dumps(kv),
                "name": name,
            },
            old_file_id=old_file_id,
        )
        _prompt_job_cache.invalidate(_scoped_cache_key("prompt_job", job_id))
        return result
    except Exception as e:
        dbg("save_prompt_job_failed", {"job_id": job_id, "error": str(e)})
        return old_file_id


# =============================================================================
# region Core
# =============================================================================


def create_file_access_link(cid: str, expires=1800):
    """
    Uses JWT to sign and allow accessing actual data behind a file.
    Default expiration is 1800 (30 seconds).
    """
    if not isinstance(cid, str) or len(cid) < MIN_CID_LENGTH:
        raise ValueError("Invalid parameters.")

    payload = {
        "url": f"https://{PNT_GATEWAY_HOST}/files/{cid}",
        "expires": expires,
        "date": int(time.time()),
        "method": "GET",
    }

    res = pinata_httpx.post(f"{PNT_BASE_URL}/files/private/download_link", json=payload)
    url = res.json()["data"]

    return url


def get_json_from_cid(cid: str):
    cached_json = _cid_json_cache.get(cid)
    if cached_json is not None:
        return _deep_copy_json(cached_json)

    t0 = time.time()
    dl_url = _cid_download_link_cache.get(cid)
    if not isinstance(dl_url, str) or not dl_url:
        dl_url = create_file_access_link(cid)
        _cid_download_link_cache.set(cid, dl_url)
    t1 = time.time()
    res = pinata_httpx.get(dl_url)
    if res.status_code in (401, 403):
        # Signed links expire; refresh once and retry.
        _cid_download_link_cache.invalidate(cid)
        dl_url = create_file_access_link(cid)
        _cid_download_link_cache.set(cid, dl_url)
        res = pinata_httpx.get(dl_url)
    t2 = time.time()
    try:
        dbg("pinata.get_link_ms", int((t1 - t0) * 1000))
        dbg("pinata.get_json_ms", int((t2 - t1) * 1000))
    except Exception:
        pass
    data = res.json()
    _cid_json_cache.set(cid, _deep_copy_json(data))
    return data


def save_json(json_data: dict, form_data: dict):
    file_name = form_data["name"] or "data.json"
    json_bytes = json.dumps(json_data).encode("utf-8")
    files = {"file": (file_name, io.BytesIO(json_bytes), "application/json")}
    t0 = time.time()
    res = pinata_httpx.post(
        f"{PNT_UPLOADS_BASE_URL}/files",
        data=form_data,
        files=files,
    )
    t1 = time.time()
    try:
        dbg("pinata.save_json_ms", int((t1 - t0) * 1000))
    except Exception:
        pass
    return res


def replace_json(
    json_data: dict,
    form_data: dict,
    old_file_id: str = None,
    *,
    raise_on_error: bool = False,
):
    save_file_id = None
    save_res_ok = False

    # Upload the new JSON
    if json_data:  # Upload only non-empty JSONs
        t0 = time.time()
        save_res = save_json(json_data=json_data, form_data=form_data)
        try:
            save_json_body = save_res.json()
        except Exception as e:
            dbg(f"❌ Failed to parse save_json response: {e}")
            save_json_body = {}

        if save_res.status_code != 200:
            dbg(f"❌ save_json failed", {"status": save_res.status_code, "body": save_json_body})
            if raise_on_error:
                raise RuntimeError(f"Pinata save_json failed with status {save_res.status_code}")
            return old_file_id  # Gracefully fall back without deleting previous file

        save_data = save_json_body.get("data") if isinstance(save_json_body, dict) else None
        if not save_data or "id" not in save_data:
            dbg(f"⚠️ Unexpected save_json response structure", {"body": save_json_body})
            if raise_on_error:
                raise RuntimeError("Pinata save_json response missing file id")
            return old_file_id  # Avoid crashing on unexpected structure

        save_file_id = save_data["id"]
        save_res_ok = True
        dbg(f"Save new json", save_res.status_code)
        try:
            dbg("pinata.replace_upload_ms", int((time.time() - t0) * 1000))
        except Exception:
            pass

    # If the following were to be true, then that means new file and old file
    # contents are completely same, therefore do not proceed with deletion
    # (would delete the only file that is on IPFS of this content).
    if save_file_id and save_file_id == old_file_id:
        return save_file_id

    # Delete the old JSON
    if (not json_data or save_res_ok) and old_file_id:
        tdel0 = time.time()
        delete_res = pinata_httpx.delete(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{old_file_id}"
        )
        dbg(f"Delete old json", delete_res.status_code)
        try:
            dbg("pinata.replace_delete_ms", int((time.time() - tdel0) * 1000))
        except Exception:
            pass

    return save_file_id


_DEFAULT_REPLACE_JSON = replace_json


def remove_older_subscription_files(user_id: str, keep_file_id: str | None = None):
    """Delete older subscription files for user, keeping the newest/keep_file_id."""
    try:
        res = pinata_httpx.get(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
            params={
                "group": get_pinata_group_id("PNT_USER_SUBSCRIPTIONS_GROUP_ID"),
                "keyvalues[user_id]": user_id,
                "order": "DESC",
            },
        )
        files = res.json().get("data", {}).get("files", [])
        # Keep the first (newest) and optionally the explicitly provided keep_file_id
        keep_ids = set()
        if files:
            keep_ids.add(files[0].get("id"))
        if keep_file_id:
            keep_ids.add(keep_file_id)
        for f in files:
            fid = f.get("id")
            if fid and fid not in keep_ids:
                try:
                    pinata_httpx.delete(f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{fid}")
                except Exception:
                    continue
    except Exception:
        pass


# ============================================================================
# region Dev
# ============================================================================


def get_all_files(group_name: str = None):
    """DEV"""
    return  # INVOKE SELECTIVELY (REASON: EXPOSES ALL FILE METADATA)

    res = pinata_httpx.get(
        f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
        params={
            "limit": 999,
            "group": current_app.config[group_name] if group_name else None,
        },
    )

    # Use safe response parsing
    files, error = safe_pinata_response(res, f"get_all_files({group_name})")
    if error:
        dbg(f"❌ get_all_files error: {error}")
        return []
    return files


def delete_all_files():
    """DEV"""
    return  # INVOKE SELECTIVELY (REASON: DELETES ALL FILES)

    files = get_all_files()
    nr = 1

    for file in files:
        delete_res = pinata_httpx.delete(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{file['id']}"
        )
        dbg(f"Delete file #{nr}", delete_res.status_code)
        nr += 1


def delete_all_groups():
    """DEV"""
    return  # INVOKE SELECTIVELY (REASON: DELETES ALL GROUPS, BUT NOT FILES THEREIN)

    res = pinata_httpx.get(f"{PNT_BASE_URL}/groups/{PNT_NETWORK}")
    data = res.json()["data"]

    for group in data["groups"]:
        pinata_httpx.delete(f"{PNT_BASE_URL}/groups/{PNT_NETWORK}/{group['id']}")
