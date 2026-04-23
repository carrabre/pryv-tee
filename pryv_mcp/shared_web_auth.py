from __future__ import annotations

import base64
import hmac
import re
from dataclasses import dataclass
from hashlib import sha256


PRYV_AUTH_COOKIE_NAME = "pryv-auth"
_WALLET_ADDRESS_RE = re.compile(r"^0x[a-fA-F0-9]{40}$")


@dataclass(frozen=True, slots=True)
class VerifiedPryvAuthCookie:
    wallet_address: str
    expires_at: int


def _base64url_decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def verify_pryv_auth_cookie(
    raw_cookie_value: str | None,
    secret: str | None,
) -> VerifiedPryvAuthCookie | None:
    if not isinstance(raw_cookie_value, str) or not raw_cookie_value:
        return None
    if not isinstance(secret, str) or not secret:
        return None

    parts = raw_cookie_value.split(".")
    if len(parts) != 3:
        return None

    addr_b64, exp_raw, sig_b64 = parts
    try:
        expires_at = int(exp_raw)
    except Exception:
        return None
    if expires_at <= 0:
        return None

    try:
        wallet_address = _base64url_decode(addr_b64).decode("utf-8").strip()
        signature = _base64url_decode(sig_b64)
    except Exception:
        return None

    if not _WALLET_ADDRESS_RE.fullmatch(wallet_address):
        return None

    payload = f"{wallet_address}|{expires_at}".encode("utf-8")
    expected_signature = hmac.new(secret.encode("utf-8"), payload, sha256).digest()
    if not hmac.compare_digest(signature, expected_signature):
        return None

    return VerifiedPryvAuthCookie(
        wallet_address=wallet_address.lower(),
        expires_at=expires_at,
    )
