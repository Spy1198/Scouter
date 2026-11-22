"""Adaptive (AIMD) request-rate limiter for Smogon page fetches. Opt-in: SCOUT_ADAPTIVE_RATE=1.

Starts at the current effective rate, raises it by a small step only after a run of clean responses, and on any
403/429/PoW-challenge/timeout/slowdown halves the rate, pauses every caller and lowers the cap for the rest of the
run. The lowered cap is persisted (smogon_rate_state.json next to the DB) and respected by later runs for 1 hour.
A burst of throttles (several 429s in a row) counts as ONE throttle for the cap: it is lowered once, not once per 429.
Hard cap: env SCOUT_SMOGON_MAX_RPS (default = the starting rate, i.e. no speed-up unless the user raises it).
"""

import json
import logging
import os
import threading
import time
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

ENV_FLAG = "SCOUT_ADAPTIVE_RATE"
ENV_MAX_RPS = "SCOUT_SMOGON_MAX_RPS"
STATE_FILENAME = "smogon_rate_state.json"
STATE_TTL = 3600.0  # a persisted cap expires after 1 hour (was 6: one bad moment held later runs at the floor)
BURST_WINDOW = 60.0  # throttles closer together than this belong to the same burst and lower the cap only once

STEP_RPS = 0.1  # additive increase
CLEAN_NEEDED = 20  # consecutive clean responses before each increase
CAP_FACTOR = 0.75  # after a throttle, cap = 0.75 x the rate that triggered it
MIN_RPS_ABS = 0.25
COOLDOWN_BLOCK = 30.0  # pause after 403/429/PoW/timeout
COOLDOWN_SLOW = 10.0  # pause after sustained slowdown
SLOW_FACTOR = 2.5  # slow = latency > 2.5 x EWMA baseline ...
SLOW_ABS = 4.0  # ... or above this many seconds
SLOW_STREAK = 3  # consecutive slow responses that count as a slowdown (one spike is ignored)
EWMA_ALPHA = 0.2


def adaptive_enabled(environ=None) -> bool:
    return (environ if environ is not None else os.environ).get(ENV_FLAG, "") == "1"


def state_path_for(db_path: str) -> str:
    """The state file lives next to the DB file."""
    return os.path.join(os.path.dirname(os.path.abspath(db_path)), STATE_FILENAME)


def load_saved_cap(path: Optional[str], wall: Callable[[], float] = time.time, ttl: float = STATE_TTL) -> Optional[float]:
    """Return the persisted cap (req/s) if the file is valid and younger than `ttl`, else None. Never raises."""
    if not path:
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        cap, ts = float(data["cap_rps"]), float(data["ts"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    age = wall() - ts
    if cap <= 0 or age < 0 or age >= ttl:
        return None
    return cap


def save_cap(path: Optional[str], cap: float, wall: Callable[[], float] = time.time) -> None:
    """Atomically write {cap_rps, ts}. Best-effort: I/O errors are logged and ignored."""
    if not path:
        return
    tmp = f"{path}.tmp{os.getpid()}"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"cap_rps": cap, "ts": wall()}, fh)
        os.replace(tmp, path)
    except OSError as exc:
        logger.warning(f"could not persist Smogon rate cap to {path}: {exc}")
        try:
            os.unlink(tmp)
        except OSError:
            pass


class AdaptiveRateLimiter:
    """Thread-safe. acquire() spaces request starts at 1/rate; record_* adjust the rate (AIMD)."""

    def __init__(
        self,
        start_rps: float,
        max_rps: Optional[float] = None,
        *,
        state_path: Optional[str] = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Any] = time.sleep,
        wall: Callable[[], float] = time.time,
        step_rps: float = STEP_RPS,
        clean_needed: int = CLEAN_NEEDED,
    ):
        self._clock, self._sleep, self._wall = clock, sleep, wall
        self._lock = threading.Lock()
        self.state_path = state_path
        self.step_rps = step_rps
        self.clean_needed = clean_needed

        self.start_rps = float(start_rps)
        env_cap = float(max_rps) if max_rps else self.start_rps
        saved = load_saved_cap(state_path, wall)
        self.cap_rps = min(env_cap, saved) if saved else env_cap
        self.floor_rps = min(MIN_RPS_ABS, self.cap_rps)
        self.rate = min(self.start_rps, self.cap_rps)

        self._next_start = 0.0
        self._last_throttle_at: Optional[float] = None
        self._clean = 0
        self._slow_run = 0
        self._ewma: Optional[float] = None
        # report counters
        self.requests = 0
        self.throttles = 0  # bursts (what lowers the cap)
        self.throttle_events = 0  # every throttle signal, including the extra ones inside a burst
        self.increases = 0
        self.paused_seconds = 0.0

    @classmethod
    def from_env(cls, start_rps: float, db_path: str, environ=None, **kw) -> "AdaptiveRateLimiter":
        env = environ if environ is not None else os.environ
        raw = env.get(ENV_MAX_RPS, "")
        try:
            max_rps = float(raw) if raw else None
        except ValueError:
            max_rps = None
        if max_rps is not None and max_rps <= 0:
            max_rps = None
        return cls(start_rps, max_rps, state_path=state_path_for(db_path), **kw)

    # -- pacing ---------------------------------------------------------------------------------------------
    def acquire(self) -> None:
        with self._lock:
            now = self._clock()
            start = max(now, self._next_start)
            self._next_start = start + 1.0 / self.rate
            self.requests += 1
        wait = start - now
        if wait > 0:
            self._sleep(wait)

    def pause(self, seconds: float) -> None:
        with self._lock:
            self._pause_locked(seconds)

    def _pause_locked(self, seconds: float) -> None:
        until = self._clock() + seconds
        if until > self._next_start:
            self.paused_seconds += until - max(self._next_start, self._clock())
            self._next_start = until

    # -- feedback -------------------------------------------------------------------------------------------
    def record_success(self, latency: float, challenge: bool = False) -> None:
        """A 2xx response. `challenge` = it was a PoW challenge page that recurred after the cookie was solved."""
        if challenge:
            self.record_throttle("pow")
            return
        with self._lock:
            slow = latency > SLOW_ABS or (self._ewma is not None and latency > SLOW_FACTOR * self._ewma)
            if slow:
                self._clean = 0
                self._slow_run += 1
                if self._slow_run < SLOW_STREAK:
                    return
                self._slow_run = 0
                self._throttle_locked("slow", COOLDOWN_SLOW)
                return
            self._slow_run = 0
            self._ewma = latency if self._ewma is None else (1 - EWMA_ALPHA) * self._ewma + EWMA_ALPHA * latency
            self._clean += 1
            if self._clean >= self.clean_needed:
                self._clean = 0
                new = min(self.cap_rps, self.rate + self.step_rps)
                if new > self.rate:
                    self.rate = new
                    self.increases += 1

    def record_throttle(self, kind: str, retry_after: Optional[float] = None) -> None:
        """403 / 429 / recurring PoW challenge / timeout / 5xx. Halve the rate, pause everyone, lower the cap."""
        with self._lock:
            cooldown = COOLDOWN_SLOW if kind == "slow" else COOLDOWN_BLOCK
            if retry_after:
                cooldown = max(cooldown, float(retry_after))
            self._throttle_locked(kind, cooldown)

    def _throttle_locked(self, kind: str, cooldown: float) -> None:
        trigger = self.rate
        now = self._clock()
        self.throttle_events += 1
        self._clean = 0
        self._slow_run = 0
        in_burst = self._last_throttle_at is not None and now - self._last_throttle_at < BURST_WINDOW
        self._last_throttle_at = now          # sliding: a storm that keeps going stays one burst
        if in_burst:
            # Same burst: keep everybody paused, but do not halve / lower the cap again (that is what used to compound
            # three 429s into the 0.25 req/s floor).
            self._pause_locked(cooldown)
            logger.warning(f"adaptive rate: {kind} again within the same burst; cap stays {self.cap_rps:.2f}, "
                           f"pausing {cooldown:.0f}s")
            return
        self.throttles += 1
        # The cap never compounds below MIN_RPS_ABS (unless the user's own cap is lower): repeated throttles
        # must not grind the crawl to ~0 req/s; the existing consecutive-429 abort is the stop condition.
        self.cap_rps = min(self.cap_rps, max(MIN_RPS_ABS, CAP_FACTOR * trigger))
        self.rate = min(self.cap_rps, max(self.floor_rps, trigger / 2.0))
        self._pause_locked(cooldown)
        logger.warning(
            f"adaptive rate: {kind} at {trigger:.2f} req/s -> rate {self.rate:.2f}, cap {self.cap_rps:.2f}, "
            f"pausing {cooldown:.0f}s"
        )
        saved = load_saved_cap(self.state_path, self._wall)
        save_cap(self.state_path, min(self.cap_rps, saved) if saved else self.cap_rps, self._wall)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "rate": self.rate, "cap": self.cap_rps, "requests": self.requests,
                "throttles": self.throttles, "throttle_events": self.throttle_events, "increases": self.increases,
                "paused_seconds": self.paused_seconds,
            }
