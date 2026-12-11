"""Name Resolution and Replay Match Classification for Scout Core.

Resolves player aliases (Scouted Alts), maps forum identities to Showdown names,
and separates confirmed matches from unconfirmed matches with explanatory reasons.
"""

import functools
import re
import logging
from datetime import datetime, timezone
from dataclasses import dataclass, field, asdict
from typing import Iterable, Optional, List, Dict, Tuple, Any, Sequence

from discussion_threads import is_commencement_title

from alt_names import is_plausible_alt_name

logger = logging.getLogger("scout.matcher")

try:
    from crawler import extract_round_label
except ImportError:
    extract_round_label = lambda text: None



def to_id(text: Any) -> str:
    """Normalize a Showdown or Smogon username to its canonical ID.

    Lowercase alphanumeric characters only, matching Pokémon Showdown's toID.
    """
    if text is None:
        return ""
    return _to_id_str(str(text))


@functools.lru_cache(maxsize=200_000)
def _to_id_str(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]", "", text).lower()


# Regex for validating canonical Showdown / Smogtours replay IDs
REPLAY_ID_REGEX = re.compile(
    r'^(?:smogtours-)?([a-zA-Z0-9]+(?:-[a-zA-Z0-9]+)*)-(\d+)(?:-([a-zA-Z0-9]+))?$',
    re.IGNORECASE,
)


@functools.lru_cache(maxsize=100_000)
def extract_replay_id(url_or_id: str) -> str:
    """Extract canonical replay ID from Showdown/Smogtours URLs or raw IDs."""
    if not url_or_id:
        return ""
    clean = url_or_id.strip()
    if "/" in clean:
        path = clean.split("?")[0].split("#")[0].rstrip("/")
        replay_id = path.split("/")[-1]
    else:
        replay_id = clean
    if replay_id.endswith(".json"):
        replay_id = replay_id[:-5]
    elif replay_id.endswith(".log"):
        replay_id = replay_id[:-4]
    if REPLAY_ID_REGEX.match(replay_id):
        return replay_id
    return ""


def _center_snippet(text: str, start_pos: int, end_pos: int, max_len: int = 200) -> str:
    """Center a window of at most max_len chars on [start_pos, end_pos]."""
    if len(text) <= max_len:
        return text
    match_len = max(0, end_pos - start_pos)
    if match_len >= max_len:
        return text[start_pos : start_pos + max_len]
    pad = max_len - match_len
    left_pad = pad // 2
    start = max(0, start_pos - left_pad)
    end = start + max_len
    if end > len(text):
        end = len(text)
        start = max(0, end - max_len)
    return text[start:end]


def _extract_numeric_id(replay_id: Optional[str]) -> Optional[str]:
    """Extract numeric battle ID from replay ID or URL, e.g. smogtours-gen8ou-966598 -> 966598."""
    if not replay_id:
        return None
    rid = extract_replay_id(replay_id) or str(replay_id).strip()
    for part in reversed(re.split(r"[-/]", rid)):
        if part.isdigit():
            return part
    return None


def _make_player_pattern(name: str) -> Optional[re.Pattern]:
    """Create a case-insensitive regex pattern matching a player's name with to_id normalization."""
    nid = to_id(name)
    if not nid:
        return None
    inner = r"[^a-zA-Z0-9]*".join(re.escape(c) for c in nid)
    pattern_str = r"(?<![a-zA-Z0-9])" + inner + r"(?![a-zA-Z0-9])"
    return re.compile(pattern_str, re.IGNORECASE)


def extract_forum_snippet(
    text: Optional[str],
    replay_id: Optional[str],
    players: Optional[Sequence[str]] = None,
    max_len: int = 200,
) -> Optional[str]:
    """Extract a snippet of at most max_len chars centered on the match.

    Search order:
    1. Exact replay ID
    2. Numeric portion of the replay ID
    3. Line or window containing both players' names (when two players known)
    4. Otherwise None
    """
    if isinstance(players, int):
        max_len = players
        players = None

    if not text:
        return None
    if not isinstance(text, str):
        text = str(text)
    if not text:
        return None

    # (1) Exact replay ID
    if replay_id:
        clean_rid = extract_replay_id(replay_id) or replay_id.strip()
        pos = text.find(clean_rid)
        if pos != -1:
            return _center_snippet(text, pos, pos + len(clean_rid), max_len)
        if replay_id != clean_rid:
            pos = text.find(replay_id)
            if pos != -1:
                return _center_snippet(text, pos, pos + len(replay_id), max_len)

    # (2) Numeric portion of the replay ID
    num_id = _extract_numeric_id(replay_id)
    if num_id:
        m = re.search(r"\b" + re.escape(num_id) + r"\b", text)
        if m:
            return _center_snippet(text, m.start(), m.end(), max_len)
        pos = text.find(num_id)
        if pos != -1:
            return _center_snippet(text, pos, pos + len(num_id), max_len)

    # (3) Line or window containing both players' names
    if players and len(players) >= 2 and players[0] and players[1]:
        pat1 = _make_player_pattern(strip_clan_tag(str(players[0])) or str(players[0]))
        pat2 = _make_player_pattern(strip_clan_tag(str(players[1])) or str(players[1]))
        if pat1 and pat2:
            # 3a. Check for a line containing both players
            for line_match in re.finditer(r"[^\r\n]+", text):
                line_str = line_match.group(0)
                m1 = pat1.search(line_str)
                if not m1:
                    continue
                m2 = pat2.search(line_str, m1.end()) if pat1.pattern == pat2.pattern else pat2.search(line_str)
                if m2:
                    p_start = line_match.start() + min(m1.start(), m2.start())
                    p_end = line_match.start() + max(m1.end(), m2.end())
                    return _center_snippet(text, p_start, p_end, max_len)

            # 3b. Check for a window containing both players
            matches1 = list(pat1.finditer(text))
            matches2 = list(pat2.finditer(text))
            best_pair = None
            min_dist = None
            for m1 in matches1:
                for m2 in matches2:
                    if m1.start() == m2.start() and m1.end() == m2.end():
                        continue
                    win_start = min(m1.start(), m2.start())
                    win_end = max(m1.end(), m2.end())
                    dist = win_end - win_start
                    if dist <= max_len:
                        if min_dist is None or dist < min_dist:
                            min_dist = dist
                            best_pair = (win_start, win_end)
            if best_pair:
                return _center_snippet(text, best_pair[0], best_pair[1], max_len)

    # (4) Otherwise None
    return None


def normalize_format(fmt: Any) -> str:
    """Normalize format string for case- and punctuation-insensitive comparison."""
    return to_id(fmt)


def extract_format_from_replay_id(replay_id: str) -> Optional[str]:
    """Extract format from replay ID prefix, e.g. smogtours-gen8ou-123 -> gen8ou."""
    if not replay_id:
        return None
    rid = extract_replay_id(replay_id) or replay_id.strip()
    clean_id = rid[10:] if rid.lower().startswith("smogtours-") else rid
    m = re.match(r"^([a-zA-Z0-9]+)-(\d+)(?:-.*)?$", clean_id, re.IGNORECASE)
    if m:
        fmt = m.group(1)
        if fmt and not fmt.isdigit() and fmt.lower() != "smogtours":
            return fmt
    return None


def strip_tier_prefix(name: str) -> str:
    """Strips a leading tier/format prefix of 1-3 words ending in a colon, e.g. 'SS OU:'."""
    if not name:
        return ""
    return re.sub(r"^[A-Za-z0-9_]+(?:\s+[A-Za-z0-9_]+){0,2}\s*:\s*", "", name.strip()).strip()


@functools.lru_cache(maxsize=200_000)
def strip_clan_tag(name: str) -> str:
    """Strips bracketed clan/team tags like '[AF] Name', '(Clan) Name', or 'Name [TAG]', as well as tier prefixes."""
    if not name:
        return ""
    cleaned = strip_tier_prefix(name)
    cleaned = re.sub(r"^[\[\(][^\]\)]+[\]\)]\s*", "", cleaned)
    cleaned = re.sub(r"\s*(?:\[[^\]]{2,6}\]|\([^)]{2,6}\))$", "", cleaned)
    return strip_tier_prefix(cleaned)


def extract_declared_alts(text: str) -> List[Tuple[str, str]]:
    """Extract explicit alt declarations from forum post text.

    Returns list of (primary_name, alt_name) tuples.
    If primary_name is unknown, returns ("", alt_name).
    """
    results = []
    if not text:
        return results

    # Pattern 1: User (Alt) vs User (Alt)
    # E.g. "SibZihafuJameza (padona_nit) vs Mallory (MalloryPS)"
    pairing_pattern = re.compile(
        r"([A-Za-z0-9_ -]{2,25})\s*\(([^)]+)\)\s*(?:vs\.?|v\.?)\s*([A-Za-z0-9_ -]{2,25})(?:\s*\(([^)]+)\))?",
        re.IGNORECASE,
    )
    for m in pairing_pattern.finditer(text):
        u1 = m.group(1).strip()
        alt1 = m.group(2).strip()
        u2 = m.group(3).strip()
        alt2 = (m.group(4) or "").strip()
        if u1 and alt1 and is_plausible_alt_name(alt1):
            results.append((u1, alt1))
        if u2 and alt2 and is_plausible_alt_name(alt2):
            results.append((u2, alt2))

    # Pattern 2: "playing as Alt", "on alt: Alt", "Showdown: Alt", "PS: Alt", "alt: Alt"
    alt_phrase_pattern = re.compile(
        r"(?:playing\s+as|on\s+alt\s*:?|alt\s*:|ps\s*:|showdown\s*:)\s*([A-Za-z0-9_ -]{3,18})",
        re.IGNORECASE,
    )
    for m in alt_phrase_pattern.finditer(text):
        alt = m.group(1).strip()
        alt = re.split(r"\s+(?:vs\.?|v\.?)\s+", alt, flags=re.IGNORECASE)[0].strip()
        if alt and is_plausible_alt_name(alt):
            results.append(("", alt))

    return results


def _vs_line_names(scope: str, opponent: str, other: str) -> bool:
    """A line of `scope` says "vs <opponent>", and what comes before "vs" on it does not name `other` (the replay's
    other player): "won vs Bob" vouches for the poster, "mabu won vs Bob" reports mabu rumoto's game."""
    if not scope or not to_id(opponent):
        return False
    words = {w for w in re.findall(r"[a-z0-9]+", str(other or "").lower()) if len(w) >= 3}
    for line in scope.splitlines():
        m = re.search(r"\bvs\.?\s*" + re.escape(opponent), line, re.I)
        if m and not words & set(re.findall(r"[a-z0-9]+", line[:m.start()].lower())):
            return True
    return False


def extract_matchup_players(text: str) -> List[Tuple[str, str]]:
    """Extract player pairings like 'PlayerA vs PlayerB' from thread titles or posts."""
    results = []
    if not text:
        return results
    text = text.replace(" ", " ").replace(" ", " ")
    pattern = re.compile(
        r"([A-Za-z0-9_ -]{2,25})\s+(?:vs\.?|v\.?)\s+([A-Za-z0-9_ -]{2,25})",
        re.IGNORECASE,
    )
    for m in pattern.finditer(text):
        p1 = m.group(1).strip()
        p2 = m.group(2).strip()
        # Filter out common false positives
        if not re.search(r"^(gen|round|week|tier|game|match|replay)\b", p1, re.I) and not re.search(
            r"^(gen|round|week|tier|game|match|replay)\b", p2, re.I
        ):
            results.append((p1, p2))
    return results


_REPLAY_URL_RE = re.compile(r"https?://replay\.pokemonshowdown\.com/\S+", re.IGNORECASE)


def local_replay_header(content: str, replay_id: str) -> Tuple[str, int, int]:
    """The pairing line a replay link sits under, how many distinct replays the post links, and how many
    distinct pairing lines those links sit under (>= 2 means a roundup post listing several matchups).

    The header is the last non-blank line before the link that is not itself a replay link (links of the
    same matchup share one header). Returns ("", n_replays, n_headers) when the replay has no such line.
    """
    if not content or not replay_id:
        return "", 0, 0
    header = ""
    mine = ""
    seen_ids: set[str] = set()
    headers: set[str] = set()
    for line in re.split(r"[\r\n]+", content.replace("\u00a0", " ")):
        line = line.strip()
        if not line:
            continue
        urls = list(_REPLAY_URL_RE.finditer(line))
        if not urls:
            header = line
            continue
        here = header
        rest = _REPLAY_URL_RE.sub("", line).strip()
        if rest:
            here = rest  # "Round 1 vs Foo https://replay..." carries its own header
        for m in urls:
            rid = extract_replay_id(m.group(0))
            if not rid:
                continue
            seen_ids.add(rid)
            if here:
                headers.add(here)
            if rid == replay_id and not mine:
                mine = here
    return mine, len(seen_ids), len(headers)


# Every pairing line below needs this in the text, so a post without it has no pairings (most posts).
# " v ", " vs. " ...: written to start at the "v", which lets the search skip everything else (checked identical to
# r"\s(?:vs?\.?)\s" ignoring case on 320,000 cached posts, and a third faster)
_PAIRING_MARK_RE = re.compile(r"[vV](?<=\s[vV])[sS]?\.?(?=\s)")


def extract_pairings_from_text(text: str) -> List[Tuple[List[str], List[str], str]]:
    """Extract candidate player pairings from forum post text line by line.

    Returns list of (p1_candidates, p2_candidates, raw_chunk).
    Handles 'target vs X', 'X vs target', spaces and symbols in names,
    Unicode whitespace around 'vs', and ignores 'Bye N' opponents.
    """
    if not text or not _PAIRING_MARK_RE.search(text):
        return []
    # The same posts are read by many rules in one run: parse once, hand every caller its own lists.
    return [(list(p1), list(p2), line) for p1, p2, line in _parse_pairings(text)]


@functools.lru_cache(maxsize=100_000)
def _parse_pairings(text: str) -> List[Tuple[List[str], List[str], str]]:
    text = text.replace(" ", " ").replace(" ", " ")
    results = []

    def is_bye(name: str) -> bool:
        cleaned = re.sub(r'[@\[\]\(\)]', '', name).strip()
        return bool(re.match(r'^bye(?:\s*\d+)?$', cleaned, re.I))

    def _get_name_candidates(raw_name: str) -> List[str]:
        cands = []
        cleaned = strip_clan_tag(raw_name).lstrip('@').strip()
        pm = re.match(r'^(.*?)\s*\(([^)]+)\)', cleaned)
        if pm and pm.group(1).strip() and not is_plausible_alt_name(pm.group(2).strip()):
            cleaned = pm.group(1).strip()  # '(1-0, 55.55%)' is a score, not an alt: drop it
            pm = None
        if cleaned:
            cands.append(cleaned)
        if pm:
            main = pm.group(1).strip()
            alt = pm.group(2).strip()
            if main:
                cands.append(main)
            if alt and is_plausible_alt_name(alt):
                cands.append(alt)
        return [c for c in cands if c]

    # Split text into lines/chunks
    lines = re.split(r'[\r\n]+', text)
    for line in lines:
        line = line.strip()
        if not line:
            continue
        parts = re.split(r'\s+(?:vs\.?|v\.?)\s+', line, flags=re.I)
        if len(parts) == 2:
            p1_raw, p2_raw = parts[0].strip(), parts[1].strip()
            p1 = re.sub(r'^(?:\[\d+\]|\(\d+\)|\d+[\.\)]|[\*\-•])\s*', '', p1_raw).strip()
            p2 = re.split(r'\s+[-–—]\s+|\s+(?=\d+[\.\)]\s+)', p2_raw)[0].strip()
            if not p1 or not p2:
                continue
            if is_bye(p1) or is_bye(p2):
                continue
            p1_cands = _get_name_candidates(p1)
            p2_cands = _get_name_candidates(p2)
            if p1_cands and p2_cands:
                results.append((p1_cands, p2_cands, line))
        elif len(parts) > 2:
            # Fallback for multiple pairings on one line separated by semicolons or pipes
            sub_chunks = re.split(r'[;\|]+', line)
            if len(sub_chunks) > 1:
                for sub in sub_chunks:
                    sub = sub.strip()
                    sub_parts = re.split(r'\s+(?:vs\.?|v\.?)\s+', sub, flags=re.I)
                    if len(sub_parts) == 2:
                        p1_raw, p2_raw = sub_parts[0].strip(), sub_parts[1].strip()
                        p1 = re.sub(r'^(?:\[\d+\]|\(\d+\)|\d+[\.\)]|[\*\-•])\s*', '', p1_raw).strip()
                        p2 = re.split(r'\s+[-–—]\s+|\s+(?=\d+[\.\)]\s+)', p2_raw)[0].strip()
                        if p1 and p2 and not is_bye(p1) and not is_bye(p2):
                            p1_cands = _get_name_candidates(p1)
                            p2_cands = _get_name_candidates(p2)
                            if p1_cands and p2_cands:
                                results.append((p1_cands, p2_cands, sub))
    return results


def to_unix_timestamp(val: Any) -> Optional[int]:
    """Parses a timestamp, YYYY-MM-DD string, or ISO string into a UTC unix timestamp."""
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        return int(val)
    if isinstance(val, str):
        if val.isdigit():
            return int(val)
        try:
            dt = datetime.fromisoformat(val)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return int(dt.timestamp())
        except Exception:
            pass
        for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S%z"):
            try:
                dt = datetime.strptime(val, fmt).replace(tzinfo=timezone.utc)
                return int(dt.timestamp())
            except ValueError:
                continue
    return None


@dataclass
class MatchRecord:
    replay_id: str
    player: str
    opponent: str
    result: str
    winner: Optional[str]
    round_label: Optional[str] = None
    thread_title: Optional[str] = None
    thread_id: Optional[str] = None
    post_id: Optional[str] = None
    post_url: Optional[str] = None
    source: str = "search"
    replay_url: str = ""
    uploadtime: Optional[int] = None
    date: str = ""
    formatid: str = ""
    turn_count: int = 0
    p1_team: List[Dict[str, Any]] = field(default_factory=list)
    p2_team: List[Dict[str, Any]] = field(default_factory=list)
    target_team: List[Dict[str, Any]] = field(default_factory=list)
    opponent_team: List[Dict[str, Any]] = field(default_factory=list)
    why_it_counts: str = ""
    link_type: Optional[str] = None
    why_not_labelled: Optional[str] = None
    alt_source: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class UnconfirmedMatchRecord:
    replay_id: str
    replay_url: str = ""
    players: List[str] = field(default_factory=list)
    winner: Optional[str] = None
    result: str = ""
    round_label: Optional[str] = None
    thread_title: Optional[str] = None
    thread_id: Optional[str] = None
    post_id: Optional[str] = None
    post_url: Optional[str] = None
    source: str = "forum"
    why_not_counted: str = ""
    date: Optional[str] = None
    forum_text: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


NAME_MISMATCH_REASON = "Neither player matches target player or known alts"


def opponent_name_variants(name: Any) -> List[str]:
    """ids a pairing line may use for a Showdown name: the whole name without the clan tag, then every shorter run of
    its words ("Seni SIB" -> "sib", "seni"). Runs under 3 characters are dropped. Used only after an exact match failed."""
    words = strip_clan_tag(str(name or "")).split()
    out: List[str] = []
    for n in range(len(words) - 1, 0, -1):
        for i in range(len(words) - n + 1):
            vid = to_id(" ".join(words[i:i + n]))
            if len(vid) >= 3 and vid not in out:
                out.append(vid)
    # initials of the leading words + the remaining words whole: "Elastic web" -> "eweb"
    for k in range(1, len(words)):
        vid = to_id("".join(w[0] for w in words[:k]) + "".join(words[k:]))
        if len(vid) >= 3 and vid not in out:
            out.append(vid)
    return out


def contained_pairing_key(name: Any, keys: Iterable[str]) -> Optional[str]:
    """The one pairing key equal to a word run of the Showdown name; None when there is none or several."""
    hits = [v for v in opponent_name_variants(name) if v in set(keys)]
    return hits[0] if len(hits) == 1 else None


class MatchClassifier:
    """Classifies replays for a target player into confirmed tournament/scouted matches
    vs unconfirmed matches with explanatory reasons, resolving player alts and forum identities.
    """

    def __init__(
        self,
        target_player: str,
        db=None,
        known_alts: Optional[List[str]] = None,
        forum_usernames: Optional[List[str]] = None,
        target_format: Optional[str] = None,
        user_alts: Optional[List[str]] = None,
        exclude_ids: Optional[Iterable[str]] = None,
        protected_ids: Optional[Iterable[str]] = None,  # ids, or {id: reason} to say why each is protected
        origin_hints: Optional[Dict[str, Dict[str, Any]]] = None,
        ignore_stored: bool = False,
    ):
        self.target_player = target_player
        self.target_id = to_id(target_player)
        # Never attachable as an alt of this target: per-run excludes (--exclude-alt) and the names of other
        # scouted players. A user-asserted alt (--alt) overrides protection but not an exclude.
        self.exclude_ids: set[str] = {to_id(x) for x in (exclude_ids or []) if to_id(x)} - {self.target_id}
        self.protected_ids: set[str] = {to_id(x) for x in (protected_ids or []) if to_id(x)} - {self.target_id}
        self.protected_reason: Dict[str, str] = (
            {to_id(k): str(v) for k, v in protected_ids.items()} if isinstance(protected_ids, dict) else {})
        # How an alt was first attached earlier in this run (a later classifier reloads it from player_alts and
        # would otherwise report it as "stored").
        self.origin_hints: Dict[str, Dict[str, Any]] = origin_hints or {}
        self.blocked: dict[str, str] = {}  # alt_id -> why it was refused ("excluded" / "other scouted player")
        # alt_id -> how it was attached: {"rule", "post_id", "replay_id", "author", "thread"}
        self.alt_origin: dict[str, Dict[str, Any]] = {self.target_id: {"rule": "primary"}}
        # Only these may vouch for a contextual alt (the target and its forum names): an alt inferred earlier
        # in the run, or loaded from player_alts, never vouches for more alts (no transitive merging).
        self.anchor_ids: set[str] = {self.target_id}
        self.db = db
        self.target_format = target_format
        self.other_format_replays: set[str] = set()
        self.other_format_count: int = 0

        # Set of canonical IDs associated with the target player
        self.target_ids: set[str] = {self.target_id}

        # Map of canonical ID -> display name
        self.scouted_alts: dict[str, str] = {self.target_id: target_player}

        # User-asserted alts: canonical_id -> display_name
        self.user_alts: dict[str, str] = {}
        if user_alts:
            for ua in user_alts:
                ua_clean = str(ua).strip()
                ua_id = to_id(ua_clean)
                if ua_id and ua_id not in self.exclude_ids and is_plausible_alt_name(ua_clean):
                    self.user_alts[ua_id] = ua_clean
                    self.alt_origin.setdefault(ua_id, {"rule": "manual alt"})
                    self.target_ids.add(ua_id)
                    if ua_id not in self.scouted_alts:
                        self.scouted_alts[ua_id] = ua_clean

        # Results keyed by canonical replay_id
        self.confirmed_matches: dict[str, MatchRecord] = {}
        self.unconfirmed_matches: dict[str, UnconfirmedMatchRecord] = {}
        # rid -> (replay_data, forum_context) for games rejected only on name matching,
        # kept so they can be re-checked once alts learned later in the pass are known
        self._name_unmatched: dict[str, Tuple[Dict[str, Any], Dict[str, Any]]] = {}

        # Load alts from DB if available
        if self.db and not ignore_stored:  # ignore_stored: rebuild the alts from evidence only (rows are kept)
            db_alts = self.db.get_player_alts(target_player)
            for alt in db_alts:
                self.add_alt(alt, persist=False, origin={"rule": "stored (player_alts)"})

        # Add explicit known alts
        if known_alts:
            for alt in known_alts:
                self.add_alt(alt, persist=True, origin={"rule": "known (passed in)"})

        # Add forum usernames
        if forum_usernames:
            for fu in forum_usernames:
                fu_id = to_id(fu)
                if fu_id in self.exclude_ids:
                    continue
                self.target_ids.add(fu_id)
                self.anchor_ids.add(fu_id)
                self.alt_origin.setdefault(fu_id, {"rule": "forum username"})
                if fu_id not in self.scouted_alts:
                    self.scouted_alts[fu_id] = fu

    def can_attach(self, alt_name: str) -> bool:
        """False for a name that must never become an alt of this target (excluded / another scouted player)."""
        alt_id = to_id(alt_name)
        if not alt_id or alt_id == self.target_id or alt_id in self.user_alts:
            return True
        if alt_id in self.exclude_ids:
            self.blocked.setdefault(alt_id, "excluded (--exclude-alt)")
            return False
        if alt_id in self.protected_ids:
            self.blocked.setdefault(alt_id, self.protected_reason.get(alt_id, "another scouted player"))
            return False
        return True

    def add_alt(self, alt_name: str, persist: bool = True, origin: Optional[Dict[str, Any]] = None) -> bool:
        """Register an alt for the target player. Returns False when the name was refused."""
        if not alt_name or re.search(r"\s+vs\.?$", alt_name.strip(), re.IGNORECASE):
            return False
        alt_id = to_id(alt_name)
        if not alt_id:
            return False
        if alt_id != self.target_id and not is_plausible_alt_name(alt_name):
            return False  # score/percentage/digit-heavy tokens (e.g. '1-0', '55.55%') are never names
        if not self.can_attach(alt_name):
            return False
        self.alt_origin.setdefault(alt_id, self.origin_hints.get(alt_id) or origin or {"rule": "added"})
        self.target_ids.add(alt_id)
        if alt_id not in self.scouted_alts:
            self.scouted_alts[alt_id] = alt_name
        if persist and self.db and alt_id not in self.user_alts:
            self.db.save_player_alt(self.target_player, alt_name)
        return True

    def is_forum_target(self, name: str) -> bool:
        """Check if name matches the target player or forum identities, excluding user-asserted alts."""
        if not name:
            return False
        nid = to_id(name)
        if nid in self.user_alts:
            return False
        stripped_id = to_id(strip_clan_tag(name))
        if stripped_id and stripped_id in self.user_alts:
            return False
        # Only the target and its forum names vouch (an inferred or stored alt does not).
        return nid in self.anchor_ids or bool(stripped_id and stripped_id in self.anchor_ids)

    def is_target_player(self, name: str) -> bool:
        """Check whether a name matches the target player or any known alt/forum identity."""
        if not name:
            return False
        nid = to_id(name)
        if nid in self.target_ids:
            return True
        stripped_id = to_id(strip_clan_tag(name))
        if stripped_id and stripped_id in self.target_ids:
            return True
        return False

    def link_forum_identity(self, forum_name: str, showdown_name: str, persist: bool = True):
        """Explicitly links a forum username to a Showdown username."""
        if not is_plausible_alt_name(forum_name) or not is_plausible_alt_name(showdown_name):
            return
        if not (self.can_attach(forum_name) and self.can_attach(showdown_name)):
            return
        f_id = to_id(forum_name)
        s_id = to_id(showdown_name)
        self.target_ids.add(f_id)
        self.target_ids.add(s_id)
        self.scouted_alts[f_id] = forum_name
        self.scouted_alts[s_id] = showdown_name
        if persist and self.db:
            self.db.save_player_alt(self.target_player, showdown_name)
            self.db.save_player_alt(self.target_player, forum_name)

    def classify_replay(
        self,
        replay_data: Dict[str, Any],
        forum_context: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, Any]:
        """Classify a single replay into confirmed or unconfirmed.

        Args:
            replay_data: dict containing replay metadata and/or log.
            forum_context: optional dict with post/thread context.

        Returns:
            (True, MatchRecord) if confirmed,
            (False, UnconfirmedMatchRecord) if unconfirmed.
        """
        forum_context = forum_context or {}
        source = forum_context.get("source", "search")

        rid = extract_replay_id(
            replay_data.get("id") or replay_data.get("replay_id") or ""
        )
        if not rid and replay_data.get("url"):
            rid = extract_replay_id(replay_data.get("url"))
        replay_url = replay_data.get("url") or (f"https://replay.pokemonshowdown.com/{rid}" if rid else "")

        # Try to parse log data if needed so format fields from log are available
        parsed = replay_data
        if "p1_team" not in replay_data and ("log" in replay_data or "log_data" in replay_data):
            from parser import parse_replay_log
            p = parse_replay_log(replay_data)
            if p is not None:
                parsed = p

        # Determine date string and forum text snippet
        uploadtime = (parsed.get("uploadtime") if isinstance(parsed, dict) else None) or replay_data.get("uploadtime")
        date_str = ""
        if uploadtime:
            try:
                date_str = datetime.fromtimestamp(uploadtime, timezone.utc).strftime("%Y-%m-%d")
            except Exception:
                date_str = ""
        if not date_str and forum_context.get("date"):
            date_str = str(forum_context.get("date"))
        record_date = date_str or None

        forum_text = extract_forum_snippet(forum_context.get("post_content"), rid)

        # Determine replay format
        replay_format = (
            (parsed.get("formatid") if isinstance(parsed, dict) else None)
            or (parsed.get("format") if isinstance(parsed, dict) else None)
            or (parsed.get("format_tier") if isinstance(parsed, dict) else None)
            or (replay_data.get("formatid") if isinstance(replay_data, dict) else None)
            or (replay_data.get("format") if isinstance(replay_data, dict) else None)
            or (replay_data.get("format_tier") if isinstance(replay_data, dict) else None)
        )
        if not replay_format and (rid or replay_url):
            replay_format = extract_format_from_replay_id(rid or replay_url)

        if self.target_format:
            if not replay_format:
                players = (parsed.get("players") if isinstance(parsed, dict) else None) or replay_data.get("players", [])
                winner = (parsed.get("winner") if isinstance(parsed, dict) else None) or replay_data.get("winner")
                unconf = UnconfirmedMatchRecord(
                    replay_id=rid,
                    replay_url=replay_url,
                    players=players if isinstance(players, list) else [],
                    winner=winner,
                    result="",
                    round_label=forum_context.get("round_label") or replay_data.get("round_label"),
                    thread_title=forum_context.get("thread_title"),
                    thread_id=forum_context.get("thread_id"),
                    post_id=forum_context.get("post_id"),
                    post_url=forum_context.get("post_url"),
                    source=source,
                    why_not_counted="format unknown",
                    date=record_date,
                    forum_text=forum_text,
                )
                return False, unconf

            if normalize_format(replay_format) != normalize_format(self.target_format):
                rid_display = rid or replay_url or "unknown"
                logger.info(
                    f"Skipping replay {rid_display}: format '{replay_format}' does not match target format '{self.target_format}'"
                )
                if rid:
                    if rid not in self.other_format_replays:
                        self.other_format_replays.add(rid)
                        self.other_format_count += 1
                else:
                    self.other_format_count += 1
                return False, None

        if "p1_team" not in replay_data:
            if "log" in replay_data or "log_data" in replay_data:
                if "p1_team" not in parsed:
                    unconf = UnconfirmedMatchRecord(
                        replay_id=rid,
                        replay_url=replay_url,
                        round_label=forum_context.get("round_label"),
                        thread_title=forum_context.get("thread_title"),
                        thread_id=forum_context.get("thread_id"),
                        post_id=forum_context.get("post_id"),
                        post_url=forum_context.get("post_url"),
                        source=source,
                        why_not_counted="Replay log missing or empty",
                        date=record_date,
                        forum_text=forum_text,
                    )
                    return False, unconf
            else:
                # Replay has no log data
                players = replay_data.get("players", [])
                unconf = UnconfirmedMatchRecord(
                    replay_id=rid,
                    replay_url=replay_url,
                    players=players if isinstance(players, list) else [],
                    round_label=forum_context.get("round_label"),
                    thread_title=forum_context.get("thread_title"),
                    thread_id=forum_context.get("thread_id"),
                    post_id=forum_context.get("post_id"),
                    post_url=forum_context.get("post_url"),
                    source=source,
                    why_not_counted="Replay log missing or empty",
                    date=record_date,
                    forum_text=forum_text,
                )
                return False, unconf

        players = parsed.get("players") if parsed else replay_data.get("players", [])
        if len(players) < 2:
            unconf = UnconfirmedMatchRecord(
                replay_id=rid,
                replay_url=replay_url,
                players=players,
                round_label=forum_context.get("round_label"),
                thread_title=forum_context.get("thread_title"),
                thread_id=forum_context.get("thread_id"),
                post_id=forum_context.get("post_id"),
                source=source,
                why_not_counted="Replay does not contain two players",
                date=record_date,
                forum_text=forum_text,
            )
            return False, unconf

        p1, p2 = players[0], players[1]

        # Determine target player and opponent
        target_side = None
        player_name = None
        opponent_name = None

        if self.is_target_player(p1):
            target_side = "p1"
            player_name = p1
            opponent_name = p2
        elif self.is_target_player(p2):
            target_side = "p2"
            player_name = p2
            opponent_name = p1
        else:
            # Contextual alt resolution:
            # If forum context links this match to the target player:
            post_author = forum_context.get("post_author", "")
            declared_opponents = [to_id(o) for o in forum_context.get("declared_opponents", [])]

            p1_id = to_id(p1)
            p2_id = to_id(p2)

            # Evidence is the pairing line the replay link sits under, never the whole post. A roundup post
            # (several different pairing lines) vouches only for a replay whose own line names the target;
            # a replay under another matchup says nothing about its players. A post with one matchup keeps
            # the old behaviour (the author is the target).
            content = forum_context.get("post_content", "") or ""
            header, n_replays, n_headers = local_replay_header(content, rid)
            roundup = n_headers >= 2
            header_names_target = any(
                self.is_target_player(a) or self.is_target_player(b) for a, b in extract_matchup_players(header)
            ) if header else False
            vouched = self.is_forum_target(post_author) and (not roundup or header_names_target)
            origin_base = {"post_id": forum_context.get("post_id"), "replay_id": rid, "author": post_author,
                           "thread": forum_context.get("thread_title")}

            # Check if one of the replay players matches a declared opponent of the target player
            pairs = forum_context.get("thread_pairs") or {}
            if vouched and p2_id in declared_opponents and self.can_attach(p1):
                # p2 is opponent; p1 must be target player's alt
                target_side = "p1"
                player_name = p1
                opponent_name = p2
                self.add_alt(p1, origin={"rule": "declared opponent", **origin_base})
            elif vouched and p1_id in declared_opponents and self.can_attach(p2):
                # p1 is opponent; p2 must be target player's alt
                target_side = "p2"
                player_name = p2
                opponent_name = p1
                self.add_alt(p2, origin={"rule": "declared opponent", **origin_base})
            elif vouched and pairs.get(p2_id) == "only" and pairs.get(p1_id) is None and self.can_attach(p1):
                # the target posted it, and the thread pairs p2 against the target alone: p1 is the target
                target_side, player_name, opponent_name = "p1", p1, p2
                self.add_alt(p1, origin={"rule": "thread pairing", **origin_base})
            elif vouched and pairs.get(p1_id) == "only" and pairs.get(p2_id) is None and self.can_attach(p2):
                target_side, player_name, opponent_name = "p2", p2, p1
                self.add_alt(p2, origin={"rule": "thread pairing", **origin_base})
            elif vouched:
                # Target player posted their own replay: the pairing line (or, when the replay has no line of its
                # own, the post) names the opponent, so the other player is the target. Not when the line names the
                # other player itself before "vs" ("mabu won vs bahifolu": a teammate's result), nor when the
                # thread pairs that opponent with someone else.
                scope = header or content
                if (_vs_line_names(scope, p2, p1) and pairs.get(p2_id) != "shared" and self.can_attach(p1)):
                    target_side = "p1"
                    player_name = p1
                    opponent_name = p2
                    self.add_alt(p1, origin={"rule": "vs line", "line": scope[:120], **origin_base})
                elif (_vs_line_names(scope, p1, p2) and pairs.get(p1_id) != "shared" and self.can_attach(p2)):
                    target_side = "p2"
                    player_name = p2
                    opponent_name = p1
                    self.add_alt(p2, origin={"rule": "vs line", "line": scope[:120], **origin_base})

        if not target_side:
            unconf = UnconfirmedMatchRecord(
                replay_id=rid,
                replay_url=replay_url,
                players=players,
                winner=parsed.get("winner") if parsed else replay_data.get("winner"),
                result="",
                round_label=forum_context.get("round_label"),
                thread_title=forum_context.get("thread_title"),
                thread_id=forum_context.get("thread_id"),
                post_id=forum_context.get("post_id"),
                post_url=forum_context.get("post_url"),
                source=source,
                why_not_counted=NAME_MISMATCH_REASON,
                date=record_date,
                forum_text=extract_forum_snippet(
                    forum_context.get("post_content"),
                    rid,
                    players=players,
                ),
            )
            return False, unconf

        # Determine winner and result
        is_tie = parsed.get("is_tie", False) if parsed else False
        winner = parsed.get("winner") if parsed else replay_data.get("winner")

        if is_tie:
            result = "TIE"
        elif winner:
            if self.is_target_player(winner) or to_id(winner) == to_id(player_name):
                result = "WIN"
            elif to_id(winner) == to_id(opponent_name):
                result = "LOSS"
            else:
                result = "UNKNOWN"
        else:
            result = "UNKNOWN"

        if result == "UNKNOWN":
            why = (
                f"Winner '{winner}' matches neither player (result UNKNOWN)"
                if winner
                else "Winner matches neither player or missing (result UNKNOWN)"
            )
            unconf = UnconfirmedMatchRecord(
                replay_id=rid,
                replay_url=replay_url,
                players=players,
                winner=winner,
                result="UNKNOWN",
                round_label=forum_context.get("round_label") or replay_data.get("round_label"),
                thread_title=forum_context.get("thread_title"),
                thread_id=forum_context.get("thread_id"),
                post_id=forum_context.get("post_id"),
                post_url=forum_context.get("post_url"),
                source=source,
                why_not_counted=why,
                date=record_date,
                forum_text=extract_forum_snippet(
                    forum_context.get("post_content"),
                    rid,
                    players=players,
                ),
            )
            return False, unconf

        # Teams
        p1_team = parsed.get("p1_team", []) if parsed else []
        p2_team = parsed.get("p2_team", []) if parsed else []
        if target_side == "p1":
            target_team = p1_team
            opponent_team = p2_team
        else:
            target_team = p2_team
            opponent_team = p1_team

        # Ensure player_name is tracked in scouted_alts
        self.add_alt(player_name, persist=False, origin={"rule": "played as target"})

        # Determine date string
        uploadtime = parsed.get("uploadtime") if parsed else replay_data.get("uploadtime")
        date_str = ""
        if uploadtime:
            try:
                date_str = datetime.fromtimestamp(uploadtime, timezone.utc).strftime("%Y-%m-%d")
            except Exception:
                date_str = ""
        if not date_str and forum_context.get("date"):
            date_str = str(forum_context.get("date"))

        # Build "why it counts" explanation
        alt_source = None
        player_id = to_id(player_name)
        stripped_pid = to_id(strip_clan_tag(player_name))
        matched_user_alt = None
        if player_id in self.user_alts:
            matched_user_alt = self.user_alts[player_id]
        elif stripped_pid and stripped_pid in self.user_alts:
            matched_user_alt = self.user_alts[stripped_pid]

        if matched_user_alt:
            alt_source = "user"
            why_it_counts = f"manual alt {matched_user_alt}"
        elif player_id == self.target_id:
            why_it_counts = f"Player '{player_name}' matches target player '{self.target_player}'"
        else:
            why_it_counts = f"Player '{player_name}' matches known alt/pairing for target player '{self.target_player}'"

        # Determine link_type
        link_type = forum_context.get("link_type")
        if not link_type and source in ("forum", "both"):
            link_type = "replay"

        match_record = MatchRecord(
            replay_id=rid,
            player=player_name,
            opponent=opponent_name,
            result=result,
            winner=winner,
            round_label=forum_context.get("round_label") or replay_data.get("round_label"),
            thread_title=forum_context.get("thread_title"),
            thread_id=forum_context.get("thread_id"),
            post_id=forum_context.get("post_id"),
            post_url=forum_context.get("post_url"),
            source=source,
            replay_url=replay_url,
            uploadtime=uploadtime,
            date=date_str,
            formatid=(
                (parsed.get("formatid", "") if parsed else "")
                or replay_data.get("formatid", "")
                or replay_data.get("format", "")
                or replay_format
                or ""
            ),
            turn_count=parsed.get("turn_count", 0) if parsed else 0,
            p1_team=p1_team,
            p2_team=p2_team,
            target_team=target_team,
            opponent_team=opponent_team,
            why_it_counts=why_it_counts,
            link_type=link_type,
            why_not_labelled=None,
            alt_source=alt_source,
        )
        return True, match_record

    def process_forum_posts(
        self,
        posts: List[Dict[str, Any]],
        log_provider=None,
        threads_map: Optional[Dict[str, Any]] = None,
    ):
        """Processes forum posts containing replay links.

        Pass 1: Detects declared alts and maps identities.
        Pass 2: Fetches/classifies each replay link.
        """
        threads_map = threads_map or {}

        # Pass 1: scan for declared alts
        for post in posts:
            content = post.get("content", "")
            author = post.get("author", "")

            declared = extract_declared_alts(content)
            for primary, alt in declared:
                org = {"rule": "declared alt", "post_id": post.get("post_id"), "author": author,
                       "thread": post.get("thread_title") or (threads_map.get(post.get("thread_id")) or {}).get("title")}
                if primary and self.is_forum_target(primary):
                    self.add_alt(alt, origin=org)
                elif not primary and self.is_forum_target(author):
                    self.add_alt(alt, origin=org)

            if self.is_forum_target(author):
                self.add_alt(author, persist=False, origin={"rule": "forum author", "post_id": post.get("post_id")})

        # Who the forum pairs against the target in each thread (the host's matchmaking post, other posts): an
        # opponent paired only with the target there. One paired with someone else as well (a teammate in a team
        # tour) says nothing about who played it.
        paired_with: Dict[Any, Dict[str, set]] = {}
        # the matchmaking post has no replay, so it is not among `posts`: read every stored post of each thread
        thread_posts: Dict[Any, List[Dict[str, Any]]] = {}
        for post in posts:
            thread_posts.setdefault(post.get("thread_id", ""), []).append(post)
        if self.db is not None and hasattr(self.db, "get_posts_for_thread"):
            for tid in list(thread_posts):
                try:
                    stored = self.db.get_posts_for_thread(tid) if tid else []
                except Exception:
                    stored = []
                if stored:
                    seen_ids = {p.get("post_id") for p in stored}
                    thread_posts[tid] = list(stored) + [p for p in thread_posts[tid] if p.get("post_id") not in seen_ids]
        for post in (p for tposts in thread_posts.values() for p in tposts):
            text = post.get("text_raw") or post.get("content", "") or ""
            for a, b in extract_matchup_players(text):
                ia, ib = to_id(strip_clan_tag(a)), to_id(strip_clan_tag(b))
                if ia and ib:
                    by_name = paired_with.setdefault(post.get("thread_id", ""), {})
                    by_name.setdefault(ia, set()).add(ib)
                    by_name.setdefault(ib, set()).add(ia)
        thread_pairs: Dict[Any, Dict[str, str]] = {}   # thread -> {opponent id: "verdict"}
        for tid, by_name in paired_with.items():
            for name_id, others in by_name.items():
                target_side = {o for o in others if o in self.anchor_ids}
                if target_side:
                    thread_pairs.setdefault(tid, {})[name_id] = "only" if others == target_side else "shared"
            for name_id, others in by_name.items():
                if name_id not in self.anchor_ids and not (others & self.anchor_ids):
                    for o in others:          # paired with someone else: never "only" the target's opponent
                        if o in thread_pairs.get(tid, {}):
                            thread_pairs[tid][o] = "shared"

        # Pass 2: classify replays
        for post in posts:
            replay_links = post.get("replay_links", [])
            if isinstance(replay_links, str):
                import json
                try:
                    replay_links = json.loads(replay_links)
                except Exception:
                    replay_links = [replay_links]

            # Filter replay links to only valid replay IDs (ignores homepages from old DB rows)
            replay_links = [link for link in replay_links if extract_replay_id(link)]

            if not replay_links:
                continue

            thread_id = post.get("thread_id", "")
            thread_info = threads_map.get(thread_id, {})
            thread_title = thread_info.get("title", "") or post.get("thread_title", "")
            if is_commencement_title(thread_title):
                continue  # stored before the crawler skipped them: a Commencement thread's replays never count
            post_round = post.get("round_label") or thread_info.get("round_label") or extract_round_label(thread_title)
            post_author = post.get("author", "")
            post_content = post.get("text_raw") or post.get("content", "")

            # Matchup pairings
            pairings = extract_matchup_players(post_content) + extract_matchup_players(thread_title)
            declared_opponents = []
            for p1, p2 in pairings:
                if self.is_target_player(p1):
                    declared_opponents.append(p2)
                elif self.is_target_player(p2):
                    declared_opponents.append(p1)

            forum_ctx = {
                "post_id": post.get("post_id"),
                "post_url": post.get("post_url"),
                "thread_id": thread_id,
                "thread_title": thread_title,
                "round_label": post_round,
                "post_author": post_author,
                "post_content": post_content,
                "declared_opponents": declared_opponents,
                "thread_pairs": thread_pairs.get(thread_id, {}),
                "source": "forum",
                "link_type": "replay",
                "date": post.get("date", ""),
            }

            for link in replay_links:
                rid = extract_replay_id(link)
                if not rid:
                    continue

                replay_data = None
                if log_provider:
                    if callable(log_provider):
                        replay_data = log_provider(rid)
                    elif isinstance(log_provider, dict):
                        replay_data = log_provider.get(rid)
                elif self.db:
                    cached = self.db.get_replay(rid)
                    if cached:
                        replay_data = cached

                if not replay_data:
                    replay_data = {"id": rid, "url": link}
                elif isinstance(replay_data, dict):
                    replay_data = dict(replay_data)
                    replay_data.setdefault("id", rid)
                    replay_data.setdefault("url", link)

                is_conf, record = self.classify_replay(replay_data, forum_context=forum_ctx)
                if is_conf:
                    if rid in self.confirmed_matches:
                        existing = self.confirmed_matches[rid]
                        existing.source = "both"
                        existing.link_type = "replay"
                        if not existing.round_label and record.round_label:
                            existing.round_label = record.round_label
                        if not existing.thread_title and record.thread_title:
                            existing.thread_title = record.thread_title
                        if not existing.thread_id and record.thread_id:
                            existing.thread_id = record.thread_id
                        if not existing.post_id and record.post_id:
                            existing.post_id = record.post_id
                        if not existing.post_url and record.post_url:
                            existing.post_url = record.post_url
                    else:
                        self.confirmed_matches[rid] = record
                else:
                    if record is not None and rid not in self.confirmed_matches and rid not in self.unconfirmed_matches:
                        self.unconfirmed_matches[rid] = record
                        if record.why_not_counted == NAME_MISMATCH_REASON:
                            self._name_unmatched[rid] = (replay_data, forum_ctx)

        self._reclassify_name_unmatched()

    def _reclassify_name_unmatched(self) -> None:
        """Second pass: re-check games rejected only for name mismatch once all alts learned so far are known.

        Direct matches only (a logged player is now a target/alt). This never calls the contextual alt
        resolution, so it cannot learn new alts and the result does not depend on post order.
        """
        for rid in list(self._name_unmatched):
            rec = self.unconfirmed_matches.get(rid)
            if rec is None or rid in self.confirmed_matches:
                self.unconfirmed_matches.pop(rid, None)
                self._name_unmatched.pop(rid, None)
                continue
            if not any(self.is_target_player(p) for p in (rec.players or [])):
                continue
            replay_data, ctx = self._name_unmatched.pop(rid)
            is_conf, record = self.classify_replay(replay_data, forum_context=ctx)
            if is_conf:
                del self.unconfirmed_matches[rid]
                self.confirmed_matches[rid] = record
            elif record is not None:
                self.unconfirmed_matches[rid] = record

    def process_search_replays(
        self,
        search_replays: List[Dict[str, Any]],
        log_provider=None,
    ):
        """Processes replays returned by Showdown search API."""
        for item in search_replays:
            rid = extract_replay_id(item.get("id", ""))
            if not rid:
                continue

            replay_data = None
            if log_provider:
                if callable(log_provider):
                    replay_data = log_provider(rid)
                elif isinstance(log_provider, dict):
                    replay_data = log_provider.get(rid)
            elif self.db:
                cached = self.db.get_replay(rid)
                if cached:
                    replay_data = cached

            if not replay_data:
                replay_data = item
            elif isinstance(replay_data, dict):
                replay_data = dict(replay_data)
                replay_data.setdefault("id", rid)
                replay_data.setdefault("url", item.get("url"))

            search_ctx = {"source": "search"}
            is_conf, record = self.classify_replay(replay_data, forum_context=search_ctx)
            if is_conf:
                if rid in self.confirmed_matches:
                    self.confirmed_matches[rid].source = "both"
                else:
                    self.confirmed_matches[rid] = record
            else:
                if record is not None and rid not in self.confirmed_matches and rid not in self.unconfirmed_matches:
                    self.unconfirmed_matches[rid] = record
                    if record.why_not_counted == NAME_MISMATCH_REASON:
                        self._name_unmatched[rid] = (replay_data, search_ctx)

        self._reclassify_name_unmatched()

    def label_pairing_matches(
        self,
        posts: Optional[List[Dict[str, Any]]] = None,
        threads_map: Optional[Dict[str, Any]] = None,
    ):
        """Labels already confirmed matches using tournament pairings from forum posts.

        Rules:
        - Only label games that are ALREADY confirmed. Never change which games count.
        - A pairing counts only if the text explicitly features the target as one of the two named players:
          "target vs X" or "X vs target" (names matched via to_id).
          Never treat a post as evidence just because the target authored it or was named as host.
        - The cached replay must have exactly those two players, a smogtours- ID, and an upload date
          between the thread's first post date and its last post date plus 3 days (259,200 seconds).
        - If the same pairing matches more than one thread, or the thread has no round label,
          do not label it; add why_not_labelled with the reason.
        - Labelled games get round_label, thread_title, thread_id, post_id, post_url (the pairing post)
          and link_type="pairing" (replay-link matches stay "replay"). Reflected in why_it_counts.
        """
        threads_map = threads_map or {}

        # Collect all candidate posts
        all_posts: List[Dict[str, Any]] = []
        if posts:
            all_posts.extend(posts)
        if self.db:
            db_posts = self.db.get_all_posts()
            seen_pids = {p.get("post_id") for p in all_posts if p.get("post_id")}
            for p in db_posts:
                pid = p.get("post_id")
                if not pid or pid not in seen_pids:
                    all_posts.append(p)
                    if pid:
                        seen_pids.add(pid)

        if not all_posts:
            return

        # Map thread posts: thread_id -> list of posts
        thread_posts_by_id: Dict[str, List[Dict[str, Any]]] = {}
        for p in all_posts:
            tid = str(p.get("thread_id") or p.get("thread_title") or "")
            if tid:
                thread_posts_by_id.setdefault(tid, []).append(p)

        def get_thread_bounds(tid: str) -> Tuple[Optional[int], Optional[int]]:
            t_posts = thread_posts_by_id.get(tid, [])
            t_info = threads_map.get(tid)
            if not t_info and self.db:
                t_info = self.db.get_thread(tid)
            t_info = t_info or {}

            timestamps: List[int] = []
            for p in t_posts:
                ts = to_unix_timestamp(p.get("date"))
                if ts is not None:
                    timestamps.append(ts)

            if self.db:
                for db_p in self.db.get_posts_for_thread(tid):
                    ts = to_unix_timestamp(db_p.get("date"))
                    if ts is not None:
                        timestamps.append(ts)

            lpd = to_unix_timestamp(t_info.get("last_post_date"))
            if lpd is not None:
                timestamps.append(lpd)
            fpd = to_unix_timestamp(t_info.get("first_post_date") or t_info.get("date"))
            if fpd is not None:
                timestamps.append(fpd)

            if not timestamps:
                return None, None
            return min(timestamps), max(timestamps)

        def get_thread_metadata(tid: str, pairing_post: Dict[str, Any]) -> Tuple[str, Optional[str]]:
            t_info = threads_map.get(tid)
            if not t_info and self.db:
                t_info = self.db.get_thread(tid)
            t_info = t_info or {}

            title = t_info.get("title") or pairing_post.get("thread_title") or ""

            # 1. Use the thread-title label first
            title_label = extract_round_label(title)
            if title_label:
                return title, title_label

            # 2. Use a body label only if the title has none, and never from a bare word like "Playoffs" inside rules prose
            body_text = pairing_post.get("text_raw") or pairing_post.get("content") or ""
            body_label = pairing_post.get("round_label") or extract_round_label(body_text)

            if body_label:
                if body_label.lower() == "playoffs":
                    is_header = any(
                        re.match(r'^(?:[#*=-]+\s*)?playoffs(?:\s*[:\-]|\s*$)', line.strip(), re.I)
                        for line in body_text.splitlines()
                    )
                    if not is_header:
                        body_label = None

            return title, body_label

        # Extract all pairings involving the target player
        # Map: opp_canonical_id -> list of occurrence dicts
        pairings_by_opp: Dict[str, List[Dict[str, Any]]] = {}

        for post in all_posts:
            tid = str(post.get("thread_id") or post.get("thread_title") or "")
            if not tid:
                continue

            content = post.get("text_raw") or post.get("content", "")
            if not content:
                continue

            pairs = extract_pairings_from_text(content)
            for p1_cands, p2_cands, raw_chunk in pairs:
                p1_is_target = any(self.is_target_player(c) for c in p1_cands)
                p2_is_target = any(self.is_target_player(c) for c in p2_cands)

                # A pairing counts only if the text explicitly features the target as one of the two named players
                if not (p1_is_target ^ p2_is_target):
                    continue

                if p1_is_target:
                    opp_cands = p2_cands
                else:
                    opp_cands = p1_cands

                for opp in opp_cands:
                    oid = to_id(opp)
                    stripped_oid = to_id(strip_clan_tag(opp))
                    if not oid or oid in self.target_ids:
                        continue
                    occ = {
                        "thread_id": tid,
                        "post": post,
                        "opp_display": opp,
                        "raw_pairing": raw_chunk,
                    }
                    pairings_by_opp.setdefault(oid, []).append(occ)
                    if stripped_oid and stripped_oid != oid:
                        pairings_by_opp.setdefault(stripped_oid, []).append(occ)

        # Iterate over ALREADY CONFIRMED matches only
        for rid, record in self.confirmed_matches.items():
            # Matches with an existing round label keep it; replay-link matches with round label stay "replay"
            if record.round_label:
                continue

            # Non-smogtours replays are ladder games
            if not record.replay_id.startswith("smogtours-"):
                record.why_not_labelled = "ladder game (not a tournament replay)"
                continue

            opp_id = to_id(record.opponent)
            stripped_opp_id = to_id(strip_clan_tag(record.opponent))
            occurrences = pairings_by_opp.get(opp_id) or pairings_by_opp.get(stripped_opp_id)
            if not occurrences:  # "SIB" in the pairing, "Seni SIB" on Showdown
                key = contained_pairing_key(record.opponent, pairings_by_opp)
                occurrences = pairings_by_opp.get(key) if key else None

            # Check candidate threads for this pairing
            candidate_thread_ids = sorted(list({occ["thread_id"] for occ in occurrences if occ.get("thread_id")})) if occurrences else []

            # Filter candidate threads by replay date window first (first post <= replay_ts <= last post + 3 days)
            replay_ts = to_unix_timestamp(record.uploadtime) or to_unix_timestamp(record.date)
            grace_period = 3 * 86400  # 3 days = 259,200 seconds

            fitting_thread_ids = []
            if replay_ts is not None:
                for tid in candidate_thread_ids:
                    t_first, t_last = get_thread_bounds(tid)
                    if t_first is not None and t_last is not None:
                        if t_first <= replay_ts <= t_last + grace_period:
                            fitting_thread_ids.append(tid)

            # If no thread fits the date window
            if not fitting_thread_ids:
                if record.link_type == "replay":
                    record.why_not_labelled = "thread has no round label"
                    continue
                has_covering_thread = False
                if replay_ts is not None:
                    stored_thread_ids = set(thread_posts_by_id.keys()) | set(threads_map.keys())
                    for tid in stored_thread_ids:
                        t_first, t_last = get_thread_bounds(tid)
                        if t_first is not None and t_last is not None:
                            if t_first <= replay_ts <= t_last + grace_period:
                                has_covering_thread = True
                                break
                if not has_covering_thread:
                    record.why_not_labelled = "no thread covers this replay date"
                else:
                    record.why_not_labelled = "no pairing post found for these two players"
                continue

            # Separate fitting threads into round-bearing vs no-round threads
            round_bearing_threads = []
            noround_threads = []
            for tid in fitting_thread_ids:
                posts_for_tid = [occ["post"] for occ in occurrences if occ.get("thread_id") == tid]
                post = next((p for p in posts_for_tid if p.get("round_label")), posts_for_tid[0] if posts_for_tid else occurrences[0]["post"])
                title, r_label = get_thread_metadata(tid, post)
                if r_label:
                    round_bearing_threads.append((tid, post, title, r_label))
                else:
                    noround_threads.append((tid, post, title))

            # If more than one round-bearing thread fits, keep unlabelled with ambiguity
            if len(round_bearing_threads) > 1:
                record.why_not_labelled = "pairing matches more than one thread"
                continue

            # If no round-bearing thread fits
            if len(round_bearing_threads) == 0:
                record.why_not_labelled = "thread has no round label"
                continue

            # Exactly one round-bearing thread fits
            r_tid, r_post, r_title, r_label = round_bearing_threads[0]

            # Keep the linked post for post_url unless changing it is justified
            if record.post_url:
                post_url = record.post_url
                chosen_post = None
                chosen_tid = record.thread_id
                chosen_title = record.thread_title
            elif noround_threads:
                chosen_tid, chosen_post, chosen_title = noround_threads[0]
                post_url = chosen_post.get("post_url")
                if not post_url and chosen_post.get("post_id"):
                    pnum = re.sub(r"[^\d]", "", str(chosen_post.get("post_id")))
                    if pnum:
                        post_url = f"https://www.smogon.com/forums/posts/{pnum}/"
            else:
                chosen_tid, chosen_post, chosen_title = r_tid, r_post, r_title
                post_url = chosen_post.get("post_url")
                if not post_url and chosen_post.get("post_id"):
                    pnum = re.sub(r"[^\d]", "", str(chosen_post.get("post_id")))
                    if pnum:
                        post_url = f"https://www.smogon.com/forums/posts/{pnum}/"

            record.round_label = r_label
            record.thread_title = chosen_title or r_title
            record.thread_id = chosen_tid or r_tid
            if chosen_post and chosen_post.get("post_id"):
                record.post_id = chosen_post.get("post_id")
            record.post_url = post_url
            if record.link_type != "replay":
                record.link_type = "pairing"
            record.why_not_labelled = None

            pairing_desc = f"linked via tournament pairing in '{r_title}' ({r_label})" if r_title else f"linked via tournament pairing ({r_label})"
            if record.why_it_counts:
                record.why_it_counts = f"{record.why_it_counts}; {pairing_desc}"
            else:
                record.why_it_counts = f"Linked via tournament pairing in '{r_title}' ({r_label})"

        def _get_post_replay_ids(p: Dict[str, Any]) -> set:
            post_rids = set()
            r_links = p.get("replay_links", [])
            if isinstance(r_links, str):
                import json
                try:
                    r_links = json.loads(r_links)
                except Exception:
                    r_links = [r_links]
            elif not isinstance(r_links, list):
                r_links = [r_links]

            for link in r_links:
                if isinstance(link, str):
                    extracted = extract_replay_id(link)
                    if extracted:
                        post_rids.add(extracted)

            raw_p_text = str(p.get("text_raw") or p.get("content") or "")
            for word in re.findall(r'https?://[^\s<>"\']+', raw_p_text):
                extracted = extract_replay_id(word)
                if extracted:
                    post_rids.add(extracted)
            return post_rids

        # every replay id linked anywhere in a thread, worked out once per thread rather than once per replay
        thread_replay_ids: Dict[str, set] = {}

        def _ids_in_thread(tid: str) -> set:
            if tid not in thread_replay_ids:
                thread_replay_ids[tid] = set().union(*(_get_post_replay_ids(p) for p in thread_posts_by_id.get(tid, [])))
            return thread_replay_ids[tid]

        # Second pass: pairing_alias linking for confirmed smogtours replays that are still unlabelled
        for rid, record in self.confirmed_matches.items():
            if record.round_label:
                continue
            if not record.replay_id.startswith("smogtours-"):
                continue

            replay_ts = to_unix_timestamp(record.uploadtime) or to_unix_timestamp(record.date)
            if replay_ts is None:
                continue

            grace_period = 3 * 86400  # 3 days = 259,200 seconds

            all_candidate_tids = sorted(list({str(k) for k in thread_posts_by_id.keys()} | {str(k) for k in threads_map.keys()}))
            passing_threads = []

            for tid in all_candidate_tids:
                posts_in_thread = thread_posts_by_id.get(tid, [])

                # Condition 1: candidate thread must
                # (a) contain a post whose links or text contain this replay's id
                if record.replay_id not in _ids_in_thread(tid):
                    continue

                # (b) replay date fits that thread's bounds (+3-day grace)
                t_first, t_last = get_thread_bounds(tid)
                if t_first is None or t_last is None or not (t_first <= replay_ts <= t_last + grace_period):
                    continue

                # Thread must be round-bearing
                post_for_meta = next((p for p in posts_in_thread if p.get("round_label")), posts_in_thread[0] if posts_in_thread else {})
                title, r_label = get_thread_metadata(tid, post_for_meta)
                if not r_label:
                    continue

                # Condition 2: target has exactly ONE distinct opponent in pairing lines (O_forum), and to_id(O_forum) != to_id(O_ps)
                distinct_opponents: Dict[str, str] = {}
                sources_to_check = [p.get("text_raw") or p.get("content", "") for p in posts_in_thread]
                if title:
                    sources_to_check.append(title)

                for text_chunk in sources_to_check:
                    if not text_chunk:
                        continue
                    pairs = extract_pairings_from_text(text_chunk)
                    for p1_cands, p2_cands, raw_chunk in pairs:
                        p1_is_target = any(self.is_target_player(c) for c in p1_cands)
                        p2_is_target = any(self.is_target_player(c) for c in p2_cands)
                        if not (p1_is_target ^ p2_is_target):
                            continue
                        opp_cands = p2_cands if p1_is_target else p1_cands
                        if not opp_cands:
                            continue
                        raw_opp = opp_cands[0]
                        cleaned_opp = strip_clan_tag(raw_opp).lstrip('@').strip()
                        pm = re.match(r'^(.*?)\s*\(([^)]+)\)', cleaned_opp)
                        display_opp = pm.group(1).strip() if pm else cleaned_opp
                        oid = to_id(display_opp)
                        if oid and oid not in self.target_ids:
                            if oid not in distinct_opponents:
                                distinct_opponents[oid] = display_opp

                if len(distinct_opponents) != 1:
                    continue

                O_forum = list(distinct_opponents.values())[0]
                O_ps = record.opponent

                if to_id(O_forum) == to_id(O_ps):
                    continue

                # Condition 3: O_forum (the post AUTHOR) posted the exact replay URL in that same thread
                matching_post = None
                for p in posts_in_thread:
                    p_author = p.get("author", "")
                    if to_id(p_author) != to_id(O_forum) and to_id(strip_clan_tag(p_author)) != to_id(O_forum):
                        continue
                    if record.replay_id in _get_post_replay_ids(p):
                        matching_post = p
                        break

                if not matching_post:
                    continue

                # Condition 4: Result cross-check
                raw_post_text = str(matching_post.get("text_raw") or matching_post.get("content") or "")
                text_no_urls = re.sub(r'https?://\S+', '', raw_post_text)

                claims_win = bool(re.search(r'\bwon\b(?![\'’])', text_no_urls, re.I))
                claims_loss = bool(re.search(r'\blost\b(?![\'’])', text_no_urls, re.I))

                if claims_win and not claims_loss:
                    # O_forum claims win -> replay winner must be O_ps
                    if to_id(strip_clan_tag(record.winner)) != to_id(strip_clan_tag(O_ps)):
                        continue
                elif claims_loss and not claims_win:
                    # O_forum claims loss -> replay winner must be target
                    if not (self.is_target_player(record.winner) or to_id(strip_clan_tag(record.winner)) == to_id(strip_clan_tag(record.player))):
                        continue
                elif claims_win and claims_loss:
                    # Contradiction / ambiguous
                    continue

                passing_threads.append((tid, title, r_label, matching_post, O_forum, O_ps))

            if len(passing_threads) != 1:
                continue

            r_tid, r_title, r_label, matching_post, O_forum, O_ps = passing_threads[0]

            # On success:
            record.round_label = r_label
            record.thread_title = r_title
            record.thread_id = r_tid
            record.post_id = matching_post.get("post_id")
            post_url = matching_post.get("post_url")
            if not post_url and matching_post.get("post_id"):
                pnum = re.sub(r"[^\d]", "", str(matching_post.get("post_id")))
                if pnum:
                    post_url = f"https://www.smogon.com/forums/posts/{pnum}/"
            record.post_url = post_url
            record.link_type = "pairing_alias"
            record.why_not_labelled = None
            alias_desc = f"alias inferred: {O_forum} = {O_ps}"
            if record.why_it_counts:
                record.why_it_counts = f"{record.why_it_counts}; {alias_desc}"
            else:
                record.why_it_counts = alias_desc

    def get_confirmed_matches(self) -> List[Dict[str, Any]]:
        """Return list of confirmed match dictionaries."""
        return [m.to_dict() for m in self.confirmed_matches.values()]

    def get_unconfirmed_matches(self) -> List[Dict[str, Any]]:
        """Return list of unconfirmed match dictionaries."""
        return [m.to_dict() for m in self.unconfirmed_matches.values()]

    def get_scouted_alts(self) -> Dict[str, str]:
        """Return dictionary of canonical_id -> display_name."""
        return dict(self.scouted_alts)


def resolve_player_matches(
    target_player: str,
    search_replays: Optional[List[Dict[str, Any]]] = None,
    forum_posts: Optional[List[Dict[str, Any]]] = None,
    db=None,
    known_alts: Optional[List[str]] = None,
    forum_usernames: Optional[List[str]] = None,
    log_provider=None,
    threads_map: Optional[Dict[str, Any]] = None,
    target_format: Optional[str] = None,
    user_alts: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Top-level resolver function.

    Processes search replays and forum posts for target_player,
    classifies into confirmed vs unconfirmed matches, and discovers scouted alts.
    """
    classifier = MatchClassifier(
        target_player=target_player,
        db=db,
        known_alts=known_alts,
        forum_usernames=forum_usernames,
        target_format=target_format,
        user_alts=user_alts,
    )

    if forum_posts:
        classifier.process_forum_posts(forum_posts, log_provider=log_provider, threads_map=threads_map)

    if search_replays:
        classifier.process_search_replays(search_replays, log_provider=log_provider)

    if forum_posts or db:
        classifier.label_pairing_matches(posts=forum_posts, threads_map=threads_map)

    confirmed = classifier.get_confirmed_matches()
    unconfirmed = classifier.get_unconfirmed_matches()
    alts = classifier.get_scouted_alts()

    wins = sum(1 for m in confirmed if m["result"] == "WIN")
    losses = sum(1 for m in confirmed if m["result"] == "LOSS")
    ties = sum(1 for m in confirmed if m["result"] == "TIE")
    unknown = sum(1 for m in unconfirmed if m.get("result") == "UNKNOWN")
    missing_log = sum(1 for m in unconfirmed if m.get("why_not_counted") in ("Replay log missing or empty", "replay log missing"))
    showdown_names_used = sorted(list({m["player"] for m in confirmed if m.get("player")}))

    return {
        "target_player": target_player,
        "scouted_alts": sorted(list(alts.values())),
        "scouted_alts_map": alts,
        "showdown_names_used": showdown_names_used,
        "confirmed": confirmed,
        "unconfirmed": unconfirmed,
        "stats": {
            "total_games": len(confirmed),
            "total_replays": len(confirmed) + len(unconfirmed),
            "confirmed_count": len(confirmed),
            "unconfirmed_count": len(unconfirmed),
            "wins": wins,
            "losses": losses,
            "ties": ties,
            "unknown": unknown,
            "missing_log": missing_log,
            "other_format": classifier.other_format_count,
            "alts": len(alts),
        },
    }
