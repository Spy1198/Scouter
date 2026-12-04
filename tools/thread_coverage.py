#!/usr/bin/env python3
"""Read-only coverage check for tournament threads (opens scout.db with mode=ro, never fetches).

Per thread: cached pages vs total pages (from the cached page navigation), replay links, pairings naming PLAYER.
Then every PLAYER pairing line without a linked replay, the cached replays of PLAYER in the date window that no
forum post links, matched to those pairings by opponent name (exact, else a Showdown name that contains the
pairing name as whole words, e.g. "SIB" -> "Seni SIB"), and optional --expect replay ids (in cache or not).

  python tools/thread_coverage.py --player SorRel --format gen8ou --since 2026-10-20 --until 2026-12-04 \
      --threads "OUPL X - (Week \\d|Replays and Usage Stats)" "SS World Cup I - (Pools|Quarter Finals)" \
      --expect smogtours-gen8ou-992229
"""
import argparse
import datetime
import json
import os
import re
import sqlite3
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from bs4 import BeautifulSoup  # noqa: E402

from matcher import extract_pairings_from_text, opponent_name_variants, to_id  # noqa: E402
from thread_filter import replay_key  # noqa: E402

PAGE_CAP = 5


def total_pages(html):
    soup = BeautifulSoup(html, "html.parser")
    nums = [int(a.get_text(strip=True)) for a in soup.select(".pageNav a, .pageNav-main a, .pageNav-page a")
            if a.get_text(strip=True).isdigit()]
    return max(nums) if nums else 1


def ts(day, end=False):
    d = datetime.datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=datetime.timezone.utc)
    return int(d.timestamp()) + (86400 if end else 0)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default="scout.db")
    ap.add_argument("--player", required=True)
    ap.add_argument("--format", default="gen8ou")
    ap.add_argument("--since", default="2026-01-01")
    ap.add_argument("--until", default="2099-01-01")
    ap.add_argument("--threads", nargs="+", required=True, help="regexes on thread titles (case-insensitive)")
    ap.add_argument("--expect", nargs="*", default=[], help="replay ids that should be found")
    a = ap.parse_args(argv)

    con = sqlite3.connect(f"file:{os.path.abspath(a.db)}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    pats = [re.compile(p, re.I) for p in a.threads]
    me = to_id(a.player)
    threads = {r["thread_id"]: (r["title"], r["url"]) for r in con.execute("select thread_id,title,url from threads")
               if any(p.search(r["title"] or "") for p in pats)}
    print(f"{'thread':58} pages(cached/total)  uncached      cap{PAGE_CAP}  links  {a.player}-pairings")
    pair_rows, linked_ids = [], set()
    for tid, (title, url) in sorted(threads.items(), key=lambda kv: kv[1][0]):
        base = url.rstrip("/")
        pages, tp, newest = set(), 1, ""
        for r in con.execute("select url, content, status_code, fetched_at from cached_pages where url=? or url like ?",
                             (url, base + "/page-%")):
            if r["content"] and r["status_code"] == 200:
                m = re.search(r"/page-(\d+)$", r["url"].rstrip("/"))
                pages.add(int(m.group(1)) if m else 1)
                tp = max(tp, total_pages(r["content"]))
                newest = max(newest, r["fetched_at"] or "")
        posts = con.execute("select post_id,text_raw,replay_links from posts where thread_id=? order by date", (tid,)).fetchall()
        links = [replay_key(l) for p in posts for l in json.loads(p["replay_links"] or "[]")]
        linked_ids.update(links)
        n = 0
        for p in posts:
            for p1, p2, raw in extract_pairings_from_text(p["text_raw"] or ""):
                s1, s2 = {to_id(x) for x in p1}, {to_id(x) for x in p2}
                if me in s1 or me in s2:
                    n += 1
                    pair_rows.append((title, p["post_id"], sorted(s2 if me in s1 else s1), raw.strip()[:60]))
        missing = [i for i in range(1, tp + 1) if i not in pages]
        flag = "CAP CUT" if tp > PAGE_CAP else "ok"
        print(f"{title[:50]:50} {tid:>8}  {len(pages)}/{tp:<3} {str(missing):14} {flag:8} {len(links):5}  {n}  cached up to {newest[:10]}")
        if missing:
            print(f"    -> {len(missing)} page(s) never cached: posts there are invisible to a cache-only run")

    lo, hi = ts(a.since), ts(a.until, True)
    reps = [r for r in con.execute(
        "select id,uploadtime,players,winner from replays where uploadtime between ? and ? and format like ? "
        "and lower(players) like ? order by uploadtime", (lo, hi, a.format + "%", "%" + a.player.lower() + "%"))]
    unlinked = [r for r in reps if replay_key(r["id"]) not in linked_ids]
    print("\n(total pages come from the cached page navigation: a thread cached before it grew shows too few pages;"
          " compare 'cached up to' with the date of the newest posts)")
    print(f"\n{a.player} cached {a.format} replays in window: {len(reps)}; linked from a checked thread: "
          f"{len(reps) - len(unlinked)}; not linked: {len(unlinked)}")
    used = set()
    print(f"\nPairing lines naming {a.player}, one row per (thread, opponent):")
    seen = set()
    for title, pid, opps, raw in pair_rows:
        key = (title, tuple(opps))
        if key in seen:
            continue
        seen.add(key)
        found = []
        for r in reps:
            others = [x for x in json.loads(r["players"]) if to_id(x) != me]
            for x in others:
                if to_id(x) in opps or set(opponent_name_variants(x)) & set(opps):
                    found.append((r["id"], x, replay_key(r["id"]) in linked_ids))
        used.update(f[0] for f in found)
        state = ("replay " + ", ".join(f"{i} ({n}{', linked' if l else ', NOT linked'})" for i, n, l in found)) if found \
            else "NO cached replay"
        print(f"  {title[:46]:46} vs {','.join(opps):14} post {pid:16} {state}")
    print("\nUnlinked replays matching no pairing line:")
    for r in unlinked:
        if r["id"] not in used:
            print(f"  {r['id']}  {r['players']}")
    for rid in a.expect:
        key = replay_key(rid)
        in_db = con.execute("select players,format from replays where id=?", (rid,)).fetchone()
        in_post = con.execute("select post_id,thread_id from posts where replay_links like ?", (f"%{key}%",)).fetchall()
        print(f"\nexpected {rid}: replays table: {tuple(in_db) if in_db else 'ABSENT'}; "
              f"linked from posts: {[tuple(p) for p in in_post] or 'NONE'}")
        if not in_db and not in_post:
            print("  -> not in the cache: the page that posts it was never fetched; a live (non cache-only) run is needed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
