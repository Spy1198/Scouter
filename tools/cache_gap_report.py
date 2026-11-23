"""Read-only: how many forum threads hit the page cap, how many middle pages are uncached, and how many games that may hide.

Usage: .venv/bin/python tools/cache_gap_report.py DB_COPY [format ...]      (use a COPY or a backup, never the live scout.db)
Opens the database read-only. No network.
"""
import collections
import json
import os
import re
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from crawler import extract_thread_pagination  # noqa: E402

PAGE_CAP = 5            # crawler.py: pages per thread (page 1 + 4 more)
PAGE_RE = re.compile(r"/page-(\d+)")


def main() -> int:
    db = sys.argv[1]
    formats = sys.argv[2:] or ["gen6ou", "gen7ou", "gen8ou"]
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    cached_urls = {u for (u,) in con.execute("select url from cached_pages")}
    by_prefix = collections.defaultdict(set)
    for u in cached_urls:
        m = re.match(r"(.*?)/page-(\d+)/?$", u)
        if m:
            by_prefix[m.group(1).rstrip("/")].add(int(m.group(2)))
    threads = {tid: (title, url) for tid, title, url in con.execute("select thread_id, title, url from threads")}
    per_thread_fmt = collections.defaultdict(lambda: collections.Counter())      # thread -> format -> replay links seen
    for tid, links in con.execute("select thread_id, replay_links from posts where replay_links != '[]' and replay_links is not null"):
        try:
            for url in json.loads(links):
                m = re.search(r"-(gen\d[a-z0-9]+)-", url) or re.search(r"/(gen\d[a-z0-9]+)-", url)
                if m:
                    per_thread_fmt[tid][m.group(1)] += 1
        except ValueError:
            pass
    pages_per_thread = {}
    for tid, (title, url) in threads.items():
        base = url.rstrip("/")
        have = {1} if url in cached_urls or base + "/" in cached_urls else set()
        have |= by_prefix.get(base, set())
        total = None
        row = con.execute("select content from cached_pages where url = ? or url = ?", (url, base + "/")).fetchone()
        if row and row[0]:
            nums = [int(m.group(1)) for u in extract_thread_pagination(row[0], base_url="https://www.smogon.com") for m in [PAGE_RE.search(u)] if m]
            total = max(nums) if nums else 1
        pages_per_thread[tid] = (total, have)
    for fmt in formats:
        tids = [t for t, c in per_thread_fmt.items() if c.get(fmt) and t in pages_per_thread]
        n_links = sum(per_thread_fmt[t][fmt] for t in tids)
        known = [t for t in tids if pages_per_thread[t][0]]
        capped = [t for t in known if pages_per_thread[t][0] > PAGE_CAP]
        gaps, missing_pages_total, est = [], 0, 0.0
        for t in known:
            total, have = pages_per_thread[t]
            missing = [p for p in range(1, total + 1) if p not in have]
            if missing:
                gaps.append(t)
                missing_pages_total += len(missing)
                per_page = per_thread_fmt[t][fmt] / max(1, len(have))
                est += per_page * len(missing)
        print(f"{fmt}: {len(tids)} threads have {fmt} replay links ({n_links} links seen)")
        print(f"   page count known for {len(known)} of them; hit the {PAGE_CAP}-page cap (more pages than the cap): {len(capped)}")
        print(f"   with at least one uncached page: {len(gaps)}; uncached pages in total: {missing_pages_total}")
        print(f"   rough estimate of {fmt} replay links on those uncached pages: about {round(est)} "
              f"(= links per cached page of that thread x missing pages; an estimate, not a count)")
        worst = sorted(gaps, key=lambda t: -(pages_per_thread[t][0] or 0))[:5]
        for t in worst:
            total, have = pages_per_thread[t]
            print(f"      e.g. {threads[t][0][:60]!r}: {total} pages, cached {sorted(have)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
