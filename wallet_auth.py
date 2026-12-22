from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from crypto_functions import verify_signature
from utils import compact_id, ensure_private_db_file, now, runtime_log


# Nonces live in one SQLite file shared by every Gunicorn worker of an instance (the pattern of
# sealed_inference.SealedReplayCache). A row outlives the 10-minute span of accepted timestamps and is
# only ever deleted after it expires; a full or failing store refuses the request.
NONCE_TTL_MS = 11 * 60 * 1000
NONCE_MAX_PAGES = 32768  # 128 MiB of 4 KiB pages
# Rows are fixed-size: 16 bytes of SHA-256(nonce), 8 of SHA-256(wallet) and the expiry. Admission caps
# new nonces per second across workers, so the table never holds more than 500 x 660 s = 330k rows
# (well under the page cap); past it, requests are refused for that second, nothing is evicted.
NONCE_MAX_INSERTS_PER_SECOND = 500
# Per wallet: at most this many new nonces per minute and per 11-minute TTL window.
NONCE_MAX_PER_WALLET_PER_MINUTE = 240
NONCE_MAX_PER_WALLET = 1200
MAX_AUTH_MESSAGE_BYTES = 1024
_NONCE_FORMAT = re.compile(r"[A-Za-z0-9-]{1,64}")  # a UUID or another short token
_NONCE_TABLES = (
    "CREATE TABLE IF NOT EXISTS nonces (hash BLOB PRIMARY KEY, wallet BLOB NOT NULL, expires_ms INTEGER NOT NULL)"
    " WITHOUT ROWID",
    "CREATE INDEX IF NOT EXISTS nonces_expiry ON nonces (expires_ms)",
    "CREATE INDEX IF NOT EXISTS nonces_wallet ON nonces (wallet, expires_ms)",
)
# These actions also sign the SHA-256 of the exact request body as ` | body=<hex>`.
BODY_BOUND_ACTIONS = frozenset(
    {
        "account_keys_write",
        "storage_epoch_commit",
        "storage_epoch_reopen",
        "storage_epoch_rollback",
        "storage_epoch_retire",
        "chat_delete_v2",
        "chats_delete_v2",
        "chat_write",
        "chat_history_write",
        "chat_mode_activate",
        "chat_branch",
        "chat_history_pin",
        "chat_history_unpin",
    }
)


# Exactly what Pryv's clients sign: web and mobile, the API platform, and the MCP sign-in. The fields
# somewhere in another site's text are no credential. A client that signs anything else must be added.
_VALUE = r"[^|\s]+"
_MESSAGE_FORMATS = re.compile(
    rf"Pryv TEE \| action={_VALUE} \| nonce={_VALUE} \| ts={_VALUE}(?: \| keyId={_VALUE})?(?: \| body={_VALUE})?"
    rf"|Pryv API key mgmt \| action={_VALUE} \| keyId=(?:{_VALUE})? \| nonce={_VALUE} \| ts={_VALUE}"
    rf"|Pryv MCP authorization\nclient=[^\n]{{0,64}}\nrequestId={_VALUE}\naction=mcp_authorize nonce={_VALUE} ts={_VALUE}"
)


@dataclass(frozen=True)
class WalletAuthResult:
    ok: bool
    code: str
    user_id: str | None = None
    retry_after: int | None = None  # seconds, with RATE_LIMITED


_RE_ACTION = re.compile(r"(?:^|[\s|])action=([^|\s]+)")
_RE_KEYID = re.compile(r"(?:^|[\s|])keyId=([^|\s]*)")
_RE_NONCE = re.compile(r"(?:^|[\s|])nonce=([^|\s]+)")
_RE_TS = re.compile(r"(?:^|[\s|])ts=([^|\s]+)")
_RE_BODY = re.compile(r"(?:^|[\s|])body=([^|\s]+)")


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


def auth_state_directory() -> Path:
    return Path(os.environ.get("PRYV_WALLET_AUTH_STATE_DIR") or Path(tempfile.gettempdir()) / "pryv-wallet-auth")


def _nonce_store() -> sqlite3.Connection:
    path = auth_state_directory() / "nonces.sqlite3"
    ensure_private_db_file(path)
    connection = sqlite3.connect(path, timeout=5.0, isolation_level=None)
    try:
        connection.execute(f"PRAGMA max_page_count = {int(NONCE_MAX_PAGES)}")
        connection.execute("DROP TABLE IF EXISTS seen")  # the earlier, unbounded TEXT-keyed table
        for sql in _NONCE_TABLES:
            connection.execute(sql)
    except BaseException:
        connection.close()
        raise
    return connection


def _digest(value: str, size: int) -> bytes:
    return hashlib.sha256(value.encode("utf-8")).digest()[:size]


def _nonce_is_replayed(nonce: str, now_ms: int) -> bool | None:
    """Early check before the signature work. None when the store is unavailable."""
    if not isinstance(nonce, str) or not nonce:
        return True
    try:
        connection = _nonce_store()
        try:
            seen = connection.execute(
                "SELECT 1 FROM nonces WHERE hash = ? AND expires_ms > ?", (_digest(nonce, 16), now_ms)
            ).fetchone()
        finally:
            connection.close()
    except (OSError, sqlite3.Error):
        return None
    return seen is not None


def _nonce_record(nonce: str, now_ms: int, wallet: str = "") -> str:
    """Atomically record a nonce for every worker: "recorded", "replayed", "busy" or "unavailable".

    "busy" means admission refused it: too many new nonces this second, or from this wallet.
    """
    return _nonce_admit(nonce, now_ms, wallet)[0]


def _nonce_admit(nonce: str, now_ms: int, wallet: str = "") -> tuple[str, int]:
    """_nonce_record's outcome, with the seconds to wait before retrying when it is "busy"."""
    if not isinstance(nonce, str) or not nonce:
        return "replayed", 0
    key, wallet_key = _digest(nonce, 16), _digest(str(wallet or "").lower(), 8)
    expires_ms = now_ms + NONCE_TTL_MS
    try:
        connection = _nonce_store()
        try:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("DELETE FROM nonces WHERE expires_ms <= ?", (now_ms,))
            if connection.execute("SELECT 1 FROM nonces WHERE hash = ?", (key,)).fetchone():
                connection.execute("ROLLBACK")
                return "replayed", 0
            last_second = connection.execute(
                "SELECT COUNT(*) FROM nonces WHERE expires_ms > ?", (expires_ms - 1000,)
            ).fetchone()[0]
            wallet_minute, wallet_window = connection.execute(
                "SELECT COALESCE(SUM(expires_ms > ?), 0), COUNT(*) FROM nonces WHERE wallet = ?",
                (expires_ms - 60_000, wallet_key),
            ).fetchone()
            wait_ms = 0
            if wallet_window >= NONCE_MAX_PER_WALLET:  # until this wallet's oldest nonce expires
                oldest = connection.execute("SELECT MIN(expires_ms) FROM nonces WHERE wallet = ?", (wallet_key,))
                wait_ms = oldest.fetchone()[0] - now_ms
            elif wallet_minute >= NONCE_MAX_PER_WALLET_PER_MINUTE:  # until its oldest leaves the minute
                oldest = connection.execute(
                    "SELECT MIN(expires_ms) FROM nonces WHERE wallet = ? AND expires_ms > ?",
                    (wallet_key, expires_ms - 60_000),
                )
                wait_ms = oldest.fetchone()[0] - NONCE_TTL_MS + 60_000 - now_ms
            elif last_second >= NONCE_MAX_INSERTS_PER_SECOND:
                wait_ms = 1000
            if wait_ms:
                connection.execute("ROLLBACK")
                return "busy", max(1, -(-wait_ms // 1000))
            connection.execute("INSERT INTO nonces VALUES (?, ?, ?)", (key, wallet_key, expires_ms))
            connection.execute("COMMIT")
            return "recorded", 0
        finally:
            connection.close()
    except (OSError, sqlite3.Error):
        return "unavailable", 0


def verify_wallet_auth_message(
    *,
    wallet_address: str,
    message: str,
    signature: str,
    expected_action: str,
    expected_key_id: str | None = None,
    max_age_ms: int = 5 * 60 * 1000,
    body: bytes | None = None,
) -> WalletAuthResult:
    """
    Anti-replay wallet auth for key mgmt + billing endpoints. The message must be one of
    _MESSAGE_FORMATS, character for character.

    Required message fields:
      - action=<expected_action>
      - nonce=<uuid>
      - ts=<iso8601>
      - keyId=<...> required when expected_key_id provided
      - body=<sha256 hex of the exact request body> for BODY_BOUND_ACTIONS
    """
    wallet_ref = compact_id(wallet_address, 8, 4)
    # Bounded before any parsing or store access: a message is at most 1 KiB and a nonce is a short
    # token (a UUID in every Pryv client), so the shared nonce store cannot be filled with large values.
    if isinstance(message, str) and len(message.encode("utf-8", "replace")) > MAX_AUTH_MESSAGE_BYTES:
        runtime_log(
            "auth.wallet.reject",
            {"reason": "INVALID_MESSAGE", "expected_action": expected_action, "wallet_ref": wallet_ref},
            level="WARNING",
        )
        return WalletAuthResult(False, "INVALID_MESSAGE")
    action = _parse_field(_RE_ACTION, message)
    nonce = _parse_field(_RE_NONCE, message)
    ts_raw = _parse_field(_RE_TS, message)
    if nonce is not None and not _NONCE_FORMAT.fullmatch(nonce):
        runtime_log(
            "auth.wallet.reject",
            {"reason": "INVALID_NONCE", "expected_action": expected_action, "wallet_ref": wallet_ref},
            level="WARNING",
        )
        return WalletAuthResult(False, "INVALID_NONCE")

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

    if expected_action in BODY_BOUND_ACTIONS and (
        _has_duplicate_field(_RE_BODY, message)
        or not isinstance(body, bytes)
        or _parse_field(_RE_BODY, message) != hashlib.sha256(body).hexdigest()
    ):
        runtime_log(
            "auth.wallet.reject",
            {"reason": "BODY_MISMATCH", "expected_action": expected_action, "wallet_ref": wallet_ref},
            level="WARNING",
        )
        return WalletAuthResult(False, "BODY_MISMATCH")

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

    if not _MESSAGE_FORMATS.fullmatch(message):
        runtime_log(
            "auth.wallet.reject",
            {
                "reason": "INVALID_MESSAGE",
                "expected_action": expected_action,
                "action": action,
                "wallet_ref": wallet_ref,
            },
            level="WARNING",
        )
        return WalletAuthResult(False, "INVALID_MESSAGE")

    replayed = _nonce_is_replayed(nonce, now_ms)
    if replayed is not False:
        code = "NONCE_REPLAY" if replayed else "NONCE_STORE_UNAVAILABLE"
        runtime_log(
            "auth.wallet.reject",
            {
                "reason": code,
                "expected_action": expected_action,
                "action": action,
                "wallet_ref": wallet_ref,
                "nonce_ref": compact_id(nonce, 8, 4),
            },
            level="WARNING",
        )
        return WalletAuthResult(False, code)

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

    recorded, retry_after = _nonce_admit(nonce, now_ms, wallet_address)
    if recorded != "recorded":
        code = {"replayed": "NONCE_REPLAY", "busy": "RATE_LIMITED"}.get(recorded, "NONCE_STORE_UNAVAILABLE")
        runtime_log(
            "auth.wallet.reject",
            {
                "reason": code,
                "expected_action": expected_action,
                "action": action,
                "wallet_ref": wallet_ref,
                "nonce_ref": compact_id(nonce, 8, 4),
            },
            level="WARNING",
        )
        return WalletAuthResult(False, code, retry_after=retry_after or None)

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
