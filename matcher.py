"""Name Resolution and Replay Match Classification for Scout Core.

Resolves player aliases (Scouted Alts), maps forum identities to Showdown names,
and separates confirmed matches from unconfirmed matches with explanatory reasons.
"""

import re
from datetime import datetime, timezone
from dataclasses import dataclass, field, asdict
from typing import Optional, List, Dict, Tuple, Any


def to_id(text: Any) -> str:
    """Normalize a Showdown or Smogon username to its canonical ID.

    Lowercase alphanumeric characters only, matching Pokémon Showdown's toID.
    """
    if text is None:
        return ""
    return re.sub(r"[^a-zA-Z0-9]", "", str(text)).lower()


# Regex for validating canonical Showdown / Smogtours replay IDs
REPLAY_ID_REGEX = re.compile(
    r'^(?:smogtours-)?([a-zA-Z0-9]+(?:-[a-zA-Z0-9]+)*)-(\d+)(?:-([a-zA-Z0-9]+))?$',
    re.IGNORECASE,
)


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


def strip_clan_tag(name: str) -> str:
    """Strips bracketed clan/team tags like '[AF] Name' or '(Clan) Name'."""
    if not name:
        return ""
    cleaned = re.sub(r"^[\[\(][^\]\)]+[\]\)]\s*", "", name.strip())
    return cleaned.strip()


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
        if u1 and alt1:
            results.append((u1, alt1))
        if u2 and alt2:
            results.append((u2, alt2))

    # Pattern 2: "playing as Alt", "on alt: Alt", "Showdown: Alt", "PS: Alt", "alt: Alt"
    alt_phrase_pattern = re.compile(
        r"(?:playing\s+as|on\s+alt\s*:?|alt\s*:|ps\s*:|showdown\s*:)\s*([A-Za-z0-9_ -]{3,18})",
        re.IGNORECASE,
    )
    for m in alt_phrase_pattern.finditer(text):
        alt = m.group(1).strip()
        alt = re.split(r"\s+(?:vs\.?|v\.?)\s+", alt, flags=re.IGNORECASE)[0].strip()
        if alt:
            results.append(("", alt))

    return results


def extract_matchup_players(text: str) -> List[Tuple[str, str]]:
    """Extract player pairings like 'PlayerA vs PlayerB' from thread titles or posts."""
    results = []
    if not text:
        return results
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

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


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
    ):
        self.target_player = target_player
        self.target_id = to_id(target_player)
        self.db = db

        # Set of canonical IDs associated with the target player
        self.target_ids: set[str] = {self.target_id}

        # Map of canonical ID -> display name
        self.scouted_alts: dict[str, str] = {self.target_id: target_player}

        # Results keyed by canonical replay_id
        self.confirmed_matches: dict[str, MatchRecord] = {}
        self.unconfirmed_matches: dict[str, UnconfirmedMatchRecord] = {}

        # Load alts from DB if available
        if self.db:
            db_alts = self.db.get_player_alts(target_player)
            for alt in db_alts:
                self.add_alt(alt, persist=False)

        # Add explicit known alts
        if known_alts:
            for alt in known_alts:
                self.add_alt(alt, persist=True)

        # Add forum usernames
        if forum_usernames:
            for fu in forum_usernames:
                fu_id = to_id(fu)
                self.target_ids.add(fu_id)
                if fu_id not in self.scouted_alts:
                    self.scouted_alts[fu_id] = fu

    def add_alt(self, alt_name: str, persist: bool = True):
        """Register an alt for the target player."""
        alt_id = to_id(alt_name)
        if not alt_id:
            return
        self.target_ids.add(alt_id)
        if alt_id not in self.scouted_alts:
            self.scouted_alts[alt_id] = alt_name
        if persist and self.db:
            self.db.save_player_alt(self.target_player, alt_name)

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
        replay_url = replay_data.get("url") or f"https://replay.pokemonshowdown.com/{rid}"

        # Ensure we have parsed data
        parsed = replay_data
        if "p1_team" not in replay_data:
            if "log" in replay_data or "log_data" in replay_data:
                from parser import parse_replay_log
                parsed = parse_replay_log(replay_data)
                if parsed is None:
                    unconf = UnconfirmedMatchRecord(
                        replay_id=rid,
                        replay_url=replay_url,
                        round_label=forum_context.get("round_label"),
                        thread_title=forum_context.get("thread_title"),
                        thread_id=forum_context.get("thread_id"),
                        post_id=forum_context.get("post_id"),
                        source=source,
                        why_not_counted="Replay log missing or empty",
                    )
                    return False, unconf
            else:
                # Replay has no log data
                players = replay_data.get("players", [])
                unconf = UnconfirmedMatchRecord(
                    replay_id=rid,
                    replay_url=replay_url,
                    players=players,
                    round_label=forum_context.get("round_label"),
                    thread_title=forum_context.get("thread_title"),
                    thread_id=forum_context.get("thread_id"),
                    post_id=forum_context.get("post_id"),
                    source=source,
                    why_not_counted="Replay log missing or empty",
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

            # Check if one of the replay players matches a declared opponent of the target player
            if p2_id in declared_opponents:
                # p2 is opponent; p1 must be target player's alt
                target_side = "p1"
                player_name = p1
                opponent_name = p2
                self.add_alt(p1)
            elif p1_id in declared_opponents:
                # p1 is opponent; p2 must be target player's alt
                target_side = "p2"
                player_name = p2
                opponent_name = p1
                self.add_alt(p2)
            elif self.is_target_player(post_author):
                # Target player posted their own replay
                # If post content mentions one player as opponent, the other is target player
                content = forum_context.get("post_content", "")
                if to_id(p2) and re.search(r"\bvs\.?\s*" + re.escape(p2), content, re.I):
                    target_side = "p1"
                    player_name = p1
                    opponent_name = p2
                    self.add_alt(p1)
                elif to_id(p1) and re.search(r"\bvs\.?\s*" + re.escape(p1), content, re.I):
                    target_side = "p2"
                    player_name = p2
                    opponent_name = p1
                    self.add_alt(p2)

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
                why_not_counted="Neither player matches target player or known alts",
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
        self.add_alt(player_name, persist=False)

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
        if to_id(player_name) == self.target_id:
            why_it_counts = f"Player '{player_name}' matches target player '{self.target_player}'"
        else:
            why_it_counts = f"Player '{player_name}' matches known alt/pairing for target player '{self.target_player}'"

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
            formatid=(parsed.get("formatid", "") if parsed else "") or replay_data.get("formatid", "") or replay_data.get("format", ""),
            turn_count=parsed.get("turn_count", 0) if parsed else 0,
            p1_team=p1_team,
            p2_team=p2_team,
            target_team=target_team,
            opponent_team=opponent_team,
            why_it_counts=why_it_counts,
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
                if primary and self.is_target_player(primary):
                    self.add_alt(alt)
                elif not primary and self.is_target_player(author):
                    self.add_alt(alt)

            if self.is_target_player(author):
                self.add_alt(author, persist=False)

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
            post_round = post.get("round_label") or thread_info.get("round_label")
            post_author = post.get("author", "")
            post_content = post.get("content", "")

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
                "source": "forum",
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
                    unconf = UnconfirmedMatchRecord(
                        replay_id=rid,
                        replay_url=link,
                        round_label=post_round,
                        thread_title=thread_title,
                        thread_id=thread_id,
                        post_id=post.get("post_id"),
                        post_url=post.get("post_url"),
                        source="forum",
                        why_not_counted="Replay log missing or empty",
                    )
                    self.unconfirmed_matches[rid] = unconf
                    continue

                parsed = replay_data
                if "p1_team" not in replay_data and ("log" in replay_data or "log_data" in replay_data):
                    from parser import parse_replay_log
                    p = parse_replay_log(replay_data)
                    if p is None:
                        unconf = UnconfirmedMatchRecord(
                            replay_id=rid,
                            replay_url=link,
                            round_label=post_round,
                            thread_title=thread_title,
                            thread_id=thread_id,
                            post_id=post.get("post_id"),
                            post_url=post.get("post_url"),
                            source="forum",
                            why_not_counted="Replay log missing or empty",
                        )
                        self.unconfirmed_matches[rid] = unconf
                        continue
                    parsed = p
                    parsed["id"] = rid
                    parsed["url"] = link

                is_conf, record = self.classify_replay(parsed, forum_context=forum_ctx)
                if is_conf:
                    if rid in self.confirmed_matches:
                        existing = self.confirmed_matches[rid]
                        existing.source = "both"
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
                    if rid not in self.confirmed_matches:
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

            parsed = replay_data
            if "p1_team" not in replay_data and ("log" in replay_data or "log_data" in replay_data):
                from parser import parse_replay_log
                p = parse_replay_log(replay_data)
                if p:
                    parsed = p
                    parsed["id"] = rid

            is_conf, record = self.classify_replay(parsed, forum_context={"source": "search"})
            if is_conf:
                if rid in self.confirmed_matches:
                    self.confirmed_matches[rid].source = "both"
                else:
                    self.confirmed_matches[rid] = record
            else:
                if rid not in self.confirmed_matches:
                    self.unconfirmed_matches[rid] = record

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
    )

    if forum_posts:
        classifier.process_forum_posts(forum_posts, log_provider=log_provider, threads_map=threads_map)

    if search_replays:
        classifier.process_search_replays(search_replays, log_provider=log_provider)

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
            "alts": len(alts),
        },
    }
