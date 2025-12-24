from __future__ import annotations

import re
import threading
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone

from crypto_functions import verify_signature
from utils import now


_NONCE_LOCK = threading.Lock()
_NONCE_LRU: OrderedDict[str, int] = OrderedDict()  # nonce -> ts_ms_seen
_NONCE_TTL_MS = 10 * 60 * 1000
_NONCE_MAX = 10_000


@dataclass(frozen=True)
class WalletAuthResult:
    ok: bool
    code: str
    user_id: str | None = None


_RE_ACTION = re.compile(r"(?:^|[\s|])action=([^|\s]+)")
_RE_KEYID = re.compile(r"(?:^|[\s|])keyId=([^|\s]*)")
_RE_NONCE = re.compile(r"(?:^|[\s|])nonce=([^|\s]+)")
_RE_TS = re.compile(r"(?:^|[\s|])ts=([^|\s]+)")


def _parse_field(regex: re.Pattern, message: str) -> str | None:
    try:
        m = regex.search(message or "")
        if not m:
            return None
        return (m.group(1) or "").strip()
    except Exception:
        return None


def _parse_iso_ts(ts: str) -> int | None:
    try:
        if not isinstance(ts, str) or not ts:
            return None
        # Support Z
        if ts.endswith("Z"):
            ts = ts[:-1] + "+00:00"
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
    except Exception:
        return None


def _nonce_check_and_store(nonce: str, now_ms: int) -> bool:
    if not isinstance(nonce, str) or not nonce:
        return False
    with _NONCE_LOCK:
        # purge expired
        dead = []
        for n, ts in _NONCE_LRU.items():
            if (now_ms - ts) > _NONCE_TTL_MS:
                dead.append(n)
        for n in dead:
            _NONCE_LRU.pop(n, None)
        # replay?
        if nonce in _NONCE_LRU:
            return False
        _NONCE_LRU[nonce] = now_ms
        # cap
        while len(_NONCE_LRU) > _NONCE_MAX:
            _NONCE_LRU.popitem(last=False)
        return True


def verify_wallet_auth_message(
    *,
    wallet_address: str,
    message: str,
    signature: str,
    expected_action: str,
    expected_key_id: str | None = None,
    max_age_ms: int = 5 * 60 * 1000,
) -> WalletAuthResult:
    """
    Anti-replay wallet auth for key mgmt + billing endpoints.

    Required message fields:
      - action=<expected_action>
      - nonce=<uuid>
      - ts=<iso8601>
      - keyId=<...> required when expected_key_id provided
    """
    if not wallet_address or not message or not signature:
        return WalletAuthResult(False, "MISSING_AUTH_FIELDS")

    action = _parse_field(_RE_ACTION, message)
    if action != expected_action:
        return WalletAuthResult(False, "ACTION_MISMATCH")

    if expected_key_id is not None:
        key_id = _parse_field(_RE_KEYID, message)
        if key_id != expected_key_id:
            return WalletAuthResult(False, "KEY_ID_MISMATCH")

    nonce = _parse_field(_RE_NONCE, message)
    ts_raw = _parse_field(_RE_TS, message)
    if not nonce or not ts_raw:
        return WalletAuthResult(False, "MISSING_NONCE_OR_TS")

    ts_ms = _parse_iso_ts(ts_raw)
    if ts_ms is None:
        return WalletAuthResult(False, "INVALID_TS")

    now_ms = now()
    if abs(now_ms - ts_ms) > max_age_ms:
        return WalletAuthResult(False, "TS_EXPIRED")

    if not _nonce_check_and_store(nonce, now_ms):
        return WalletAuthResult(False, "NONCE_REPLAY")

    try:
        if not verify_signature(message, signature, wallet_address):
            return WalletAuthResult(False, "SIGNATURE_INVALID")
    except Exception:
        return WalletAuthResult(False, "SIGNATURE_VERIFY_ERROR")

    # Caller can compute user_id separately (salt_wallet_address) if needed.
    return WalletAuthResult(True, "OK", None)


