"""Configuration for the Discord /scout bot.

Values come from environment variables, falling back to a bot.env file next to this module.
The token is never printed, logged, or included in error messages.
"""

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, Iterable, List, Mapping, Optional

from config import SUBFORUMS_CONFIG_FILE

DEFAULT_ENV_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot.env")
EXPECTED_SUBFORUM_COUNT = 60

ENV_TOKEN = "SCOUT_BOT_TOKEN"
ENV_GUILD_ID = "SCOUT_GUILD_ID"
ENV_ALLOWED_USER_IDS = "SCOUT_ALLOWED_USER_IDS"  # comma- or space-separated Discord user IDs
ENV_BOT_ALTS = "SCOUT_BOT_ALTS"  # opt-in: 1/true/yes (any case) turns on auto-found alts; anything else is off
ENV_SKIP_OFFFORMAT = "SCOUT_SKIP_OFFFORMAT"  # opt-in: 1/true/yes skips subforums that cannot hold the format
ENV_REPLAY_WORKERS = "SCOUT_REPLAY_WORKERS"  # opt-in: 2-4 parallel Showdown replay-log fetches (default 1)
ENV_PAIRING_FIRST = "SCOUT_PAIRING_FIRST"  # opt-in: 1/true/yes fetches thread pages 2+ only when the player is on page 1
ENV_ATTACH_MAX_MB = "SCOUT_DISCORD_ATTACH_MAX_MB"  # largest xlsx attached to Discord when the Drive upload fails (default 8)
DEFAULT_ATTACH_MAX_MB = 8
MAX_REPLAY_WORKERS = 4
ENV_ADAPTIVE_RATE = "SCOUT_ADAPTIVE_RATE"  # opt-in: 1/true/yes turns on the adaptive Smogon rate limiter in scout.py
ENV_SMOGON_MAX_RPS = "SCOUT_SMOGON_MAX_RPS"  # hard cap (req/s) for that limiter; unset = current rate
ENV_ROLE_ID = "SCOUT_ROLE_ID"  # optional: members with this Discord role may use /scout, /teams and /scout-status (limited)
ENV_MAX_QUEUE = "SCOUT_MAX_QUEUE"  # optional: most jobs allowed to wait behind the running one (role members only)
ENV_COOLDOWN_MINUTES = "SCOUT_USER_COOLDOWN_MINUTES"  # optional: minutes a role member waits after a finished job
DEFAULT_MAX_QUEUE = 5
DEFAULT_COOLDOWN_MINUTES = 10
MAX_QUEUE_LIMIT = 50
_ENV_NAMES = (ENV_TOKEN, ENV_GUILD_ID, ENV_ALLOWED_USER_IDS, ENV_BOT_ALTS, ENV_SKIP_OFFFORMAT, ENV_REPLAY_WORKERS,
              ENV_PAIRING_FIRST, ENV_ATTACH_MAX_MB, ENV_ADAPTIVE_RATE, ENV_SMOGON_MAX_RPS,
              ENV_ROLE_ID, ENV_MAX_QUEUE, ENV_COOLDOWN_MINUTES)


class ConfigError(Exception):
    """Startup configuration is missing or invalid. Messages never contain secret values."""


@dataclass(frozen=True)
class BotConfig:
    token: str = field(repr=False)  # keeps the token out of repr()/str()/logs
    guild_id: int
    allowed_user_ids: FrozenSet[int]
    bot_alts: bool = False
    skip_offformat: bool = False
    replay_workers: int = 1
    pairing_first: bool = False
    attach_max_mb: int = DEFAULT_ATTACH_MAX_MB
    adaptive_rate: bool = False
    smogon_max_rps: Optional[float] = None
    role_id: Optional[int] = None  # None: only the allow-list may use the bot
    max_queue: int = DEFAULT_MAX_QUEUE
    cooldown_seconds: float = DEFAULT_COOLDOWN_MINUTES * 60.0


def load_env_file(path: str) -> Dict[str, str]:
    """Parse KEY=VALUE lines ('#' comments, optional 'export ', optional quotes). Missing file gives {}."""
    values: Dict[str, str] = {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return values
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        key, sep, value = line.partition("=")
        if not sep:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        values[key.strip()] = value
    return values


def _parse_int(name: str, text: str) -> int:
    if not re.fullmatch(r"[0-9]+", text.strip()):
        raise ConfigError(f"{name} must be a whole number.")
    return int(text.strip())


def _parse_flag(text: Optional[str]) -> bool:
    return (text or "").strip().lower() in ("1", "true", "yes")


def load_config(env_path: str = DEFAULT_ENV_PATH, environ: Optional[Mapping[str, str]] = None) -> BotConfig:
    """Environment variables override bot.env. The allow-list is required (fails closed when empty)."""
    environ = os.environ if environ is None else environ
    merged = load_env_file(env_path)
    for name in _ENV_NAMES:
        if environ.get(name, "").strip():
            merged[name] = environ[name]

    token = merged.get(ENV_TOKEN, "").strip()
    if not token:
        raise ConfigError(f"{ENV_TOKEN} is not set (environment or bot.env).")

    guild_text = merged.get(ENV_GUILD_ID, "").strip()
    if not guild_text:
        raise ConfigError(f"{ENV_GUILD_ID} is not set (environment or bot.env).")
    guild_id = _parse_int(ENV_GUILD_ID, guild_text)

    allowed_text = merged.get(ENV_ALLOWED_USER_IDS, "")
    parts = [p for p in re.split(r"[,\s]+", allowed_text) if p]
    if not parts:
        raise ConfigError(f"{ENV_ALLOWED_USER_IDS} is not set or empty (environment or bot.env).")
    allowed = frozenset(_parse_int(ENV_ALLOWED_USER_IDS, p) for p in parts)

    workers_text = merged.get(ENV_REPLAY_WORKERS, "").strip()
    workers = _parse_int(ENV_REPLAY_WORKERS, workers_text) if workers_text else 1
    if not 1 <= workers <= MAX_REPLAY_WORKERS:
        raise ConfigError(f"{ENV_REPLAY_WORKERS} must be between 1 and {MAX_REPLAY_WORKERS}.")

    attach_text = merged.get(ENV_ATTACH_MAX_MB, "").strip()
    attach_mb = _parse_int(ENV_ATTACH_MAX_MB, attach_text) if attach_text else DEFAULT_ATTACH_MAX_MB

    rps_text = merged.get(ENV_SMOGON_MAX_RPS, "").strip()
    max_rps: Optional[float] = None
    if rps_text:
        try:
            max_rps = float(rps_text)
        except ValueError:
            raise ConfigError(f"{ENV_SMOGON_MAX_RPS} must be a positive number.") from None
        if not 0 < max_rps < float("inf"):
            raise ConfigError(f"{ENV_SMOGON_MAX_RPS} must be a positive number.")

    role_text = merged.get(ENV_ROLE_ID, "").strip()
    role_id = _parse_int(ENV_ROLE_ID, role_text) if role_text else None

    queue_text = merged.get(ENV_MAX_QUEUE, "").strip()
    max_queue = _parse_int(ENV_MAX_QUEUE, queue_text) if queue_text else DEFAULT_MAX_QUEUE
    if not 1 <= max_queue <= MAX_QUEUE_LIMIT:
        raise ConfigError(f"{ENV_MAX_QUEUE} must be between 1 and {MAX_QUEUE_LIMIT}.")

    cool_text = merged.get(ENV_COOLDOWN_MINUTES, "").strip()
    cooldown_minutes = _parse_int(ENV_COOLDOWN_MINUTES, cool_text) if cool_text else DEFAULT_COOLDOWN_MINUTES
    if cooldown_minutes > 24 * 60:
        raise ConfigError(f"{ENV_COOLDOWN_MINUTES} must be at most 1440.")

    return BotConfig(token=token, guild_id=guild_id, allowed_user_ids=allowed,
                     role_id=role_id, max_queue=max_queue, cooldown_seconds=cooldown_minutes * 60.0,
                     adaptive_rate=_parse_flag(merged.get(ENV_ADAPTIVE_RATE)),
                     smogon_max_rps=max_rps,
                     bot_alts=_parse_flag(merged.get(ENV_BOT_ALTS)),
                     skip_offformat=_parse_flag(merged.get(ENV_SKIP_OFFFORMAT)),
                     replay_workers=workers,
                     pairing_first=_parse_flag(merged.get(ENV_PAIRING_FIRST)),
                     attach_max_mb=attach_mb)


def is_owner(user_id: int, config: BotConfig) -> bool:
    """On the allow-list (SCOUT_ALLOWED_USER_IDS): every command, no queue limits."""
    return user_id in config.allowed_user_ids


def has_scout_role(config: BotConfig, role_ids: Iterable[int] = ()) -> bool:
    return config.role_id is not None and config.role_id in set(role_ids)


def is_authorised(user_id: int, config: BotConfig, role_ids: Iterable[int] = ()) -> bool:
    """May use /scout, /teams and /scout-status: an owner, or a member holding the configured role."""
    return is_owner(user_id, config) or has_scout_role(config, role_ids)


def check_subforums_file(
    path: str = SUBFORUMS_CONFIG_FILE,
    expected: int = EXPECTED_SUBFORUM_COUNT,
) -> List[Dict[str, Any]]:
    """Startup check: subforums.json must exist and hold exactly `expected` entries. Returns the entries.

    The bot passes `--subforums all`, which reads this file (scout.py, pipeline.get_candidate_subforums),
    so a missing or short file would silently change which forums are crawled.
    """
    if not os.path.isfile(path):
        raise ConfigError(f"{os.path.basename(path)} is missing; the bot needs it for '--subforums all'.")
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise ConfigError(f"{os.path.basename(path)} could not be read: {type(e).__name__}.") from None
    raw = data.get("subforums") if isinstance(data, dict) else data
    if not isinstance(raw, list):
        raise ConfigError(f"{os.path.basename(path)} has no 'subforums' list.")
    entries = [e for e in raw if isinstance(e, dict) and e.get("id") not in (None, "")]
    if len(entries) != expected:
        raise ConfigError(
            f"{os.path.basename(path)} has {len(entries)} usable entries; expected {expected}."
        )
    return entries
