from __future__ import annotations

import re
import threading
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone

from crypto_functions import verify_signature
from utils import compact_id, now, runtime_log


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


def _has_duplicate_field(regex: re.Pattern, message: str) -> bool:
    try:
        return len(regex.findall(message or "")) > 1
    except Exception:
        return False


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


def _purge_expired_nonces_locked(now_ms: int) -> None:
    cutoff = now_ms - _NONCE_TTL_MS
    while _NONCE_LRU:
        _, ts = next(iter(_NONCE_LRU.items()))
        if ts < cutoff:
            _NONCE_LRU.popitem(last=False)
        else:
            break


def _nonce_is_replayed(nonce: str, now_ms: int) -> bool:
    if not isinstance(nonce, str) or not nonce:
        return True
    with _NONCE_LOCK:
        _purge_expired_nonces_locked(now_ms)
        return nonce in _NONCE_LRU


def _nonce_record(nonce: str, now_ms: int) -> bool:
    if not isinstance(nonce, str) or not nonce:
        return False
    with _NONCE_LOCK:
        _purge_expired_nonces_locked(now_ms)
        if nonce in _NONCE_LRU:
            return False
        _NONCE_LRU[nonce] = now_ms
        _NONCE_LRU.move_to_end(nonce)
        while len(_NONCE_LRU) > _NONCE_MAX:
            _NONCE_LRU.popitem(last=False)
        return True


def _nonce_check_and_store(nonce: str, now_ms: int) -> bool:
    return _nonce_record(nonce, now_ms)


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
    wallet_ref = compact_id(wallet_address, 8, 4)
    action = _parse_field(_RE_ACTION, message)
    nonce = _parse_field(_RE_NONCE, message)
    ts_raw = _parse_field(_RE_TS, message)

    if not wallet_address or not message or not signature:
        runtime_log(
            "auth.wallet.reject",
            {
                "reason": "MISSING_AUTH_FIELDS",
                "expected_action": expected_action,
                "action": action,
                "wallet_ref": wallet_ref,
                "has_message": bool(message),
                "has_signature": bool(signature),
            },
            level="WARNING",
        )
        return WalletAuthResult(False, "MISSING_AUTH_FIELDS")

    if (
        _has_duplicate_field(_RE_ACTION, message)
        or _has_duplicate_field(_RE_NONCE, message)
        or _has_duplicate_field(_RE_TS, message)
        or (expected_key_id is not None and _has_duplicate_field(_RE_KEYID, message))
    ):
        runtime_log(
            "auth.wallet.reject",
            {
                "reason": "DUPLICATE_AUTH_FIELD",
                "expected_action": expected_action,
                "action": action,
                "wallet_ref": wallet_ref,
            },
            level="WARNING",
        )
        return WalletAuthResult(False, "ACTION_MISMATCH")

    if action != expected_action:
        runtime_log(
            "auth.wallet.reject",
            {
                "reason": "ACTION_MISMATCH",
                "expected_action": expected_action,
                "action": action,
                "wallet_ref": wallet_ref,
                "has_nonce": bool(nonce),
                "has_ts": bool(ts_raw),
            },
            level="WARNING",
        )
        return WalletAuthResult(False, "ACTION_MISMATCH")

    if expected_key_id is not None:
        key_id = _parse_field(_RE_KEYID, message)
        if key_id != expected_key_id:
            runtime_log(
                "auth.wallet.reject",
                {
                    "reason": "KEY_ID_MISMATCH",
                    "expected_action": expected_action,
                    "action": action,
                    "wallet_ref": wallet_ref,
                    "key_id": compact_id(key_id, 8, 4),
                    "expected_key_id": compact_id(expected_key_id, 8, 4),
                },
                level="WARNING",
            )
            return WalletAuthResult(False, "KEY_ID_MISMATCH")

    if not nonce or not ts_raw:
        runtime_log(
            "auth.wallet.reject",
            {
                "reason": "MISSING_NONCE_OR_TS",
                "expected_action": expected_action,
                "action": action,
                "wallet_ref": wallet_ref,
                "has_nonce": bool(nonce),
                "has_ts": bool(ts_raw),
            },
            level="WARNING",
        )
        return WalletAuthResult(False, "MISSING_NONCE_OR_TS")

    ts_ms = _parse_iso_ts(ts_raw)
    if ts_ms is None:
        runtime_log(
            "auth.wallet.reject",
            {
                "reason": "INVALID_TS",
                "expected_action": expected_action,
                "action": action,
                "wallet_ref": wallet_ref,
                "ts_raw": compact_id(ts_raw, 18, 6),
            },
            level="WARNING",
        )
        return WalletAuthResult(False, "INVALID_TS")

    now_ms = now()
    if abs(now_ms - ts_ms) > max_age_ms:
        runtime_log(
            "auth.wallet.reject",
            {
                "reason": "TS_EXPIRED",
                "expected_action": expected_action,
                "action": action,
                "wallet_ref": wallet_ref,
                "skew_ms": now_ms - ts_ms,
                "max_age_ms": max_age_ms,
                "nonce_ref": compact_id(nonce, 8, 4),
            },
            level="WARNING",
        )
        return WalletAuthResult(False, "TS_EXPIRED")

    if _nonce_is_replayed(nonce, now_ms):
        runtime_log(
            "auth.wallet.reject",
            {
                "reason": "NONCE_REPLAY",
                "expected_action": expected_action,
                "action": action,
                "wallet_ref": wallet_ref,
                "nonce_ref": compact_id(nonce, 8, 4),
            },
            level="WARNING",
        )
        return WalletAuthResult(False, "NONCE_REPLAY")

    try:
        if not verify_signature(message, signature, wallet_address):
            runtime_log(
                "auth.wallet.reject",
                {
                    "reason": "SIGNATURE_INVALID",
                    "expected_action": expected_action,
                    "action": action,
                    "wallet_ref": wallet_ref,
                    "nonce_ref": compact_id(nonce, 8, 4),
                },
                level="WARNING",
            )
            return WalletAuthResult(False, "SIGNATURE_INVALID")
    except Exception as exc:
        runtime_log(
            "auth.wallet.reject",
            {
                "reason": "SIGNATURE_VERIFY_ERROR",
                "expected_action": expected_action,
                "action": action,
                "wallet_ref": wallet_ref,
                "nonce_ref": compact_id(nonce, 8, 4),
                "error": str(exc),
            },
            level="ERROR",
        )
        return WalletAuthResult(False, "SIGNATURE_VERIFY_ERROR")

    if not _nonce_record(nonce, now_ms):
        runtime_log(
            "auth.wallet.reject",
            {
                "reason": "NONCE_REPLAY",
                "expected_action": expected_action,
                "action": action,
                "wallet_ref": wallet_ref,
                "nonce_ref": compact_id(nonce, 8, 4),
            },
            level="WARNING",
        )
        return WalletAuthResult(False, "NONCE_REPLAY")

    runtime_log(
        "auth.wallet.accept",
        {
            "action": action,
            "wallet_ref": wallet_ref,
            "nonce_ref": compact_id(nonce, 8, 4),
        },
    )
    # Caller can compute user_id separately (salt_wallet_address) if needed.
    return WalletAuthResult(True, "OK", None)


def wallet_auth_diagnostics(
    *,
    wallet_address: str | None,
    message: str | None,
    signature: str | None,
) -> dict:
    action = _parse_field(_RE_ACTION, message or "")
    key_id = _parse_field(_RE_KEYID, message or "")
    nonce = _parse_field(_RE_NONCE, message or "")
    ts_raw = _parse_field(_RE_TS, message or "")
    ts_ms = _parse_iso_ts(ts_raw) if ts_raw else None
    now_ms = now()

    return {
        "wallet_ref": compact_id(wallet_address, 8, 4),
        "action": action,
        "key_id": compact_id(key_id, 8, 4),
        "has_nonce": bool(nonce),
        "nonce_ref": compact_id(nonce, 8, 4),
        "has_ts": bool(ts_raw),
        "ts_ref": compact_id(ts_raw, 18, 6),
        "ts_age_ms": (now_ms - ts_ms) if ts_ms is not None else None,
        "message_len": len(message) if isinstance(message, str) else None,
        "signature_len": len(signature) if isinstance(signature, str) else None,
    }
