"""The SQLite files that worker processes share: nonces, sealed replay ids, PII drafts, rate limits and
OAuth state.

Closing any descriptor of a file drops every POSIX lock the process holds on it, so a store that opens
its own database outside SQLite makes SQLite's locks disappear. These tests run real processes and
threads, because one process calling the store in turn never shows it.
"""

from __future__ import annotations

import collections
import json
import os
import sqlite3
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

import app as app_module
import sealed_inference
import wallet_auth
from pryv_mcp.oauth_store import SQLiteOAuthStore
from utils import ensure_private_db_file

REPO = Path(__file__).resolve().parents[1]
PROCESSES, THREADS = 4, 8


def _python(script: str, *args: str) -> str:
    done = subprocess.run([sys.executable, "-c", script, *args], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


# Another process tries to take the byte range that every SQLite connection holds a shared lock on
# while it reads, writes or has a WAL database open (PENDING_BYTE + 2, 510 bytes).
PROBE = """
import fcntl, os, sys
fd = os.open(sys.argv[1], os.O_RDWR)
try:
    fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB, 510, 0x40000000 + 2)
    print("free")
except OSError:
    print("held")
"""


def _nonces(directory: Path, monkeypatch):
    monkeypatch.setenv("PRYV_WALLET_AUTH_STATE_DIR", str(directory))
    return directory / "nonces.sqlite3", wallet_auth._nonce_store


def _sealed_replays(directory: Path, _monkeypatch):
    path = directory / "replay.sqlite3"
    # Every call is a first use, like the threads of a new worker that arrive together.
    return path, lambda: sealed_inference.SealedReplayCache(path)._connect()


def _pii_drafts(directory: Path, monkeypatch):
    path = directory / "pii-drafts.sqlite3"
    monkeypatch.setenv("PII_DRAFT_DB_PATH", str(path))

    def connect():
        app_module._PII_DRAFT_DB_INITIALIZED.discard(str(path))  # a first use again
        return app_module._pii_draft_db_connect()

    return path, connect


def _oauth_state(directory: Path, _monkeypatch):
    path = directory / "oauth.sqlite3"

    def connect():
        SQLiteOAuthStore(str(path))
        return sqlite3.connect(path)

    return path, connect


@pytest.mark.parametrize("store", [_nonces, _sealed_replays, _pii_drafts, _oauth_state])
def test_using_a_store_keeps_the_locks_of_other_threads(tmp_path, monkeypatch, store):
    path, connect = store(tmp_path / "state", monkeypatch)
    writer = connect()
    writer.execute("BEGIN IMMEDIATE")
    connect().close()  # another thread of this process uses the store
    assert _python(PROBE, str(path)) == "held"
    writer.execute("ROLLBACK")
    writer.close()
    assert _python(PROBE, str(path)) == "free"  # the probe itself works


def test_a_new_database_file_is_private_and_a_planted_link_is_refused(tmp_path):
    path = tmp_path / "state" / "new.sqlite3"
    ensure_private_db_file(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and path.stat().st_nlink == 1
    assert [entry.name for entry in path.parent.iterdir()] == ["new.sqlite3"]
    path.write_bytes(b"kept")
    ensure_private_db_file(path)
    assert path.read_bytes() == b"kept"

    planted = tmp_path / "state" / "planted.sqlite3"
    planted.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(OSError, match="plain file"):
        ensure_private_db_file(planted)
    assert not (tmp_path / "elsewhere").exists()


# Every process runs this: it reports when it is ready, waits for the start time, then all threads of
# all processes offer the same ids at the same moment, one database after the other.
WORKER = """
import collections, json, os, sys, threading, time
sys.path.insert(0, sys.argv[1])
work = json.loads(sys.argv[2])
if work["store"] == "nonces":
    import wallet_auth
    def offer(_index, value):
        return wallet_auth._nonce_admit(value, int(time.time() * 1000), value)[0]
    offer(0, os.urandom(8).hex())  # steady state: this worker has used the store before
else:
    import sealed_inference
    caches = [sealed_inference.SealedReplayCache(path) for path in work["paths"]]
    def offer(index, value):
        return "recorded" if caches[index].accept(value, int(time.time() * 1000)) else "replayed"
print("ready", flush=True)
start = float(sys.stdin.readline())
results, lock = collections.Counter(), threading.Lock()
def run():
    for index, ids in enumerate(work["ids"]):
        time.sleep(max(0.0, start + index * work["pause"] - time.time()))
        for value in ids:
            try:
                outcome = offer(index, value)
            except Exception as exc:
                outcome = f"{type(exc).__name__}: {exc}"
            with lock:
                results[value + " " + outcome] += 1
threads = [threading.Thread(target=run) for _ in range(work["threads"])]
[thread.start() for thread in threads]
[thread.join() for thread in threads]
print(json.dumps(results))
"""


def _run_workers(command: list[str], env: dict | None = None) -> list:
    """Run the command in every process from the same moment on; the JSON each of them prints."""
    workers = [
        subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, env={**os.environ, **(env or {})})
        for _ in range(PROCESSES)
    ]
    try:
        for worker in workers:
            assert worker.stdout.readline().strip() == "ready", worker.stderr.read()
        start = time.time() + 0.3
        for worker in workers:
            worker.stdin.write(f"{start}\n")
            worker.stdin.flush()
        results = []
        for worker in workers:
            stdout, stderr = worker.communicate(timeout=90)
            assert worker.returncode == 0, stderr
            results.append(json.loads(stdout))
        return results
    finally:
        for worker in workers:
            worker.kill()
            worker.wait()


def _offer_everywhere(work: dict, env: dict | None = None) -> dict[str, collections.Counter]:
    """Outcomes per id, over every thread of every worker process."""
    outcomes: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for result in _run_workers([sys.executable, "-c", WORKER, str(REPO), json.dumps({"threads": THREADS, **work})], env):
        for key, count in result.items():
            value, outcome = key.split(" ", 1)
            outcomes[value][outcome] += count
    return outcomes


def _exactly_once(outcomes: dict[str, collections.Counter], ids: list[str]) -> None:
    expected = {"recorded": 1, "replayed": PROCESSES * THREADS - 1}
    assert {value: dict(outcomes[value]) for value in ids if dict(outcomes[value]) != expected} == {}


def _intact(path: Path) -> bool:
    connection = sqlite3.connect(path)
    try:
        return connection.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    finally:
        connection.close()


def test_a_wallet_nonce_is_accepted_once_across_processes_and_threads(tmp_path):
    ids = [[uuid.uuid4().hex for _ in range(100)] for _ in range(4)]
    env = {"PRYV_WALLET_AUTH_STATE_DIR": str(tmp_path)}
    outcomes = _offer_everywhere({"store": "nonces", "ids": ids, "pause": 0.5}, env)
    _exactly_once(outcomes, [value for group in ids for value in group])
    assert _intact(tmp_path / "nonces.sqlite3")


def test_a_sealed_request_id_is_accepted_once_from_the_first_use_on(tmp_path):
    paths = [tmp_path / str(index) / "replay.sqlite3" for index in range(8)]
    ids = [[os.urandom(16).hex() for _ in range(12)] for _ in paths]
    outcomes = _offer_everywhere({"store": "replay", "paths": [str(path) for path in paths], "ids": ids, "pause": 0.2})
    _exactly_once(outcomes, [value for group in ids for value in group])
    assert all(_intact(path) for path in paths)


LIMITER = """
import json, sys, time
sys.path.insert(0, sys.argv[1])
from rate_limiter import SQLiteRateLimiter
print("ready", flush=True)
start = float(sys.stdin.readline())
allowed = []
for index, path in enumerate(json.loads(sys.argv[2])):
    time.sleep(max(0.0, start + index * 0.1 - time.time()))
    limiter = SQLiteRateLimiter(path)
    allowed.append(sum(limiter.check_rate_limit(key_id="k", rpm_limit=20, tpm_limit=1000)[0] for _ in range(10)))
print(json.dumps(allowed))
"""


def test_workers_that_start_together_share_one_rate_limit(tmp_path):
    """Four workers create the limiter at the same moment, as gunicorn starts them: all must come up,
    and a key limited to 20 a minute gets 20 in total, not 20 per worker."""
    paths = [str(tmp_path / str(index) / "rate-limits.sqlite3") for index in range(40)]
    results = _run_workers([sys.executable, "-c", LIMITER, str(REPO), json.dumps(paths)])
    assert [sum(worker[index] for worker in results) for index in range(len(paths))] == [20] * len(paths)
    assert stat.S_IMODE(Path(paths[0]).stat().st_mode) == 0o600
