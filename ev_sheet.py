"""The "EV Inference" and "Paste" worksheets. Everything on them is INFERENCE; the sheets say so, loudly."""
from __future__ import annotations

from typing import Any, Dict, List

from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

import ev_infer as E
import ev_report as R

SHEET_EV = "EV Inference"
SHEET_PASTE = "Paste"
_BOLD = Font(bold=True)
_WARN = PatternFill("solid", fgColor="FFF2CC")
_HEAD = PatternFill("solid", fgColor="D9E1F2")
_LOOSE = PatternFill("solid", fgColor="FCE4D6")
_WRAP = Alignment(wrap_text=True, vertical="top")


def _ev_ranges(pairs) -> str:
    """{(EV, multiplier)} -> '+ nature: 0-252 | neutral: 0-252 | - nature: ...' in plain words."""
    if pairs is None:
        return "no hits of this kind (nothing known)"
    names = {1.1: "boosting nature", 1.0: "neutral nature", 0.9: "hindering nature"}
    out = []
    for m in (1.1, 1.0, 0.9):
        evs = sorted(ev for ev, mm in pairs if mm == m)
        if not evs:
            continue
        out.append(f"{names[m]}: EV {evs[0]}" + (f"-{evs[-1]}" if evs[-1] != evs[0] else "") + (f" ({len(evs)} values)" if len(evs) < (evs[-1] - evs[0]) // 4 + 1 else ""))
    return "; ".join(out) if out else "none fit (assumption broken)"


def _title(ws, row: int, text: str, cols: int = 8, fill=_WARN) -> int:
    ws.cell(row=row, column=1, value=text).font = Font(bold=True, size=12)
    for c in range(1, cols + 1):
        ws.cell(row=row, column=c).fill = fill
    return row + 1


def _header(ws, row: int, labels: List[str]) -> int:
    for i, label in enumerate(labels, 1):
        c = ws.cell(row=row, column=i, value=label)
        c.font, c.fill, c.alignment = _BOLD, _HEAD, _WRAP
    return row + 1


def _speed_text(sr) -> str:
    s = sr.speed
    if s is None:
        return "no usable turn order"
    if not s.possible:
        return f"unknown ({s.used} turns read, none informative)" if s.used else "unknown (turns skipped, see bottom)"
    lo, hi = E._raw_speed_range(sr.gen, sr.species, 100)
    kept = f"{round(100 * (sr.speed_kept or 1))}% of the possible range"
    return f"Speed stat {s.lo}-{s.hi} (range for this species {lo}-{hi}; {kept}; {s.informative} informative turn(s))"


def build_ev_sheet(ws, report: R.EvReport) -> None:
    ws.sheet_view.showGridLines = False
    r = _title(ws, 1, "EV INFERENCE - this is INFERENCE from replay logs, NOT FACT. Natures and EVs are never shown in a replay.", 9)
    ws.cell(row=r, column=1, value=f"Player: {report.player}    Format: {report.format}    "
            f"Games read from the cache: {report.games_read} of {report.games_total} "
            f"({report.games_exact} with exact HP, {report.games_percent} percent-only, {report.games_no_log} without a usable log)")
    r += 1
    for text in (
        "POSSIBLE = every value consistent with the hits seen, over every attacker spread, item and ability the log leaves open. It is built never to exclude the truth, so it is usually very wide.",
        "LIKELY = a ranking inside the possible set (how well each candidate explains the hits under common attacker spreads). A ranking, not a claim; the best guess is typically 7-10% off in the real stat.",
        "HP is exact when the log shows exact HP. Attack / Sp. Atk are NOT inferred. IVs are assumed 31 (Speed also tried at 0). Percent-only logs give LOOSE ranges only.",
        "Skipped on purpose (shown at the bottom, never guessed): multi-hit and variable-power moves, KOs, abilities / items the calculator does not model, Tera turns, Dynamax, unsupported generations."):
        c = ws.cell(row=r, column=1, value=text)
        c.alignment = _WRAP
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=9)
        ws.row_dimensions[r].height = 30
        r += 1
    if report.unsupported_gen:
        r += 1
        ws.cell(row=r, column=1, value=f"Format {report.format} is not supported by the calculator (gens 6-9 only, not Pokemon Champions): no inference was attempted.").font = _BOLD
        return
    r += 1
    for sr in report.species:
        r = _title(ws, r, f"{sr.species}   |   brought in {sr.games_brought} game(s)   |   confidence: {sr.label}", 9, _HEAD)
        b = sr.bulk
        exact = [c for c in (b.clusters if b else [])]
        if exact:
            cl = max(exact, key=lambda c: len(c.hits))
            ws.cell(row=r, column=1, value="POSSIBLE (exact-HP logs)").font = _BOLD
            hp = "unknown" if cl.hp_evs is None else ", ".join(str(x) for x in sorted(cl.hp_evs))
            ws.cell(row=r, column=2, value=f"HP EV (exact from max HP): {hp}.   Def: {_ev_ranges(cl.sets['def'])}.   SpD: {_ev_ranges(cl.sets['spd'])}.")
            ws.cell(row=r, column=2).alignment = _WRAP
            ws.merge_cells(start_row=r, start_column=2, end_row=r, end_column=9)
            ws.row_dimensions[r].height = 32
            r += 1
            if len(exact) > 1:
                ws.cell(row=r, column=1, value=f"{len(exact)} sets seen: the hits contradict a single spread (different sets across games?). Showing the one with most hits.")
                r += 1
        if b is not None and b.loose is not None:
            lo = b.loose
            ws.cell(row=r, column=1, value="LOOSE (percent-only logs)").font = _BOLD
            ws.cell(row=r, column=2, value=f"HP unknown.   Def: {_ev_ranges(lo.sets['def'])}.   SpD: {_ev_ranges(lo.sets['spd'])}.   "
                    f"({b.loose_used} percent-only hit(s); wide by nature.)")
            ws.cell(row=r, column=2).alignment = _WRAP
            ws.merge_cells(start_row=r, start_column=2, end_row=r, end_column=9)
            for c in range(1, 10):
                ws.cell(row=r, column=c).fill = _LOOSE
            ws.row_dimensions[r].height = 32
            r += 1
        ws.cell(row=r, column=1, value="SPEED").font = _BOLD
        ws.cell(row=r, column=2, value=_speed_text(sr))
        r += 1
        if sr.likely:
            r = _header(ws, r, ["LIKELY rank", "HP EV", "Def EV", "SpD EV", "Nature(s)", "Speed (likely)", "Score", "Hits Def/SpD", "Source"])
            for i, x in enumerate(sr.likely[:5], 1):
                ls = sr.likely_speed[0] if (sr.likely_speed and sr.speed_kept is not None and sr.speed_kept < 0.9) else None
                row = [i, x["hp_ev"] if not sr.loose else "?", x["def_ev"], x["spd_ev"], ", ".join(x["natures"][:4]),
                       f"{ls['spe_ev']} EV x{ls['spe_mult']} IV{ls['iv']}" if ls else "not narrowed",
                       x["score"], f"{x['hits_def']}/{x['hits_spd']}", "loose (percent-only)" if sr.loose else "exact HP"]
                for c, v in enumerate(row, 1):
                    cell = ws.cell(row=r, column=c, value=v)
                    if sr.loose:
                        cell.fill = _LOOSE
                r += 1
        else:
            ws.cell(row=r, column=1, value="insufficient data: no usable hit, so no spread is suggested (the Paste sheet shows a standard spread marked guess).")
            r += 1
        hits = [h for c in exact for h in c.hits] + (list(b.loose.hits) if b is not None and b.loose is not None else [])
        if hits:
            r = _header(ws, r, ["Evidence: game", "Turn", "Move", "Attacker", "Damage", "Target HP before", "Stat", "Grid kept", "Log"])
            for h in hits[:40]:
                o = h.obs
                dmg = f"{o['dmg']} HP" if o.get("exact", True) else f"~{o['hp_before'] - o['hp_after']}%"
                row = [o.get("game") or "", o["turn"], o["move"] + (" (crit)" if o["crit"] else ""), o["att"]["species"], dmg,
                       f"{o['hp_before']}/{o['maxhp']}" if o.get("exact", True) else f"{o['hp_before']}%",
                       "Def" if h.stat == "def" else "SpD", f"{round(100 * len(h.feasible) / 192)}%", "exact" if o.get("exact", True) else "percent-only"]
                for c, v in enumerate(row, 1):
                    ws.cell(row=r, column=c, value=v)
                r += 1
            if len(hits) > 40:
                ws.cell(row=r, column=1, value=f"... and {len(hits) - 40} more hit(s) not listed")
                r += 1
        r += 1
    r = _title(ws, r, "SKIPPED / NOT CALCULATED (counts of hits or turns; nothing here was guessed)", 9)
    for label, counter in (("Hits dropped while reading the logs (both sides)", report.parse_skipped),
                           ("Hits on the target not usable by the calculator", report.skipped),
                           ("Turns not usable for speed", report.speed_skipped)):
        ws.cell(row=r, column=1, value=label).font = _BOLD
        r += 1
        for reason, n in counter.most_common(25):
            ws.cell(row=r, column=1, value=reason)
            ws.cell(row=r, column=7, value=n)
            r += 1
        r += 1
    for i, w in enumerate((26, 9, 24, 18, 22, 22, 12, 14, 18), 1):
        ws.column_dimensions[get_column_letter(i)].width = w


def build_paste_sheet(ws, report: R.EvReport) -> None:
    ws.sheet_view.showGridLines = False
    ws.column_dimensions["A"].width = 34
    ws.column_dimensions["B"].width = 100
    ws.cell(row=1, column=1, value=f"PASTE - {R.INFERRED_HEADER}").font = Font(bold=True, size=13)
    ws.cell(row=2, column=1, value="Each cell in column B is one block you can copy into the Showdown teambuilder (Import). "
            "EVs/nature are inferred or marked (guess); item, ability and moves are only what the logs revealed.")
    ws.cell(row=2, column=1).alignment = _WRAP
    ws.merge_cells("A2:B2")
    ws.row_dimensions[2].height = 32
    r = 4

    def put(label: str, text: str):
        nonlocal r
        a = ws.cell(row=r, column=1, value=label)
        a.font, a.alignment = _BOLD, _WRAP
        b = ws.cell(row=r, column=2, value=text[:32000])
        b.alignment = _WRAP
        ws.row_dimensions[r].height = min(409, max(30, 15 * (text.count("\n") + 1)))
        r += 1

    if report.unsupported_gen:
        put("Not supported", f"Format {report.format} is not supported (gens 6-9 only, not Pokemon Champions).")
        return
    names, counts, exact = R.most_used_team(report)
    by = {s.species: s for s in report.species}
    team_text = "\n\n".join([f"// {R.INFERRED_HEADER}", "// usage: " + ", ".join(f"{n} {counts[n]}x" for n in names)]
                            + [R.set_paste(by[n]) for n in names if n in by])
    put(f"Most used {'team' if exact else 'core (no team repeated)'}", team_text)
    for s in report.species:
        put(f"{s.species} ({s.games_brought} game(s), {s.label})", R.set_paste(s))
    for t in report.teams:
        put(f"Game {t.date} {t.result} {t.replay_id}", R.team_paste(report, t.members, f"{t.date} {t.result} {t.replay_id} {t.url}"))


def add_ev_sheets(wb, report: R.EvReport) -> None:
    """Called by excel_writer.build_workbook when results['ev_infer'] is set."""
    ws = wb.create_sheet(title=SHEET_EV)
    build_ev_sheet(ws, report)
    wp = wb.create_sheet(title=SHEET_PASTE)
    build_paste_sheet(wp, report)
