from __future__ import annotations

import hashlib
import os
import secrets


API_KEY_PREFIX = "pryv_"


def generate_api_key() -> tuple[str, str, str | None]:
    """
    Generate an API key and return (plain_key, key_index_hash, key_bcrypt_hash).
    The bcrypt hash is optional and may be None (if bcrypt isn't installed).
    """
    plain = f"{API_KEY_PREFIX}{secrets.token_hex(32)}"  # 64 hex chars
    index_hash = compute_api_key_index_hash(plain)
    bcrypt_hash = None
    try:
        bcrypt_hash = bcrypt_hash_api_key(plain)
    except Exception:
        bcrypt_hash = None
    return (plain, index_hash, bcrypt_hash)


def compute_api_key_index_hash(key: str) -> str:
    pepper = os.environ.get("API_KEY_INDEX_PEPPER")
    if not pepper:
        raise RuntimeError("API_KEY_INDEX_PEPPER not configured")
    if not isinstance(key, str) or not key:
        raise ValueError("Invalid api key")
    payload = (pepper + key).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def bcrypt_hash_api_key(key: str) -> str:
    """
    Optional defense-in-depth. Not used for lookup.
    Requires bcrypt dependency.
    """
    import bcrypt  # type: ignore

    rounds = int(os.environ.get("API_KEY_BCRYPT_ROUNDS", "12"))
    salt = bcrypt.gensalt(rounds)
    return bcrypt.hashpw(key.encode("utf-8"), salt).decode("utf-8")


def verify_api_key_bcrypt(key: str, key_bcrypt_hash: str) -> bool:
    import bcrypt  # type: ignore

    if not isinstance(key_bcrypt_hash, str) or not key_bcrypt_hash:
        return False
    return bcrypt.checkpw(key.encode("utf-8"), key_bcrypt_hash.encode("utf-8"))
