"""The PRIVATE team library: parse Showdown pastes in teams_library/ into teams_library/library.db.

Only scout-cli imports this module (library-import, library-scan, --use-team-library). The Discord bot and scout.py
must never import it (test_team_library.BotCannotReachTheLibrary), so the library cannot get into a bot report.
The only network use is fetching the pokepast.es links listed in teams_library/links.txt, one at a time, once each.
"""
from __future__ import annotations

import collections
import json
import os
import re
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from team_reveals import family, to_id

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LIBRARY_DIR = os.path.join(BASE_DIR, "teams_library")
DB_NAME = "library.db"
CACHE_NAME = "cache"
LINKS_NAME = "links.txt"
FOLDERS_NAME = "folders.txt"              # folders elsewhere that library-import reads where they are
MAX_FILE_BYTES = 50 * 1024 * 1024
FETCH_PAUSE = 2.0
USER_AGENT = "team-importer/1.0"   # deliberately anonymous: nothing about the user goes to pokepast.es
UNKNOWN = "unknown"

STAT_ORDER = ("hp", "atk", "def", "spa", "spd", "spe")
_STAT_NAMES = {"hp": "hp", "atk": "atk", "def": "def", "spa": "spa", "spd": "spd", "spe": "spe", "spc": "spa"}

# "=== [format] name ===". Long names come cut off, with part or none of the closing "===", so with a [format] tag the
# closing marks are optional; without one they are required.
_HEADER = re.compile(r"^\s*===\s*(?:\[([^\]]*)\]\s*(.*?)[\s=]*|(?!\[)(.*?)\s*===\s*)$")
_ATTR = re.compile(r"^(Ability|Level|Shiny|EVs|IVs|Tera Type|Happiness|Pokeball|Hidden Power|Gigantamax|"
                   r"Dynamax Level)\s*:\s*(.*)$", re.I)
_NATURE = re.compile(r"^(\w+)\s+Nature\b", re.I)
_MOVE = re.compile(r"^[-~]\s*(.+)$")
_LABEL = re.compile(r"^(?:#+\s*(.+)|team\s*#?\s*\d+\b.*|-{3,}|={3,}|\*{3,}|_{3,})$", re.I)
_FORMAT_LINE = re.compile(r"^\s*format\s*:\s*(\[?\s*gen\s*\d\s*\]?[\sa-z0-9]*?)\]?\s*$", re.I)
_PACKED = re.compile(r"^([a-z0-9-]*)\]([^|\n]*)\|(.*\|.*\|.*\|.*)$")


def normalize_format(text: Any) -> str:
    """'gen8ou', '[Gen 8] OU' and 'Gen8OU' are one format."""
    return to_id(text) or UNKNOWN


@dataclass
class Team:
    sets: List[Dict[str, Any]]
    format: str = UNKNOWN
    name: str = ""
    rule: str = ""
    header_format: str = ""
    source: str = ""
    position: int = 0
    total: int = 0
    also_in: List[str] = field(default_factory=list)

    @property
    def species(self) -> List[str]:
        return [s["species"] for s in self.sets]

    def flags(self) -> List[str]:
        out = []
        if len(self.sets) != 6:
            out.append(f"{len(self.sets)} Pokemon")
        repeated = [n for n, c in collections.Counter(family(s) for s in self.species).items() if c > 1]
        if repeated:
            out.append("repeated species: " + ", ".join(sorted(repeated)))
        if "then" in self.rule:
            out.append("several teams under one header, split by count")
        return out

    def key(self) -> Tuple:
        """Same sets = one team, whatever the order, nickname or name."""
        def one(s: Dict[str, Any]) -> Tuple:
            return (to_id(s["species"]), to_id(s.get("item")), to_id(s.get("ability")), to_id(s.get("tera")),
                    tuple(sorted(to_id(m) for m in s.get("moves") or [])), to_id(s.get("nature")),
                    tuple(sorted((s.get("evs") or {}).items())), tuple(sorted((s.get("ivs") or {}).items())))
        return (self.format, tuple(sorted(one(s) for s in self.sets)))


# ---------------------------------------------------------------------------- text pastes

def _stats(text: str) -> Dict[str, int]:
    out = {}
    for part in text.split("/"):
        m = re.match(r"\s*(\d+)\s+([A-Za-z]+)", part)
        if m and m.group(2).lower() in _STAT_NAMES:
            out[_STAT_NAMES[m.group(2).lower()]] = int(m.group(1))
    return out


def parse_name_line(line: str) -> Dict[str, Any]:
    """'Nickname (Species) (F) @ Item' in all its shorter forms."""
    text, item = line.strip(), ""
    if " @ " in text or text.endswith(" @"):
        text, _, item = text.rpartition("@")
        text, item = text.strip(), item.strip()
    gender = ""
    m = re.search(r"\s*\((M|F)\)$", text)
    if m:
        gender, text = m.group(1), text[:m.start()]
    nickname, species = "", text.strip()
    m = re.match(r"^(.*?)\s*\(([^()]+)\)$", species)
    if m:
        nickname, species = m.group(1).strip(), m.group(2).strip()
    return {"species": species, "nickname": nickname, "gender": gender, "item": item, "ability": "", "tera": "",
            "nature": "", "evs": {}, "ivs": {}, "level": None, "moves": []}


def _is_detail(line: str) -> bool:
    return bool(_ATTR.match(line) or _NATURE.match(line) or _MOVE.match(line))


def _add_detail(s: Dict[str, Any], line: str) -> None:
    m = _ATTR.match(line)
    if m:
        name, value = m.group(1).lower(), m.group(2).strip()
        if name == "ability":
            s["ability"] = value
        elif name == "tera type":
            s["tera"] = value
        elif name == "evs":
            s["evs"] = _stats(value)
        elif name == "ivs":
            s["ivs"] = _stats(value)
        elif name == "level" and value.isdigit():
            s["level"] = int(value)
        return
    m = _NATURE.match(line)
    if m:
        s["nature"] = m.group(1).title()
        return
    m = _MOVE.match(line)
    if m and m.group(1).strip():
        s["moves"].append(m.group(1).strip())


def parse_sets(lines: List[str]) -> List[Tuple[Dict[str, Any], int]]:
    """[(set, blank lines before it)]. A name line starts a set when it has an '@' or details follow it."""
    out: List[Tuple[Dict[str, Any], int]] = []
    current: Optional[Dict[str, Any]] = None
    blanks, widest = 0, 0
    stripped = [ln.strip() for ln in lines]
    for i, line in enumerate(stripped):
        if not line:
            blanks += 1
            widest = max(widest, blanks)
            continue
        blanks = 0
        if _is_detail(line):
            if current is not None:
                _add_detail(current, line)
            continue
        following = next((x for x in stripped[i + 1:] if x), "")
        if _FORMAT_LINE.match(line) or _LABEL.match(line) or not (" @ " in line or _is_detail(following)):
            current = None                       # a heading or a comment, not a set
            continue
        current = parse_name_line(line)
        out.append((current, widest))
        widest = 0
    return out


def _chunk_by_count(sets: List[Tuple[Dict[str, Any], int]]) -> Tuple[List[List[Dict[str, Any]]], bool]:
    """New team after 6 sets, or at a gap of 2+ blank lines after a complete set. Returns (teams, a gap was used)."""
    teams: List[List[Dict[str, Any]]] = []
    used_gap = False
    for s, gap in sets:
        if not teams or len(teams[-1]) >= 6 or (gap >= 2 and teams[-1][-1]["moves"]):
            used_gap = used_gap or bool(teams and len(teams[-1]) < 6)
            teams.append([])
        teams[-1].append(s)
    return teams, used_gap


def _unpack_mon(text: str, names: Callable[[str, str], str]) -> Optional[Dict[str, Any]]:
    f = text.split("|")
    if len(f) < 5:
        return None
    f += [""] * (12 - len(f))
    nickname, species = f[0], names("species", f[1] or f[0])
    if not species:
        return None

    def stats(value: str) -> Dict[str, int]:
        return {k: int(v) for k, v in zip(STAT_ORDER, value.split(",")) if v.strip().isdigit()}

    misc = f[11].split(",") + [""] * 6
    ability = "" if f[3] in ("", "0", "1", "H", "S") else names("ability", f[3])
    return {"species": species, "nickname": nickname if f[1] else "", "gender": f[7], "item": names("item", f[2]),
            "ability": ability, "tera": misc[5].strip(), "nature": f[5], "evs": stats(f[6]), "ivs": stats(f[8]),
            "level": int(f[10]) if f[10].isdigit() else None,
            "moves": [names("move", m) for m in f[4].split(",") if m]}


def is_packed_line(line: str) -> bool:
    return bool(_PACKED.match(line)) and line.count("|") >= 11


def parse_team_text(text: str, default_format: str = UNKNOWN,
                    names: Optional[Callable[[str, str], str]] = None) -> List[Team]:
    """Splits one file or paste into teams: packed backup lines, '===' headers, labelled sections, or counting."""
    names = names or (lambda kind, value: value)
    lines = text.lstrip("﻿").replace("\r", "").split("\n")
    teams: List[Team] = []

    packed = [ln for ln in lines if is_packed_line(ln)]
    if packed:
        for line in packed:
            m = _PACKED.match(line.rstrip())
            fmt = m.group(1).split("-box")[0]
            fmt, name = normalize_format(fmt) if fmt else "", m.group(2).strip()
            sets = [s for s in (_unpack_mon(x, names) for x in m.group(3).split("]")) if s]
            if sets:
                teams.append(Team(sets, fmt or default_format, name, "packed backup lines", fmt))
        lines = [ln for ln in lines if not is_packed_line(ln)]

    file_format = next((normalize_format(m.group(1)) for m in map(_FORMAT_LINE.match, lines) if m), "") or default_format
    sections: List[Tuple[str, str, str, List[str]]] = [("", "", "", [])]   # (rule, header format, name, lines)
    has_headers = any(_HEADER.match(ln) for ln in lines)
    for line in lines:
        head = _HEADER.match(line)
        label = None if has_headers else _LABEL.match(line.strip())
        if head:
            tagged = to_id(head.group(1))
            sections.append(("=== headers", tagged, (head.group(2) or head.group(3) or "").strip(), []))
        elif label:
            name = (label.group(1) or line).strip().strip("-=*_ ")
            last = sections[-1]
            if last[0] and not any(x.strip() for x in last[3]):     # a rule line right under a heading
                sections[-1] = (last[0], last[1], last[2] or name, last[3])
            else:
                sections.append(("labelled sections", "", name, []))
        else:
            sections[-1][3].append(line)

    for rule, header_format, name, body in sections:
        sets = parse_sets(body)
        if not sets:
            continue
        if rule == "=== headers" and len(sets) <= 6:
            groups, used = [[s for s, _ in sets]], rule
        elif rule == "=== headers":           # more than one team under one header
            groups, used = _chunk_by_count(sets)[0], "=== headers, then 6 sets"
        else:
            groups, used_gap = _chunk_by_count(sets)
            used = rule or ("blank-line gaps / 6 sets" if used_gap else "6 sets per team")
        for group in groups:
            teams.append(Team(group, header_format or file_format, name, used, header_format))
    return teams


# ---------------------------------------------------------------------------- display names for packed backups

def build_names(teams: List[Team]) -> Callable[[str, str], str]:
    """id -> display name, learned from the readable pastes and the calculator's tables (unknown ids stay ids)."""
    table: Dict[str, Dict[str, str]] = {k: {} for k in ("species", "item", "ability", "move")}
    try:
        import ev_infer
        data = ev_infer._raw()
        for gen in ("9", "8", "7", "6"):
            for name in data["species"].get(gen, {}):
                table["species"].setdefault(to_id(name), name)
            for name in data["moves"].get(gen, {}):
                table["move"].setdefault(to_id(name), name)
        for name in data.get("items", []):
            table["item"].setdefault(to_id(name), name)
        for name in data.get("abilities", []):
            table["ability"].setdefault(to_id(name), name)
    except (ImportError, OSError, KeyError, ValueError):   # pragma: no cover - names stay ids
        pass
    for team in teams:
        for s in team.sets:
            table["species"][to_id(s["species"])] = s["species"]
            for kind in ("item", "ability"):
                if s.get(kind) and s[kind] != to_id(s[kind]):
                    table[kind][to_id(s[kind])] = s[kind]
            for move in s.get("moves") or []:
                if move != to_id(move):
                    table["move"][to_id(move)] = move
    return lambda kind, value: table[kind].get(to_id(value), value)


# ---------------------------------------------------------------------------- reading the folder, fetching links

_LINK = re.compile(r"https://pokepast\.es/[0-9a-f]+/?")


def _link_lines(folder: str) -> List[Tuple[int, str, str]]:
    """(line number, url part, format part) for every line of links.txt that is not blank or a # comment."""
    path = os.path.join(folder, LINKS_NAME)
    out = []
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig") as fh:
            for number, line in enumerate(fh, 1):
                if line.strip() and not line.strip().startswith("#"):
                    url, _, fmt = line.partition("|")
                    out.append((number, url.strip(), fmt.strip()))
    return out


def read_links(folder: str) -> List[Tuple[str, str]]:
    """[(url, default format)] from links.txt; lines that are not 'https://pokepast.es/<id> | format' are skipped."""
    return [(url.rstrip("/"), normalize_format(fmt)) for _, url, fmt in _link_lines(folder) if _LINK.fullmatch(url)]


def bad_link_lines(folder: str) -> List[int]:
    return [number for number, url, _ in _link_lines(folder) if not _LINK.fullmatch(url)]


def fetch_link(url: str, folder: str, *, get: Optional[Callable] = None,
               sleep: Callable[[float], Any] = time.sleep) -> Tuple[str, bool]:
    """(raw paste text, fetched now). Cached for good: a cached paste is never fetched again."""
    paste_id = url.rsplit("/", 1)[1]
    cache = os.path.join(folder, CACHE_NAME, paste_id + ".txt")
    if os.path.exists(cache):
        with open(cache, encoding="utf-8", errors="replace") as fh:
            return fh.read(), False
    if get is None:
        import requests
        get = requests.get
    response = get(f"https://pokepast.es/{paste_id}/raw", headers={"User-Agent": USER_AGENT}, timeout=30)
    sleep(FETCH_PAUSE)
    if response.status_code != 200:
        raise OSError(f"HTTP {response.status_code}")
    text = response.content.decode("utf-8", errors="replace")
    os.makedirs(os.path.dirname(cache), exist_ok=True)
    with open(cache, "w", encoding="utf-8") as fh:
        fh.write(text)
    return text, True


def json_strings(value: Any) -> List[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return [s for item in value for s in json_strings(item)]
    return []


_STAT_LINE = re.compile(r"^[+-]?\d+ (?:hp|atk|def|spa|spd|spe)$", re.I)
_TYPE_LINE = re.compile(r"^(?:normal|fire|water|electric|grass|ice|fighting|poison|ground|flying|psychic|bug|rock|ghost|"
                        r"dragon|dark|steel|fairy|stellar)$", re.I)


def restore_labels(text: str) -> str:
    """A paste whose "EVs:", "IVs:" and "Tera Type:" labels are gone, leaving "252 HP" lines and a bare type, gets
    them back: bare stats before the Nature line are EVs, after it IVs, and a bare type right under the Ability
    (or Level / Shiny / Happiness) line is the Tera Type. A paste that still has its labels comes back unchanged."""
    lines = text.replace("\r", "").split("\n")
    out: List[str] = []
    stats: List[str] = []
    after_nature = False
    under_ability = False

    def flush() -> None:
        if stats:
            out.append(("IVs: " if after_nature else "EVs: ") + " / ".join(stats))
            stats.clear()

    for i, raw in enumerate(lines):
        line = raw.strip()
        if _STAT_LINE.match(line):
            stats.append(line.replace("+", "").replace("-", "") if line[0] in "+-" else line)
            continue
        flush()
        if i + 1 < len(lines) and lines[i + 1].strip().startswith("Ability:"):
            after_nature = False                    # the name line of a new set
        if under_ability and _TYPE_LINE.match(line):
            out.append("Tera Type: " + line)
            continue
        under_ability = line.startswith(("Ability:", "Level:", "Shiny:", "Happiness:"))
        if line.endswith(" Nature"):
            after_nature = True
        out.append(raw)
    flush()
    return "\n".join(out)


def _sheet_text(path: str) -> str:
    """A spreadsheet's teams as '=== [format] ===' sections. A sheet with a "Cleaned" column (the paste) is read row by
    row, taking the format from its "Format" column; any other sheet gives its cells that hold sets, with no format.
    Read only; the workbook is never changed."""
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    out: List[str] = []
    try:
        for ws in wb.worksheets:
            rows = ws.iter_rows(values_only=True)
            head = [str(v or "").strip().lower() for v in next(rows, ())]
            paste, fmt = (head.index("cleaned") if "cleaned" in head else None), (head.index("format") if "format" in head else None)
            for row in rows:
                if paste is not None:
                    text = row[paste] if paste < len(row) else None
                    tag = normalize_format(row[fmt]) if fmt is not None and fmt < len(row) and row[fmt] else UNKNOWN
                    if isinstance(text, str) and text.strip():
                        text = restore_labels(text)
                        out.append(f"=== [{tag}] ===\n{text}" if tag != UNKNOWN else text)
                else:
                    out += [v for v in row if isinstance(v, str) and ("Ability:" in v or "EVs:" in v)]
    finally:
        wb.close()
    return "\n\n\n".join(out)


def file_text(path: str) -> str:
    """A .txt/.md file's text, every string inside a .json file, or the teams in an .xlsx sheet."""
    if path.lower().endswith(".xlsx"):
        return _sheet_text(path)
    with open(path, encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    if path.lower().endswith(".json"):
        try:
            return "\n\n\n".join(json_strings(json.loads(text)))
        except ValueError:
            return ""
    return text


def format_from_filename(name: str) -> str:
    bracketed = re.search(r"\[gen\s*(\d)\]\s*([a-z0-9]+)", name.lower())
    if bracketed:
        return f"gen{bracketed.group(1)}{bracketed.group(2)}"
    m = re.search(r"gen\d[a-z0-9]*", name.lower())
    return m.group(0) if m else UNKNOWN


def library_files(folder: str) -> List[str]:
    """The files in teams_library/ itself: every text file but the two lists and the cache of fetched links."""
    cache = os.path.join(folder, CACHE_NAME)
    return [p for p in external_files(folder, cache)[0]
            if not (os.path.dirname(p) == folder and os.path.basename(p) in (LINKS_NAME, FOLDERS_NAME))]


# ---------------------------------------------------------------------------- folders read in place

def external_files(folder: str, skip_dir: str = "") -> Tuple[List[str], List[Tuple[str, str]]]:
    """Every readable text file under `folder`, whatever its extension, and [(path, why)] for what is left out
    (hidden files and folders are not listed at all; links are not followed). Reads only."""
    skip = os.path.realpath(skip_dir) if skip_dir else None
    files_out: List[str] = []
    skipped: List[Tuple[str, str]] = []
    walk = [(os.path.dirname(folder), [], [os.path.basename(folder)])] if os.path.isfile(folder) else os.walk(folder, followlinks=False)
    for root, dirs, files in walk:
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and os.path.realpath(os.path.join(root, d)) != skip)
        if os.path.realpath(root) == skip:
            continue
        for name in sorted(files):
            path = os.path.join(root, name)
            if name.startswith(".") or os.path.islink(path) or not os.path.isfile(path):
                continue
            try:
                if os.path.getsize(path) > MAX_FILE_BYTES:
                    skipped.append((path, "over 50 MB"))
                    continue
                with open(path, "rb") as fh:
                    if b"\0" in fh.read(65536) and not name.lower().endswith(".xlsx"):   # a workbook is a zip: read by file_text
                        skipped.append((path, "binary"))
                        continue
            except OSError:
                skipped.append((path, "unreadable"))
                continue
            files_out.append(path)
    return files_out, skipped


def read_folders(library_dir: str) -> List[str]:
    path = os.path.join(library_dir, FOLDERS_NAME)
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return [line.strip() for line in fh if line.strip() and not line.startswith("#")]


def add_folder(folder: str, library_dir: str) -> bool:
    """Remembers a folder for library-import. Nothing in it is copied or changed. False: already listed."""
    folder = os.path.abspath(folder)
    if folder in read_folders(library_dir):
        return False
    os.makedirs(library_dir, exist_ok=True)
    with open(os.path.join(library_dir, FOLDERS_NAME), "a", encoding="utf-8") as fh:
        fh.write(folder + "\n")
    return True


# ---------------------------------------------------------------------------- database

def save(teams: List[Team], folder: str) -> str:
    path = os.path.join(folder, DB_NAME)
    con = sqlite3.connect(path)
    with con:
        con.execute("DROP TABLE IF EXISTS team_library")
        con.execute("""CREATE TABLE team_library (id INTEGER PRIMARY KEY, format TEXT, name TEXT, source TEXT,
                       position INTEGER, total INTEGER, species TEXT, sets TEXT, split_rule TEXT, flags TEXT,
                       also_in TEXT)""")
        con.executemany(
            "INSERT INTO team_library (format, name, source, position, total, species, sets, split_rule, flags,"
            " also_in) VALUES (?,?,?,?,?,?,?,?,?,?)",
            [(t.format, t.name, t.source, t.position, t.total, json.dumps(t.species), json.dumps(t.sets), t.rule,
              json.dumps(t.flags()), json.dumps(t.also_in)) for t in teams])
    con.close()
    return path


def load(folder: str = LIBRARY_DIR) -> List[Team]:
    path = os.path.join(folder, DB_NAME)
    if not os.path.exists(path):
        return []
    con = sqlite3.connect(f"file:{os.path.abspath(path)}?mode=ro", uri=True)
    try:
        rows = con.execute("SELECT format, name, source, position, total, sets, split_rule, also_in"
                           " FROM team_library ORDER BY id").fetchall()
    finally:
        con.close()
    return [Team(json.loads(sets), fmt, name, rule, "", source, pos, total, json.loads(also))
            for fmt, name, source, pos, total, sets, rule, also in rows]


# ---------------------------------------------------------------------------- import

def run_import(folder: str = LIBRARY_DIR, say: Callable[[str], Any] = print, *, get: Optional[Callable] = None,
               sleep: Callable[[float], Any] = time.sleep) -> Dict[str, Any]:
    """Reads every file and link, writes teams_library/library.db from scratch, reports per source."""
    sources: List[Tuple[str, str, str, bool]] = []      # (label, default format, text, is a link)
    for path in library_files(folder):
        label = os.path.relpath(path, folder)
        sources.append((label, format_from_filename(label), file_text(path), False))
    for number in bad_link_lines(folder):
        say(f"{LINKS_NAME} line {number}: SKIPPED (not 'https://pokepast.es/<id> | format')")
    for url, fmt in read_links(folder):
        try:
            text, fetched = fetch_link(url, folder, get=get, sleep=sleep)
        except Exception as exc:                          # one dead link must not lose the others
            say(f"{url}: NOT FETCHED ({exc})")
            continue
        say(f"{url}: {'fetched' if fetched else 'cached'}")
        sources.append((url, fmt, text, True))

    sizes: Dict[str, int] = {}
    for outside in read_folders(folder):              # after the library's own sources, so "duplicate" means stored
        if not os.path.exists(outside):
            say(f"{outside}: FOLDER MISSING, its teams are not in the library")
            continue
        found, skipped = external_files(outside, folder)
        one_file = os.path.isfile(outside)                 # a single file named in folders.txt
        for path, why in skipped:
            say(f"{os.path.basename(path) if one_file else os.path.relpath(path, outside)}: skipped ({why})")
        for path in found:
            relative = os.path.basename(path) if one_file else os.path.relpath(path, outside)
            label = relative if one_file else os.path.join(os.path.basename(outside), relative)
            sizes[label] = os.path.getsize(path)
            sources.append((label, format_from_filename(relative), file_text(path), False))

    readable = [t for _, fmt, text, _ in sources for t in parse_team_text(text, fmt) if t.rule != "packed backup lines"]
    names = build_names(readable)
    unique: Dict[Tuple, Team] = {}
    report: List[Dict[str, Any]] = []
    for label, default, text, is_link in sources:
        teams = parse_team_text(text, default, names)
        duplicates = 0
        for position, team in enumerate(teams, 1):
            team.source, team.position, team.total = label, position, len(teams)
            kept = unique.setdefault(team.key(), team)
            if kept is not team:
                duplicates += 1
                kept.also_in.append(f"{label} #{position} of {len(teams)}")
        headers = collections.Counter(t.header_format for t in teams if t.header_format)
        report.append({
            "size": sizes.get(label),
            "source": label, "link": is_link, "default": default, "teams": len(teams), "duplicates": duplicates,
            "rules": dict(collections.Counter(t.rule for t in teams)), "headers": dict(headers),
            "formats": dict(collections.Counter(t.format for t in teams)),
            "disagree": {k: v for k, v in headers.items() if default != UNKNOWN and k != default},
            "flagged": [(t.position, t.flags()) for t in teams if t.flags()],
        })
    kept_teams = list(unique.values())
    path = save(kept_teams, folder)
    return {"report": report, "teams": len(kept_teams), "db": path,
            "formats": dict(collections.Counter(t.format for t in kept_teams))}


def report_lines(result: Dict[str, Any], flags_shown: int = 4) -> List[str]:
    out = []
    for r in result["report"]:
        rules = ", ".join(f"{k} ({v})" for k, v in r["rules"].items()) or "no teams found"
        size = "" if r.get("size") is None else f" ({r['size']:,} bytes)"
        formats = ", ".join(f"{k} {v}" for k, v in sorted(r["formats"].items(), key=lambda kv: (-kv[1], kv[0])))
        out.append(f"{r['source']}{size} [{r['default']}]: {r['teams']} teams, split by {rules}; "
                   f"{r['teams'] - r['duplicates']} new, {r['duplicates']} duplicate(s); {len(r['flagged'])} unsure")
        if formats:
            out.append(f"   formats: {formats}")
        if r["disagree"]:
            out.append("   header disagrees with '| format': "
                       + ", ".join(f"{k} x{v}" for k, v in sorted(r["disagree"].items())))
        for position, flags in r["flagged"][:flags_shown]:          # never team names: this goes to the terminal
            why = "; ".join("a repeated species" if f.startswith("repeated species") else f for f in flags)
            out.append(f"   unsure: team #{position} of {r['teams']}: {why}")
        if len(r["flagged"]) > flags_shown:
            out.append(f"   ... and {len(r['flagged']) - flags_shown} more unsure")
    out.append(f"{result['teams']} distinct teams stored in {result['db']}")
    out.append("per format: " + ", ".join(f"{k} {v}" for k, v in sorted(result["formats"].items())))
    unknown = result["formats"].get(UNKNOWN, 0)
    if unknown:
        out.append(f"{unknown} team(s) have no format ('{UNKNOWN}'): add a 'format: genN...' line to their file")
    return out


def stats_lines(folder: str = LIBRARY_DIR) -> List[str]:
    """What the library holds: distinct teams per format and per source (a file or a link). Reads only."""
    teams = load(folder)
    per_format = collections.Counter(t.format for t in teams)
    stored: Dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    again: collections.Counter = collections.Counter()
    for t in teams:
        stored[t.source][t.format] += 1
        for other in t.also_in:                       # "<source> #<position> of <total>"
            again[other.rsplit(" #", 1)[0]] += 1
    out = [f"{len(teams)} distinct teams"]
    out += [f"  {fmt}: {n}" for fmt, n in sorted(per_format.items(), key=lambda kv: (-kv[1], kv[0]))]
    linked = dict(read_links(folder))
    for title, names in (("links", sorted(set(linked) | {s for s in set(stored) | set(again) if _LINK.fullmatch(s)})),
                         ("files", sorted(s for s in set(stored) | set(again) if not _LINK.fullmatch(s)))):
        if names:
            out.append(f"per {title[:-1]}:")
        for name in names:
            found = ", ".join(f"{fmt} {n}" for fmt, n in sorted(stored.get(name, {}).items()))
            repeats = f" (+{again[name]} already stored from elsewhere or repeated)" if again[name] else ""
            if not found and not repeats:
                found = "not imported yet: run library-import"
            tag = f" [| {linked[name]}]" if name in linked else ""
            out.append(f"  {name}{tag}: {found or 'no new teams'}{repeats}")
    return out
