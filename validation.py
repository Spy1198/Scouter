"""Input validation for the Discord /scout bot (no Discord or network imports).

Every function raises ValidationError with a message that is safe to show to the user.
"""

import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from matcher import is_plausible_alt_name, to_id

DEFAULT_FORMAT = "gen9ou"
MAX_PLAYER_LEN = 30
MAX_TOUR_TERMS = 60
MAX_ALTS = 10

# /scout time_limit: fixed choices (label -> seconds; None means "until done", bounded by the safety ceiling).
DEFAULT_TIME_LIMIT = "15 min (default)"
TIME_LIMITS: Dict[str, Optional[int]] = {
    "15 min (default)": 15 * 60,
    "30 min": 30 * 60,
    "1 hour": 60 * 60,
    "2 hours": 2 * 60 * 60,
    "4 hours": 4 * 60 * 60,
    "Until done": None,
}

# First character may not be '-' (it could be read as a command-line option).
_PLAYER_RE = re.compile(r"[A-Za-z0-9 ._][A-Za-z0-9 ._-]*")
_FORMAT_RE = re.compile(r"gen[1-9][a-z]{2}[a-z0-9]{0,28}")  # letters must follow the digit, so "gen10ou" is rejected
_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_DIGITS_RE = re.compile(r"[0-9]+")


class ValidationError(ValueError):
    """A user-supplied value was rejected."""


@dataclass(frozen=True)
class ScoutRequest:
    player: str
    format: str
    since: str  # YYYY-MM-DD
    tour: Optional[List[str]]  # subforum IDs, or None meaning "all"
    format_filter: bool
    time_limit: str = DEFAULT_TIME_LIMIT  # one of TIME_LIMITS (canonical label)
    alts: Tuple[str, ...] = ()  # manual alts: Showdown names the user says are this player's, for this run only
    include_probable: bool = False  # also count the probable (unconfirmed) alts


def validate_player(raw: Optional[str]) -> str:
    """Whitelist: letters, digits, space, '.', '_', '-'; no leading '-'; max 30 chars."""
    player = (raw or "").strip()
    if not player:
        raise ValidationError("Player name is required.")
    if len(player) > MAX_PLAYER_LEN:
        raise ValidationError(f"Player name is too long (max {MAX_PLAYER_LEN} characters).")
    if player.startswith("-"):
        raise ValidationError("Player name cannot start with '-'.")
    if not _PLAYER_RE.fullmatch(player):
        raise ValidationError(
            "Player name may only contain letters, digits, spaces, '.', '_' and '-'."
        )
    return player


def validate_alts(raw: Optional[str], player: str = "") -> Tuple[str, ...]:
    """Comma-separated Showdown names. Duplicates and the player's own name are dropped."""
    seen = {to_id(player)}
    out: List[str] = []
    for part in (raw or "").split(","):
        if not part.strip():
            continue
        try:
            name = validate_player(part)
        except ValidationError as e:
            raise ValidationError(f"Alt: {e}")
        if not is_plausible_alt_name(name):
            raise ValidationError(f"Alt is not a usable Showdown name: {name}")
        if to_id(name) not in seen:
            seen.add(to_id(name))
            out.append(name)
    if len(out) > MAX_ALTS:
        raise ValidationError(f"Too many alts (max {MAX_ALTS}).")
    return tuple(out)


def validate_format(raw: Optional[str]) -> str:
    """Showdown format id such as gen9ou or gen9ubers; blank means the default."""
    fmt = (raw or "").strip().lower()
    if not fmt:
        return DEFAULT_FORMAT
    if not _FORMAT_RE.fullmatch(fmt):
        raise ValidationError("Format must look like gen9ou (generation digit 1-9, then letters/digits).")
    return fmt


def validate_time_limit(raw: Optional[str]) -> str:
    """One of the fixed TIME_LIMITS labels (case and spacing are forgiven); blank means the default."""
    text = " ".join((raw or "").split())
    if not text:
        return DEFAULT_TIME_LIMIT
    for label in TIME_LIMITS:
        if text.casefold() == label.casefold():
            return label
    raise ValidationError("Time limit must be one of: " + ", ".join(TIME_LIMITS) + ".")


def time_limit_seconds(label: str) -> Optional[int]:
    """Seconds for a validated label; None means 'until done'."""
    return TIME_LIMITS[label]


def _utc_today() -> date:
    return datetime.now(timezone.utc).date()


def default_since(today: Optional[date] = None) -> str:
    """Today minus 12 months as YYYY-MM-DD (29 Feb becomes 28 Feb)."""
    today = today or _utc_today()
    try:
        start = today.replace(year=today.year - 1)
    except ValueError:
        start = today.replace(year=today.year - 1, day=28)
    return start.isoformat()


def validate_since(raw: Optional[str], today: Optional[date] = None) -> str:
    """Strict YYYY-MM-DD, not in the future; blank means the rolling 12-month default.

    Anything else is rejected, because scout.py silently treats an unparseable value as "no limit".
    """
    today = today or _utc_today()
    text = (raw or "").strip()
    # Discord sometimes leaves the option's own name in the box ("since: 2025-10-01"): drop it
    text = re.sub(r"^(?:since\s*:\s*)+", "", text, flags=re.I).strip()
    if not text:
        return default_since(today)
    if not _DATE_RE.fullmatch(text):
        raise ValidationError("Since must be a date in YYYY-MM-DD form.")
    try:
        parsed = datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        raise ValidationError("Since is not a real calendar date.") from None
    if parsed > today:
        raise ValidationError("Since cannot be in the future.")
    return parsed.isoformat()


def validate_tour(raw: Optional[str], entries: Sequence[Dict[str, Any]]) -> Optional[List[str]]:
    """Turn a comma-separated list of subforum IDs or names into IDs (None means all subforums).

    A term matches an exact ID, else an exact name (case-insensitive), else a unique name substring.
    """
    if raw is None or not raw.strip():
        return None
    terms: List[str] = []
    for part in raw.split(","):
        part = part.strip()
        if part and part not in terms:
            terms.append(part)
    if not terms:
        raise ValidationError("Tour list is empty.")
    if len(terms) > MAX_TOUR_TERMS:
        raise ValidationError(f"Too many tour entries (max {MAX_TOUR_TERMS}).")

    known = [(str(e.get("id", "")), str(e.get("name", ""))) for e in entries if isinstance(e, dict)]
    ids: List[str] = []
    for term in terms:
        if _DIGITS_RE.fullmatch(term):
            match = [sid for sid, _ in known if sid == term]
            if not match:
                raise ValidationError(f"Unknown subforum ID: {term}")
            found = match[0]
        else:
            folded = term.casefold()
            exact = [sid for sid, name in known if name.casefold() == folded]
            if exact:
                found = exact[0]
            else:
                partial = [sid for sid, name in known if folded in name.casefold()]
                if not partial:
                    raise ValidationError(f"Unknown tour: {term}")
                if len(partial) > 1:
                    raise ValidationError(f"Ambiguous tour '{term}' matches {len(partial)} subforums; use the ID.")
                found = partial[0]
        if found not in ids:
            ids.append(found)
    return ids


def validate_request(
    player: Optional[str],
    format: Optional[str] = None,
    since: Optional[str] = None,
    tour: Optional[str] = None,
    format_filter: bool = False,
    entries: Sequence[Dict[str, Any]] = (),
    today: Optional[date] = None,
    time_limit: Optional[str] = None,
    alts: Optional[str] = None,
    include_probable: bool = False,
) -> ScoutRequest:
    name = validate_player(player)
    return ScoutRequest(
        player=name,
        alts=validate_alts(alts, name),
        include_probable=bool(include_probable),
        format=validate_format(format),
        since=validate_since(since, today),
        tour=validate_tour(tour, entries),
        format_filter=bool(format_filter),
        time_limit=validate_time_limit(time_limit),
    )
