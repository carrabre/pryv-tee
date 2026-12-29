from __future__ import annotations

import base64
import contextlib
import contextvars
import fcntl
import io
import json
import os
import re
import tempfile
import time
import functools
import random
import copy

from flask import current_app, has_request_context, request
import time

import stripe_links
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
    multireplace,
    now,
    runtime_log,
    sanitize_for_logging,
)
from typing import Any, Optional
from urllib.parse import urlsplit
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

    def clear(self):
        with self._lock:
            self._cache.clear()

    def invalidate_prefix(self, prefix: str):
        """Invalidate all keys starting with prefix."""
        with self._lock:
            keys_to_delete = [k for k in self._cache.keys() if k.startswith(prefix)]
            for k in keys_to_delete:
                del self._cache[k]


class _ByteBoundedTTLCache:
    """LRU + TTL cache bounded by entry count and by the total byte size its callers report."""

    def __init__(self, ttl_seconds: int, max_size: int, max_bytes: int):
        self._cache: OrderedDict[str, tuple[float, int, any]] = OrderedDict()
        self._ttl, self._max_size, self._max_bytes = ttl_seconds, max(1, int(max_size)), int(max_bytes)
        self._bytes = 0
        self._lock = threading.Lock()

    def get(self, key: str):
        with self._lock:
            entry = self._cache.get(key)
            if entry is None:
                return None
            if time.time() >= entry[0]:
                self._drop(key)
                return None
            self._cache.move_to_end(key)
            return entry[2]

    def set(self, key: str, value: any, size: int):
        with self._lock:
            self._drop(key)
            if size > self._max_bytes:
                return
            self._cache[key] = (time.time() + self._ttl, size, value)
            self._bytes += size
            while len(self._cache) > self._max_size or self._bytes > self._max_bytes:
                self._drop(next(iter(self._cache)))

    def invalidate(self, key: str):
        with self._lock:
            self._drop(key)

    def _drop(self, key: str):
        entry = self._cache.pop(key, None)
        if entry is not None:
            self._bytes -= entry[1]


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
# Immutable CID contents. Bounded by bytes too: one stored document can be up to 16 MiB.
_cid_json_cache = _ByteBoundedTTLCache(ttl_seconds=3600, max_size=2048, max_bytes=64 * 1024 * 1024)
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
        "dev.example.com,test.example.com,api-sandbox.example.com",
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


# Nothing is billed any more. Every other status (past_due, paused, billing_retry) can still charge.
ENDED_SUBSCRIPTION_STATUSES = frozenset({"canceled", "incomplete_expired", "expired", "revoked", "refunded"})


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


def _forget_cached_profile(user_id: str) -> None:
    """Read the user and subscription records again: another worker may have written them since."""
    _user_cache.invalidate(_scoped_cache_key("user", user_id))
    _subscription_cache.invalidate(_scoped_cache_key("subscription", user_id))


def _one_change_at_a_time(change):
    """For functions that read, change and write a user's profile or plan: one at a time per user, in
    every worker, starting from what is stored now. Otherwise usage, tier or plan would be overwritten."""
    @functools.wraps(change)
    def serialized(user_id: str, *args, **kwargs):
        user_id = _normalize_user_hash(user_id)
        with storage_write_lock(user_id):
            _forget_cached_profile(user_id)
            return change(user_id, *args, **kwargs)
    return serialized


def _sync_user_tier_with_subscription(user_id: str, subscription_result: dict):
    """Keep the user document tier aligned with the latest subscription entitlement."""
    try:
        user_hash = _normalize_user_hash(user_id)
        has_subscription = bool(subscription_result.get("has_subscription"))
        desired_tier = subscription_result.get("tier") if has_subscription else "free"
        desired_tier = desired_tier or "free"
        if get_user(user_hash)[0].get("tier") != desired_tier:
            _change_user_tier(user_hash, desired_tier, has_subscription)
    except Exception as e:
        dbg_stripe(f"⚠️ Failed to sync user tier with subscription: {e}")


@_one_change_at_a_time
def _change_user_tier(user_id: str, desired_tier: str, has_subscription: bool) -> None:
    (user, old_user_file_id) = get_user(user_id)
    if user.get("tier") == desired_tier:
        return
    user["tier"] = desired_tier
    if has_subscription:
        # Ensure period tracking exists; keep existing usage to avoid erasing history
        if not user.get("period_begin_time"):
            user["period_begin_time"] = now()
    else:
        defaults = create_new_user()
        for key in ("usd_spent_in_period", "period_begin_time", "spent_on_model", "requests_by_model"):
            user[key] = defaults[key]
    save_user(user, user_id, old_user_file_id)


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


def _listed_files(group_key: str, keyvalues: dict[str, str], context: str) -> list[dict]:
    """The first page of a listing, newest first. Raises 503 when storage cannot answer: a failed
    lookup must never read as an empty chat, "not found" or "no subscription"."""
    params = {"group": get_pinata_group_id(group_key), "order": "DESC"}
    params.update({f"keyvalues[{key}]": value for key, value in keyvalues.items()})
    try:
        files, error = safe_pinata_response(
            pinata_httpx.get(f"{PNT_BASE_URL}/files/{PNT_NETWORK}", params=params), context
        )
    except Exception as exc:
        raise _storage_unavailable() from exc
    if error or not isinstance(files, list):
        raise _storage_unavailable()
    return files


def _require_no_storage() -> None:
    """For a lookup whose group is missing. Without any storage (development, tests) there is nothing
    to find; with storage, a group that cannot be resolved is a failed lookup."""
    if any(get_pinata_group_id(key) for key in PINATA_GROUP_SPECS):
        raise _storage_unavailable()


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


def _recent_event_seen(user_id: str, event_key: str, now_ms: int, *, saved: bool = False) -> bool:
    dq = _recent_subscription_events[user_id]
    # purge old
    while dq and (now_ms - dq[0][0]) > _RECENT_EVENT_TTL_MS:
        dq.popleft()
    # check
    for (_, ek) in dq:
        if ek == event_key:
            return True
    if not saved:  # an event that could not be saved must not suppress its repetition
        return False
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


# A server that speaks the same API instead of Pinata: storage/cloudflare. PNT_JWT is then its token.
STORAGE_BASE_URL = os.environ.get("STORAGE_BASE_URL", "").rstrip("/")
PNT_BASE_URL = f"{STORAGE_BASE_URL or 'https://api.pinata.cloud'}/v3"
PNT_UPLOADS_BASE_URL = f"{STORAGE_BASE_URL or 'https://uploads.pinata.cloud'}/v3"
PNT_API_HOST = urlsplit(PNT_BASE_URL).hostname  # at Pinata: names, ids and links. Contents use the other two hosts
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
STRIPE_HOST = "api.stripe.com"
STRIPE_API_BASE = f"https://{STRIPE_HOST}/v1"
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
    exempt_host=PNT_API_HOST,
)

if PNT_JWT:
    pinata_httpx.headers.update({"Authorization": f"Bearer {PNT_JWT}"})
else:
    dbg("PNT_JWT not set - Pinata features will be limited")

def _build_stripe_httpx(secret_key: str | None) -> SecureHTTPXClient:
    client = SecureHTTPXClient(
        timeout=30.0,
        verify=True,
        allowed_hosts={STRIPE_HOST},
        exempt_host=STRIPE_HOST,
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
                # The format this code reads. Without it, the account's default version decides, and since
                # 2025-03-31 the period dates of a subscription are elsewhere.
                "Stripe-Version": "2025-02-24.acacia",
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
        url = f"{PNT_BASE_URL}/groups/{PNT_NETWORK}"
        res = pinata_httpx.get(url, params=params) if params else pinata_httpx.get(url)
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
            return _require_no_storage()

    files = _listed_files(
        "PNT_API_BILLING_GROUP_ID", {"user_id": user_id, "type": "api_account"}, f"get_api_account_file({user_id})"
    )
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
            return _require_no_storage()

    files = _listed_files(
        "PNT_API_BILLING_GROUP_ID",
        {"user_id": user_id, "type": "api_ledger", "ym": year_month},
        f"get_api_ledger_file({user_id},{year_month})",
    )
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
            return _require_no_storage()

    files = _listed_files(
        "PNT_API_BILLING_GROUP_ID",
        {"principal_id": principal_id, "type": "mpp_usage", "ym": year_month},
        f"get_direct_paid_usage_file({principal_id},{year_month})",
    )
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
    floor_at_zero: bool = False,
) -> tuple[ApiAccount, CreditLedgerEntry]:
    """
    Apply a balance delta (credit/debit) and append a ledger entry.

    - Enforces balance never goes below 0. `floor_at_zero` takes what is left instead of refusing: for
      output that was already received.
    - One lock for every worker process: the balance and the ledger are read, changed and written back.
    - Changes nothing when either cannot be read, and credits a payment once however often it is reported.
    """
    validate_user_id(user_id)
    if not isinstance(delta_microusd, int):
        raise ValueError("delta_microusd must be int")

    user_id = _normalize_user_hash(user_id)
    ts = now()
    ym = _utc_year_month(ts)

    with storage_write_lock(user_id):
        (account, account_file_id) = get_api_account(user_id, bypass_cache=True)
        (entries, ledger_file_id) = get_api_ledger(user_id, ym, bypass_cache=True)
        old_balance = int(account.get("balance_microusd") or 0)
        new_balance = old_balance + int(delta_microusd)
        # Stripe can report one payment in two events, so the payment counts as well as the event.
        payment_ids = {value for value in (stripe_event_id, stripe_payment_intent, payment_challenge_id) if value}
        if payment_ids:
            payments = account.get("applied_payments") or []
            known = entries
            if payment_ids.intersection(payments) and (earlier := _utc_year_month(ts - 7 * 86_400_000)) != ym:
                known = [*entries, *get_api_ledger(user_id, earlier, bypass_cache=True)[0]]  # repeated after the month ended
            for recorded in known:
                if payment_ids & {recorded.get(key) for key in ("stripe_event_id", "stripe_payment_intent", "payment_challenge_id")}:
                    return (account, recorded)
            # Kept with the balance, in one write: if the ledger entry below cannot be written, the next
            # report of this payment adds only that.
            if payment_ids.intersection(payments):
                new_balance = old_balance
            else:
                account["applied_payments"] = [*payments, *sorted(payment_ids)][-200:]
        if new_balance < 0:
            if not floor_at_zero or old_balance <= 0:
                raise ValueError("INSUFFICIENT_CREDITS")
            delta_microusd, new_balance = -old_balance, 0

        account["balance_microusd"] = new_balance
        account["updated_at"] = ts
        if not account.get("created_at"):
            account["created_at"] = ts
        account_file_id = save_api_account(account, user_id, account_file_id)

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
        }

        entries.append(entry)
        try:
            save_api_ledger(entries, user_id, ym, ledger_file_id)
        except Exception:
            if new_balance < old_balance:
                # The caller refuses the request now, so it must not cost anything.
                save_api_account({**account, "balance_microusd": old_balance}, user_id, account_file_id)
            raise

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
    # For a minute after a revocation, no worker answers from a listing it may have read before.
    if not bypass_cache and now() - api_key_revoked_at(key_index_hash) > 60_000:
        cached = _api_keys_cache.get(cache_key)
        if cached is not None:
            return cached if cached != "__NONE__" else None

    if not get_pinata_group_id("PNT_API_KEYS_GROUP_ID"):
        if not ensure_public_api_key_groups_initialized():
            return _require_no_storage()

    files = _listed_files(
        "PNT_API_KEYS_GROUP_ID",
        {"type": "api_key", "key_index_hash": key_index_hash},
        f"get_api_key_file_by_index_hash({key_index_hash[:10]}...)",
    )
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
            _require_no_storage()
            return []

    # Raises (503) rather than leaving a key out: its owner could not revoke what the list hides.
    return [_load_json_object(f) for f in _list_storage_files("PNT_API_KEYS_GROUP_ID", {"type": "api_key", "user_id": user_id})]


def api_key_index_hashes() -> frozenset[str]:
    """Of every stored API key: one storage request for each 1,000 keys."""
    return frozenset(str(_keyvalues_of(file).get("key_index_hash")) for file in _list_storage_files("PNT_API_KEYS_GROUP_ID", {"type": "api_key"}))


def get_api_key_file_by_key_id(user_id: str, key_id: str):
    validate_user_id(user_id)
    user_id = _normalize_user_hash(user_id)
    if not isinstance(key_id, str) or len(key_id) < 6:
        raise ValueError("Invalid key_id")

    if not get_pinata_group_id("PNT_API_KEYS_GROUP_ID"):
        if not ensure_public_api_key_groups_initialized():
            return _require_no_storage()

    files = _listed_files(
        "PNT_API_KEYS_GROUP_ID",
        {"type": "api_key", "user_id": user_id, "key_id": key_id},
        f"get_api_key_file_by_key_id({user_id},{key_id})",
    )
    return files[0] if files else None


def revoke_api_key(user_id: str, key_id: str) -> bool:
    with storage_write_lock(user_id):
        f = get_api_key_file_by_key_id(user_id, key_id)
        if f is None:
            return False
        rec = _load_json_object(f)
        rec["is_active"] = False
        save_api_key(rec, old_file_id=f.get("id"))
        _mark_event("api-key-revoked", str(rec.get("key_index_hash")))
    return True


def api_key_revoked_at(key_index_hash: str) -> int:
    """When this instance last revoked the key (ms), or 0. Workers drop what they cached before."""
    return _event_ns("api-key-revoked", key_index_hash) // 1_000_000


def touch_api_key_last_used(api_key: ApiKey) -> None:
    """
    Best-effort update of last_used_at for a key.

    Only on the stored record, read under the lock that revocation takes, and only while it is active:
    the caller's copy may predate a revocation, and writing it back would undo that.
    """
    try:
        kih = api_key.get("key_index_hash")
        if not isinstance(kih, str) or not kih:
            return
        with storage_write_lock(str(api_key.get("account_user_id") or "")):
            f = get_api_key_file_by_index_hash(kih, bypass_cache=True)
            stored = _load_json_object(f) if f else {}
            if not stored.get("is_active"):
                return
            stored["last_used_at"] = now()
            save_api_key(stored, old_file_id=f.get("id"))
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
            return _require_no_storage()

    files = _listed_files(
        "PNT_CHATS_GROUP_ID", {"user_id": user_id, "chat_id": chat_id}, f"get_chat_file({user_id}, {chat_id})"
    )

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
            _require_no_storage()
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

        chat: Chat = _load_json_object(file)
        message_count = len(chat.get("messages", []))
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
    encrypted_document_format(document)


def validate_encrypted_chat_history_document(document: EncryptedChatHistoryDocument) -> None:
    if not isinstance(document, dict):
        raise ValueError("Encrypted chat history document must be an object")
    _reject_plaintext_looking_encrypted_fields(document, field_name="document")

    version = document.get("version")
    if version not in (2, "2", "v2"):
        raise ValueError("Encrypted chat history document version must be 2")
    encrypted_document_format(document)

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
                _document_keyvalues(
                    document,
                    {
                        "type": "encrypted_chat_v2",
                        "user_id": user_id,
                        "chat_id": chat_id,
                    },
                )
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
            return _require_no_storage()

    files = _listed_files(
        "PNT_ENCRYPTED_CHATS_GROUP_ID",
        {"type": "encrypted_chat_v2", "user_id": user_id, "chat_id": chat_id},
        f"get_encrypted_chat_file({user_id}, {chat_id})",
    )
    if len(files) == 0:
        _encrypted_chat_file_cache.set(cache_key, "__NONE__")
        return None

    file = files[0]
    _encrypted_chat_file_cache.set(cache_key, file)
    return file


def get_encrypted_chat_document(
    user_id: str, chat_id: str, bypass_cache: bool = False
) -> tuple[EncryptedChatDocument | None, str | None]:
    validate_user_id(user_id)
    validate_chat_id(chat_id)
    user_id = _normalize_user_hash(user_id)

    payload_cache_key = _encrypted_chat_payload_cache_key(user_id, chat_id)
    cached_payload = None if bypass_cache else _encrypted_chat_payload_cache.get(payload_cache_key)
    if isinstance(cached_payload, dict) and isinstance(cached_payload.get("document"), dict):
        document = _deep_copy_json(cached_payload["document"])
        file_id = cached_payload.get("file_id")
        return document, file_id if isinstance(file_id, str) else None

    file = get_encrypted_chat_file(user_id, chat_id, bypass_cache=bypass_cache)
    if file is None:
        return None, None

    document = _load_json_object(file)

    _encrypted_chat_payload_cache.set(
        payload_cache_key,
        {
            "document": _deep_copy_json(document),
            "file_id": file.get("id"),
        },
    )
    return document, file.get("id")


def delete_encrypted_chat_document(user_id: str, chat_id: str) -> None:
    """Delete every version of one chat, verified; the client then rewrites the history (CAS)."""
    validate_user_id(user_id)
    validate_chat_id(chat_id)
    user_id = _normalize_user_hash(user_id)
    try:
        _purge_user_objects(user_id, [("PNT_ENCRYPTED_CHATS_GROUP_ID", {"user_id": user_id, "chat_id": chat_id})])
    finally:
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
                _document_keyvalues(
                    document,
                    {
                        "type": "encrypted_chat_history_v2",
                        "user_id": user_id,
                    },
                )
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
            return _require_no_storage()

    files = _listed_files(
        "PNT_ENCRYPTED_CHAT_HISTORIES_GROUP_ID",
        {"type": "encrypted_chat_history_v2", "user_id": user_id},
        f"get_encrypted_chat_history_file({user_id})",
    )
    if len(files) == 0:
        _encrypted_chat_history_cache.set(cache_key, "__NONE__")
        return None

    file = files[0]
    _encrypted_chat_history_cache.set(cache_key, file)
    return file


def get_encrypted_chat_history_document(
    user_id: str, bypass_cache: bool = False
) -> tuple[EncryptedChatHistoryDocument | None, str | None]:
    file = get_encrypted_chat_history_file(user_id, bypass_cache=bypass_cache)
    if file is None:
        return None, None
    return _load_json_object(file), file.get("id")


class ArchiveInventoryError(ValueError):
    """A complete inventory of the indexed V2 ciphertext could not be read."""


EXPORT_PAGE_MAX_CHATS = 500
EXPORT_PAGE_MAX_BYTES = 32 * 1024 * 1024


class ArchiveChangedError(ArchiveInventoryError):
    """The history, or a chat already exported, changed during a (paginated) export: start again."""


class ExportCursorError(ValueError):
    """An export cursor this server did not issue."""


def _export_digest(previous: str, chat_id: str, cid: str) -> str:
    return hashlib.sha256(f"{previous}\n{chat_id}:{cid}".encode()).hexdigest()


def _export_cursor(history_cid: str, offset: int, digest: str) -> str:
    raw = json.dumps({"h": history_cid, "o": offset, "d": digest}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _parse_export_cursor(cursor: str) -> tuple[str, int, str]:
    try:
        value = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        history_cid, offset, digest = value["h"], value["o"], value["d"]
    except Exception as exc:
        raise ExportCursorError("cursor is invalid") from exc
    valid_digest = isinstance(digest, str) and re.fullmatch(r"(?:[0-9a-f]{64})?", digest)
    if not (isinstance(history_cid, str) and isinstance(offset, int) and offset > 0 and valid_digest):
        raise ExportCursorError("cursor is invalid")
    return history_cid, offset, digest


def get_indexed_encrypted_chat_export(user_id: str, cursor: str | None = None, limit: int | None = None) -> dict:
    """The history and the newest version of each chat it lists, from one paginated listing of the
    account's chat versions (not two listings per chat).

    Without `limit`: one response, within MAX_EXPORT_CHATS and MAX_EXPORT_BYTES. With `limit`: a
    page of at most `limit` chats (EXPORT_PAGE_MAX_CHATS) and EXPORT_PAGE_MAX_BYTES, the history on
    the first page only, and `next_cursor` until the last page. The cursor carries the history's
    CID and a digest of the (chat, CID) pairs served so far. Every page checks the history is
    unchanged; the last page lists the chats again and checks every chat served is still current.
    Any change raises ArchiveChangedError: the client starts again. Commit verifies the inventory
    it builds from the pages again (docs/ACCOUNT_KEYS.md §8).

    A listed chat with no stored object is reported in missing_chat_ids. Listing errors raise
    instead, so a transient failure is never mistaken for a deleted chat.
    """
    user_id = _normalize_user_hash(user_id)
    offset, digest, expected_history = 0, "", None
    if cursor is not None:
        expected_history, offset, digest = _parse_export_cursor(cursor)
    history_files = _history_versions(user_id)
    if not history_files:
        raise ArchiveInventoryError("No encrypted history is stored.")
    newest = history_files[0]
    if not all(isinstance(newest.get(key), str) and newest[key] for key in ("id", "cid")):
        raise ArchiveInventoryError("An indexed archive object is unavailable.")
    history_ref = {"file_id": newest["id"], "cid": newest["cid"]}
    if expected_history is not None and expected_history != history_ref["cid"]:
        raise ArchiveChangedError("Archive changed during export.")
    history = get_json_from_cid(history_ref["cid"])
    try:
        validate_encrypted_chat_history_document(history)
    except ValueError as exc:
        raise ArchiveInventoryError("Invalid encrypted history.") from exc
    chat_ids = [item["id"] for item in history["items"]]
    if len(chat_ids) != len(set(chat_ids)):
        raise ArchiveInventoryError("Duplicate chat ID in encrypted history.")
    paged = limit is not None
    if not paged:
        check_export_size(len(chat_ids), 0)

    def current_refs() -> dict[str, dict]:
        versions = _chat_versions_by_id(user_id)
        refs = {}
        for chat_id in chat_ids:
            files = versions.get(chat_id)
            if not files:
                continue
            if not all(isinstance(files[0].get(key), str) and files[0][key] for key in ("id", "cid")):
                raise ArchiveInventoryError("An indexed archive object is unavailable.")
            refs[chat_id] = {"file_id": files[0]["id"], "cid": files[0]["cid"]}
        return refs

    refs = current_refs()
    end = len(chat_ids) if not paged else min(len(chat_ids), offset + min(limit, EXPORT_PAGE_MAX_CHATS))
    chats, missing, total, position = [], [], 0, offset
    while position < end:
        chat_id = chat_ids[position]
        ref = refs.get(chat_id)
        if ref is None:
            missing.append(chat_id)
            position += 1
            continue
        document = get_json_from_cid(ref["cid"])
        try:
            validate_encrypted_chat_document(document, expected_chat_id=chat_id)
        except ValueError as exc:
            raise ArchiveInventoryError("Invalid encrypted chat.") from exc
        size = len(json.dumps(document, separators=(",", ":")))
        if paged and chats and total + size > EXPORT_PAGE_MAX_BYTES:
            break  # this chat starts the next page
        total += size
        if not paged:
            check_export_size(len(chat_ids), total)
        chats.append({"chat_id": chat_id, **ref, "document": document})
        digest = _export_digest(digest, chat_id, ref["cid"])
        position += 1

    if position >= len(chat_ids):
        # Last page: every chat served on any page must still be current, and the history too.
        after = current_refs()
        expected = ""
        for chat_id in chat_ids:
            if chat_id in after:
                expected = _export_digest(expected, chat_id, after[chat_id]["cid"])
        newest_now = _history_versions(user_id)
        if expected != digest or not newest_now or newest_now[0].get("cid") != history_ref["cid"]:
            raise ArchiveChangedError("Archive changed during export.")
    payload = {
        "format": "pryv.indexed_encrypted_chat_export.v1",
        "user_id": user_id,
        "version": 1,
        "encrypted": True,
        "chats": chats,
        "missing_chat_ids": missing,
    }
    if cursor is None:
        payload["history"] = {**history_ref, "document": history}
    if paged:
        payload["next_cursor"] = None if position >= len(chat_ids) else _export_cursor(history_ref["cid"], position, digest)
    return payload


def check_export_size(chat_count: int, total_bytes: int) -> None:
    """Exports are held in memory: refuse past MAX_EXPORT_CHATS chats or MAX_EXPORT_BYTES."""
    if chat_count > MAX_EXPORT_CHATS or total_bytes > MAX_EXPORT_BYTES:
        raise StorageEpochError(
            413,
            "EXPORT_TOO_LARGE",
            f"Exports are limited to {MAX_EXPORT_CHATS} chats and {MAX_EXPORT_BYTES >> 20} MiB.",
        )


def delete_chat_v2(user_id: str, chat_id: str) -> int:
    """DELETE /v2/chat: every version of one chat, legacy and encrypted, and its job records, verified
    under the lock.

    The encrypted history is the client's to edit: it drops the chat with a conditional write.
    """
    validate_user_id(user_id)
    validate_chat_id(chat_id)
    user_id = _normalize_user_hash(user_id)
    try:
        with _deleting("chat-deleted", user_id, chat_id):
            return _purge_user_objects(
                user_id,
                [
                    ("PNT_CHATS_GROUP_ID", {"user_id": user_id, "chat_id": chat_id}),
                    ("PNT_ENCRYPTED_CHATS_GROUP_ID", {"user_id": user_id, "chat_id": chat_id}),
                ],
            ) + _purge_prompt_jobs(user_id, chat_id)
    finally:
        _invalidate_chat_read_caches(user_id, chat_id)
        _invalidate_encrypted_chat_read_caches(user_id, chat_id)


def delete_all_chats_v2(user_id: str, *, plaintext_only: bool = False) -> int:
    """DELETE /v2/chats: every chat and history object, legacy and encrypted, in one locked pass.
    With plaintext_only (scope "plaintext"), only pre-V2 plaintext chats and history: the client's
    legacy cleanup, which retirement requires. It refuses to delete the only version of a chat.

    The account-key manifest stays, so the storage epoch survives.
    """
    validate_user_id(user_id)
    with storage_write_lock(user_id):
        if plaintext_only and (chat_ids := _chats_only_in_plaintext(_normalize_user_hash(user_id))):
            raise StorageEpochError(
                409, "PLAINTEXT_NOT_CONVERTED", "Some plaintext chats have no encrypted version yet.", chat_ids=chat_ids
            )
        return delete_chat_history(user_id, include_encrypted=not plaintext_only)


def _chats_only_in_plaintext(user_id: str) -> list[str]:
    """The plaintext chats that have messages but no encrypted version. A client that lost track of a
    chat, or could not read it, must not delete it."""
    encrypted = {
        _keyvalues_of(file).get("chat_id")
        for file in _list_storage_files("PNT_ENCRYPTED_CHATS_GROUP_ID", {"type": "encrypted_chat_v2", "user_id": user_id})
    }
    return sorted({
        str(_keyvalues_of(file).get("chat_id"))
        for file in _list_storage_files("PNT_CHATS_GROUP_ID", {"user_id": user_id})
        if _keyvalues_of(file).get("chat_id") not in encrypted and _load_json_object(file).get("messages")
    })


def delete_encrypted_chat_history_document(user_id: str, *, include_account_keys: bool = False) -> int:
    """Delete every history version and, for account deletion, the account-key manifest last."""
    validate_user_id(user_id)
    user_id = _normalize_user_hash(user_id)
    groups = [("PNT_ENCRYPTED_CHAT_HISTORIES_GROUP_ID", {"type": _HISTORY_FILTER_TYPE, "user_id": user_id})]
    if include_account_keys:
        groups.append(("PNT_ENCRYPTED_CHAT_HISTORIES_GROUP_ID", {"type": ACCOUNT_KEY_MANIFEST_TYPE, "user_id": user_id}))
    return _purge_user_objects(user_id, groups)


# =============================================================================
# region Account keys and storage epochs (spec: pryv-chat-ui docs/ACCOUNT_KEYS.md)
# =============================================================================

STORAGE_EPOCHS = ("legacy", "migrating", "committed", "retired")
ACCOUNT_KEY_MANIFEST_TYPE = "account_key_manifest_v1"
ENCRYPTED_CHAT_V2_MARKER_TYPE = "encrypted_chat_v2_activated"
PNT_ACCOUNT_KEY_MANIFEST_FILE_NAME = "account-keys.json"
RETAINED_PRIOR_VERSIONS = 3
# Size limits (docs/ACCOUNT_KEYS.md §9). Retention keeps up to five versions of each document.
MAX_ENCRYPTED_CHAT_BYTES = 16 * 1024 * 1024
MAX_ENCRYPTED_HISTORY_BYTES = 8 * 1024 * 1024
MAX_EXPORT_CHATS = 5000
MAX_EXPORT_BYTES = 128 * 1024 * 1024
STORAGE_LOCK_TIMEOUT_S = 30.0
STORAGE_LOCK_STRIPES = 1024
_HISTORY_FILTER_TYPE = "encrypted_chat_history_v2"
_storage_thread_locks = _BoundedLockMap(max_size=4096)
_storage_lock_state = threading.local()


class StorageEpochError(Exception):
    """A storage write or transition refused by the account-key rules."""

    def __init__(self, status: int, code: str, message: str, **extra: Any):
        super().__init__(message)
        self.status = status
        self.code = code
        self.extra = extra

    def payload(self) -> dict:
        return {"error": str(self), "code": self.code, **self.extra}


class DataDeletedError(StorageEpochError):
    """A write that began before its chat or account was deleted. It must not bring the data back."""

    def __init__(self):
        super().__init__(409, "DATA_DELETED", "This data was deleted.")


def _storage_unavailable() -> StorageEpochError:
    return StorageEpochError(503, "STORAGE_UNAVAILABLE", "Storage is unavailable. Try again.")


def _is_hex_id(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 32 and all(ch in "0123456789abcdef" for ch in value)


def _positive_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def parse_expected_revision(value: Any, *, required: bool = False) -> int | None:
    if value is None and not required:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError("expectedRevision must be a non-negative integer")
    return value


def encrypted_document_format(document: dict) -> str:
    """Return "account" or "legacy" for a V2 document, rejecting a half-marked one."""
    has_epoch = "key_epoch" in document
    if has_epoch != ("account_key_id" in document):
        raise ValueError("key_epoch and account_key_id must be provided together")
    if not has_epoch:
        return "legacy"
    if _positive_int(document.get("key_epoch")) is None:
        raise ValueError("key_epoch must be a positive integer")
    if not _is_hex_id(document.get("account_key_id")):
        raise ValueError("account_key_id must be 32 lowercase hex characters")
    if _positive_int(document.get("revision")) is None:
        raise ValueError("Account-key documents need a positive integer revision")
    return "account"


def _document_keyvalues(document: dict, keyvalues: dict[str, str]) -> dict[str, str]:
    keyvalues = dict(keyvalues)
    revision = _positive_int(document.get("revision"))
    if revision is not None:
        keyvalues["revision"] = str(revision)
    keyvalues["format"] = encrypted_document_format(document)
    if keyvalues["format"] == "account":
        keyvalues["key_epoch"] = str(document["key_epoch"])
        keyvalues["account_key_id"] = document["account_key_id"]
    return keyvalues


def _storage_lock_directory() -> str:
    directory = os.environ.get("PRYV_STORAGE_LOCK_DIR") or os.path.join(tempfile.gettempdir(), "pryv-storage-locks")
    os.makedirs(directory, mode=0o700, exist_ok=True)
    return directory


def _storage_lock_path(user_id: str) -> str:
    """One of a fixed set of lock files, so the directory stays bounded. Users may share one."""
    digest = hashlib.sha256(f"{_cache_scope()}:{_normalize_user_hash(user_id)}".encode("utf-8")).digest()
    stripe = int.from_bytes(digest[:4], "big") % STORAGE_LOCK_STRIPES
    return os.path.join(_storage_lock_directory(), f"stripe-{stripe:04d}.lock")


# Events that every worker process of this instance must see at once, such as a revoked API key: one
# empty file each, whose modification time is the event's. Older ones than any use of them are removed.
EVENT_MARK_TTL_S = 24 * 60 * 60


def _event_mark_path(*event: str) -> str:
    digest = hashlib.sha256("\0".join([_cache_scope(), *event]).encode("utf-8")).hexdigest()
    return os.path.join(_storage_lock_directory(), f"event-{digest}")


def _event_ns(*event: str) -> int:
    path = _event_mark_path(*event)
    try:
        at_ns = os.stat(path).st_mtime_ns
    except FileNotFoundError:
        return 0
    if at_ns > time.time_ns():  # a deletion that has not ended, unless the process that ran it is gone
        with contextlib.suppress(OSError), open(path, "ab") as mark:
            fcntl.flock(mark, fcntl.LOCK_EX | fcntl.LOCK_NB)
            _mark_event(*event)
            at_ns = time.time_ns()
    return at_ns


def _mark_event(*event: str, at_ns: int | None = None) -> None:
    at_ns = at_ns or time.time_ns()
    path = _event_mark_path(*event)
    with open(path, "ab"):
        os.utime(path, ns=(at_ns, at_ns))
    with contextlib.suppress(OSError), os.scandir(os.path.dirname(path)) as entries:
        for entry in entries:
            if entry.name.startswith("event-") and time.time() - entry.stat().st_mtime > EVENT_MARK_TTL_S:
                os.unlink(entry.path)


# Everything that belongs to an account, which deleting it removes. Billing records do not: the
# subscription record while something is still billed, the prepaid balance and its ledger, and Apple's
# notifications.
ACCOUNT_DATA_GROUPS = (
    "PNT_API_KEYS_GROUP_ID",
    "PNT_CHATS_GROUP_ID",
    "PNT_CHAT_HISTORIES_GROUP_ID",
    "PNT_ENCRYPTED_CHATS_GROUP_ID",
    "PNT_ENCRYPTED_CHAT_HISTORIES_GROUP_ID",
    "PNT_PROMPT_JOBS_GROUP_ID",
    "PNT_USERS",
)

# When the request that writes began (ns), or the request that started the job that writes, and the
# account it was authenticated for. Job threads run in a copy of the request's context.
_storage_writer: contextvars.ContextVar[tuple[int, str | None]] = contextvars.ContextVar(
    "pryv_storage_writer", default=(0, None)
)


def begin_storage_request() -> None:
    _storage_writer.set((time.time_ns(), None))


def storage_request_authenticated(user_id: str) -> None:
    _storage_writer.set((_storage_writer.get()[0], user_id))


@contextlib.contextmanager
def _deleting(*event: str):
    """Refuse writes of what is being deleted while this runs, and afterwards from every request and
    job that began before it ended. A prompt still running cannot bring the data back."""
    running = time.time_ns() + 3600 * 10**9
    _mark_event(*event, at_ns=running)
    with open(_event_mark_path(*event), "ab") as mark:
        fcntl.flock(mark, fcntl.LOCK_SH)  # until this ends, or its process does (_event_ns)
        _mark_event(*event, at_ns=running)
        try:
            yield
        finally:
            _mark_event(*event)


def _deletions(user_id: str, chat_id: str | None, group: str, encrypted: bool) -> list[tuple[str, ...]]:
    """The deletions that cover an object, as events."""
    events = [("account-deleted", user_id)]
    if group not in ("PNT_USERS", "PNT_API_KEYS_GROUP_ID"):
        events += [("chats-deleted", user_id), ("chat-deleted", user_id, chat_id or "")]
        if not encrypted:
            events.append(("plaintext-deleted", user_id))
    return events


def data_deleted_since(user_id: str, chat_id: str | None, since_ms: int, *, encrypted: bool) -> bool:
    """True when the chat, all chats or the account were deleted after `since_ms`."""
    events = _deletions(_normalize_user_hash(user_id), chat_id, "", encrypted)
    return any(_event_ns(*event) // 1_000_000 >= since_ms for event in events)


def _is_late_write(form_data: dict) -> bool:
    keyvalues = json.loads(form_data.get("keyvalues") or "{}")
    user_id, group_id = keyvalues.get("user_id"), form_data.get("group_id")
    if not user_id or not group_id:
        return False
    group = next((key for key in ACCOUNT_DATA_GROUPS if get_pinata_group_id(key) == group_id), None)
    if group is None:
        return False
    began = _storage_writer.get()[0] or time.time_ns()
    encrypted = group.startswith("PNT_ENCRYPTED_") or keyvalues.get("format") == "v2"
    return any(_event_ns(*event) >= began for event in _deletions(user_id, keyvalues.get("chat_id"), group, encrypted))


@contextlib.contextmanager
def storage_write_lock(user_id: str):
    """Serialize one user's storage checks and writes across this instance's threads and worker processes.

    Re-entrant within a thread. Each enclave instance has its own lock directory, so this assumes one
    instance serves a user's storage writes at a time (see docs/ACCOUNT_KEYS.md, Concurrency).
    """
    path = _storage_lock_path(user_id)
    held = getattr(_storage_lock_state, "held", None)
    if held is None:
        held = _storage_lock_state.held = set()
    if path in held:
        yield
        return
    busy = StorageEpochError(503, "STORAGE_BUSY", "Storage is busy. Try again.")
    deadline = time.monotonic() + STORAGE_LOCK_TIMEOUT_S
    thread_lock = _storage_thread_locks[path]
    if not thread_lock.acquire(timeout=STORAGE_LOCK_TIMEOUT_S):
        raise busy
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise busy from None
                    time.sleep(0.01)
            held.add(path)
            try:
                yield
            finally:
                held.discard(path)
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
    finally:
        thread_lock.release()


def _list_storage_files(config_key: str, keyvalues: dict[str, str]) -> list[dict]:
    """Every matching object, newest first, across pages. Never cached; raises instead of guessing."""
    group_id = get_pinata_group_id(config_key)
    if not group_id and _ensure_groups_initialized([config_key], "Storage"):
        group_id = get_pinata_group_id(config_key)
    if not group_id:
        raise StorageEpochError(503, "STORAGE_UNAVAILABLE", "Storage is not configured.")
    params = {"group": group_id, "order": "DESC", "limit": 1000}
    params.update({f"keyvalues[{key}]": value for key, value in keyvalues.items()})
    files: list[dict] = []
    seen_tokens: set[str] = set()
    while True:
        try:
            res = pinata_httpx.get(f"{PNT_BASE_URL}/files/{PNT_NETWORK}", params=params)
            page, error = safe_pinata_response(res, "list_storage_files")
            next_token = (res.json().get("data") or {}).get("next_page_token") if not error else None
        except Exception as exc:
            raise _storage_unavailable() from exc
        if error or not isinstance(page, list):
            raise _storage_unavailable()
        files.extend(file for file in page if isinstance(file, dict))
        if not page or not isinstance(next_token, str) or not next_token:
            return files
        if next_token in seen_tokens:
            raise _storage_unavailable()  # a repeated page token would end the listing early
        seen_tokens.add(next_token)
        params["pageToken"] = next_token


def _keyvalues_of(file: dict) -> dict:
    keyvalues = file.get("keyvalues")
    return keyvalues if isinstance(keyvalues, dict) else {}


def _is_account_version(file: dict) -> bool:
    return _keyvalues_of(file).get("format") == "account"


def _load_json_object(file: dict) -> dict:
    try:
        value = get_json_from_cid(file["cid"])
    except Exception as exc:
        raise _storage_unavailable() from exc
    if not isinstance(value, dict):
        raise _storage_unavailable()
    return value


def _version_revision(file: dict) -> int:
    try:
        revision = int(_keyvalues_of(file).get("revision"))
        if revision > 0:
            return revision
    except (TypeError, ValueError):
        pass
    return _positive_int(_load_json_object(file).get("revision")) or 0


def _upload_storage_object(config_key: str, keyvalues: dict[str, str], name: str, json_data: dict) -> str:
    try:
        file_id = replace_json(
            json_data=json_data,
            form_data={
                "network": PNT_NETWORK,
                "group_id": get_pinata_group_id(config_key),
                "keyvalues": json.dumps(keyvalues),
                "name": name,
            },
        )
    except StorageEpochError:
        raise
    except Exception as exc:
        raise _storage_unavailable() from exc
    if not isinstance(file_id, str) or not file_id:
        raise _storage_unavailable()
    return file_id


def _delete_storage_objects(files: list[dict], *, attempt_all: bool = False) -> bool:
    """Delete a newest-first listing, each document's versions oldest first. True when all were deleted.

    Within one document (a chat, the history or the manifest) a failure stops that document's pass,
    so a partial pass never leaves an older version or manifest as its newest object; the other
    documents are still deleted. With attempt_all (only non-current versions, as retire and rollback
    delete), every delete is attempted and the caller verifies.
    """
    documents: dict[tuple, list[dict]] = {}
    for file in files:
        keyvalues = _keyvalues_of(file)
        identity = tuple(keyvalues.get(key) for key in ("type", "chat_id", "job_id", "key_id"))
        documents.setdefault(identity, []).append(file)
    deleted_all = True
    for versions in documents.values():
        for file in reversed(versions):
            file_id = file.get("id")
            if not isinstance(file_id, str) or not file_id:
                continue
            try:
                ok = pinata_httpx.delete(f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{file_id}").status_code in (200, 204, 404)
            except Exception:
                ok = False
            if not ok:
                deleted_all = False
                if not attempt_all:
                    break
    return deleted_all


def _purge_user_objects(user_id: str, groups: list[tuple[str, dict[str, str]]], *, only=lambda _file: True) -> int:
    """Delete every listed object that `only` selects, in order, under the storage lock, and re-list to
    verify."""
    deleted = 0
    with storage_write_lock(user_id):
        try:
            for config_key, keyvalues in groups:
                files = [file for file in _list_storage_files(config_key, keyvalues) if only(file)]
                _delete_storage_objects(files)
                deleted += len(files)
                if any(only(file) for file in _list_storage_files(config_key, keyvalues)):
                    raise StorageEpochError(
                        503, "STORAGE_UNAVAILABLE", "Some stored chat data could not be deleted. Try again."
                    )
        finally:
            _invalidate_encrypted_user_caches(user_id)
    return deleted


def _may_hold_plaintext(job_file: dict) -> bool:
    """Job records of encrypted chats carry format=v2; any other may hold an answer in plaintext."""
    return _keyvalues_of(job_file).get("format") != "v2"


def _purge_prompt_jobs(user_id: str, chat_id: str | None = None, *, plaintext_only: bool = False) -> int:
    """Delete job records: they can hold an answer, and always say when which chat was used."""
    keyvalues = {"user_id": user_id, **({"chat_id": chat_id} if chat_id else {})}
    try:
        return _purge_user_objects(
            user_id,
            [("PNT_PROMPT_JOBS_GROUP_ID", keyvalues)],
            only=_may_hold_plaintext if plaintext_only else lambda _file: True,
        )
    finally:
        _prompt_job_cache.clear()


def _document_storage(user_id: str, chat_id: str | None) -> tuple[str, dict[str, str], str]:
    if chat_id is None:
        return (
            "PNT_ENCRYPTED_CHAT_HISTORIES_GROUP_ID",
            {"type": _HISTORY_FILTER_TYPE, "user_id": user_id},
            PNT_ENCRYPTED_CHAT_HISTORY_FILE_NAME,
        )
    return (
        "PNT_ENCRYPTED_CHATS_GROUP_ID",
        {"type": "encrypted_chat_v2", "user_id": user_id, "chat_id": chat_id},
        PNT_ENCRYPTED_CHAT_FILE_NAME,
    )


def _chat_versions_by_id(user_id: str) -> dict[str, list[dict]]:
    chats: dict[str, list[dict]] = {}
    for file in _list_storage_files("PNT_ENCRYPTED_CHATS_GROUP_ID", {"type": "encrypted_chat_v2", "user_id": user_id}):
        chat_id = _keyvalues_of(file).get("chat_id")
        if isinstance(chat_id, str) and chat_id:
            chats.setdefault(chat_id, []).append(file)
    return chats


def _history_versions(user_id: str) -> list[dict]:
    return _list_storage_files("PNT_ENCRYPTED_CHAT_HISTORIES_GROUP_ID", {"type": _HISTORY_FILTER_TYPE, "user_id": user_id})


def _history_item_ids(history_file: dict) -> list[str]:
    items = _load_json_object(history_file).get("items")
    return [item.get("id") for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def _invalidate_encrypted_user_caches(user_id: str) -> None:
    _encrypted_chat_file_cache.invalidate_prefix(_scoped_cache_key("encrypted_chat_file", user_id) + ":")
    _encrypted_chat_payload_cache.invalidate_prefix(_scoped_cache_key("encrypted_chat_payload", user_id) + ":")
    _encrypted_chat_history_cache.invalidate(_scoped_cache_key("encrypted_chat_history", user_id))


def _read_manifest(user_id: str) -> tuple[dict | None, list[dict]]:
    """The current manifest and all manifest objects. Fails closed: no error ever reads as legacy."""
    files = _list_storage_files(
        "PNT_ENCRYPTED_CHAT_HISTORIES_GROUP_ID", {"type": ACCOUNT_KEY_MANIFEST_TYPE, "user_id": user_id}
    )
    if not files:
        return None, []
    manifest = _load_json_object(files[0])
    if manifest.get("storage_epoch") not in STORAGE_EPOCHS[1:] or _positive_int(manifest.get("revision")) is None:
        raise _storage_unavailable()
    return manifest, files


def read_storage_epoch(user_id: str) -> tuple[str, dict | None]:
    """The user's storage epoch and manifest, read from storage without caches."""
    manifest, _files = _read_manifest(_normalize_user_hash(user_id))
    return (manifest["storage_epoch"] if manifest else "legacy"), manifest


def _under_account_key(file: dict, manifest: dict) -> bool:
    keyvalues = _keyvalues_of(file)
    return _is_account_version(file) and (keyvalues.get("key_epoch"), keyvalues.get("account_key_id")) == (
        str(manifest["key_epoch"]),
        manifest["account_key_id"],
    )


ROLLBACK_TOKEN_TTL_MS = 24 * 60 * 60 * 1000


def _rollback_token_matches(manifest: dict | None, token: Any) -> bool:
    """True when a rollback is pending, its reopen is less than 24 hours old, and the token hashes
    to the one that reopen stored."""
    expected = manifest.get("rollback_token_hash") if manifest and manifest.get("rollback_pending") else None
    started = manifest.get("rollback_started_at") if manifest else None
    if not isinstance(started, int) or not 0 <= now() - started < ROLLBACK_TOKEN_TTL_MS:
        return False
    if not isinstance(expected, str) or not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{64}", token):
        return False
    return hmac.compare_digest(hashlib.sha256(bytes.fromhex(token)).hexdigest(), expected)


def _account_format_data_exists(user_id: str) -> bool:
    """Any account-format chat or history version is stored (fails closed on listing errors)."""
    stored = [file for versions in _chat_versions_by_id(user_id).values() for file in versions]
    return any(_is_account_version(file) for file in [*stored, *_history_versions(user_id)])


def guard_encrypted_document_write(
    user_id: str,
    document: dict,
    *,
    chat_id: str | None = None,
    history: bool = False,
    rollback_token: Any = None,
) -> str:
    """Apply the per-epoch format rules and return the epoch. Hold storage_write_lock around the write."""
    user_id = _normalize_user_hash(user_id)
    epoch, manifest = read_storage_epoch(user_id)
    if encrypted_document_format(document) == "account":
        if manifest is None:
            raise StorageEpochError(
                409, "ACCOUNT_KEYS_NOT_ACTIVE", "Account-key storage is not active for this account.", storage_epoch=epoch
            )
        if (document["key_epoch"], document["account_key_id"]) != (manifest["key_epoch"], manifest["account_key_id"]):
            raise StorageEpochError(
                409, "ACCOUNT_KEY_MISMATCH", "This document uses another account key. Reload and try again.", storage_epoch=epoch
            )
        if history and epoch in ("committed", "retired"):
            # Readers hold only the account key now, so every listed chat that exists must be
            # current under it. Commit established this; refuse writes that would break it.
            chats = _chat_versions_by_id(user_id)
            items = document.get("items") if isinstance(document.get("items"), list) else []
            listed = {item.get("id") for item in items if isinstance(item, dict)}
            unconverted = sorted(
                chat_id for chat_id in listed if chats.get(chat_id) and not _under_account_key(chats[chat_id][0], manifest)
            )
            if unconverted:
                raise StorageEpochError(
                    409,
                    "LEGACY_CHAT_IN_HISTORY",
                    "The history lists chats that still use the wallet key. Leave them out of the history.",
                    chat_ids=unconverted,
                    storage_epoch=epoch,
                )
        return epoch
    upgrade = StorageEpochError(
        426,
        "UPGRADE_REQUIRED",
        "This account now stores chats with an account key. Update Pryv on this device to keep saving chats.",
        storage_epoch=epoch,
    )
    if epoch in ("committed", "retired"):
        raise upgrade
    # A wallet-format write never replaces an account-format version, whatever the manifest says,
    # unless it carries the secret token of the rollback in progress (its hash is in the manifest).
    # A withheld or replayed manifest therefore cannot downgrade a document.
    if not _rollback_token_matches(manifest, rollback_token):
        config_key, keyvalues, _name = _document_storage(user_id, None if history else chat_id)
        versions = _list_storage_files(config_key, keyvalues)
        if versions and _is_account_version(versions[0]):
            raise upgrade
    return epoch


def put_encrypted_document_version(
    user_id: str,
    document: dict,
    epoch: str,
    *,
    chat_id: str | None = None,
    expected_revision: int | None = None,
) -> int:
    """Store a new version of a chat (chat_id) or the history under the conditional-write rules."""
    user_id = _normalize_user_hash(user_id)
    revision = _positive_int(document.get("revision"))
    if revision is None:
        raise ValueError("document.revision must be a positive integer")
    with storage_write_lock(user_id):
        config_key, keyvalues, name = _document_storage(user_id, chat_id)
        versions = _list_storage_files(config_key, keyvalues)
        current_revision = _version_revision(versions[0]) if versions else 0
        if revision <= current_revision or expected_revision not in (None, current_revision):
            raise StorageEpochError(
                409,
                "REVISION_CONFLICT",
                "This document changed. Reload it and try again.",
                current_revision=current_revision,
            )
        file_id = _upload_storage_object(config_key, _document_keyvalues(document, keyvalues), name, document)

        # Before any migration, keep today's footprint: only the current version.
        keep = {file.get("id") for file in versions[: 0 if epoch == "legacy" else RETAINED_PRIOR_VERSIONS]}
        anchor = next((file for file in versions if not _is_account_version(file)), None)
        if epoch in ("migrating", "committed") and anchor is not None:
            keep.add(anchor.get("id"))
        _delete_storage_objects(
            [
                file
                for file in versions
                if file.get("id") not in keep or (epoch == "retired" and not _is_account_version(file))
            ]
        )
        if chat_id is None:
            _encrypted_chat_history_cache.invalidate(_scoped_cache_key("encrypted_chat_history", user_id))
        else:
            _invalidate_encrypted_chat_read_caches(user_id, chat_id)
            _encrypted_chat_payload_cache.set(
                _encrypted_chat_payload_cache_key(user_id, chat_id),
                {"document": _deep_copy_json(document), "file_id": file_id},
            )
        return revision


def _validated_manifest_wraps(draft: Any) -> tuple[int, str, list[dict]]:
    if not isinstance(draft, dict) or draft.get("version") != 1:
        raise ValueError("manifest.version must be 1")
    key_epoch = _positive_int(draft.get("key_epoch"))
    if key_epoch is None:
        raise ValueError("manifest.keyEpoch must be a positive integer")
    if not _is_hex_id(draft.get("account_key_id")):
        raise ValueError("manifest.accountKeyId must be 32 lowercase hex characters")
    wraps = draft.get("wraps")
    if not isinstance(wraps, list) or len(wraps) != 1:
        raise ValueError("manifest.wraps must hold exactly one recovery wrap")
    wrap = wraps[0]
    # The account key is wrapped by the recovery key only, never by a wallet-derived key.
    if not isinstance(wrap, dict) or wrap.get("kind") != "recovery":
        raise ValueError("manifest.wraps[0].kind must be recovery")
    if not _is_hex_id(wrap.get("wrap_id")):
        raise ValueError("manifest.wraps[0].wrapId must be 32 lowercase hex characters")
    _validate_encrypted_key_envelope(wrap, field_name="manifest.wraps[0]")
    return key_epoch, draft["account_key_id"], [
        {key: wrap[key] for key in ("kind", "wrap_id", "algorithm", "nonce", "wrapped_key", "aad")}
    ]


def _store_manifest(user_id: str, manifest: dict) -> dict:
    keyvalues = {"type": ACCOUNT_KEY_MANIFEST_TYPE, "user_id": user_id, "revision": str(manifest["revision"])}
    file_id = _upload_storage_object(
        "PNT_ENCRYPTED_CHAT_HISTORIES_GROUP_ID", keyvalues, PNT_ACCOUNT_KEY_MANIFEST_FILE_NAME, manifest
    )
    # Read the new object back before deleting older ones, so a lost upload never drops the manifest.
    stored, files = _read_manifest(user_id)
    if not files or files[0].get("id") != file_id or stored.get("revision") != manifest["revision"]:
        raise _storage_unavailable()
    _delete_storage_objects(files[1:])
    return manifest


def _revision_conflict(current_revision: int) -> StorageEpochError:
    return StorageEpochError(
        409,
        "REVISION_CONFLICT",
        "Account-key settings changed. Reload and try again.",
        current_revision=current_revision,
    )


def put_account_key_manifest(user_id: str, draft: Any, expected_revision: int) -> tuple[str, dict]:
    """Create the manifest (legacy -> migrating) or replace its recovery wrap, compare-and-swap on revision."""
    user_id = _normalize_user_hash(user_id)
    with storage_write_lock(user_id):
        current, _files = _read_manifest(user_id)
        if expected_revision != (current["revision"] if current else 0):
            raise _revision_conflict(current["revision"] if current else 0)
        key_epoch, account_key_id, wraps = _validated_manifest_wraps(draft)
        timestamp = now()
        if current is None:
            # No manifest is listed, yet account-format versions exist: storage is withholding it.
            # A second key here would strand the first key's documents and recovery wrap.
            if _account_format_data_exists(user_id):
                raise StorageEpochError(
                    409,
                    "ACCOUNT_FORMAT_DATA_EXISTS",
                    "Chats encrypted with an account key are stored, but their settings could not be read. Try again later.",
                )
            manifest = {
                "version": 1,
                "revision": 1,
                "storage_epoch": "migrating",
                "key_epoch": key_epoch,
                "account_key_id": account_key_id,
                "wraps": wraps,
                "ever_committed": False,
                "rollback_pending": False,
                "cleanup_pending": False,
                "created_at": timestamp,
                "updated_at": timestamp,
                "committed_at": None,
                "retired_at": None,
            }
        elif (key_epoch, account_key_id) != (current["key_epoch"], current["account_key_id"]):
            raise StorageEpochError(
                409, "ACCOUNT_KEY_MISMATCH", "The account key cannot change.", storage_epoch=current["storage_epoch"]
            )
        else:
            manifest = {**current, "wraps": wraps, "revision": current["revision"] + 1, "updated_at": timestamp}
        return manifest["storage_epoch"], _store_manifest(user_id, manifest)


def _parse_commit_inventory(inventory: Any) -> tuple[int, dict[str, int]]:
    if not isinstance(inventory, dict):
        raise ValueError("inventory is required to commit")
    history_revision = inventory.get("history_revision")
    if not isinstance(history_revision, int) or isinstance(history_revision, bool) or history_revision < 0:
        raise ValueError("inventory.historyRevision must be a non-negative integer")
    entries = inventory.get("chats")
    if not isinstance(entries, list):
        raise ValueError("inventory.chats must be an array")
    chats: dict[str, int] = {}
    for index, entry in enumerate(entries):
        chat_id = entry.get("chat_id") if isinstance(entry, dict) else None
        revision = _positive_int(entry.get("revision")) if isinstance(entry, dict) else None
        if not isinstance(chat_id, str) or len(chat_id) < MIN_UUID_LENGTH or chat_id in chats or revision is None:
            raise ValueError(f"inventory.chats[{index}] needs a unique chatId and a positive revision")
        chats[chat_id] = revision
    return history_revision, chats


def _verify_commit_inventory(user_id: str, manifest: dict, inventory: Any) -> None:
    history_revision, expected_chats = _parse_commit_inventory(inventory)

    def is_current(file: dict, revision: int) -> bool:
        return _under_account_key(file, manifest) and _keyvalues_of(file).get("revision") == str(revision)

    history_files = _history_versions(user_id)
    if not history_files:
        raise StorageEpochError(
            409, "INVENTORY_MISMATCH", "Commit needs a stored chat history.", mismatched_chat_ids=[], history_mismatch=True
        )
    history_ok = is_current(history_files[0], history_revision)
    item_ids = _history_item_ids(history_files[0])
    chats = _chat_versions_by_id(user_id)
    # A listed chat with no stored version (a deleted one) is ignored, as in the history guard.
    stored = {chat_id for chat_id in item_ids if chats.get(chat_id)}
    mismatched = sorted(
        chat_id
        for chat_id in stored | set(expected_chats)
        if chat_id not in expected_chats or chat_id not in stored or not is_current(chats[chat_id][0], expected_chats[chat_id])
    )
    if mismatched or not history_ok or len(item_ids) != len(set(item_ids)):
        raise StorageEpochError(
            409,
            "INVENTORY_MISMATCH",
            "Some chats changed or are not converted yet. Resume the migration.",
            mismatched_chat_ids=mismatched,
            history_mismatch=not history_ok,
        )


def _current_formats(user_id: str) -> tuple[dict[str, list[dict]], list[dict], list[str], list[str], bool, bool]:
    """Versions per chat and of the history, with the chats and history currently in each format."""
    chats = _chat_versions_by_id(user_id)
    history_files = _history_versions(user_id)
    account_chats = sorted(chat_id for chat_id, versions in chats.items() if _is_account_version(versions[0]))
    legacy_chats = sorted(chat_id for chat_id, versions in chats.items() if not _is_account_version(versions[0]))
    account_history = bool(history_files) and _is_account_version(history_files[0])
    legacy_history = bool(history_files) and not account_history
    return chats, history_files, account_chats, legacy_chats, account_history, legacy_history


def _legacy_objects_remain(user_id: str) -> bool:
    return any(not _is_account_version(file) for file in _history_versions(user_id)) or any(
        not _is_account_version(file) for versions in _chat_versions_by_id(user_id).values() for file in versions
    )


def transition_storage_epoch(
    user_id: str, transition: Any, expected_revision: int, inventory: Any = None, rollback_token_hash: Any = None
) -> tuple[str, dict | None]:
    """Apply commit, reopen, rollback or retire under the per-user storage lock."""
    allowed_from = {
        "commit": ("migrating",),
        "reopen": ("migrating", "committed"),
        "rollback": ("migrating",),
        "retire": ("committed", "retired"),
    }
    if transition not in allowed_from:
        raise ValueError("transition must be commit, reopen, rollback or retire")
    if transition == "reopen" and not (
        isinstance(rollback_token_hash, str) and re.fullmatch(r"[0-9a-f]{64}", rollback_token_hash)
    ):
        raise ValueError("reopen needs rollbackTokenHash, the hex SHA-256 of a random 32-byte token")
    user_id = _normalize_user_hash(user_id)
    with storage_write_lock(user_id):
        manifest, files = _read_manifest(user_id)
        epoch = manifest["storage_epoch"] if manifest else "legacy"
        if epoch not in allowed_from[transition]:
            raise StorageEpochError(
                409, "INVALID_TRANSITION", f"Cannot {transition} while storage is {epoch}.", storage_epoch=epoch
            )
        if expected_revision != manifest["revision"]:
            raise _revision_conflict(manifest["revision"])
        timestamp = now()

        def advance(**changes: Any) -> tuple[str, dict]:
            updated = {**manifest, **changes, "revision": manifest["revision"] + 1, "updated_at": timestamp}
            return updated["storage_epoch"], _store_manifest(user_id, updated)

        if transition == "commit":
            _verify_commit_inventory(user_id, manifest, inventory)
            return advance(
                storage_epoch="committed",
                committed_at=timestamp,
                ever_committed=True,
                rollback_pending=False,
                rollback_token_hash=None,
                rollback_started_at=None,
            )
        if transition == "reopen":
            # Rolling back starts here: wallet-format writes that carry the reopening device's token
            # may replace account-format versions.
            return advance(
                storage_epoch="migrating",
                committed_at=None,
                rollback_pending=True,
                rollback_token_hash=rollback_token_hash,
                rollback_started_at=timestamp,  # the token is honoured for 24 hours after this
            )
        chats, history_files, account_chats, legacy_chats, account_history, legacy_history = _current_formats(user_id)
        if transition == "rollback":
            # The client converts everything back first. Restoring older wallet-format copies here
            # could drop newer account-format writes, so the server never does.
            if account_chats or account_history:
                raise StorageEpochError(
                    409,
                    "ROLLBACK_INCOMPLETE",
                    "Convert these chats back to the wallet key before rolling back.",
                    chat_ids=account_chats,
                    history=account_history,
                )
            versions = [file for group in [*chats.values(), history_files] for file in group]
            # A failed delete keeps the manifest, so the retry finishes instead of leaving orphans.
            if not _delete_storage_objects([file for file in versions if _is_account_version(file)], attempt_all=True):
                raise _storage_unavailable()
            _invalidate_encrypted_user_caches(user_id)
            # Oldest manifest first, the current one last, then list again: a partial pass can never
            # expose an older epoch over wallet-format data.
            if not _delete_storage_objects(files) or _read_manifest(user_id)[1]:
                raise _storage_unavailable()
            return "legacy", None

        # retire: never delete a current version, so every chat and the history must be converted first,
        # and pre-V2 plaintext chats and job records deleted (the client's legacy cleanup) or migrated.
        legacy_plaintext = bool(
            _list_storage_files("PNT_CHATS_GROUP_ID", {"user_id": user_id})
            or _list_storage_files("PNT_CHAT_HISTORIES_GROUP_ID", {"user_id": user_id})
            or any(map(_may_hold_plaintext, _list_storage_files("PNT_PROMPT_JOBS_GROUP_ID", {"user_id": user_id})))
        )
        if legacy_chats or legacy_history or legacy_plaintext:
            raise StorageEpochError(
                409,
                "RETIRE_INCOMPLETE",
                "Convert these chats to the account key, list them in the history and delete pre-V2 plaintext chats before retiring.",
                chat_ids=legacy_chats,
                history=legacy_history,
                legacy_plaintext=legacy_plaintext,
            )
        if epoch == "committed":
            epoch, manifest = advance(storage_epoch="retired", retired_at=timestamp, cleanup_pending=True)
        elif not manifest.get("cleanup_pending"):
            return epoch, manifest
        versions = [file for group in [*chats.values(), history_files] for file in group]
        _delete_storage_objects([file for file in versions if not _is_account_version(file)], attempt_all=True)
        _invalidate_encrypted_user_caches(user_id)
        _current, manifests = _read_manifest(user_id)
        _delete_storage_objects(manifests[1:])  # older manifest objects an earlier failed delete left
        _current, remaining = _read_manifest(user_id)
        if len(remaining) != 1 or _legacy_objects_remain(user_id):
            raise _storage_unavailable()  # cleanup_pending stays set; repeating retire finishes it
        return advance(cleanup_pending=False)


def delete_chat(user_id: str, chat_id: str) -> int:
    """Legacy DELETE /chat: every plaintext object of one chat, its job records included, paginated and
    verified under the lock.

    Legacy routes never touch V2 objects. Those go only through DELETE /v2/chat, whose signature
    binds the chat (pryv-chat-ui docs/ACCOUNT_KEYS.md §7).
    """
    if (
        not isinstance(user_id, str)
        or not isinstance(chat_id, str)
        or len(user_id) < MIN_USER_ID_LENGTH
        or len(chat_id) < MIN_UUID_LENGTH
    ):
        raise ValueError("Invalid parameters.")
    try:
        with _deleting("chat-deleted", user_id, chat_id):
            return _purge_user_objects(
                user_id, [("PNT_CHATS_GROUP_ID", {"user_id": user_id, "chat_id": chat_id})]
            ) + _purge_prompt_jobs(user_id, chat_id)
    finally:
        _invalidate_chat_read_caches(user_id, chat_id)


def delete_all_chats(user_id: str, *, include_encrypted: bool = True) -> int:
    """Delete every chat object of a user and return how many objects were deleted.

    Pages through every listing under the storage lock and lists again to verify. Raises
    StorageEpochError when storage cannot be listed or objects remain, so no caller reports success.
    """
    if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
        raise ValueError("Invalid parameters.")
    groups = [("PNT_CHATS_GROUP_ID", {"user_id": user_id})]
    if include_encrypted:
        groups.append(("PNT_ENCRYPTED_CHATS_GROUP_ID", {"type": "encrypted_chat_v2", "user_id": user_id}))
    try:
        return _purge_user_objects(user_id, groups)
    finally:
        _chat_file_cache.invalidate_prefix(_scoped_cache_key("chat_file", user_id) + ":")
        _chat_payload_cache.invalidate_prefix(_scoped_cache_key("chat_payload", user_id) + ":")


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


def generate_title(clean_context: str, pii_parameters: dict[str, str] | None) -> str:
    """The beginning of the message, which is how the clients title encrypted chats. No provider is asked:
    the text can hold what the user redacted, and the user chose a provider for the chat, not for this."""
    title = multireplace(clean_context, pii_parameters or {}).strip()
    if not title:
        return "New Chat"
    return title if len(title) <= 80 else f"{title[:77]}..."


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

            replace_json(
                [chat_history_item],
                form_data=form_data,
            )
            _chat_history_cache.invalidate(_scoped_cache_key("chat_history", user_id))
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


def has_legacy_chats(user_id: str) -> bool:
    """Whether the legacy plaintext chat history lists any chat (GET /user hasLegacyChats).

    When that cannot be established the answer is true. A wrong false would let a verified-only
    client activate encrypted chat V2 and leave legacy chats out of its reach (never exposed); a
    wrong true only asks the user to finish the migration in a standard build first. One history
    read, cached like get_chat_history; never a per-chat listing.
    """
    try:
        if not ensure_chat_history_groups_initialized():
            return True
        file = get_chat_history_file(user_id)
        return file is not None and bool(_normalize_chat_history(get_json_from_cid(file["cid"])))
    except Exception:
        return True


def get_chat_history_file(user_id: str, bypass_cache: bool = False):
    """The legacy chat history file, or None. A failed lookup raises (503) instead of reading as "no
    history": a caller would save a new list with one entry. Only a lookup that succeeded is cached."""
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
            return _require_no_storage()

    files = _listed_files(
        "PNT_CHAT_HISTORIES_GROUP_ID", {"user_id": user_id}, f"get_chat_history_file({user_id})"
    )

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
    """The history file kept in the legacy chats group, or None. Raises when the lookup fails."""
    if not get_pinata_group_id("PNT_CHATS_GROUP_ID"):
        if not ensure_chat_groups_initialized():
            raise _storage_unavailable()

    files = _list_storage_files("PNT_CHATS_GROUP_ID", {"user_id": user_id})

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
    """Delete all chats for a user, their job records and the chat history file."""
    if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
        raise ValueError("Invalid parameters.")

    # Every listing is paginated and verified; a partial delete raises instead of reporting success.
    with _deleting("chats-deleted" if include_encrypted else "plaintext-deleted", user_id):
        deleted = delete_all_chats(user_id, include_encrypted=include_encrypted)
        try:
            deleted += _purge_user_objects(user_id, [("PNT_CHAT_HISTORIES_GROUP_ID", {"user_id": user_id})])
        finally:
            _chat_history_cache.invalidate(_scoped_cache_key("chat_history", user_id))
        if include_encrypted:
            deleted += delete_encrypted_chat_history_document(user_id)
        deleted += _purge_prompt_jobs(user_id, plaintext_only=not include_encrypted)
    return deleted


# ============================================================================
# region Stripe
# ============================================================================


def find_user_id_by_subscription_id(subscription_id: str) -> Optional[str]:
    """Try to locate the userId for a given Stripe subscription by scanning the subscription files group.
    This is a fallback in case a webhook lacks metadata.user_id. Raises when storage cannot tell.
    """
    if not get_pinata_group_id("PNT_USER_SUBSCRIPTIONS_GROUP_ID"):
        return _require_no_storage()
    unreadable = False
    for file in _list_storage_files("PNT_USER_SUBSCRIPTIONS_GROUP_ID", {}):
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
            unreadable = True
    if unreadable:
        raise _storage_unavailable()
    return None


def find_user_id_by_original_transaction_id(original_transaction_id: str) -> Optional[str]:
    """Locate the userId for an Apple subscription by original_transaction_id via metadata query.
    Raises when storage cannot tell: "nobody has it" would let another account claim it."""
    if not isinstance(original_transaction_id, str) or not original_transaction_id.strip():
        return None
    if not get_pinata_group_id("PNT_USER_SUBSCRIPTIONS_GROUP_ID"):
        return _require_no_storage()
    normalized_tx_id = original_transaction_id.strip()
    unreadable = False
    for file in _listed_files(
        "PNT_USER_SUBSCRIPTIONS_GROUP_ID",
        {"original_transaction_id": normalized_tx_id},
        "find_user_id_by_original_transaction_id",
    ):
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
            unreadable = True
    if unreadable:
        raise _storage_unavailable()
    return None


def find_user_id_by_app_account_token(app_account_token: str) -> Optional[str]:
    """Try to locate the userId for an Apple subscription by app_account_token.
    Used by ASSN webhooks to map notifications back to users. Raises when storage cannot tell.
    """
    if not isinstance(app_account_token, str) or len(app_account_token) < MIN_UUID_LENGTH:
        return None
    if not get_pinata_group_id("PNT_USERS"):
        return _require_no_storage()

    unreadable = False
    for file in _listed_files(
        "PNT_USERS", {"apple_app_account_token": app_account_token}, "find_user_id_by_app_account_token"
    ):
        try:
            kv = file.get("keyvalues") or {}
            uid = kv.get("user_id")
            if uid and isinstance(uid, str) and len(uid) >= MIN_USER_ID_LENGTH:
                return uid
        except Exception:
            continue

    for file in _list_storage_files("PNT_USER_SUBSCRIPTIONS_GROUP_ID", {}):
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
            unreadable = True
    if unreadable:
        raise _storage_unavailable()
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
    with storage_write_lock(user_id):
        _forget_cached_profile(user_id)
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

        # A customer can have several subscriptions over time, and events about any of them arrive late or
        # out of order. The end of one, or a sandbox purchase, never replaces another one that still runs.
        def standing(of_provider: str, of_status: str | None, terms: dict) -> int:
            """3 gives access and renews, 2 gives access until it ends, 1 is unpaid but still billed, 0 has ended."""
            if _subscription_status_has_entitlement(of_provider, of_status):
                return 2 if terms.get("cancel_at_period_end") or terms.get("auto_renew_status") is False else 3
            return 0 if str(of_status or "").lower() in ENDED_SUBSCRIPTION_STATUSES else 1

        other_subscription = False
        if isinstance(existing_data, dict):
            stored_provider = existing_data.get("provider") or "stripe"
            stored_id, incoming_id = (
                (existing_data.get("original_transaction_id"), original_transaction_id)
                if provider == "apple"
                else (existing_data.get("subscription_id"), subscription_id)
            )
            other_subscription = stored_provider != provider or (
                not {stored_id, incoming_id} & {None, "", "0"} and str(stored_id) != str(incoming_id)
            )
            from_sandbox = (
                provider == "apple"
                and _normalize_apple_environment_name((webhook_data or {}).get("environment")) == "Sandbox"
                and not (stored_provider == "apple" and _apple_subscription_environment(existing_data) == "Sandbox")
            )
            stored_standing = standing(stored_provider, existing_data.get("status"), existing_data)
            if other_subscription and stored_standing and (
                from_sandbox or stored_standing > standing(provider, status, webhook_data or {})
            ):
                runtime_log(
                    "subscription.save.other_subscription_skip",
                    {
                        "uid_ref": compact_id(user_id),
                        "existing_provider": stored_provider,
                        "existing_status": existing_data.get("status"),
                        "incoming_provider": provider,
                        "incoming_status": status,
                        "incoming_sub_ref": compact_id(subscription_id, 10, 4),
                    },
                    level="WARNING",
                )
                return existing_data

            # Without a Stripe key nobody can say what is true now, so the newest event counts. Of two from
            # the same second, the one that keeps the plan on does: a purchase sends several at once.
            if not other_subscription and (webhook_data or {}).get("events_only"):
                said_at, heard_at = webhook_data["event_created"], existing_data.get("stripe_event_created") or 0
                if said_at < heard_at or (
                    said_at == heard_at and standing(provider, status, webhook_data) < stored_standing
                ):
                    return existing_data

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

            if existing_provider == "apple" and not other_subscription:
                existing_has_entitlement = _subscription_status_has_entitlement(
                    "apple",
                    existing_data.get("status"),
                )
                incoming_has_entitlement = _subscription_status_has_entitlement(
                    "apple",
                    status,
                )
                existing_period_end = _subscription_record_period_end({**existing_data, "cancel_at": None})
                incoming_period_end = _subscription_record_period_end(
                    webhook_data if isinstance(webhook_data, dict) else None
                )
                # Apple dates what it signs. An older statement says nothing new, and the end of an earlier
                # period says nothing about the current one. The end of the stored period itself (expired,
                # refunded, revoked) always counts, and so does a live answer of the App Store.
                live_answer = bool((webhook_data or {}).get("last_reconciled_at"))
                signed_at = _coerce_epoch_ms((webhook_data or {}).get("last_seen_at"))
                last_signed_at = _coerce_epoch_ms(existing_data.get("last_seen_at"))
                signed_before = bool(signed_at and last_signed_at and signed_at < last_signed_at)
                earlier_period = existing_has_entitlement and not incoming_has_entitlement and (
                    incoming_period_end is None
                    or (existing_period_end is not None and incoming_period_end < existing_period_end)
                )
                if not live_answer and (signed_before or earlier_period):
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

        if str(status or "").lower() in ENDED_SUBSCRIPTION_STATUSES and _account_stays_deleted(user_id):
            # The subscription that outlived its account has ended too: there is nothing left to manage.
            if provider == "apple" or (existing_data or {}).get("subscription_id") in (None, subscription_id):
                _purge_user_objects(user_id, [("PNT_USER_SUBSCRIPTIONS_GROUP_ID", {"user_id": user_id})])
                _subscription_cache.invalidate(_scoped_cache_key("subscription", user_id))
            return {"subscription_id": subscription_id, "status": status, "provider": provider}

        # Start from previous data to avoid zeroing-out fields when webhook omits them
        subscription_record = {} if other_subscription else dict(existing_data or {})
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

            if webhook_data.get("events_only"):
                subscription_record["stripe_event_created"] = webhook_data["event_created"]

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
                        "stripe_event_created",
                        "wallet_address",  # For minting on renewals
                    ]
                }

            if _meaningful(existing_data) == _meaningful(subscription_record):
                dbg_stripe(f"🛑 No changes detected for {user_id}, skipping save")
                # Still perform cleanup to reduce duplicates if any
                if existing_file:
                    remove_older_subscription_files(user_id, keep_file_id=existing_file.get("id"))
                _recent_event_seen(user_id, idem_key, now_ms, saved=True)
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
            saved_file_id = replace_json(
                subscription_record,
                form_data={
                    "network": PNT_NETWORK,
                    "group_id": get_pinata_group_id("PNT_USER_SUBSCRIPTIONS_GROUP_ID"),
                    "keyvalues": json.dumps(subscription_keyvalues),
                    "name": PNT_STRIPE_SUB_FILE_NAME,
                },
                old_file_id=existing_file["id"] if existing_file else None,
            )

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

        _recent_subscription_events[user_id].clear()  # only what is stored now can be a duplicate
        _recent_event_seen(user_id, idem_key, now_ms, saved=True)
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

    # A failed lookup raises (503): it must not tell a paying user that there is no subscription. Nor may one
    # that comes while the enclave still looks up its groups (see get_user_file).
    if not get_pinata_group_id("PNT_USER_SUBSCRIPTIONS_GROUP_ID"):
        if not os.environ.get("PNT_JWT"):
            return _require_no_storage()
        if not _ensure_groups_initialized(["PNT_USER_SUBSCRIPTIONS_GROUP_ID"], "Subscription"):
            raise _storage_unavailable()
    files = _listed_files(
        "PNT_USER_SUBSCRIPTIONS_GROUP_ID", {"user_id": user_id}, f"get_user_subscription_file({user_id})"
    )

    if len(files) == 0:
        _subscription_cache.set(cache_key, "__NONE__")
        runtime_log(
            "subscription.file_lookup.empty",
            {
                "uid_ref": compact_id(user_id),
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
            # The paid period ended after the last word from Stripe or Apple. Their message about the renewal
            # or the end can get lost, so ask them once.
            paid_until, heard_at = user_subscription.get("current_period_end"), user_subscription.get("updated_at")
            if paid_until and heard_at and heard_at < paid_until < now():
                need_periods = True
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
    paid_until = user_subscription.get("current_period_end")
    if (
        is_active and provider == "stripe" and paid_until and now() > paid_until + stripe_links.SILENCE_LIMIT_MS
        and stripe_links.payment_links()
    ):
        is_active, status = False, "past_due"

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


@_one_change_at_a_time
def remove_user_subscription(user_id: str, subscription_id: str | None = None):
    """Remove user subscription record (when cancelled/expired). With `subscription_id`, only when the
    record is that Stripe subscription: the customer may have another one by now."""
    if not isinstance(user_id, str) or len(user_id) < MIN_USER_ID_LENGTH:
        raise ValueError("Invalid user_id")

    # Normalize wallet input to stored hash format
    user_id = _normalize_user_hash(user_id)

    subscription_file = get_user_subscription_file(user_id)
    if subscription_file and subscription_id:
        record = _load_json_object(subscription_file)
        if (record.get("provider") or "stripe") != "stripe" or record.get("subscription_id") != subscription_id:
            return

    _recent_subscription_events.pop(user_id, None)
    if subscription_file:
        _purge_user_objects(user_id, [("PNT_USER_SUBSCRIPTIONS_GROUP_ID", {"user_id": user_id})])
        _subscription_cache.invalidate(_scoped_cache_key("subscription", user_id))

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


class UserLookupError(Exception):
    """The user record could not be read. Never answered with a default user: saving one would
    reset the tier and the encrypted-chat flag."""


def get_user(user_id: str) -> tuple[User, str | None]:
    """The user record, or a new default user when none is listed. Fails closed (UserLookupError)
    when the record cannot be read. The default for an account that already stores encrypted chats
    (a new account before its record exists, or a withheld listing) carries the encrypted-chat flag,
    so saving it can never turn the account back to plaintext (docs/ACCOUNT_KEYS.md §7)."""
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
        user = create_new_user()
        if get_pinata_group_id("PNT_USERS"):
            # A deleted account whose plan is still paid for goes on where it was.
            plan_file = get_user_subscription_file(user_id, bypass_cache=True)
            user.update((_load_json_object(plan_file).get("usage_before_deletion") or {}) if plan_file else {})
            if has_encrypted_chat_data(user_id):
                user["encrypted_chat_v2_enabled"] = True
                user["encrypted_chat_v2_enabled_at"] = now()
        return (user, None)

    try:
        user: User = get_json_from_cid(file["cid"])
        if not isinstance(user, dict):
            raise ValueError("user record is not an object")
    except Exception as e:
        dbg(f"get_user transport error: {e}")
        # Fail closed: a default user saved by any caller would reset the account.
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
        raise UserLookupError("The user record could not be read.") from e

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

    # The enclave takes requests while its groups are still being looked up. A default user returned
    # then, and saved later, would reset the account.
    users_group = get_pinata_group_id("PNT_USERS")
    if not users_group:
        if not os.environ.get("PNT_JWT") or not _ensure_groups_initialized(["PNT_USERS"], "User"):
            return _require_no_storage()
        users_group = get_pinata_group_id("PNT_USERS")
    try:
        res = pinata_httpx.get(
            f"{PNT_BASE_URL}/files/{PNT_NETWORK}",
            params={
                "group": users_group,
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
        raise UserLookupError("The user record could not be listed.") from e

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
        raise UserLookupError("The user record could not be listed.")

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

    if old_file_id is None and _account_stays_deleted(user_id):
        return None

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


ACCOUNT_DELETED_TYPE = "account_deleted"


def account_deleted_at(user_id: str) -> int | None:
    """When the account was last deleted (ms), also after its owner signed up again. Access that was
    approved for MCP apps before then is over."""
    user_id = _normalize_user_hash(user_id)
    if not get_pinata_group_id("PNT_USERS"):
        return None
    markers = _listed_files("PNT_USERS", {"type": ACCOUNT_DELETED_TYPE, "deleted_user_id": user_id}, "account_deleted_at")
    return _positive_int(_load_json_object(markers[0]).get("deleted_at")) if markers else None


def _account_stays_deleted(user_id: str) -> bool:
    """True for a deleted account while someone other than its owner writes: a late webhook, an old
    checkout link. Such a write must not create the account again. Its owner may, by signing in."""
    if _storage_writer.get()[1] == user_id or not get_pinata_group_id("PNT_USERS"):
        return False
    return get_user_file(user_id) is None and bool(
        _listed_files("PNT_USERS", {"type": ACCOUNT_DELETED_TYPE, "deleted_user_id": user_id}, "account_deleted")
    )


def is_user_encrypted_chat_v2_enabled(user_id: str) -> bool:
    validate_user_id(user_id)
    user_id = _normalize_user_hash(user_id)
    user, _old_user_file_id = get_user(user_id)
    return is_encrypted_chat_only(user_id, user)


def is_encrypted_chat_only(user_id: str, user: dict) -> bool:
    """True when the account's chats must stay encrypted: the V2 flag was ever set, or it stores
    any encrypted history or account-key manifest. Fails closed with StorageEpochError (503)."""
    if user.get("encrypted_chat_v2_enabled") or isinstance(user.get("encrypted_chat_v2_enabled_at"), int):
        return True
    return has_encrypted_chat_data(user_id)


def has_encrypted_chat_data(user_id: str) -> bool:
    """Any stored encrypted history version or account-key manifest. Raises 503 when the group
    cannot be resolved or listed, never reading as "none"."""
    user_id = _normalize_user_hash(user_id)
    return bool(_list_storage_files("PNT_ENCRYPTED_CHAT_HISTORIES_GROUP_ID", {"user_id": user_id}))


@_one_change_at_a_time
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
        # Activation also leaves a marker in encrypted storage, so the account stays encrypted-only
        # even if its user record is later withheld before any chat exists (§7).
        marker = {"type": ENCRYPTED_CHAT_V2_MARKER_TYPE, "user_id": user_id}
        if not _list_storage_files("PNT_ENCRYPTED_CHAT_HISTORIES_GROUP_ID", marker):
            _upload_storage_object(
                "PNT_ENCRYPTED_CHAT_HISTORIES_GROUP_ID", marker, "encrypted-chat-v2.json", {"activated_at": timestamp}
            )
    elif "encrypted_chat_v2_enabled_at" in user:
        user["encrypted_chat_v2_enabled_at"] = None
        changed = True

    if changed:
        save_user(user, user_id, old_user_file_id)
    return user


def get_or_create_user_apple_app_account_token(user_id: str) -> str:
    return get_user_apple_app_account_token(user_id) or _create_user_apple_app_account_token(user_id)


@_one_change_at_a_time
def _create_user_apple_app_account_token(user_id: str) -> str:
    validate_user_id(user_id)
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


@_one_change_at_a_time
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
    """Delete everything ACCOUNT_DATA_GROUPS holds of the account, under one storage lock, so no storage
    write lands between its steps. Requests and jobs that began before it ended can write nothing back.

    Billing is not touched: nothing here cancels a Stripe or Apple subscription, and the prepaid balance
    and its ledger stay. The subscription record goes only once the subscription has ended; until then
    its owner needs it to reach the billing portal. `remaining` says what is left.

    Returns {"success": bool, "deleted": {...}, "remaining": {...}, "errors": [...]}. When something
    could not be deleted, success is False and calling it again finishes the rest.
    """
    validate_user_id(user_id)
    with storage_write_lock(user_id), _deleting("account-deleted", user_id):
        return _delete_user_account_locked(user_id)


def _delete_user_account_locked(user_id: str) -> dict:
    deleted: dict[str, Any] = {
        "chats": 0, "chat_history": False, "subscription": False, "user": False, "api_keys": 0, "prompt_jobs": 0,
    }
    remaining: dict[str, Any] = {}
    errors: list[str] = []

    def step(what: str, action) -> Any:
        try:
            return action()
        except Exception as exc:
            dbg(f"❌ Error deleting {what}: {exc}")
            errors.append(f"Could not delete {what}.")
            return None

    def api_keys() -> int:
        group = ("PNT_API_KEYS_GROUP_ID", {"user_id": user_id})
        files = _list_storage_files(*group)
        count = _purge_user_objects(user_id, [group])
        for file in files:  # every worker drops its cached verification
            _mark_event("api-key-revoked", str(_keyvalues_of(file).get("key_index_hash")))
        return count

    def chat_history() -> bool:
        # Every version, paginated and verified. The account-key manifest goes last, below.
        _purge_user_objects(user_id, [("PNT_CHAT_HISTORIES_GROUP_ID", {"user_id": user_id})])
        delete_encrypted_chat_history_document(user_id)
        return True

    def subscription() -> bool:
        file = get_user_subscription_file(user_id, bypass_cache=True)
        record = _load_json_object(file) if file else {}
        status = str(record.get("status") or "").lower()
        if file and status not in ENDED_SUBSCRIPTION_STATUSES:
            remaining["subscription"] = {
                "provider": record.get("provider") or "stripe",
                "status": status or None,
                "cancel_at_period_end": bool(record.get("cancel_at_period_end")),
                "current_period_end": record.get("current_period_end"),
            }
            # Its owner can sign in again. Without this, every deletion would start a new monthly cap (get_user).
            _forget_cached_profile(user_id)
            user, _file_id = get_user(user_id)
            record["usage_before_deletion"] = {key: user[key] for key in ("usd_spent_in_period", "period_begin_time")}
            replace_json(
                record,
                form_data={
                    "network": PNT_NETWORK,
                    "group_id": get_pinata_group_id("PNT_USER_SUBSCRIPTIONS_GROUP_ID"),
                    "keyvalues": json.dumps(_keyvalues_of(file)),
                    "name": PNT_STRIPE_SUB_FILE_NAME,
                },
                old_file_id=file["id"],
            )
            return False
        _purge_user_objects(user_id, [("PNT_USER_SUBSCRIPTIONS_GROUP_ID", {"user_id": user_id})])
        return True

    def profile() -> bool:
        # A marker without any other data, so that a late webhook does not create the account again.
        marker = {"type": ACCOUNT_DELETED_TYPE, "deleted_user_id": user_id}
        older = _list_storage_files("PNT_USERS", marker)
        _upload_storage_object("PNT_USERS", marker, "account-deleted.json", {"deleted_at": now()})
        _delete_storage_objects(older, attempt_all=True)
        # Every record, not just the newest: parallel prompts can leave more than one.
        _purge_user_objects(user_id, [("PNT_USERS", {"user_id": user_id})])
        return True

    deleted["api_keys"] = step("API keys", api_keys) or 0
    deleted["chats"] = step("chats", lambda: delete_all_chats(user_id)) or 0
    deleted["chat_history"] = bool(step("the chat history", chat_history))
    deleted["prompt_jobs"] = step("prompt job records", lambda: _purge_prompt_jobs(user_id)) or 0
    deleted["subscription"] = bool(step("the subscription record", subscription))
    deleted["user"] = bool(step("the profile", profile))

    # The account-key manifest goes last, and only once everything else is gone, so a retry still
    # finds the storage epoch that protects any document left behind.
    if not errors:
        step("the account keys", lambda: _purge_user_objects(
            user_id,
            # The manifest, then the activation marker and anything else left in that group.
            [
                ("PNT_ENCRYPTED_CHAT_HISTORIES_GROUP_ID", {"type": ACCOUNT_KEY_MANIFEST_TYPE, "user_id": user_id}),
                ("PNT_ENCRYPTED_CHAT_HISTORIES_GROUP_ID", {"user_id": user_id}),
            ],
        ))

    try:
        account, file_id = get_api_account(user_id, bypass_cache=True)
        if file_id:
            remaining["api_credit_microusd"] = int(account.get("balance_microusd") or 0)
    except StorageEpochError:
        remaining["api_credit_microusd"] = None  # there may be one: it could not be read

    for cache, key in (
        (_chat_history_cache, "chat_history"), (_subscription_cache, "subscription"), (_user_cache, "user"),
    ):
        cache.invalidate(_scoped_cache_key(key, user_id))
    return {"success": not errors, "deleted": deleted, "remaining": remaining, "errors": errors}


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
            return _require_no_storage()

    files = _listed_files(
        "PNT_PROMPT_JOBS_GROUP_ID", {"type": "prompt_job", "job_id": job_id}, f"get_prompt_job_file({job_id})"
    )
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
    """The job file for a request id, or None. A failed lookup raises instead of reading as
    "no job", so the status route never answers 404 for a lookup it could not make."""
    if not isinstance(request_id, str) or len(request_id) < 8:
        raise ValueError("Invalid request_id")

    cache_key = _scoped_cache_key("prompt_job_by_request", request_id)
    if not bypass_cache:
        cached = _prompt_job_cache.get(cache_key)
        if cached is not None:
            return cached if cached != "__NONE__" else None

    if not get_pinata_group_id("PNT_PROMPT_JOBS_GROUP_ID"):
        if not ensure_pinata_groups_initialized():
            raise RuntimeError("prompt job storage is not configured")

    files = _listed_files(
        "PNT_PROMPT_JOBS_GROUP_ID",
        {"type": "prompt_job", "request_id": request_id},
        f"get_prompt_job_file_by_request_id({request_id})",
    )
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
        if job.get("encryptedChatV2") is True and not {"assistantMessage", "outputText", "outputPreview"} & job.keys():
            kv["format"] = "v2"  # no plaintext in it (_may_hold_plaintext)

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
    """The stored JSON. Raises 503 unless the download succeeded: an error body is not the content."""
    cached_json = _cid_json_cache.get(cid)
    if cached_json is not None:
        return _deep_copy_json(cached_json)
    try:
        return _download_json(cid)
    except StorageEpochError:
        raise
    except Exception as exc:
        raise _storage_unavailable() from exc


def _download_json(cid: str):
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
    if not 200 <= res.status_code < 300:
        raise _storage_unavailable()
    data = res.json()
    raw = getattr(res, "content", None)
    size = len(raw) if isinstance(raw, (bytes, bytearray)) else len(str(getattr(res, "text", "")))
    _cid_json_cache.set(cid, _deep_copy_json(data), size)
    return data


def save_json(json_data: dict, form_data: dict):
    if _is_late_write(form_data):
        raise DataDeletedError()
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
    if res.status_code == 200 and _is_late_write(form_data):
        # Deleted during the upload, perhaps after the deletion listed what to remove: take it back.
        with contextlib.suppress(Exception):
            pinata_httpx.delete(f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{res.json()['data']['id']}")
        raise DataDeletedError()
    return res


def replace_json(
    json_data: dict,
    form_data: dict,
    old_file_id: str = None,
):
    """Upload a new version, then delete the old one. Raises 503 when the upload did not succeed, so
    no caller reports or caches a version that is not stored."""
    save_file_id = None

    # Upload the new JSON
    if json_data:  # Upload only non-empty JSONs
        t0 = time.time()
        try:
            save_res = save_json(json_data=json_data, form_data=form_data)
            save_file_id = save_res.json()["data"]["id"] if save_res.status_code == 200 else None
        except StorageEpochError:
            raise
        except Exception as exc:
            raise _storage_unavailable() from exc
        if not save_file_id:
            raise _storage_unavailable()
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
    if old_file_id:
        tdel0 = time.time()
        try:
            deleted = pinata_httpx.delete(
                f"{PNT_BASE_URL}/files/{PNT_NETWORK}/{old_file_id}"
            ).status_code in (200, 204, 404)
        except Exception:
            deleted = False
        # A leftover older version is harmless next to a newer one, but not when it was the change.
        if not deleted and not json_data:
            raise _storage_unavailable()
        try:
            dbg("pinata.replace_delete_ms", int((time.time() - tdel0) * 1000))
        except Exception:
            pass

    return save_file_id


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
