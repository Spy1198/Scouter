"""EV Inference report: cached replay logs -> per-Pokemon inference, evidence, and Showdown-importable pastes.

Everything here is INFERENCE, never fact. `collect()` is pure given a `fetch_log(replay_id)` callable (the CLI
passes one that reads scout.db read-only), so it is testable without a database or network.
"""
from __future__ import annotations

import collections
import json
import re
import sqlite3
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

import ev_infer as E
import ev_log

INFERRED_HEADER = "INFERRED - best guess, not exact"


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def gen_of(format_id: str) -> Optional[int]:
    m = re.match(r"gen(\d)", format_id or "")
    return int(m.group(1)) if m else None


def db_log_fetcher(db_path: str) -> Callable[[str], Optional[str]]:
    """Reads one cached replay log from scout.db, read-only (nothing is ever written)."""
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)

    def fetch(replay_id: str) -> Optional[str]:
        row = con.execute("select log_data from replays where id = ?", (replay_id,)).fetchone()
        if not row or not row[0]:
            return None
        try:
            data = json.loads(row[0])
        except ValueError:
            return None
        return data.get("log") if isinstance(data, dict) else data if isinstance(data, str) else None
    return fetch


@dataclass
class SpeciesReport:
    species: str
    gen: int
    games_brought: int = 0
    items: collections.Counter = field(default_factory=collections.Counter)
    abilities: collections.Counter = field(default_factory=collections.Counter)
    moves: collections.Counter = field(default_factory=collections.Counter)
    tera: collections.Counter = field(default_factory=collections.Counter)
    obs: List[dict] = field(default_factory=list)
    speed_items: List[Tuple[dict, str]] = field(default_factory=list)
    bulk: Optional[E.BulkResult] = None
    speed: Optional[E.SpeedResult] = None
    # filled by finish()
    label: str = "insufficient data"
    primary: Optional[E.Cluster] = None
    likely: List[dict] = field(default_factory=list)
    likely_speed: List[dict] = field(default_factory=list)
    kept_def: Optional[float] = None
    kept_spd: Optional[float] = None
    speed_kept: Optional[float] = None

    @property
    def loose(self) -> bool:
        return self.primary is not None and self.bulk is not None and self.primary is self.bulk.loose


@dataclass
class GameTeam:
    replay_id: str
    date: str
    result: str
    url: str
    members: List[dict]            # target_team entries that were brought


@dataclass
class EvReport:
    player: str
    format: str
    gen: Optional[int]
    species: List[SpeciesReport] = field(default_factory=list)
    teams: List[GameTeam] = field(default_factory=list)
    games_total: int = 0
    games_read: int = 0
    games_exact: int = 0
    games_percent: int = 0
    games_no_log: int = 0
    skipped: collections.Counter = field(default_factory=collections.Counter)
    parse_skipped: collections.Counter = field(default_factory=collections.Counter)
    speed_skipped: collections.Counter = field(default_factory=collections.Counter)
    unsupported_gen: bool = False


def _confidence(sr: SpeciesReport) -> str:
    b = sr.bulk
    if b is None or (not b.clusters and b.loose is None):
        return "insufficient data"
    if b.clusters:
        cl = max(b.clusters, key=lambda c: len(c.hits))
        fr = [len(cl.sets[k]) / 192 for k in ("def", "spd") if cl.sets[k] is not None]
        if fr and min(fr) <= 0.6 and len(cl.hits) >= 3:
            return "medium"
        return "low (HP exact, Def/SpD wide)"
    return "loose (percent-only logs)"


def collect(results: dict, fetch_log: Callable[[str], Optional[str]]) -> EvReport:
    fmt = results.get("format") or ""
    gen = gen_of(fmt)
    report = EvReport(player=results.get("target_player") or "?", format=fmt, gen=gen)
    species: Dict[str, SpeciesReport] = {}
    matches = list(results.get("confirmed") or [])
    report.games_total = len(matches)
    if gen not in E.SUPPORTED_GENS or "champions" in fmt.lower():     # Champions has its own stat system
        report.unsupported_gen = True
        return report
    for m in matches:
        team = [e for e in (m.get("target_team") or []) if isinstance(e, dict)]
        brought = [e for e in team if e.get("brought", True)]
        report.teams.append(GameTeam(m.get("replay_id", ""), str(m.get("date", "")), str(m.get("result", "")),
                                     m.get("replay_url") or "", brought))
        for e in brought:
            sp = species.setdefault(ev_log.base_species(e["species"]), SpeciesReport(ev_log.base_species(e["species"]), gen))
            sp.games_brought += 1
            if e.get("item"):
                sp.items[e["item"]] += 1
            if e.get("ability"):
                sp.abilities[e["ability"]] += 1
            for mv in e.get("moves") or []:
                sp.moves[mv] += 1
            if e.get("tera_type"):
                sp.tera[e["tera_type"]] += 1
        rid = m.get("replay_id")
        log = fetch_log(rid) if rid else None
        if not log:
            report.games_no_log += 1
            continue
        g = ev_log.parse_game(log, game_id=rid)
        side = next((s for s, n in g.players.items() if _norm(n) == _norm(m.get("player", ""))), None)
        if side is None:
            report.games_no_log += 1
            continue
        report.games_read += 1
        report.games_exact += bool(g.exact_hp)
        report.games_percent += not g.exact_hp
        report.parse_skipped.update(g.skips)
        for o in g.observations:
            if o["def_side"] == side:
                species.setdefault(ev_log.base_species(o["dfn"]["species"]), SpeciesReport(ev_log.base_species(o["dfn"]["species"]), gen)).obs.append(o)
        for ev in g.speed_events:
            name = ev_log.base_species(ev["snap"][side]["species"])
            species.setdefault(name, SpeciesReport(name, gen)).speed_items.append((ev, side))
    for sp in species.values():
        sp.bulk = E.infer_bulk(sp.obs) if sp.obs else None
        sp.speed = E.infer_speed(sp.speed_items) if sp.speed_items else None
        _finish(sp, report)
    report.species = sorted(species.values(), key=lambda s: (-s.games_brought, s.species))
    return report


def _finish(sp: SpeciesReport, report: EvReport) -> None:
    b = sp.bulk
    if b is not None:
        report.skipped.update(b.skipped)
        if b.clusters:
            sp.primary = max(b.clusters, key=lambda c: len(c.hits))
        elif b.loose is not None:
            sp.primary = b.loose
        if sp.primary is not None:
            sp.likely = E.likely_spreads(sp.primary, top=5)
            sp.kept_def = None if sp.primary.sets["def"] is None else len(sp.primary.sets["def"]) / 192
            sp.kept_spd = None if sp.primary.sets["spd"] is None else len(sp.primary.sets["spd"]) / 192
    sp.label = _confidence(sp)
    s = sp.speed
    if s is not None:
        report.speed_skipped.update(s.skipped)
        if s.possible:
            lo, hi = E._raw_speed_range(sp.gen, sp.species, 100)
            sp.speed_kept = len(s.possible) / max(1, hi - lo + 1)
            sp.likely_speed = E.likely_speed(s, sp.gen, sp.species, 100, top=3)


# ----------------------------------------------------------------------------- standard spreads (placeholders)
def standard_spread(gen: int, species: str) -> Tuple[Dict[str, int], str, str]:
    """A typical competitive spread for the species' stat shape: (EVs, nature, short description). A GUESS."""
    hp, atk, de, spa, sd, spe = E.species_info(gen, species)[0]
    off_phys = atk >= spa
    off = max(atk, spa)
    if off >= 100 or (off >= 85 and spe >= 90):
        fast = spe >= 80
        if off_phys:
            return {"atk": 252, "spe": 252, "hp": 4}, "Jolly" if fast else "Adamant", "offensive physical"
        return {"spa": 252, "spe": 252, "hp": 4}, "Timid" if fast else "Modest", "offensive special"
    if de >= sd:
        return {"hp": 252, "def": 252, "spd": 4}, "Bold", "physically bulky"
    return {"hp": 252, "spd": 252, "def": 4}, "Calm", "specially bulky"


def pick_nature(def_mult: float, spd_mult: float, spe_mult: Optional[float], role_phys: bool) -> str:
    names = E.natures_for(def_mult, spd_mult)
    if spe_mult is not None:
        names = [n for n in names if E.nature_mult(n, "spe") == spe_mult] or names
    if not names:
        return "Hardy"

    def key(n: str) -> Tuple[int, str]:
        plus, minus = E.nature_effect(n)
        bad = 0
        if plus == minus:
            bad = 1                                    # neutral natures last
        elif minus == ("spa" if role_phys else "atk"):
            bad = -1                                   # cutting the unused offence is the common choice
        return (bad, n)
    return sorted(names, key=key)[0]


def _ev_line(evs: Dict[str, int]) -> str:
    order = (("hp", "HP"), ("atk", "Atk"), ("def", "Def"), ("spa", "SpA"), ("spd", "SpD"), ("spe", "Spe"))
    parts = [f"{evs[k]} {label}" for k, label in order if evs.get(k)]
    return "EVs: " + " / ".join(parts) if parts else "EVs: 0 HP"


def set_paste(sr: SpeciesReport, *, game: Optional[dict] = None) -> str:
    """One Showdown-importable set. `game` (a target_team entry) overrides item/ability/moves with what that game showed."""
    gen = sr.gen
    info = game or {}
    item = info.get("item") or (sr.items.most_common(1)[0][0] if sr.items else None)
    abilities = E.species_abilities(gen, sr.species)
    ability = info.get("ability") or (sr.abilities.most_common(1)[0][0] if sr.abilities else None)
    ability_note = ""
    if not ability and len(set(abilities)) == 1:
        ability, ability_note = abilities[0], "only one possible"
    moves = list(info.get("moves") or [])
    if not game or not moves:
        moves = [m for m, _ in sr.moves.most_common(4)]
    moves = moves[:4]
    tera = info.get("tera_type") or (sr.tera.most_common(1)[0][0] if sr.tera else None)

    lines = [f"// {INFERRED_HEADER}"]
    lines.append(f"{sr.species} @ {item}" if item else sr.species)
    if not item:
        lines.append("// Item: ? (not revealed)")
    lines.append(f"Ability: {ability}" + (f"  // {ability_note}" if ability_note else "") if ability else "// Ability: ? (not revealed)")
    if tera:
        lines.append(f"Tera Type: {tera}")
    base = E.species_info(gen, sr.species)[0]
    phys = base[1] >= base[3]
    guess = sr.label in ("insufficient data", "loose (percent-only logs)") or not sr.likely
    if guess:
        evs, nature, kind = standard_spread(gen, sr.species)
        lines.append(f"// EVs/nature below are a standard {kind} spread: (guess), "
                     f"{'percent-only logs only' if sr.label.startswith('loose') else 'not enough usable hits'}")
    else:
        top = sr.likely[0]
        evs = {"hp": top["hp_ev"], "def": top["def_ev"], "spd": top["spd_ev"]}
        spe_mult = None
        if sr.likely_speed and sr.speed_kept is not None and sr.speed_kept < 0.9:
            ls = sr.likely_speed[0]
            evs["spe"] = ls["spe_ev"]
            spe_mult = ls["spe_mult"]
        nature = pick_nature(top["def_mult"], top["spd_mult"], spe_mult, phys)
        lines.append("// EVs are the best-ranked inferred HP/Def/SpD" + (" and Spe" if "spe" in evs else "")
                     + " (offence is not inferred); the real spread may differ a lot")
    lines.append(_ev_line(evs))
    lines.append(f"{nature} Nature")
    lines.append("// IVs: 31 assumed")
    for mv in moves:
        lines.append(f"- {mv}")
    if len(moves) < 4:
        lines.append(f"// {4 - len(moves)} move slot(s) not revealed")
    return "\n".join(lines)


def team_paste(report: EvReport, members: List[dict], title: str) -> str:
    by = {s.species: s for s in report.species}
    blocks = [f"// {title}", f"// {INFERRED_HEADER}"]
    for e in members:
        sr = by.get(ev_log.base_species(e["species"]))
        if sr is None:
            continue
        blocks.append(set_paste(sr, game=e))
    return "\n\n".join(blocks)


def most_used_team(report: EvReport) -> Tuple[List[str], collections.Counter, bool]:
    """(species, counts, exact_team): the most frequent full team if one repeats, else the most-used core."""
    counts: collections.Counter = collections.Counter()
    teams: collections.Counter = collections.Counter()
    for t in report.teams:
        names = tuple(sorted(ev_log.base_species(e["species"]) for e in t.members))
        if len(names) == 6:
            teams[names] += 1
        counts.update(names)
    if teams:
        best, n = teams.most_common(1)[0]
        if n >= 2:
            return list(best), counts, True
    return [s for s, _ in counts.most_common(6)], counts, False


def render_text(report: EvReport) -> str:
    """The whole paste file: header, most-used team with counts, every set, then every game's team."""
    out = [f"// {INFERRED_HEADER}", f"// Player: {report.player}   Format: {report.format}",
           f"// {report.games_read} of {report.games_total} games read from the cache "
           f"({report.games_exact} with exact HP, {report.games_percent} percent-only). Everything below is INFERENCE.",
           "// EVs = best-ranked inferred HP/Def/SpD (and Spe when move order narrowed it); offence is not inferred;",
           "// loose / insufficient-data Pokemon get a standard spread marked (guess).", ""]
    names, counts, exact = most_used_team(report)
    by = {s.species: s for s in report.species}
    out.append(f"=== [{report.format}] Most used {'team' if exact else 'core (no team repeated)'} ===")
    out.append("// usage: " + ", ".join(f"{n} {counts[n]}x" for n in names))
    for n in names:
        if n in by:
            out.append("")
            out.append(set_paste(by[n]))
    out.append("")
    out.append("// ----- every Pokemon seen -----")
    for s in report.species:
        out.append("")
        out.append(f"// {s.species}: brought in {s.games_brought} game(s); confidence: {s.label}")
        out.append(set_paste(s))
    out.append("")
    out.append("// ----- team per game -----")
    for t in report.teams:
        out.append("")
        out.append(f"=== [{report.format}] {t.date} {t.result} {t.replay_id} ===")
        for e in t.members:
            sr = by.get(ev_log.base_species(e["species"]))
            if sr is not None:
                out.append("")
                out.append(set_paste(sr, game=e))
    return "\n".join(out) + "\n"
