"""Clerk sign-in for the signed-request format of wallet_auth.

A Clerk account signs requests with a key held on its device. The signature field carries both proofs:

    0x<65-byte EIP-191 device signature>.<Clerk session token>

The token (RS256, checked offline against the pinned instance key) says who the user is and lists the
device keys the user enrolled (`pryv_dk`, from the user's Clerk metadata). The device signature covers
the action, nonce, timestamp and body, so a copied token alone authorizes nothing.

The account identifier is an address-shaped digest of the Clerk issuer and user id. Everything that
takes a wallet address works on it unchanged, and it has no private key.
"""

from __future__ import annotations

import hashlib
import os
import re

import jwt

DEVICE_KEYS_CLAIM = "pryv_dk"
# A token lives one minute. An upload may outlast it, so it stays usable for the same five minutes as
# the signed timestamp; only an enrolled device key can use it.
TOKEN_LEEWAY_SECONDS = 5 * 60
MAX_CREDENTIAL_BYTES = 8192
_CREDENTIAL = re.compile(r"(0x[0-9a-fA-F]{130})\.([A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)")
_ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}")


def is_clerk_credential(signature: object) -> bool:
    return isinstance(signature, str) and "." in signature


def account_address(issuer: str, subject: str) -> str:
    return "0x" + hashlib.sha256(f"pryv-clerk-account-v1|{issuer}|{subject}".encode()).hexdigest()[:40]


def split_credential(signature: str, claimed_address: str) -> tuple[str, frozenset[str]] | None:
    """The device signature and the enrolled device addresses (lowercase), or None unless the token is
    valid and belongs to `claimed_address`."""
    issuer = os.environ.get("CLERK_ISSUER")
    public_key = os.environ.get("CLERK_JWT_PUBLIC_KEY")
    if not issuer or not public_key or len(signature) > MAX_CREDENTIAL_BYTES:
        return None
    match = _CREDENTIAL.fullmatch(signature)
    if match is None:
        return None
    try:
        claims = jwt.decode(
            match[2],
            public_key.replace("\\n", "\n"),
            algorithms=["RS256"],
            issuer=issuer,
            leeway=TOKEN_LEEWAY_SECONDS,
            options={"require": ["exp", "iat", "iss", "sub"], "verify_aud": False},
        )
    except (jwt.PyJWTError, ValueError):
        return None
    subject = claims["sub"]
    # `sts` is "pending" while a session still has a required step (such as a second factor) to finish.
    if not isinstance(subject, str) or not subject or claims.get("sts", "active") != "active":
        return None
    if account_address(issuer, subject) != claimed_address.lower():
        return None
    devices = claims.get(DEVICE_KEYS_CLAIM)
    if not isinstance(devices, list):
        return None
    return match[1], frozenset(d.lower() for d in devices if isinstance(d, str) and _ADDRESS.fullmatch(d))
