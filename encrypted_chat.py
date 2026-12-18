from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
from typing import Any

try:
    from nacl.bindings import (
        crypto_aead_xchacha20poly1305_ietf_decrypt,
        crypto_aead_xchacha20poly1305_ietf_encrypt,
        crypto_aead_xchacha20poly1305_ietf_KEYBYTES,
        crypto_aead_xchacha20poly1305_ietf_NPUBBYTES,
    )

    _HAS_PYNACL = True
except Exception:
    crypto_aead_xchacha20poly1305_ietf_decrypt = None
    crypto_aead_xchacha20poly1305_ietf_encrypt = None
    crypto_aead_xchacha20poly1305_ietf_KEYBYTES = 32
    crypto_aead_xchacha20poly1305_ietf_NPUBBYTES = 24
    _HAS_PYNACL = False


DEFAULT_WRAP_INFO = b"pryv/chat-wrap/v1"
DEFAULT_WRAP_AAD = b"pryv/chat-key-wrap/v1"
DEFAULT_MESSAGE_AAD = b"pryv/chat-message/v1"
DEFAULT_HISTORY_AAD = b"pryv/chat-history/v1"


def _require_pynacl() -> None:
    if not _HAS_PYNACL:
        raise RuntimeError("PyNaCl is required for XChaCha20-Poly1305 helpers")


_BASE64URL_UNPADDED_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _b64u_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _b64u_decode(value: str) -> bytes:
    if not isinstance(value, str) or not value or not _BASE64URL_UNPADDED_RE.fullmatch(value):
        raise ValueError("Expected non-empty canonical unpadded base64url string")
    if len(value) % 4 == 1:
        raise ValueError("Invalid base64url length")
    padding = "=" * ((4 - (len(value) % 4)) % 4)
    decoded = base64.urlsafe_b64decode((value + padding).encode("ascii"))
    if _b64u_encode(decoded) != value:
        raise ValueError("Non-canonical base64url encoding")
    return decoded


def _validate_cipher_key(key: bytes) -> bytes:
    if not isinstance(key, (bytes, bytearray)) or len(key) != crypto_aead_xchacha20poly1305_ietf_KEYBYTES:
        raise ValueError("Invalid XChaCha20-Poly1305 key length")
    key_bytes = bytes(key)
    if key_bytes == b"\x00" * crypto_aead_xchacha20poly1305_ietf_KEYBYTES:
        raise ValueError("All-zero XChaCha20-Poly1305 key is forbidden")
    return key_bytes


def hkdf_sha256(
    ikm: bytes,
    *,
    length: int = 32,
    salt: bytes = b"",
    info: bytes = DEFAULT_WRAP_INFO,
) -> bytes:
    if not isinstance(ikm, (bytes, bytearray)) or not ikm:
        raise ValueError("ikm must be non-empty bytes")
    if not isinstance(length, int) or length <= 0:
        raise ValueError("length must be a positive integer")
    if length > hashlib.sha256().digest_size * 255:
        raise ValueError("length exceeds HKDF-SHA256 maximum")

    hash_len = hashlib.sha256().digest_size
    prk = hmac.new(salt or (b"\x00" * hash_len), bytes(ikm), hashlib.sha256).digest()
    out = bytearray()
    previous = b""
    counter = 1
    while len(out) < length:
        previous = hmac.new(prk, previous + (info or b"") + bytes([counter]), hashlib.sha256).digest()
        out.extend(previous)
        counter += 1
    return bytes(out[:length])


def derive_user_wrap_key(
    wallet_owned_secret: bytes,
    *,
    salt: bytes = b"",
    info: bytes = DEFAULT_WRAP_INFO,
) -> bytes:
    return hkdf_sha256(wallet_owned_secret, length=crypto_aead_xchacha20poly1305_ietf_KEYBYTES, salt=salt, info=info)


def generate_chat_key() -> bytes:
    return secrets.token_bytes(crypto_aead_xchacha20poly1305_ietf_KEYBYTES)


def _encrypt_bytes(
    plaintext: bytes,
    *,
    key: bytes,
    aad: bytes,
    nonce: bytes | None = None,
) -> dict[str, str]:
    _require_pynacl()
    key_bytes = _validate_cipher_key(key)
    if not isinstance(plaintext, (bytes, bytearray)):
        raise ValueError("plaintext must be bytes")
    if not isinstance(aad, bytes) or not aad:
        raise ValueError("Explicit AAD bytes are required")
    actual_nonce = nonce if isinstance(nonce, bytes) else secrets.token_bytes(crypto_aead_xchacha20poly1305_ietf_NPUBBYTES)
    if len(actual_nonce) != crypto_aead_xchacha20poly1305_ietf_NPUBBYTES:
        raise ValueError("Invalid XChaCha20-Poly1305 nonce length")
    ciphertext = crypto_aead_xchacha20poly1305_ietf_encrypt(bytes(plaintext), aad, actual_nonce, key_bytes)
    return {
        "algorithm": "xchacha20poly1305",
        "nonce": _b64u_encode(actual_nonce),
        "ciphertext": _b64u_encode(ciphertext),
        "aad": _b64u_encode(aad),
    }


def _decrypt_bytes(envelope: dict[str, Any], *, key: bytes, aad: bytes) -> bytes:
    _require_pynacl()
    if not isinstance(envelope, dict):
        raise ValueError("envelope must be a dict")
    key_bytes = _validate_cipher_key(key)
    if envelope.get("algorithm") != "xchacha20poly1305":
        raise ValueError("Unsupported algorithm")
    if not isinstance(aad, bytes) or not aad:
        raise ValueError("Explicit AAD bytes are required")
    if "aad" in envelope and envelope.get("aad") is not None:
        envelope_aad = envelope.get("aad")
        if not isinstance(envelope_aad, str) or not envelope_aad:
            raise ValueError("Invalid encrypted envelope AAD")
        if not hmac.compare_digest(_b64u_decode(envelope_aad), aad):
            raise ValueError("Unexpected encrypted field context")
    ciphertext = _b64u_decode(str(envelope.get("ciphertext") or ""))
    nonce = _b64u_decode(str(envelope.get("nonce") or ""))
    if len(nonce) != crypto_aead_xchacha20poly1305_ietf_NPUBBYTES:
        raise ValueError("Invalid XChaCha20-Poly1305 nonce length")
    return crypto_aead_xchacha20poly1305_ietf_decrypt(ciphertext, aad, nonce, key_bytes)


def wrap_chat_key(chat_key: bytes, user_wrap_key: bytes, *, aad: bytes = DEFAULT_WRAP_AAD) -> dict[str, str]:
    envelope = _encrypt_bytes(chat_key, key=user_wrap_key, aad=aad)
    return {
        "algorithm": envelope["algorithm"],
        "nonce": envelope["nonce"],
        "wrapped_key": envelope["ciphertext"],
        "aad": envelope["aad"],
    }


def unwrap_chat_key(envelope: dict[str, Any], user_wrap_key: bytes, *, aad: bytes = DEFAULT_WRAP_AAD) -> bytes:
    normalized_envelope = dict(envelope or {})
    wrapped_key = (
        normalized_envelope.get("wrapped_key")
        or normalized_envelope.get("wrappedKey")
        or normalized_envelope.get("ciphertext")
    )
    if not isinstance(wrapped_key, str) or not wrapped_key:
        raise ValueError("Encrypted chat key envelope is missing wrapped_key")
    normalized_envelope["ciphertext"] = wrapped_key
    return _decrypt_bytes(normalized_envelope, key=user_wrap_key, aad=aad)


def encrypt_message_text(plaintext: str, chat_key: bytes, *, aad: bytes = DEFAULT_MESSAGE_AAD) -> dict[str, str]:
    if not isinstance(plaintext, str):
        raise ValueError("plaintext must be a string")
    return _encrypt_bytes(plaintext.encode("utf-8"), key=chat_key, aad=aad)


def decrypt_message_text(envelope: dict[str, Any], chat_key: bytes, *, aad: bytes = DEFAULT_MESSAGE_AAD) -> str:
    return _decrypt_bytes(envelope, key=chat_key, aad=aad).decode("utf-8")


def encrypt_history_title(title: str, chat_key: bytes, *, aad: bytes = DEFAULT_HISTORY_AAD) -> dict[str, str]:
    if not isinstance(title, str):
        raise ValueError("title must be a string")
    return _encrypt_bytes(title.encode("utf-8"), key=chat_key, aad=aad)


def decrypt_history_title(envelope: dict[str, Any], chat_key: bytes, *, aad: bytes = DEFAULT_HISTORY_AAD) -> str:
    return _decrypt_bytes(envelope, key=chat_key, aad=aad).decode("utf-8")


def encrypt_json_value(value: Any, chat_key: bytes, *, aad: bytes = DEFAULT_MESSAGE_AAD) -> dict[str, str]:
    serialized = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return _encrypt_bytes(serialized.encode("utf-8"), key=chat_key, aad=aad)


def decrypt_json_value(envelope: dict[str, Any], chat_key: bytes, *, aad: bytes = DEFAULT_MESSAGE_AAD) -> Any:
    plaintext = _decrypt_bytes(envelope, key=chat_key, aad=aad).decode("utf-8")
    return json.loads(plaintext)
