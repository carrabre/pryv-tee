from __future__ import annotations

import os
import sqlite3
import threading
import time
from collections import defaultdict, deque

from utils import ensure_private_db_file


class RateLimiter:
    """
    In-memory per-key rate limiter (RPM + TPM) using a 60s sliding window.
    Suitable for single-process deployments; can be replaced by Redis later.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._req_times: dict[str, deque[int]] = defaultdict(deque)  # key_id -> [ts_ms]
        self._tok_events: dict[str, deque[tuple[int, int]]] = defaultdict(deque)  # key_id -> [(ts_ms, tokens)]

    @staticmethod
    def _now_ms() -> int:
        return int(time.time() * 1000)

    @staticmethod
    def _prune_times(dq: deque[int], now_ms: int, window_ms: int) -> None:
        while dq and (now_ms - dq[0]) > window_ms:
            dq.popleft()

    @staticmethod
    def _prune_token_events(dq: deque[tuple[int, int]], now_ms: int, window_ms: int) -> None:
        while dq and (now_ms - dq[0][0]) > window_ms:
            dq.popleft()

    def check_rate_limit(
        self,
        *,
        key_id: str,
        rpm_limit: int,
        tpm_limit: int,
        tokens: int = 0,
    ) -> tuple[bool, dict]:
        """
        Returns (allowed, info) where info can be used to set headers.
        """
        now_ms = self._now_ms()
        window_ms = 60_000

        if not isinstance(key_id, str) or not key_id:
            return False, {"code": "rate_limit_invalid_key"}
        if not isinstance(rpm_limit, int) or rpm_limit <= 0:
            rpm_limit = 60
        if not isinstance(tpm_limit, int) or tpm_limit <= 0:
            tpm_limit = 100_000
        if not isinstance(tokens, int) or tokens < 0:
            tokens = 0

        with self._lock:
            rq = self._req_times[key_id]
            tq = self._tok_events[key_id]
            self._prune_times(rq, now_ms, window_ms)
            self._prune_token_events(tq, now_ms, window_ms)

            used_rpm = len(rq)
            used_tpm = sum(t for (_ts, t) in tq)

            rpm_remaining = max(0, rpm_limit - used_rpm)
            tpm_remaining = max(0, tpm_limit - used_tpm)

            # reset is when the oldest event falls out of the window
            rpm_reset_ms = (rq[0] + window_ms) if rq else (now_ms + window_ms)
            tpm_reset_ms = (tq[0][0] + window_ms) if tq else (now_ms + window_ms)
            reset_ms = min(rpm_reset_ms, tpm_reset_ms)

            rpm_blocked = used_rpm >= rpm_limit
            tpm_blocked = (used_tpm + tokens) > tpm_limit if tokens else used_tpm >= tpm_limit

            if rpm_blocked or tpm_blocked:
                if not rq:
                    self._req_times.pop(key_id, None)
                if not tq:
                    self._tok_events.pop(key_id, None)
                info = {
                    "allowed": False,
                    "code": "rate_limit_exceeded_rpm" if rpm_blocked else "rate_limit_exceeded_tpm",
                    "retry_after_s": max(1, int((reset_ms - now_ms + 999) / 1000)),
                    "rpm": {
                        "limit": rpm_limit,
                        "remaining": rpm_remaining,
                        "reset": int(rpm_reset_ms / 1000),
                    },
                    "tpm": {
                        "limit": tpm_limit,
                        "remaining": tpm_remaining,
                        "reset": int(tpm_reset_ms / 1000),
                    },
                }
                return False, info

            # record usage
            rq.append(now_ms)
            if tokens:
                tq.append((now_ms, tokens))
            elif not tq:
                self._tok_events.pop(key_id, None)

            if len(self._req_times) > 1024:
                stale_req = [
                    k for k, v in self._req_times.items()
                    if not v or (now_ms - v[-1]) > window_ms
                ]
                for k in stale_req:
                    self._req_times.pop(k, None)
                stale_tok = [
                    k for k, v in self._tok_events.items()
                    if not v or (now_ms - v[-1][0]) > window_ms
                ]
                for k in stale_tok:
                    self._tok_events.pop(k, None)

            used_rpm2 = len(rq)
            used_tpm2 = sum(t for (_ts, t) in tq)

            info = {
                "allowed": True,
                "code": "ok",
                "retry_after_s": None,
                "rpm": {
                    "limit": rpm_limit,
                    "remaining": max(0, rpm_limit - used_rpm2),
                    "reset": int(((rq[0] + window_ms) if rq else (now_ms + window_ms)) / 1000),
                },
                "tpm": {
                    "limit": tpm_limit,
                    "remaining": max(0, tpm_limit - used_tpm2),
                    "reset": int(((tq[0][0] + window_ms) if tq else (now_ms + window_ms)) / 1000),
                },
            }
            return True, info


class SQLiteRateLimiter:
    """
    SQLite-backed rate limiter for single-host multi-process setups.
    Uses a shared DB file for a 60s sliding window.
    """

    _PURGE_INTERVAL_MS = 30_000

    def __init__(self, db_path: str):
        self._lock = threading.Lock()
        self._db_path = db_path
        self._last_purge_ms = 0
        self._conn = self._connect(db_path)
        self._init_schema()

    @staticmethod
    def _now_ms() -> int:
        return int(time.time() * 1000)

    def _connect(self, db_path: str) -> sqlite3.Connection:
        ensure_private_db_file(db_path, wal=True)  # the workers of an instance start together
        conn = sqlite3.connect(db_path, timeout=5.0, check_same_thread=False)
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_schema(self) -> None:
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS rate_req (key_id TEXT, ts_ms INTEGER)"
        )
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS rate_tok (key_id TEXT, ts_ms INTEGER, tokens INTEGER)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_rate_req ON rate_req (key_id, ts_ms)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_rate_tok ON rate_tok (key_id, ts_ms)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_rate_req_ts ON rate_req (ts_ms)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_rate_tok_ts ON rate_tok (ts_ms)"
        )
        self._conn.commit()

    def check_rate_limit(
        self,
        *,
        key_id: str,
        rpm_limit: int,
        tpm_limit: int,
        tokens: int = 0,
    ) -> tuple[bool, dict]:
        now_ms = self._now_ms()
        window_ms = 60_000
        if not isinstance(key_id, str) or not key_id:
            return False, {"code": "rate_limit_invalid_key"}
        if not isinstance(rpm_limit, int) or rpm_limit <= 0:
            rpm_limit = 60
        if not isinstance(tpm_limit, int) or tpm_limit <= 0:
            tpm_limit = 100_000
        if not isinstance(tokens, int) or tokens < 0:
            tokens = 0
        window_start = now_ms - window_ms
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("BEGIN IMMEDIATE")
            try:
                if (now_ms - self._last_purge_ms) >= self._PURGE_INTERVAL_MS:
                    cur.execute("DELETE FROM rate_req WHERE ts_ms < ?", (window_start,))
                    cur.execute("DELETE FROM rate_tok WHERE ts_ms < ?", (window_start,))
                    self._last_purge_ms = now_ms
                cur.execute(
                    "SELECT COUNT(1) FROM rate_req WHERE key_id = ? AND ts_ms >= ?",
                    (key_id, window_start),
                )
                used_rpm = int(cur.fetchone()[0] or 0)
                cur.execute(
                    "SELECT COALESCE(SUM(tokens), 0) FROM rate_tok WHERE key_id = ? AND ts_ms >= ?",
                    (key_id, window_start),
                )
                used_tpm = int(cur.fetchone()[0] or 0)
                rpm_remaining = max(0, rpm_limit - used_rpm)
                tpm_remaining = max(0, tpm_limit - used_tpm)
                rpm_blocked = used_rpm >= rpm_limit
                tpm_blocked = (used_tpm + tokens) > tpm_limit if tokens else used_tpm >= tpm_limit
                rpm_reset_ms = now_ms + window_ms
                tpm_reset_ms = now_ms + window_ms
                info = {
                    "allowed": not (rpm_blocked or tpm_blocked),
                    "code": "ok",
                    "retry_after_s": None,
                    "rpm": {
                        "limit": rpm_limit,
                        "remaining": rpm_remaining,
                        "reset": int(rpm_reset_ms / 1000),
                    },
                    "tpm": {
                        "limit": tpm_limit,
                        "remaining": tpm_remaining,
                        "reset": int(tpm_reset_ms / 1000),
                    },
                }
                if rpm_blocked or tpm_blocked:
                    info["code"] = "rate_limit_exceeded_rpm" if rpm_blocked else "rate_limit_exceeded_tpm"
                    info["retry_after_s"] = max(
                        1,
                        int((min(rpm_reset_ms, tpm_reset_ms) - now_ms + 999) / 1000),
                    )
                    self._conn.rollback()
                    return False, info
                cur.execute("INSERT INTO rate_req (key_id, ts_ms) VALUES (?, ?)", (key_id, now_ms))
                if tokens:
                    cur.execute(
                        "INSERT INTO rate_tok (key_id, ts_ms, tokens) VALUES (?, ?, ?)",
                        (key_id, now_ms, tokens),
                    )
                self._conn.commit()
                info["rpm"]["remaining"] = max(0, rpm_limit - (used_rpm + 1))
                info["tpm"]["remaining"] = max(0, tpm_limit - (used_tpm + tokens))
                return True, info
            except Exception:
                try:
                    self._conn.rollback()
                except Exception:
                    pass
                raise


def build_rate_limiter():
    db_path = os.environ.get("RATE_LIMIT_DB_PATH")
    if isinstance(db_path, str) and db_path.strip():
        return SQLiteRateLimiter(db_path.strip())
    return RateLimiter()


