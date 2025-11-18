#!/usr/bin/env python3
"""
Synthetic benchmark that highlights the latency savings of running
`get_user` and `get_chat` concurrently versus serially. This mirrors the new
threaded approach in `app.py`.
"""

import statistics
import time
from concurrent.futures import ThreadPoolExecutor


USER_LATENCY_S = 0.12
CHAT_LATENCY_S = 0.14
ITERATIONS = 20


def fake_get_user() -> None:
    """Simulate a typical Pinata user fetch."""
    time.sleep(USER_LATENCY_S)


def fake_get_chat() -> None:
    """Simulate a typical Pinata chat fetch."""
    time.sleep(CHAT_LATENCY_S)


def run_sequential() -> list[float]:
    """Run the two simulated fetches one after the other."""
    durations: list[float] = []
    for _ in range(ITERATIONS):
        start = time.perf_counter()
        fake_get_user()
        fake_get_chat()
        durations.append(time.perf_counter() - start)
    return durations


def run_concurrent() -> list[float]:
    """Run the two simulated fetches in parallel threads."""
    durations: list[float] = []
    with ThreadPoolExecutor(max_workers=2) as executor:
        for _ in range(ITERATIONS):
            start = time.perf_counter()
            futures = [
                executor.submit(fake_get_user),
                executor.submit(fake_get_chat),
            ]
            for future in futures:
                future.result()
            durations.append(time.perf_counter() - start)
    return durations


def summarize(label: str, durations: list[float]) -> None:
    ms = [d * 1000 for d in durations]
    print(
        f"{label}: avg {statistics.mean(ms):.2f}ms, "
        f"median {statistics.median(ms):.2f}ms, "
        f"min {min(ms):.2f}ms, "
        f"max {max(ms):.2f}ms"
    )


def main() -> None:
    print(f"Simulated latencies: user={USER_LATENCY_S * 1000:.0f}ms, chat={CHAT_LATENCY_S * 1000:.0f}ms")
    sequential = run_sequential()
    concurrent = run_concurrent()
    summarize("Sequential", sequential)
    summarize("Concurrent", concurrent)
    ratio = statistics.mean(concurrent) / statistics.mean(sequential)
    print(f"Concurrent run is {ratio * 100:.1f}% of sequential time.")


if __name__ == "__main__":
    main()
