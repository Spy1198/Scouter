"""--thread-include REGEX: keep only confirmed games whose source thread title matches, label games with their week.

Pure functions over the result lists; the pipeline calls them before stats, the alt report and the Excel input are
computed, so everything downstream sees the kept games only. Unconfirmed games are never touched.
"""

import re
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from matcher import opponent_name_variants as _variants, to_id

NO_TITLE = "(no thread title)"
_WEEK_RE = re.compile(r"\bweek\s*(\d+)\b", re.I)


def compile_patterns(items: Optional[Iterable[str]]) -> List["re.Pattern[str]"]:
    """Case-insensitive patterns; a regex may contain commas, so items are never split. Raises ValueError."""
    out: List["re.Pattern[str]"] = []
    for raw in items or []:
        text = str(raw)
        if not text.strip():
            continue
        try:
            out.append(re.compile(text, re.I))
        except re.error as exc:
            raise ValueError(f"invalid --thread-include regex {text!r}: {exc}") from exc
    return out


def title_matches(title: Optional[str], patterns: List["re.Pattern[str]"]) -> bool:
    t = (title or "").strip()
    return bool(t) and any(p.search(t) for p in patterns)


def week_from_title(title: Optional[str]) -> Optional[int]:
    m = _WEEK_RE.search(title or "")
    return int(m.group(1)) if m else None


def filter_confirmed(confirmed: List[Dict[str, Any]], patterns: List["re.Pattern[str]"],
                     unconfirmed_count: int = 0) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """(kept games, info). info['threads'] = [{title, kept, dropped}] sorted by title; games without a title are dropped."""
    kept: List[Dict[str, Any]] = []
    dropped: List[Dict[str, Any]] = []
    per: Dict[str, Dict[str, int]] = {}
    for m in confirmed:
        title = str(m.get("thread_title") or "").strip()
        row = per.setdefault(title or NO_TITLE, {"kept": 0, "dropped": 0})
        if title_matches(title, patterns):
            kept.append(m)
            row["kept"] += 1
        else:
            row["dropped"] += 1
            dropped.append({k: m.get(k) for k in ("replay_id", "date", "result", "player", "opponent", "thread_id",
                                                  "post_id", "source", "thread_title")})
    info = {
        "patterns": [p.pattern for p in patterns],
        "kept": len(kept),
        "dropped": len(confirmed) - len(kept),
        "unconfirmed_unfiltered": unconfirmed_count,
        "dropped_games": dropped,
        "threads": [{"title": t, **per[t]} for t in sorted(per, key=str.lower)],
    }
    return kept, info


def build_week_pairings(pairing_posts: Iterable[Dict[str, Any]], title_of: Callable[[str], str],
                        extract: Callable[[str], list]) -> Dict[int, List[Tuple[set, set]]]:
    """week number -> [(ids of side 1, ids of side 2)] from posts of threads whose title says 'Week N'."""
    weeks: Dict[int, List[Tuple[set, set]]] = {}
    cache: Dict[str, Optional[int]] = {}
    for p in pairing_posts:
        tid = str(p.get("thread_id") or "")
        if not tid:
            continue
        if tid not in cache:
            cache[tid] = week_from_title(title_of(tid))
        week = cache[tid]
        if week is None:
            continue
        text = p.get("text_raw") or p.get("content") or ""
        for p1, p2, _raw in extract(text) if text else []:
            s1 = {to_id(c) for c in p1 if to_id(c)}
            s2 = {to_id(c) for c in p2 if to_id(c)}
            if s1 and s2:
                weeks.setdefault(week, []).append((s1, s2))
    return weeks


def replay_key(ref: Any) -> str:
    """'https://replay.pokemonshowdown.com/smogtours-gen8ou-1?p1' / 'smogtours-gen8ou-1' -> 'smogtours-gen8ou-1'."""
    return str(ref or "").split("?")[0].rstrip("/").rsplit("/", 1)[-1].lower()


def build_replay_weeks(pairing_posts: Iterable[Dict[str, Any]], title_of: Callable[[str], str]) -> Dict[str, set]:
    """replay id -> weeks of the 'Week N' threads whose posts link that replay."""
    out: Dict[str, set] = {}
    cache: Dict[str, Optional[int]] = {}
    for p in pairing_posts:
        links = p.get("replay_links") or []
        tid = str(p.get("thread_id") or "")
        if not links or not tid:
            continue
        if tid not in cache:
            cache[tid] = week_from_title(title_of(tid))
        if cache[tid] is not None:
            for link in links:
                out.setdefault(replay_key(link), set()).add(cache[tid])
    return out


def label_weeks(kept: List[Dict[str, Any]], week_pairings: Dict[int, List[Tuple[set, set]]],
                own_ids: Iterable[str], replay_weeks: Optional[Dict[str, set]] = None) -> None:
    """Sets m['week'] (str) on each kept game, first match wins: the week in its own thread title; the Week
    thread(s) that link the same replay; the week(s) whose pairings name the opponent next to one of own_ids
    ('?' when none, 'Week 2/4' when several)."""
    own = set(own_ids)
    for m in kept:
        w = week_from_title(m.get("thread_title"))
        if w is not None:
            m["week"] = f"Week {w}"
            continue
        linked = sorted((replay_weeks or {}).get(replay_key(m.get("replay_id")), ()))
        if linked:
            m["week"] = "Week " + "/".join(str(x) for x in linked)
            continue
        opp = to_id(m.get("opponent"))
        def weeks_for(names: set) -> List[int]:
            return sorted(wk for wk, pairs in week_pairings.items()
                          if any((a & own and names & b) or (b & own and names & a) for a, b in pairs))

        found = weeks_for({opp}) if opp else []
        if not found and opp:  # "SIB" in the pairing, "Seni SIB" on Showdown: only when the exact name found nothing
            found = weeks_for(set(_variants(m.get("opponent"))))
        m["week"] = "?" if not found else ("Week " + "/".join(str(x) for x in found))


def filter_lines(results: Dict[str, Any]) -> List[str]:
    """Plain-text block for the terminal; empty when --thread-include was not used."""
    info = results.get("thread_filter")
    if not info:
        return []
    lines = [f"Thread filter (--thread-include {' | '.join(info['patterns'])}): kept {info['kept']} of "
             f"{info['kept'] + info['dropped']} confirmed games, dropped {info['dropped']}."]
    for t in info["threads"]:
        lines.append(f"  {'KEPT   ' if t['kept'] else 'dropped'} {t['title']}: kept {t['kept']}, dropped {t['dropped']}")
    lines.append(f"  Unconfirmed games are NOT filtered ({info['unconfirmed_unfiltered']} unconfirmed, as in an "
                 "unfiltered run); stats, W-L-T, alt report and Excel use the kept confirmed games only.")
    weeks = [m for m in results.get("confirmed") or [] if m.get("week")]
    if weeks:
        lines.append("Kept games by week:")
        for m in sorted(weeks, key=lambda g: (str(g.get("week")), str(g.get("date") or ""))):
            lines.append(f"  {m['week']}: {m.get('result')} vs {m.get('opponent')} ({m.get('date') or '?'}) "
                         f"[{m.get('thread_title')}] {m.get('replay_url') or m.get('replay_id')}")
    return lines
