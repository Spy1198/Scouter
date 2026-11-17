"""Parallel Showdown replay-log fetching (replay.pokemonshowdown.com ONLY; never used for Smogon).

`fetch_logs_in_order` returns results in the same order as the input ids, so everything done with them
(parsing, db.save_replay) happens in the same order as the serial loop and the output is identical.
Requests are bounded twice: at most `workers` in flight with a bounded look-ahead window, and a shared
per-host limiter that spaces request starts across all workers.
"""

import collections
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, Iterator, Optional, Sequence, Tuple

MIN_REQUEST_INTERVAL = 0.5  # seconds between request STARTS on the host, across all workers
FAILURE_PAUSE = 2.0  # extra global pause after an empty result (404, 429 give-up, network error)
WINDOW_PER_WORKER = 4  # bounded queue: ids submitted ahead of the one being consumed


class HostRateLimiter:
    """Thread-safe: acquire() blocks until the next request may start; pause() delays every worker."""

    def __init__(
        self,
        min_interval: float = MIN_REQUEST_INTERVAL,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Any] = time.sleep,
    ):
        self.min_interval = min_interval
        self._clock, self._sleep = clock, sleep
        self._lock = threading.Lock()
        self._next_start = 0.0

    def acquire(self) -> None:
        with self._lock:
            now = self._clock()
            start = max(now, self._next_start)
            self._next_start = start + self.min_interval
        wait = start - now
        if wait > 0:
            self._sleep(wait)

    def pause(self, seconds: float) -> None:
        with self._lock:
            self._next_start = max(self._next_start, self._clock() + seconds)


def fetch_logs_in_order(
    ids: Sequence[str],
    fetch_one: Callable[..., Dict[str, Any]],
    *,
    workers: int,
    delay: float = 0.5,
    limiter: Optional[HostRateLimiter] = None,
) -> Iterator[Tuple[str, Dict[str, Any]]]:
    """Yield (id, log) pairs in input order, fetching up to `workers` logs at a time.

    `fetch_one(rid, delay=delay)` is the normal fetch_replay_log. An exception from a fetch is raised
    when its turn comes (as the serial loop would), and the remaining work is cancelled.
    """
    limiter = limiter or HostRateLimiter()

    def work(rid: str) -> Dict[str, Any]:
        limiter.acquire()
        data = fetch_one(rid, delay=delay)
        if not data:
            limiter.pause(FAILURE_PAUSE)
        return data

    window = max(1, workers) * WINDOW_PER_WORKER
    pending: "collections.deque[Tuple[str, Any]]" = collections.deque()
    todo = iter(ids)
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        try:
            while True:
                while len(pending) < window:
                    rid = next(todo, None)
                    if rid is None:
                        break
                    pending.append((rid, pool.submit(work, rid)))
                if not pending:
                    return
                rid, future = pending.popleft()
                yield rid, future.result()
        finally:
            for _rid, future in pending:
                future.cancel()
