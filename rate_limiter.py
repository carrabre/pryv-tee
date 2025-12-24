from __future__ import annotations

import threading
import time
from collections import defaultdict, deque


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


