"""--ev-infer: after a scout finishes, add the "EV Inference" and "Paste" sheets and write the paste text file.

Reads cached replay logs from scout.db READ-ONLY; writes only a new workbook and a text file under output/.
Nothing is cached in scout.db, no network is used.
"""
from __future__ import annotations

import json
import os
import sys
from typing import Any, Callable, Dict, Optional

import ev_report
import team_finder


def run_ev_infer(results: Dict[str, Any], db_path: str, out_dir: str, *,
                 build_workbook: Optional[Callable[..., str]] = None,
                 fetch_log: Optional[Callable[[str], Optional[str]]] = None) -> Dict[str, str]:
    """Returns {"workbook": path, "paste": path}. The workbook is a fresh copy of the report plus the two sheets."""
    if build_workbook is None:
        from excel_writer import build_workbook as bw
        build_workbook = bw
    report = ev_report.collect(results, fetch_log or ev_report.db_log_fetcher(db_path))
    os.makedirs(out_dir, exist_ok=True)
    workbook = build_workbook(team_finder.attach(dict(results, ev_infer=report), db_path), out_dir=out_dir)
    paste = os.path.join(out_dir, f"{report.player}_{report.format}_paste.txt")
    with open(paste, "w", encoding="utf-8") as fh:
        fh.write(ev_report.render_text(report))
    return {"workbook": workbook, "paste": paste, "games_read": str(report.games_read), "species": str(len(report.species))}


if __name__ == "__main__":      # python ev_cli.py results.json scout.db OUT_DIR   (smoke test from the cache)
    res = json.load(open(sys.argv[1], encoding="utf-8"))
    print(run_ev_infer(res, sys.argv[2], sys.argv[3]))
