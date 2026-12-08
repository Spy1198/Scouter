"""Teams that players posted on the forum themselves (pokepast.es links in cached posts), as exact examples.

`python posted_teams.py` fetches each linked paste once (one at a time, 1 s apart) into posted_teams/ next to the
database and rebuilds posted_teams/index.json. A scout only reads that file: it makes no request of its own.
These are public posts. This is NOT the private team library and imports nothing from it.
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import re
import sqlite3
import sys
import time
from functools import lru_cache
from typing import Any, Callable, Dict, Iterable, List, Optional

from team_reveals import family, move_id, to_id
from usage_threads import is_skipped_title

HERE = os.path.dirname(os.path.abspath(__file__))
FOLDER_NAME = "posted_teams"
INDEX_NAME = "index.json"
LINK = re.compile(r"pokepast\.es/([0-9a-f]{16})")
USER_AGENT = "team-importer/1.0"      # deliberately anonymous
GAP_SECONDS = 1.0
_STAT = {"hp": "hp", "atk": "atk", "def": "def", "spa": "spa", "spd": "spd", "spe": "spe"}


def collect(db_path: str) -> Dict[str, List[str]]:
    """{paste id: [ids of the authors who posted it]}, never from a usage-stats or replay-dump thread."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        skipped = {tid for tid, title in conn.execute("SELECT thread_id, title FROM threads") if is_skipped_title(title)}
        out: Dict[str, set] = {}
        for thread_id, author, content, raw in conn.execute(
                "SELECT thread_id, author, content, text_raw FROM posts "
                "WHERE content LIKE '%pokepast.es/%' OR text_raw LIKE '%pokepast.es/%'"):
            if thread_id in skipped:
                continue
            for paste_id in LINK.findall(f"{content or ''}\n{raw or ''}"):
                out.setdefault(paste_id, set()).add(to_id(author))
    finally:
        conn.close()
    return {paste_id: sorted(a for a in authors if a) for paste_id, authors in out.items()}


def fetch(paste_ids: Iterable[str], folder: str, get: Optional[Callable[..., Any]] = None,
          sleep: Callable[[float], None] = time.sleep, say: Callable[[str], Any] = print) -> int:
    """Downloads the pastes not cached yet. A missing paste is remembered; repeated failures stop the run."""
    if get is None:
        import requests
        get = requests.get
    os.makedirs(folder, exist_ok=True)
    wanted = [p for p in sorted(paste_ids) if not os.path.exists(os.path.join(folder, p + ".txt"))]
    done, failures = 0, 0
    for number, paste_id in enumerate(wanted):
        if number:
            sleep(GAP_SECONDS)
        try:
            response = get(f"https://pokepast.es/{paste_id}/raw", headers={"User-Agent": USER_AGENT}, timeout=30)
            status = response.status_code
        except Exception as exc:
            status, response = type(exc).__name__, None
        if status not in (200, 404):
            failures += 1
            say(f"fetch failed ({status})")
            if failures >= 5:
                say("stopping: the site keeps failing")
                break
            sleep(10.0)
            continue
        failures = 0
        with open(os.path.join(folder, paste_id + ".txt"), "w", encoding="utf-8") as fh:
            fh.write(response.text if status == 200 else "")
        done += 1
        if done % 100 == 0:
            say(f"{done} of {len(wanted)} fetched")
    return done


def parse_paste(text: str) -> List[Dict[str, Any]]:
    """The sets of a Showdown export. Anything that is not one gives []."""
    sets = []
    for block in re.split(r"\n\s*\n", (text or "").replace("\r", "")):
        lines = [x.strip() for x in block.split("\n") if x.strip() and not x.startswith("===")]
        moves = [x.lstrip("-~ ").strip().split(" / ")[0] for x in lines if x.startswith(("- ", "~ "))]
        if not lines or not moves or len(moves) > 4:
            continue
        name, _, item = lines[0].partition(" @ ")
        name = re.sub(r"\s*\((?:M|F)\)\s*$", "", name.strip())
        nickname = re.search(r"\(([^()]+)\)\s*$", name)
        entry = {"species": (nickname.group(1) if nickname else name).strip(), "item": item.strip(), "ability": "",
                 "tera": "", "nature": "", "evs": {}, "moves": [m.replace("[", "").replace("]", "") for m in moves]}
        for line in lines[1:]:
            if line.startswith("Ability:"):
                entry["ability"] = line[8:].strip()
            elif line.startswith("Tera Type:"):
                entry["tera"] = line[10:].strip()
            elif line.endswith(" Nature"):
                entry["nature"] = line[:-7].strip()
            elif line.startswith("EVs:"):
                for part in line[4:].split("/"):
                    found = re.match(r"\s*(\d+)\s+(\w+)", part)
                    if found and found.group(2).lower() in _STAT:
                        entry["evs"][_STAT[found.group(2).lower()]] = int(found.group(1))
        sets.append(entry)
    return sets


def build_index(links: Dict[str, List[str]], folder: str) -> int:
    teams, seen = [], {}
    for paste_id, authors in sorted(links.items()):
        try:
            with open(os.path.join(folder, paste_id + ".txt"), encoding="utf-8") as fh:
                sets = parse_paste(fh.read())
        except OSError:
            continue
        if len(sets) != 6:
            continue
        key = json.dumps(sets, sort_keys=True)
        if key in seen:
            seen[key]["authors"] = sorted(set(seen[key]["authors"]) | set(authors))
            continue
        seen[key] = {"id": paste_id, "authors": authors, "sets": sets}
        teams.append(seen[key])
    with open(os.path.join(folder, INDEX_NAME), "w", encoding="utf-8") as fh:
        json.dump(teams, fh, separators=(",", ":"))
    return len(teams)


def folder_for(db_path: str) -> str:
    return os.path.join(os.path.dirname(os.path.abspath(db_path)), FOLDER_NAME)


@lru_cache(maxsize=4)
def load(folder: str) -> Dict[frozenset, List[Dict[str, Any]]]:
    """{the six species: [teams]}; empty when nothing was fetched."""
    try:
        with open(os.path.join(folder, INDEX_NAME), encoding="utf-8") as fh:
            teams = json.load(fh)
    except (OSError, ValueError):
        return {}
    out: Dict[frozenset, List[Dict[str, Any]]] = {}
    for team in teams:
        out.setdefault(frozenset(family(s["species"]) for s in team["sets"]), []).append(team)
    return out


def compatible(member: Dict[str, Any], entry: Dict[str, Any], gen: int) -> bool:
    """Does everything the replays showed about this Pokemon fit the posted set?"""
    have = {move_id(m) for m in entry["moves"]}
    if any(move_id(m) not in have for m in member["moves"]):
        return False
    if member["items"] and to_id(entry["item"]) not in {to_id(i) for i in member["items"]}:
        return False
    if entry["item"] and entry["item"] in member.get("not_items", ()):
        return False
    if member["abilities"] and entry["ability"] and "-Mega" not in member["species"] \
            and to_id(entry["ability"]) not in {to_id(a) for a in member["abilities"]}:
        return False
    if member["teras"] and to_id(entry["tera"]) not in {to_id(t) for t in member["teras"]}:
        return False
    return gen == 9 or not entry["tera"]


def match(index: Dict[frozenset, List[Dict[str, Any]]], members: List[Dict[str, Any]], gen: int,
          names: Iterable[str]) -> Optional[Dict[str, Any]]:
    """{"teams": [posted teams that fit], "own": posted by this player} or None. The player's own come alone."""
    candidates = index.get(frozenset(m["family"] for m in members)) or []
    fitting = []
    for team in candidates:
        by_family = {family(s["species"]): s for s in team["sets"]}
        if all(compatible(m, by_family[m["family"]], gen) for m in members):
            fitting.append(team)
    if not fitting:
        return None
    mine = {to_id(n) for n in names}
    own = [t for t in fitting if mine.intersection(t["authors"])]
    return {"teams": own or fitting, "own": bool(own)}


def preferences(found: Dict[str, Any], fam: str) -> Dict[str, List[str]]:
    """What the matching posted teams run on this Pokemon, most common first (paste_fill fills gaps with these)."""
    counts: Dict[str, collections.Counter] = {part: collections.Counter() for part in "imat"}
    for team in found["teams"]:
        for s in team["sets"]:
            if family(s["species"]) == fam:
                counts["i"].update([s["item"]] if s["item"] else [])
                counts["m"].update(s["moves"])
                counts["a"].update([s["ability"]] if s["ability"] else [])
                counts["t"].update([s["tera"]] if s["tera"] else [])
    return {part: [value for value, _ in c.most_common()] for part, c in counts.items()}


def spreads(found: Dict[str, Any], fam: str) -> List[tuple]:
    """[(nature, EVs)] the matching posted teams give this Pokemon, most common first."""
    counts: collections.Counter = collections.Counter()
    for team in found["teams"]:
        for s in team["sets"]:
            if family(s["species"]) == fam and s["evs"] and s["nature"]:
                counts[(s["nature"], tuple(s["evs"].get(k, 0) for k in _STAT))] += 1
    return [(nature, dict(zip(_STAT, evs))) for (nature, evs), _ in counts.most_common()]


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--db", default=os.path.join(HERE, "scout.db"))
    args = parser.parse_args(argv)
    folder = folder_for(args.db)
    links = collect(args.db)
    print(f"{len(links)} team links in cached forum posts", flush=True)
    new = fetch(links, folder, say=lambda text: print(text, flush=True))
    print(f"{new} new pastes fetched; {build_index(links, folder)} distinct six-Pokemon teams indexed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
