#!/usr/bin/env python3
"""Read-only audit: every alt name stored in player_alts under 2+ primaries, each primary's own evidence, the verdict.

    python tools/alt_ownership_audit.py [--db scout.db]

Opens the database read-only (nothing is written, nothing is fetched)."""

import argparse
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from alt_ownership import shared_alt_audit  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", default="scout.db")
    args = ap.parse_args(argv)
    conn = sqlite3.connect(f"file:{os.path.abspath(args.db)}?mode=ro", uri=True)
    try:
        rows = shared_alt_audit(conn)
    finally:
        conn.close()
    print(f"{len(rows)} alt name(s) stored under 2+ primaries")
    for r in rows:
        print(f"\n{r['name']}  ->  {r['verdict']}")
        for p in r["primaries"]:
            ev = r["evidence"][p]
            print(f"  {p}: " + (", ".join(f"{k}={v}" for k, v in ev.items()) if ev else "no own evidence"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
