from __future__ import annotations

from collections import deque
import contextlib
from functools import wraps
import hashlib
import hmac
import math
import os
import threading
import time
from typing import Any, Callable

from flask import current_app, jsonify, request

from api_key_functions import compute_api_key_index_hash, is_tagged_api_key, verify_api_key_bcrypt
from pinata import (
    StorageEpochError,
    api_key_index_hashes,
    api_key_revoked_at,
    get_api_key_by_index_hash,
    storage_request_authenticated,
    touch_api_key_last_used,
)

_DEFAULT_GET_API_KEY_BY_INDEX_HASH = get_api_key_by_index_hash
_DEFAULT_TOUCH_API_KEY_LAST_USED = touch_api_key_last_used

_API_KEY_CACHE_SECRET = os.urandom(32)
_API_KEY_CACHE_TTL_MS = 60_000
_API_KEY_CACHE_MAX = 1024
_API_KEY_CACHE_LOCK = threading.Lock()
_VERIFIED_API_KEY_CACHE: dict[str, tuple[int, dict[str, Any]]] = {}

# Looking up a made-up key costs a call to the storage provider, which limits the calls of all users
# together. Each worker looks up at most this many keys a minute that turn out not to exist. Keys that
# carry this server's tag, or were verified in this worker before, are always looked up. Beyond the limit,
# one listing a minute tells which keys exist: made-up ones must not keep the owners of untagged keys out.
_UNKNOWN_KEY_LOOKUPS_PER_MINUTE = 30
_UNKNOWN_KEY_LOOKUPS: deque[float] = deque()
_KNOWN_KEYS: set[str] = set()  # _api_key_cache_key of the untagged ones
_LISTED_KEYS: tuple[float, frozenset[str]] = (-math.inf, frozenset())  # when, and the index hashes

_TOUCH_DEBOUNCE_MS = 5 * 60 * 1000
_TOUCH_CACHE_LOCK = threading.Lock()
_LAST_TOUCH_SENT_MS: dict[str, int] = {}


def _api_key_cache_key(index_hash: str, api_key: str) -> str:
    mac = hmac.new(_API_KEY_CACHE_SECRET, api_key.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{index_hash}:{mac}"


def invalidate_api_key_cache(key_index_hash: str | None = None, key_id: str | None = None) -> None:
    with _API_KEY_CACHE_LOCK:
        if not key_index_hash and not key_id:
            _VERIFIED_API_KEY_CACHE.clear()
            return
        to_delete = [
            k
            for k, (_exp, rec) in _VERIFIED_API_KEY_CACHE.items()
            if (key_index_hash and k.startswith(f"{key_index_hash}:"))
            or (key_id and rec.get("key_id") == key_id)
        ]
        for k in to_delete:
            _VERIFIED_API_KEY_CACHE.pop(k, None)


def _reset_api_key_auth_caches_for_testing() -> None:
    global _LISTED_KEYS
    _LISTED_KEYS = (-math.inf, frozenset())
    invalidate_api_key_cache()
    with _TOUCH_CACHE_LOCK:
        _LAST_TOUCH_SENT_MS.clear()
    _UNKNOWN_KEY_LOOKUPS.clear()
    _KNOWN_KEYS.clear()


def _reserve_unknown_key_lookup() -> bool:
    with _API_KEY_CACHE_LOCK:
        minute_ago = time.monotonic() - 60
        while _UNKNOWN_KEY_LOOKUPS and _UNKNOWN_KEY_LOOKUPS[0] <= minute_ago:
            _UNKNOWN_KEY_LOOKUPS.popleft()
        if len(_UNKNOWN_KEY_LOOKUPS) >= _UNKNOWN_KEY_LOOKUPS_PER_MINUTE:
            return False
        _UNKNOWN_KEY_LOOKUPS.append(time.monotonic())
        return True


def _is_listed_key(index_hash: str) -> bool:
    global _LISTED_KEYS
    with _API_KEY_CACHE_LOCK:
        due = time.monotonic() - _LISTED_KEYS[0] > 60
        if due:  # the other threads go on with the last listing
            _LISTED_KEYS = (time.monotonic(), _LISTED_KEYS[1])
    if due:
        with contextlib.suppress(StorageEpochError):
            _LISTED_KEYS = (time.monotonic(), api_key_index_hashes())
    return index_hash in _LISTED_KEYS[1]


def _debounced_touch_api_key_last_used(key_rec: dict[str, Any]) -> None:
    if touch_api_key_last_used is not _DEFAULT_TOUCH_API_KEY_LAST_USED:
        touch_api_key_last_used(key_rec)  # type: ignore[arg-type]
        return
    key_id = str(key_rec.get("key_id") or key_rec.get("key_index_hash") or "")
    if not key_id:
        return
    now_ms = int(time.time() * 1000)
    with _TOUCH_CACHE_LOCK:
        prev = _LAST_TOUCH_SENT_MS.get(key_id, 0)
        if (now_ms - prev) < _TOUCH_DEBOUNCE_MS:
            return
        _LAST_TOUCH_SENT_MS[key_id] = now_ms
        if len(_LAST_TOUCH_SENT_MS) > 2048:
            cutoff = now_ms - _TOUCH_DEBOUNCE_MS
            stale = [k for k, ts in _LAST_TOUCH_SENT_MS.items() if ts < cutoff]
            for k in stale:
                _LAST_TOUCH_SENT_MS.pop(k, None)
    rec_copy = dict(key_rec)
    app = current_app._get_current_object()

    def _run():
        try:
            with app.app_context():
                touch_api_key_last_used(rec_copy)  # type: ignore[arg-type]
        except Exception:
            pass

    threading.Thread(target=_run, name="api-key-last-used", daemon=True).start()


def _openai_auth_error(message: str, code: str, http_status: int = 401):
    return (
        jsonify(
            {
                "error": {
                    "message": message,
                    "type": "authentication_error",
                    "code": code,
                }
            }
        ),
        http_status,
    )


def require_api_key(f: Callable[..., Any]):
    """Flask decorator that validates API key from Authorization header."""

    @wraps(f)
    def decorated_function(*args, **kwargs):
        auth_header = request.headers.get("Authorization")
        if not auth_header or not auth_header.startswith("Bearer "):
            return _openai_auth_error("Missing or invalid API key", "missing_api_key", 401)

        api_key = auth_header[len("Bearer ") :].strip()
        if not api_key:
            return _openai_auth_error("Missing or invalid API key", "missing_api_key", 401)

        try:
            index_hash = compute_api_key_index_hash(api_key)
        except Exception:
            return _openai_auth_error("Missing or invalid API key", "invalid_api_key", 401)

        now_ms = int(time.time() * 1000)
        cache_enabled = (
            get_api_key_by_index_hash is _DEFAULT_GET_API_KEY_BY_INDEX_HASH
            and compute_api_key_index_hash.__module__ == "api_key_functions"
        )
        cache_key = _api_key_cache_key(index_hash, api_key) if cache_enabled else None

        key_rec: dict[str, Any] | None = None
        known = is_tagged_api_key(api_key) or cache_key in _KNOWN_KEYS
        if cache_key is not None:
            with _API_KEY_CACHE_LOCK:
                cached = _VERIFIED_API_KEY_CACHE.get(cache_key)
                if cached is not None:
                    exp_ms, cached_rec = cached
                    # Verified before the owner revoked it, in this worker or another: check again.
                    revoked = api_key_revoked_at(index_hash) >= exp_ms - _API_KEY_CACHE_TTL_MS
                    if now_ms < exp_ms and not revoked:
                        key_rec = cached_rec
                    else:
                        _VERIFIED_API_KEY_CACHE.pop(cache_key, None)

        if key_rec is None:
            reserved = known or _reserve_unknown_key_lookup()
            if not reserved and not _is_listed_key(index_hash):
                response, status = _openai_auth_error("Too many requests with unknown API keys. Try again later.", "rate_limited", 429)
                response.headers["Retry-After"] = "60"
                return response, status
            try:
                key_rec, _file_id = get_api_key_by_index_hash(index_hash)
            except StorageEpochError as exc:  # the key may be valid: 401 would tell its owner otherwise
                error = {"message": str(exc), "type": "api_error", "code": "storage_unavailable"}
                return jsonify({"error": error}), exc.status
            if not key_rec:
                return _openai_auth_error("Missing or invalid API key", "invalid_api_key", 401)
            if not known:
                with _API_KEY_CACHE_LOCK:
                    if reserved and _UNKNOWN_KEY_LOOKUPS:
                        _UNKNOWN_KEY_LOOKUPS.pop()  # it exists after all
                    if len(_KNOWN_KEYS) >= 4096:
                        _KNOWN_KEYS.clear()
                    if cache_key is not None:
                        _KNOWN_KEYS.add(cache_key)

            if not key_rec.get("is_active"):
                return _openai_auth_error("API key is inactive", "inactive_api_key", 401)

            expires_at = key_rec.get("expires_at") or key_rec.get("expiresAt")
            if isinstance(expires_at, (int, float)) and int(expires_at) > 0:
                if int(expires_at) <= now_ms:
                    return _openai_auth_error("API key expired", "api_key_expired", 401)

            bcrypt_hash = key_rec.get("key_bcrypt_hash")
            if bcrypt_hash:
                try:
                    if not verify_api_key_bcrypt(api_key, bcrypt_hash):
                        return _openai_auth_error("Missing or invalid API key", "invalid_api_key", 401)
                except Exception:
                    # If bcrypt isn't installed or verify fails unexpectedly, treat as invalid
                    return _openai_auth_error("Missing or invalid API key", "invalid_api_key", 401)

            if cache_key is not None:
                with _API_KEY_CACHE_LOCK:
                    if len(_VERIFIED_API_KEY_CACHE) >= _API_KEY_CACHE_MAX:
                        expired = [k for k, (exp, _r) in _VERIFIED_API_KEY_CACHE.items() if exp <= now_ms]
                        for k in expired:
                            _VERIFIED_API_KEY_CACHE.pop(k, None)
                        if len(_VERIFIED_API_KEY_CACHE) >= _API_KEY_CACHE_MAX:
                            oldest = min(_VERIFIED_API_KEY_CACHE.items(), key=lambda item: item[1][0])[0]
                            _VERIFIED_API_KEY_CACHE.pop(oldest, None)
                    _VERIFIED_API_KEY_CACHE[cache_key] = (now_ms + _API_KEY_CACHE_TTL_MS, dict(key_rec))
        else:
            if not key_rec.get("is_active"):
                return _openai_auth_error("API key is inactive", "inactive_api_key", 401)
            expires_at = key_rec.get("expires_at") or key_rec.get("expiresAt")
            if isinstance(expires_at, (int, float)) and int(expires_at) > 0 and int(expires_at) <= now_ms:
                return _openai_auth_error("API key expired", "api_key_expired", 401)

        # Attach context for downstream handlers
        request.api_key_ctx = {
            "key_id": key_rec.get("key_id"),
            "user_id": key_rec.get("account_user_id"),
            "rate_limit_rpm": key_rec.get("rate_limit_rpm"),
            "rate_limit_tpm": key_rec.get("rate_limit_tpm"),
            "daily_spend_limit_usd": key_rec.get("daily_spend_limit_usd"),
            "model_allowlist": key_rec.get("metadata", {}).get("allowed_models"),
        }

        storage_request_authenticated(str(key_rec.get("account_user_id") or ""))
        try:
            _debounced_touch_api_key_last_used(key_rec)
        except Exception:
            pass

        return f(*args, **kwargs)

    return decorated_function


