"""Enclave side of pryv.sealed.v1: key lifecycle, replay cache, attestation and /v3/sealed.

The spec of record is docs/SEALED_INFERENCE.md in pryv-chat-ui. Operator notes are in
docs/SEALED_INFERENCE.md of this repository. Nothing here logs key material or content.
"""

from __future__ import annotations

import binascii
import collections
import contextvars
import fcntl
import hashlib
import io
import json
import os
import queue
import re
import socket
import sqlite3
import stat
import threading
import time
import weakref
from dataclasses import dataclass
from pathlib import Path

from flask import Response, current_app, request
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.http import HTTP_STATUS_CODES
from werkzeug.wrappers import Request

import sealed_channel as sc
from utils import ensure_private_db_file

SEALED_ENVIRON_KEY = "pryv.sealed"
SEALED_PATH = "/v3/sealed"
REQUEST_CONTENT_TYPE = "application/pryv-sealed-request"
RESPONSE_CONTENT_TYPE = "application/pryv-sealed-response"
EXTENSION = "pryv_sealed"
LIBNSM_PATH = "/usr/local/lib/libnsm.so"
NSM_DEVICE = "/dev/nsm"
USER_DATA_PREFIX = b"pryv.sealed.v1:"
# Enclave memory, outside the secret bundle root (NITRO_SECRET_ROOT, /tmp/nitro/runtime).
SEALED_STATE_BASE = "/tmp/nitro"  # nosec B108

KEY_LIFETIME_MS = 24 * 60 * 60 * 1000
ROTATE_BEFORE_EXPIRY_MS = 10 * 60 * 1000
KEY_GRACE_MS = 15 * 60 * 1000
CLOCK_JUMP_BACK_MS = 5 * 60 * 1000  # a smaller lag behind notBefore is a stale caller, not a jump
WORKER_KEY_CHECK_S = 60.0
REPLAY_TTL_MS = 660 * 1000  # strictly longer than the 600 s span of accepted timestamps
CLOCK_STEP_MS = 10 * 1000  # in which the replay cache remembers the newest clock reading
CLOCK_MAX_LAG_STEPS = 3  # 30 to 40 s: less than the 60 s that REPLAY_TTL_MS is longer
# Admission: at most this many new request ids per second, across all workers. The table then
# never holds more than 1000 x 660 s = 660k ids (about 63 bytes each).
REPLAY_MAX_INSERTS_PER_SECOND = 1000
# Each admitted request adds at most one more row, a prompt's request id or a tombstone, so both
# tables together stay under 1.32M rows (about 84 MiB). Reaching the cap refuses, never evicts.
REPLAY_MAX_PAGES = 32768  # 128 MiB of 4 KiB pages
MAX_CLOCK_SKEW_MS = 300 * 1000
# The sealed routes carry JSON only: at most 35 MiB of PDFs, five 1.5 MB images and a 1M-character
# context, base64-encoded twice (inner body, then the sealed envelope), is about 80 MiB.
SEALED_MAX_BODY_BYTES = 96 * 1024 * 1024
SEALED_LARGE_BODY_BYTES = 1024 * 1024
SEALED_LARGE_CONCURRENCY = 2  # per worker: bounds decryption and decoding memory
SEALED_BUSY_WAIT_S = 10.0
# Bytes of large bodies one worker holds while reading and decoding them. A slow upload holds only
# what it has sent, never a slot; one that stays below the minimum rate is cut off. The first MiB of
# every upload is free: a worker's threads bound that, and large uploads cannot crowd out small requests.
SEALED_BODY_BUDGET_BYTES = 2 * SEALED_MAX_BODY_BYTES
BODY_BUDGET_FREE_BYTES = 1024 * 1024
SEALED_MIN_UPLOAD_RATE = 32 * 1024  # bytes per second on average, after the grace period
SEALED_UPLOAD_GRACE_S = 5.0
UPLOAD_STALL_S = 10.0  # an upload that completes no 16 KiB step for this long is cut, however fast it was
# Decrypted requests hold a few dozen JSON values. Only the base64 body may be large, and base64 has none
# of these characters. Millions of tiny values would take 30 times the memory of their text.
SEALED_MAX_COMMAS = 256
SEALED_MAX_BRACKETS = 64
# The same reader, budget and rates apply to every other route, which get their bodies whole. Only the
# routes below take attachments or whole encrypted documents; None is the app's own limit.
BODY_REFUSED_KEY = "pryv.body_refused"
BODY_LIMIT_KEY = "pryv.body_limit"
DEFAULT_MAX_BODY_BYTES = 1024 * 1024
MAX_BODY_BYTES = {
    **dict.fromkeys(
        (
            "/prompt", "/pii/preview", "/v1/chat/completions", "/v1/pii/preview", "/v1/pii/redact",
            "/internal/mpp/preview", "/internal/mpp/chat",
            "/internal/mcp/preview", "/internal/mcp/chat", "/internal/mcp/agent-command",
        )
    ),
    "/v2/chat": 17 * 1024 * 1024,  # pinata.MAX_ENCRYPTED_CHAT_BYTES and its envelope
    "/v2/chat-history": 9 * 1024 * 1024,  # pinata.MAX_ENCRYPTED_HISTORY_BYTES and its envelope
    "/v2/storage-epoch": 9 * 1024 * 1024,  # lists every chat of the account
}
ATTESTATION_CONCURRENCY = 4  # NSM calls per worker; per-source limits belong at the edge
ATTESTATION_WAIT_S = 5.0
COALESCE_SECONDS = 0.1
_READ_STEP = 16 * 1024

_EPOCH_RE = re.compile(r"[0-9a-f]{32}")
_BOOT_ID_RE = re.compile(r"[0-9a-f]{32}")
_RID_RE = re.compile(r"[0-9a-f]{32}")
_SEED_RE = re.compile(r"[0-9a-f]{64}")
_ID = r"[A-Za-z0-9][A-Za-z0-9._~-]{0,127}"
_ID_RE = re.compile(_ID)
SEALED_ROUTES = tuple(
    (method, re.compile(pattern))
    for method, pattern in (
        ("POST", r"/pii/preview"),
        ("POST", r"/prompt"),
        ("POST", r"/prompt/cancel"),
        ("GET", rf"/prompt/jobs/{_ID}"),
        ("GET", rf"/prompt/jobs/{_ID}/stream"),
        ("GET", rf"/prompt/requests/{_ID}"),
    )
)
# content-type, accept, x-request-id, Prefer (async /prompt) and the wallet headers app.py reads.
SEALED_HEADERS = frozenset(
    {
        "content-type",
        "accept",
        "x-request-id",
        "prefer",
        "x-wallet-address",
        "x-pryv-tee-auth-message",
        "x-pryv-tee-auth-signature",
        "x-auth-sig",
    }
)
_INNER_KEYS = frozenset({"v", "rid", "ts", "method", "path", "query", "headers", "body"})
_HEADER_VALUE_RE = re.compile(r"[\t\x20-\x7e]*")
_QUERY_RE = re.compile(r'(?!\?)[!-"$-~]*')  # printable ASCII without space or '#'; no leading '?'
# Only connection facts come from the outer request; host, scheme and script name are canonical.
_COPIED_ENVIRON_KEYS = (
    "SERVER_PROTOCOL",
    "REMOTE_ADDR",
    "REMOTE_PORT",
    "wsgi.version",
    "wsgi.errors",
    "wsgi.multithread",
    "wsgi.multiprocess",
    "wsgi.run_once",
)
_REPLAY_TABLES = (
    "CREATE TABLE seen (rid BLOB PRIMARY KEY, expires_ms INTEGER NOT NULL) WITHOUT ROWID",
    "CREATE INDEX seen_expiry ON seen (expires_ms)",
    # A sealed prompt's x-request-id, per authenticated user (SHA-256, 16 bytes): received = 1
    # once /prompt accepted it, 0 for a tombstone left by a sealed status read that answered 404.
    "CREATE TABLE requests (id BLOB PRIMARY KEY, received INTEGER NOT NULL,"
    " expires_ms INTEGER NOT NULL) WITHOUT ROWID",
    "CREATE INDEX requests_expiry ON requests (expires_ms)",
)
_REPLAY_SCHEMA = sorted(
    (sql.split()[1].lower(), sql.split()[2], sql) for sql in _REPLAY_TABLES
)

_SEALED = contextvars.ContextVar("pryv_sealed_request", default=False)
_ATTESTATION_SLOTS = threading.BoundedSemaphore(ATTESTATION_CONCURRENCY)
_LARGE_BODY_SLOTS = threading.BoundedSemaphore(SEALED_LARGE_CONCURRENCY)


class _BodyBudget:
    def __init__(self, limit: int):
        self._limit = limit
        self._used = 0
        self._cond = threading.Condition()

    def take(self, size: int, timeout: float) -> bool:
        with self._cond:
            if not self._cond.wait_for(lambda: self._used + size <= self._limit, timeout):
                return False
            self._used += size
            return True

    def give(self, size: int) -> None:
        with self._cond:
            self._used -= size
            self._cond.notify_all()


_BODY_BUDGET = _BodyBudget(SEALED_BODY_BUDGET_BYTES)


def _now_ms() -> int:
    return int(time.time() * 1000)


def sealed_request_active() -> bool:
    """True while code runs for a request that arrived through /v3/sealed, including its jobs."""
    return _SEALED.get()


def sealed_route_allowed(method: str, path: str) -> bool:
    return any(method == allowed and pattern.fullmatch(path) for allowed, pattern in SEALED_ROUTES)


@dataclass(frozen=True, eq=False)
class SealedKey:
    key_id: bytes
    key_config: bytes
    not_before_ms: int
    not_after_ms: int
    grace_until_ms: int | None
    xwing: sc.XWingKey


def _entry_valid(entry, *, previous: bool) -> bool:
    keys = {"seed", "notBefore", "notAfter"} | ({"graceUntil"} if previous else set())
    return (
        isinstance(entry, dict)
        and entry.keys() == keys
        and isinstance(entry["seed"], str)
        and bool(_SEED_RE.fullmatch(entry["seed"]))
        and all(type(entry[name]) is int and entry[name] >= 0 for name in keys - {"seed"})
        and entry["notAfter"] - entry["notBefore"] == KEY_LIFETIME_MS
    )


def _state_valid(state) -> bool:
    """Exact key lifetime, and a previous key whose grace ends at most 15 minutes after rotation."""
    if not (
        isinstance(state, dict)
        and state.keys() == {"v", "current", "previous"}
        and state["v"] == 1
        and _entry_valid(state["current"], previous=False)
    ):
        return False
    previous = state["previous"]
    if previous is None:
        return True
    if not _entry_valid(previous, previous=True):
        return False
    rotated_at = min(previous["notAfter"], state["current"]["notBefore"])
    return previous["graceUntil"] <= rotated_at + KEY_GRACE_MS


def _rotation_due(current: dict | SealedKey, now_ms: int) -> bool:
    not_before = current["notBefore"] if isinstance(current, dict) else current.not_before_ms
    not_after = current["notAfter"] if isinstance(current, dict) else current.not_after_ms
    # A caller whose clock reading predates the newest key is stale: no rotation for that.
    return now_ms >= not_after - ROTATE_BEFORE_EXPIRY_MS or now_ms < not_before - CLOCK_JUMP_BACK_MS


def _advance(state: dict | None, now_ms: int) -> dict:
    """Rotate before expiry, keep the previous key for the grace period, then drop it."""
    current = state["current"] if state else None
    previous = state["previous"] if state else None
    if current is None or _rotation_due(current, now_ms):
        previous = None
        if current is not None:
            previous = {**current, "graceUntil": min(now_ms, current["notAfter"]) + KEY_GRACE_MS}
        current = {
            "seed": os.urandom(sc.XWING_SEED_LEN).hex(),
            "notBefore": now_ms,
            "notAfter": now_ms + KEY_LIFETIME_MS,
        }
    if previous is not None and now_ms >= previous["graceUntil"]:
        previous = None
    return {"v": 1, "current": current, "previous": previous}


def _materialize(entry: dict) -> SealedKey:
    xwing = sc.XWingKey(bytes.fromhex(entry["seed"]))
    kc = sc.encode_key_config(xwing.public_key, entry["notBefore"], entry["notAfter"])
    return SealedKey(
        sc.key_id(kc), kc, entry["notBefore"], entry["notAfter"], entry.get("graceUntil"), xwing
    )


def _due(current: SealedKey, previous: SealedKey | None, now_ms: int) -> bool:
    return _rotation_due(current, now_ms) or (
        previous is not None and now_ms >= previous.grace_until_ms
    )


class SealedKeyStore:
    """The enclave's current and previous X-Wing keys, shared by every process through one file.

    The seed comes from os.urandom (the enclave kernel RNG). The state file is mode 0600 in the
    enclave's memory-backed filesystem and is replaced atomically. Gunicorn workers and the
    enclave supervisor advance it under an exclusive flock; readers reload it when it changes.
    """

    def __init__(self, state_dir):
        self._dir = Path(state_dir)
        self._path = self._dir / "sealed-key.json"
        self._mutex = threading.Lock()
        self._cache: tuple | None = None

    def current(self, now_ms: int) -> SealedKey:
        return self._keys(now_ms)[0]

    def drop_retired(self, now_ms: int) -> None:
        """Forget what current() and lookup() would no longer use, and everything if that cannot be told."""
        try:
            self._keys(now_ms)
        except Exception:
            with self._mutex:
                self._cache = None

    def lookup(self, kid: bytes, now_ms: int) -> SealedKey | None:
        current, previous = self._keys(now_ms)
        if kid == current.key_id:
            return current
        if previous is not None and kid == previous.key_id and now_ms < previous.grace_until_ms:
            return previous
        return None

    def _signature(self):
        try:
            stat_result = os.stat(self._path, follow_symlinks=False)
        except FileNotFoundError:
            return None
        return stat_result.st_ino, stat_result.st_mtime_ns, stat_result.st_size

    def _read(self) -> dict | None:
        try:
            fd = os.open(self._path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "rb") as stream:
            raw = stream.read(4097)
        try:
            state = json.loads(raw)
        except ValueError:
            return None
        return state if _state_valid(state) else None  # anything else is replaced by a fresh key

    def _write(self, state: dict) -> None:
        temporary = self._dir / "sealed-key.json.tmp"
        temporary.unlink(missing_ok=True)
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(json.dumps(state, separators=(",", ":")).encode("ascii"))
            os.replace(temporary, self._path)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise

    def _keys(self, now_ms: int) -> tuple[SealedKey, SealedKey | None]:
        with self._mutex:
            cache = self._cache
            if cache and cache[0] == self._signature() and not _due(cache[1], cache[2], now_ms):
                return cache[1], cache[2]
            self._dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            lock_path = self._dir / "sealed-key.lock"
            lock_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX)
                # The rotation time is read under the lock, so a caller that waited never
                # rotates again with an older clock reading.
                locked_now = max(now_ms, _now_ms())
                state = self._read()
                advanced = _advance(state, locked_now)
                if advanced != state:
                    self._write(advanced)
                current = _materialize(advanced["current"])
                previous = _materialize(advanced["previous"]) if advanced["previous"] else None
                self._cache = (self._signature(), current, previous)
            finally:
                os.close(lock_fd)
            return current, previous


class ReplayBusy(Exception):
    """More new request ids per second than the replay cache admits."""


class SealedReplayCache:
    """Request ids accepted in the last 660 seconds, and the x-request-id of sealed prompts, shared
    by all workers through one SQLite file.

    Each check-and-insert is one IMMEDIATE transaction. Rows are deleted only after they expire,
    never to make room. Admission caps new ids per second across workers so the tables cannot
    reach their page cap; a full or failing database still raises and the caller refuses the
    request. The file must contain exactly this schema (no triggers or other objects). It lives
    in enclave memory, so worker restarts keep every committed row.
    """

    def __init__(self, path):
        self._path = Path(path)
        self._ready = False

    def _connect(self) -> sqlite3.Connection:
        if not self._ready:
            ensure_private_db_file(self._path)
        connection = sqlite3.connect(self._path, timeout=5.0, isolation_level=None)
        try:
            connection.execute(f"PRAGMA max_page_count = {int(REPLAY_MAX_PAGES)}")
            if not self._ready:
                for sql in _REPLAY_TABLES:
                    kind, name = sql.split()[1:3]
                    sql = sql.replace(f"{kind} {name}", f"{kind} IF NOT EXISTS {name}", 1)
                    connection.execute(sql)
                schema = connection.execute("SELECT type, name, sql FROM sqlite_master").fetchall()
                if sorted(schema) != _REPLAY_SCHEMA:
                    raise RuntimeError("unexpected replay cache schema")
                self._ready = True
        except BaseException:
            connection.close()
            raise
        return connection

    @staticmethod
    def _advance_clock(connection: sqlite3.Connection, now_ms: int) -> None:
        """Rows are deleted by clock readings. After a much older reading, a request whose row is gone
        could still count as fresh and run again, so such a reading is refused."""
        now = now_ms // CLOCK_STEP_MS
        newest = connection.execute("PRAGMA user_version").fetchone()[0]  # a number in the file's header
        if now < newest - CLOCK_MAX_LAG_STEPS:
            raise RuntimeError("the clock went back")
        connection.execute(f"PRAGMA user_version = {max(now, newest)}")

    def accept(self, rid: str, now_ms: int) -> bool:
        key = bytes.fromhex(rid)
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            self._advance_clock(connection, now_ms)
            connection.execute("DELETE FROM seen WHERE expires_ms <= ?", (now_ms,))
            if connection.execute("SELECT 1 FROM seen WHERE rid = ?", (key,)).fetchone():
                connection.execute("ROLLBACK")
                return False
            expires_ms = now_ms + REPLAY_TTL_MS
            last_second = connection.execute(
                "SELECT COUNT(*) FROM seen WHERE expires_ms > ? AND expires_ms <= ?",
                (expires_ms - 1000, expires_ms),
            ).fetchone()[0]
            if last_second >= REPLAY_MAX_INSERTS_PER_SECOND:
                connection.execute("ROLLBACK")
                raise ReplayBusy()
            connection.execute("INSERT INTO seen VALUES (?, ?)", (key, expires_ms))
            connection.execute("COMMIT")
            return True
        finally:
            connection.close()

    def _mark(self, user_id: str, request_id: str, now_ms: int, received: bool,
              force: bool = False) -> bool:
        """Atomically: if the user's id has the other mark (and not force), return False and change
        nothing; otherwise set this mark for the next 660 seconds and return True."""
        key = hashlib.sha256(f"{user_id}\0{request_id}".encode()).digest()[:16]
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            self._advance_clock(connection, now_ms)
            connection.execute("DELETE FROM requests WHERE expires_ms <= ?", (now_ms,))
            row = connection.execute("SELECT received FROM requests WHERE id = ?", (key,))
            row = row.fetchone()
            if row is not None and bool(row[0]) != received and not force:
                connection.execute("ROLLBACK")
                return False
            connection.execute(
                "INSERT OR REPLACE INTO requests VALUES (?, ?, ?)",
                (key, int(received), now_ms + REPLAY_TTL_MS),
            )
            connection.execute("COMMIT")
            return True
        finally:
            connection.close()

    def reserve(self, user_id: str, request_id: str, now_ms: int) -> bool:
        """Record a sealed prompt's request id as received, before it runs, and again when its
        job is registered. False if a sealed status read already answered 404 for that id: the
        prompt must not run."""
        return self._mark(user_id, request_id, now_ms, True)

    def tombstone(self, user_id: str, request_id: str, now_ms: int) -> bool:
        """For a sealed status read that found no job: record that the id was reported missing,
        so a prompt with it can never run, and return True; or return False if the prompt was
        received (it is still pending)."""
        return self._mark(user_id, request_id, now_ms, False)

    def abandon(self, user_id: str, request_id: str, now_ms: int) -> None:
        """A received prompt that will not run after all (its job could not be registered): a
        tombstone, so status reads answer 404 and a later copy is refused."""
        self._mark(user_id, request_id, now_ms, False, force=True)


class NsmAttester:
    """Requests an attestation document from the Nitro Secure Module through libnsm."""

    def attest(self, *, nonce: bytes, public_key: bytes, user_data: bytes) -> bytes:
        from nitro_attestation import _attest

        return _attest(user_data, nonce, public_key)


@dataclass(frozen=True, eq=False)
class SealedRuntime:
    keys: SealedKeyStore
    replay: SealedReplayCache
    attester: object
    epoch: str


def _drop_retired_keys(store_ref) -> None:
    """A worker keeps the keys it used in memory. Drop them on time also when no request comes."""
    while True:
        time.sleep(WORKER_KEY_CHECK_S)
        store = store_ref()
        if store is None:  # the app is gone (tests)
            return
        store.drop_retired(_now_ms())
        del store


def _runtime(state_dir: Path, attester, epoch: str) -> SealedRuntime:
    keys = SealedKeyStore(state_dir)
    threading.Thread(target=_drop_retired_keys, args=(weakref.ref(keys),), name="sealed-key-retirement", daemon=True).start()
    return SealedRuntime(keys, SealedReplayCache(state_dir / "replay.sqlite3"), attester, epoch)


def create_enclave_state_dir(secret_root) -> Path:
    """Run by the enclave bootstrap after the secret bundle is materialized: a fresh directory
    bound to a new boot id in NITRO_SEALED_BOOT_ID (a NITRO_* name the bundle cannot set)."""
    boot_id = os.urandom(16).hex()
    base = Path(SEALED_STATE_BASE)
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    if base.is_symlink() or not base.is_dir():
        raise RuntimeError("The sealed state base must be a plain directory.")
    path = base / f"sealed-{boot_id}"
    if path.resolve().is_relative_to(Path(secret_root).resolve()):
        raise RuntimeError("Sealed state must live outside the secret bundle root.")
    os.mkdir(path, 0o700)  # FileExistsError: refuse to start on a pre-existing directory
    os.environ["NITRO_SEALED_BOOT_ID"] = boot_id
    return path


def enclave_state_dir() -> Path | None:
    """The bootstrap-created directory of this boot, or None if absent or not as created."""
    boot_id = os.environ.get("NITRO_SEALED_BOOT_ID", "")
    if not _BOOT_ID_RE.fullmatch(boot_id):
        return None
    path = Path(SEALED_STATE_BASE) / f"sealed-{boot_id}"
    try:
        state = os.lstat(path)
    except FileNotFoundError:
        return None
    if (
        not stat.S_ISDIR(state.st_mode)
        or state.st_uid != os.geteuid()
        or stat.S_IMODE(state.st_mode) != 0o700
    ):
        return None
    return path


def _enclave_ready() -> bool:
    return (
        os.environ.get("NITRO_ENCLAVE_MODE") == "1"
        and os.path.isfile(LIBNSM_PATH)
        and bool(_EPOCH_RE.fullmatch(os.environ.get("PRYV_RELEASE_SECURITY_EPOCH", "")))
        and enclave_state_dir() is not None
    )


_ENCLAVE_KEYS: SealedKeyStore | None = None


def maintain_enclave_key() -> None:
    """Run every second by the enclave supervisor so rotation and retirement stay on time."""
    global _ENCLAVE_KEYS
    if not _enclave_ready():
        return
    if _ENCLAVE_KEYS is None:
        _ENCLAVE_KEYS = SealedKeyStore(enclave_state_dir())
    _ENCLAVE_KEYS.current(_now_ms())


def require_private_nsm_device() -> None:
    """Enclave start-up check. The NSM driver creates /dev/nsm with mode 0666; the bootstrap makes
    it root:<app group> 0660. Anyone else who can open it, such as the media user, could get
    attestation documents for this enclave's measurements with inputs of their choosing."""
    try:
        info = os.stat(NSM_DEVICE)
    except FileNotFoundError:
        return  # no NSM: nothing to protect, and no attestation either
    if info.st_uid != 0 or info.st_gid != os.getegid() or info.st_mode & 0o007:
        raise RuntimeError(f"{NSM_DEVICE} must be root:<app group> with no access for others")


def install(app) -> None:
    """Wrap the app with the /v3/sealed middleware; enable it in a Nitro enclave with libnsm."""
    if os.environ.get("NITRO_ENCLAVE_MODE") == "1":
        require_private_nsm_device()  # the app refuses to start otherwise
    if _enclave_ready():
        app.extensions[EXTENSION] = _runtime(
            enclave_state_dir(), NsmAttester(), os.environ["PRYV_RELEASE_SECURITY_EPOCH"]
        )
    app.wsgi_app = SealedChannelMiddleware(app)


def enable_local(app, *, attester, state_dir, epoch: str) -> None:
    """Enable the channel outside an enclave with an injected attester (tests, dev server)."""
    if os.environ.get("NITRO_ENCLAVE_MODE") == "1":
        raise RuntimeError("A local attester cannot be used in enclave mode.")
    if not _EPOCH_RE.fullmatch(epoch):
        raise ValueError("epoch must be 32 lowercase hexadecimal characters")
    app.extensions[EXTENSION] = _runtime(Path(state_dir), attester, epoch)


def available(app) -> bool:
    runtime = app.extensions.get(EXTENSION)
    if runtime is None:
        return False
    try:
        runtime.keys.current(_now_ms())
    except Exception:
        return False
    return True


class RequestAbandoned(Exception):
    """A sealed status read already answered 404 for this prompt's request id."""


def sealed_request_received(user_id: str, request_id: str) -> None:
    """Mark a sealed prompt's request id received for its authenticated user, before it runs and
    again when its job is registered. Raises RequestAbandoned after a 404 status read for it, and
    other errors when the ledger is unavailable: the prompt must not run in either case."""
    runtime = current_app.extensions[EXTENSION]
    if not runtime.replay.reserve(user_id, request_id, _now_ms()):
        raise RequestAbandoned()


def sealed_request_abandoned(user_id: str, request_id: str) -> None:
    current_app.extensions[EXTENSION].replay.abandon(user_id, request_id, _now_ms())


def sealed_request_missing(user_id: str, request_id: str) -> bool:
    """For a sealed GET /prompt/requests/<id> that found no job: True when the answer may be 404
    (a tombstone now prevents that prompt from ever running), False when the prompt was received
    and is still pending. Raises if the ledger cannot be read; never answer 404 then."""
    runtime = current_app.extensions[EXTENSION]
    return runtime.replay.tombstone(user_id, request_id, _now_ms())


def sealed_key_response():
    """POST /.well-known/pryv-sealed-key: attest the current key configuration for a nonce.

    NSM calls are bounded per worker (a queue with a timeout). Everything reaches the enclave
    from 127.0.0.1, so per-source rate limits belong at the edge (web proxy, parent HAProxy).
    """
    headers = {"Cache-Control": "no-store"}
    runtime = current_app.extensions.get(EXTENSION)
    if runtime is None:
        return "", 404, headers
    if request.mimetype != "application/octet-stream" or request.content_length != 32:
        return "", 400, headers
    nonce = request.get_data(cache=False)
    if len(nonce) != 32:
        return "", 400, headers
    if not _ATTESTATION_SLOTS.acquire(timeout=ATTESTATION_WAIT_S):
        return "", 503, headers
    try:
        key = runtime.keys.current(_now_ms())
        document = runtime.attester.attest(
            nonce=nonce,
            public_key=hashlib.sha256(key.key_config).digest(),
            user_data=USER_DATA_PREFIX + runtime.epoch.encode("ascii"),
        )
        body = {
            "v": 1,
            "keyConfig": binascii.b2a_base64(key.key_config, newline=False).decode("ascii"),
            "attestation": binascii.b2a_base64(document, newline=False).decode("ascii"),
        }
        return Response(json.dumps(body), headers=headers, mimetype="application/json")
    except Exception:
        # No operational details or substitute evidence on failure.
        return "", 503, headers
    finally:
        _ATTESTATION_SLOTS.release()


class _Rejected(Exception):
    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status = status
        self.code = code


def _plain(start_response, status: int, code: str):
    body = json.dumps({"code": code}).encode("ascii")
    start_response(
        f"{status} {HTTP_STATUS_CODES[status]}",
        [
            ("Content-Type", "application/json"),
            ("Content-Length", str(len(body))),
            ("Cache-Control", "no-store"),
        ],
    )
    return [body]


def _head(status: int, headers: list) -> bytes:
    head = {"v": 1, "status": status, "headers": headers}
    return json.dumps(head, separators=(",", ":")).encode("utf-8")


def _sealed_error(sealer: sc.ResponseSealer, status: int, code: str) -> list[bytes]:
    return [
        sealer.prefix,
        sealer.frame(_head(status, [["content-type", "application/json"]])),
        sealer.frame(json.dumps({"code": code}).encode("ascii"), final=True),
    ]


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _no_write(_data):
    raise RuntimeError("write() is not supported for sealed requests")


def _canonical_host() -> str:
    # DOMAIN_NAME is measured into the image; the secret bundle cannot override it.
    return os.environ.get("DOMAIN_NAME", "").strip().lower() or "localhost"


class _UploadBusy(Exception):
    pass


class _UploadTooSlow(Exception):
    pass


def _read_body(outer: Request, held: list, max_bytes: int) -> bytearray | None:
    """The outer body, or None above max_bytes. Bytes past the first BODY_BUDGET_FREE_BYTES are
    counted against the worker's budget as they arrive (held[0] tracks them for the caller to give
    back). The average rate must stay above SEALED_MIN_UPLOAD_RATE after the grace period, and no
    step may take longer than UPLOAD_STALL_S; the time a client waits for the budget counts for
    neither. Small reads keep the WSGI server from buffering and copying large blocks. A read
    returns only once its whole step has arrived (gunicorn's Body.read), so a watchdog checks both
    limits too and, when the upload falls behind, shuts the connection's read side, which ends the
    read."""
    stream = outer.stream  # werkzeug stops one byte past the cap
    body = bytearray()
    started = last_step = time.monotonic()
    waiting = False  # for the budget

    def too_slow(received: int) -> bool:
        elapsed = time.monotonic() - started - SEALED_UPLOAD_GRACE_S
        return elapsed > 0 and received < SEALED_MIN_UPLOAD_RATE * elapsed

    done, cut = threading.Event(), threading.Event()
    sock = outer.environ.get("gunicorn.socket") or outer.environ.get("werkzeug.socket")

    def watch():
        while not done.wait(0.25):
            if waiting:
                continue
            # One step may be in flight.
            if too_slow(len(body) + _READ_STEP) or time.monotonic() - last_step > UPLOAD_STALL_S:
                cut.set()
                # Not SSLSocket.shutdown: it drops the TLS state, so later writes go out clear.
                try:
                    socket.socket.shutdown(sock, socket.SHUT_RD)
                except OSError:
                    pass
                return

    if isinstance(sock, socket.socket):
        threading.Thread(target=watch, name="sealed-upload-watchdog", daemon=True).start()
    try:
        while chunk := stream.read(_READ_STEP):
            last_step = time.monotonic()
            counted = max(0, len(body) + len(chunk) - BODY_BUDGET_FREE_BYTES) - held[0]
            if counted > 0:
                waiting = True
                taken = _BODY_BUDGET.take(counted, SEALED_BUSY_WAIT_S)
                started += time.monotonic() - last_step
                last_step = time.monotonic()
                waiting = False
                if not taken:
                    raise _UploadBusy()
                held[0] += counted
            body += chunk
            if len(body) > max_bytes:
                return None
            if too_slow(len(body)):
                raise _UploadTooSlow()
    except Exception:
        if cut.is_set():
            raise _UploadTooSlow() from None
        raise
    finally:
        done.set()
    if cut.is_set():
        raise _UploadTooSlow()
    if outer.content_length is not None and len(body) != outer.content_length:
        raise ValueError("truncated body")
    return body


def _parse_inner(inner, now_ms: int):
    """Check the decoded inner request. The base64 body is taken out of `inner` and decoded,
    so no copy of it outlives this call."""
    if not isinstance(inner, dict) or inner.keys() != _INNER_KEYS:
        raise _Rejected(400, "SEALED_INVALID_REQUEST")
    rid, ts, method, path = inner["rid"], inner["ts"], inner["method"], inner["path"]
    query, headers = inner["query"], inner["headers"]
    if (
        type(inner["v"]) is not int
        or inner["v"] != 1
        or not isinstance(rid, str)
        or not _RID_RE.fullmatch(rid)
        or type(ts) is not int
        or not all(isinstance(value, str) for value in (method, path, query, inner["body"]))
        or not isinstance(headers, list)
    ):
        raise _Rejected(400, "SEALED_INVALID_REQUEST")
    if abs(now_ms - ts) > MAX_CLOCK_SKEW_MS:
        raise _Rejected(400, "SEALED_STALE_REQUEST")
    if not sealed_route_allowed(method, path):
        raise _Rejected(403, "SEALED_ROUTE_NOT_ALLOWED")
    if not _QUERY_RE.fullmatch(query):
        raise _Rejected(400, "SEALED_INVALID_REQUEST")
    seen = set()
    for item in headers:
        if not isinstance(item, list) or [type(x) for x in item] != [str, str]:
            raise _Rejected(400, "SEALED_INVALID_REQUEST")
        name, value = item
        if name not in SEALED_HEADERS or name in seen or not _HEADER_VALUE_RE.fullmatch(value):
            raise _Rejected(400, "SEALED_HEADER_NOT_ALLOWED")
        if name == "x-request-id" and not _ID_RE.fullmatch(value):  # becomes a polled route id
            raise _Rejected(400, "SEALED_HEADER_NOT_ALLOWED")
        seen.add(name)
    if method == "POST" and path == "/prompt" and "x-request-id" not in seen:
        raise _Rejected(400, "SEALED_INVALID_REQUEST")  # its status is read by this id
    body = inner.pop("body")
    try:
        payload = binascii.a2b_base64(body, strict_mode=True)
    except ValueError:  # binascii.Error, or a non-ASCII string
        raise _Rejected(400, "SEALED_INVALID_REQUEST") from None
    del body
    if method == "GET" and payload:
        raise _Rejected(400, "SEALED_INVALID_REQUEST")
    return rid, method, path, query, headers, payload


def _put(events: queue.Queue, item, stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            events.put(item, timeout=0.5)
            return
        except queue.Full:
            continue


class SealedChannelMiddleware:
    """Terminates POST /v3/sealed and runs the decrypted inner request through the Flask app.

    Errors before decryption are plaintext JSON with a code only. Everything after a successful
    decryption, including errors, is sealed to the client. Only this middleware sets
    environ["pryv.sealed"]; WSGI servers prefix client headers with HTTP_, and the key is
    removed from every incoming environ.
    """

    def __init__(self, app):
        self._app = app
        self._inner = app.wsgi_app

    def __call__(self, environ, start_response):
        environ.pop(SEALED_ENVIRON_KEY, None)
        if environ.get("PATH_INFO") != SEALED_PATH:
            return self._ordinary(environ, start_response)
        runtime = self._app.extensions.get(EXTENSION)
        if runtime is None:
            return _plain(start_response, 404, "SEALED_UNAVAILABLE")
        outer = Request(environ)
        outer.max_content_length = SEALED_MAX_BODY_BYTES + 1
        if outer.method != "POST":
            return _plain(start_response, 405, "SEALED_METHOD_NOT_ALLOWED")
        if outer.mimetype != REQUEST_CONTENT_TYPE:
            return _plain(start_response, 415, "SEALED_UNSUPPORTED_MEDIA_TYPE")
        length = outer.content_length
        if length is not None and length > SEALED_MAX_BODY_BYTES:
            return _plain(start_response, 413, "SEALED_TOO_LARGE")
        held = [0]  # body bytes counted against the worker's budget, given back once decoded
        try:
            try:
                body = _read_body(outer, held, SEALED_MAX_BODY_BYTES)
            except RequestEntityTooLarge:
                body = None
            except _UploadBusy:
                return _plain(start_response, 503, "SEALED_BUSY")
            except _UploadTooSlow:
                return _plain(start_response, 408, "SEALED_UPLOAD_TOO_SLOW")
            except Exception:
                return _plain(start_response, 400, "SEALED_MALFORMED")
            if body is None:
                return _plain(start_response, 413, "SEALED_TOO_LARGE")
            # Large bodies take one of a few per-worker slots while they are decrypted and decoded.
            large = len(body) > SEALED_LARGE_BODY_BYTES
            if large and not _LARGE_BODY_SLOTS.acquire(timeout=SEALED_BUSY_WAIT_S):
                return _plain(start_response, 503, "SEALED_BUSY")
            try:
                box = [body]
                del body
                return self._open(environ, start_response, runtime, box)
            finally:
                if large:
                    _LARGE_BODY_SLOTS.release()
        finally:
            _BODY_BUDGET.give(held[0])

    def _ordinary(self, environ, start_response):
        """Read the body of any other route before the app runs, within the same budget and rates, so
        that no client without an account can hold threads or memory with one. The app answers for a
        body that was refused (BODY_REFUSED_KEY), with its own headers."""
        outer = Request(environ, populate_request=False)
        length = outer.content_length
        chunked = "chunked" in environ.get("HTTP_TRANSFER_ENCODING", "").lower()
        if not length and not chunked:
            return self._inner(environ, start_response)
        max_bytes = MAX_BODY_BYTES.get(environ.get("PATH_INFO"), DEFAULT_MAX_BODY_BYTES)
        if max_bytes is None:
            from ai_functions import requires_verified_inference

            # A verified-only release refuses attachments here (403), so it does not read them either.
            max_bytes = DEFAULT_MAX_BODY_BYTES if requires_verified_inference() else (
                self._app.config.get("MAX_CONTENT_LENGTH") or SEALED_MAX_BODY_BYTES
            )
        outer.max_content_length = max_bytes + 1
        held, body, refused = [0], None, None
        try:
            try:
                if length is None or length <= max_bytes:
                    body = _read_body(outer, held, max_bytes)
            except RequestEntityTooLarge:
                pass
            except _UploadBusy:
                refused = (503, "SERVER_BUSY")
            except _UploadTooSlow:
                refused = (408, "UPLOAD_TOO_SLOW")
            except Exception:
                refused = (400, "INVALID_BODY")
            if body is None:
                environ[BODY_REFUSED_KEY] = refused or (413, "REQUEST_TOO_LARGE")
                environ[BODY_LIMIT_KEY] = max_bytes
            environ["wsgi.input"] = io.BytesIO(body or b"")
            environ["CONTENT_LENGTH"] = str(len(body or b""))
            environ.pop("HTTP_TRANSFER_ENCODING", None)
            del body
            return self._inner(environ, start_response)
        finally:
            _BODY_BUDGET.give(held[0])

    def _open(self, environ, start_response, runtime, box):
        body = box.pop()  # the only reference, so it can be dropped once decrypted
        try:
            kid, hdr, enc, ciphertext = sc.parse_request(body)
        except sc.SealedError:
            return _plain(start_response, 400, "SEALED_MALFORMED")
        now_ms = _now_ms()
        try:
            key = runtime.keys.lookup(kid, now_ms)
        except Exception:
            return _plain(start_response, 503, "SEALED_UNAVAILABLE")
        if key is None:
            # 412, not 421: fetch implementations retry a 421 on a new connection with the body.
            return _plain(start_response, 412, "SEALED_UNKNOWN_KEY")
        try:
            padded, context = sc.open_request(key.xwing, hdr, enc, ciphertext)
        except sc.SealedError:
            return _plain(start_response, 400, "SEALED_DECRYPT_FAILED")
        finally:
            ciphertext.release()
            del body  # only the decrypted copy stays alive

        sealer = sc.ResponseSealer(context, enc)
        start_response(
            "200 OK",
            [
                ("Content-Type", RESPONSE_CONTENT_TYPE),
                ("Cache-Control", "no-store"),
                ("X-Accel-Buffering", "no"),
            ],
        )
        try:
            # Each copy is dropped as soon as the next one exists: padded plaintext, then text,
            # then the base64 body. Peak is about twice the body instead of five times.
            try:
                with sc.unpad(padded, sc.REQUEST_BLOCK) as data:
                    text = str(data, "utf-8")
            except (sc.SealedError, UnicodeDecodeError):
                raise _Rejected(400, "SEALED_INVALID_REQUEST") from None
            finally:
                del padded
            try:
                if text.count(",") > SEALED_MAX_COMMAS or max(text.count("["), text.count("{")) > SEALED_MAX_BRACKETS:
                    raise ValueError("too many values")
                inner = json.loads(text, object_pairs_hook=_unique_keys)
            except (ValueError, RecursionError):
                raise _Rejected(400, "SEALED_INVALID_REQUEST") from None
            finally:
                del text
            rid, method, path, query, headers, payload = _parse_inner(inner, now_ms)
            del inner
            try:
                accepted = runtime.replay.accept(rid, now_ms)
            except ReplayBusy:
                raise _Rejected(503, "SEALED_BUSY") from None
            except Exception:
                raise _Rejected(503, "SEALED_UNAVAILABLE") from None
            if not accepted:
                raise _Rejected(409, "SEALED_REPLAY")
        except _Rejected as rejected:
            return _sealed_error(sealer, rejected.status, rejected.code)

        host = _canonical_host()
        inner = {name: environ[name] for name in _COPIED_ENVIRON_KEYS if name in environ}
        inner.update(
            {
                "REQUEST_METHOD": method,
                "SCRIPT_NAME": "",
                "PATH_INFO": path,
                "QUERY_STRING": query,
                "SERVER_NAME": host,
                "SERVER_PORT": "443",
                "HTTP_HOST": host,
                "CONTENT_LENGTH": str(len(payload)),
                "wsgi.url_scheme": "https",
                "wsgi.input": io.BytesIO(payload),
                SEALED_ENVIRON_KEY: True,
            }
        )
        for name, value in headers:
            http_name = "HTTP_" + name.upper().replace("-", "_")
            inner["CONTENT_TYPE" if name == "content-type" else http_name] = value
        return self._stream(sealer, inner)

    def _stream(self, sealer: sc.ResponseSealer, environ: dict):
        """Seal the inner response. The app runs on its own thread, in a copied context that
        carries the sealed flag. Body bytes are coalesced: a frame is sealed 100 ms after the
        oldest unsent byte, at 65532 unsent bytes, or at the end of the body."""
        yield sealer.prefix
        events: queue.Queue = queue.Queue(maxsize=64)
        stop = threading.Event()
        head: dict = {}

        def start_inner(status, response_headers, exc_info=None):
            if exc_info is not None and head:
                raise exc_info[1].with_traceback(exc_info[2])
            head["status"] = int(status.split(" ", 1)[0])
            head["headers"] = [[name.lower(), value] for name, value in response_headers]
            return _no_write

        def produce():
            _SEALED.set(True)  # only in this thread's copied context
            app_iter = None
            try:
                app_iter = self._inner(environ, start_inner)
                if head:
                    _put(events, ("head", None), stop)
                for chunk in app_iter:
                    if stop.is_set():
                        return
                    if chunk:
                        _put(events, ("data", bytes(chunk)), stop)
                _put(events, ("end", None), stop)
            except BaseException as exc:  # re-raised by the consumer: the stream is truncated
                _put(events, ("error", exc), stop)
            finally:
                close = getattr(app_iter, "close", None)
                if close is not None:
                    close()

        threading.Thread(
            target=contextvars.copy_context().run, args=(produce,), daemon=True, name="sealed"
        ).start()

        pending: collections.deque = collections.deque()  # (memoryview, arrival time)
        pending_bytes = 0
        sent_head = False

        def take(size: int) -> bytes:
            nonlocal pending_bytes
            parts = []
            while size:
                view, arrived = pending[0]
                if len(view) <= size:
                    pending.popleft()
                else:
                    pending[0] = (view[size:], arrived)
                    view = view[:size]
                parts.append(view)
                size -= len(view)
            data = b"".join(parts)
            pending_bytes -= len(data)
            return data

        try:
            while True:
                timeout = None
                if pending:
                    timeout = pending[0][1] + COALESCE_SECONDS - time.monotonic()
                    if timeout <= 0:
                        yield sealer.frame(take(pending_bytes))
                        continue
                try:
                    kind, value = events.get(timeout=timeout)
                except queue.Empty:
                    continue
                if kind == "error":
                    raise value
                if not sent_head:
                    sent_head = True
                    yield sealer.frame(_head(head["status"], head["headers"]))
                if kind == "end":
                    yield sealer.frame(take(pending_bytes), final=True)
                    return
                if kind == "data":
                    pending.append((memoryview(value), time.monotonic()))
                    pending_bytes += len(value)
                    while pending_bytes >= sc.MAX_FRAME_DATA:
                        yield sealer.frame(take(sc.MAX_FRAME_DATA))
        finally:
            stop.set()
