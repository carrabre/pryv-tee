from __future__ import annotations

from functools import wraps
import time
from typing import Any, Callable

from flask import jsonify, request

from api_key_functions import compute_api_key_index_hash, verify_api_key_bcrypt
from pinata import get_api_key_by_index_hash, touch_api_key_last_used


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

        key_rec, _file_id = get_api_key_by_index_hash(index_hash)
        if not key_rec:
            return _openai_auth_error("Missing or invalid API key", "invalid_api_key", 401)

        if not key_rec.get("is_active"):
            return _openai_auth_error("API key is inactive", "inactive_api_key", 401)

        expires_at = key_rec.get("expires_at") or key_rec.get("expiresAt")
        if isinstance(expires_at, (int, float)) and int(expires_at) > 0:
            now_ms = int(time.time() * 1000)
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

        # Attach context for downstream handlers
        request.api_key_ctx = {
            "key_id": key_rec.get("key_id"),
            "user_id": key_rec.get("account_user_id"),
            "rate_limit_rpm": key_rec.get("rate_limit_rpm"),
            "rate_limit_tpm": key_rec.get("rate_limit_tpm"),
            "daily_spend_limit_usd": key_rec.get("daily_spend_limit_usd"),
            "model_allowlist": key_rec.get("metadata", {}).get("allowed_models"),
        }

        try:
            touch_api_key_last_used(key_rec)
        except Exception:
            pass

        return f(*args, **kwargs)

    return decorated_function


