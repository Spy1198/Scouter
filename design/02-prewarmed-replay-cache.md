# Design: pre-warmed replay cache

Status: design only, no code.

## Goal
Make a scout of a player who has not been scouted before (a "cold" player) fast, by having the replay-log cache already filled for the formats and periods people ask about.
Today a cold run does the forum crawl (about 2.7 s per page) and fetches missing replay logs (about 1.6 s each); the 15-minute bot default can time out (see the bot-timeout branch) and big players need hours.

## What is worth warming (and what is not)
- Replay **logs** (Showdown): the `replays` table, now 4,410 logs (82 MB). A scout needs the logs of the player's games only; there is no way to know who will be scouted, but tournament replays are shared: every replay linked in a Smogon tour thread is likely to be wanted by someone.
- Forum **pages**: 13,976 thread pages (2.4 GB, see the scout.db health note). The pages of *active tournaments* change; finished tournaments never do. Finished threads are the safe thing to warm.
- Showdown **ladder** search results per player: unpredictable, not worth warming.
So: warm tournament thread pages (finished threads) and the replay logs they link, for the formats in use (gen6ou, gen7ou, gen8ou, gen9ou first).

## Data needed
- The list of tournament threads per subforum (from the cached subforum listings, `subforums.json`, `threads` table with `last_post_date`).
- Which threads are not yet fully cached: the cache-gap tool (`tools/cache_gap_report.py`) already counts uncached pages; the same query lists them.
- Which replay ids are linked in cached posts but have no log: `posts.replay_links` minus `replays.id` (a single SQL query).
- A budget and a clock: requests per night, quiet hours, and the Warp/block state.

## Steps
1. A planner (read-only, offline): from the database, produce the work list: (a) uncached pages of finished threads, ordered by number of replay links on neighbouring pages; (b) linked replays without a cached log, ordered by format priority. Output a plan file with counts and an estimated duration (no network).
2. A runner that executes a plan slice through the existing crawler/fetcher with the adaptive limiter on, a hard request budget per run (for example 400 pages + 300 logs), and stop-on-block (3 blocks in a row stops it; same rule as scout-batch).
3. A scheduler outside the code: a systemd timer or cron entry that runs the runner at night, only when Warp is connected, never while the bot has a job (check the stop file / a lock file next to `scout.db`; the bot and a warm run must not write the database together).
4. Reporting: one line per run in a log, plus a weekly counter "games now cached / still missing" per format.
5. Safety: run on a *copy-on-write* basis only after a backup; the existing `db_backup` check (5 GB free) applies; never warm while `scout.db` is being scouted.

## Risks
- **Smogon load and blocking** is the main one: more traffic from the same IP raises the chance of 403/429 and proof-of-work gates, which then also hit real scouts. Keep the budget small, the limiter on, and nights only.
- Database growth: pages are about 173 KB each; 5,000 more pages is another 0.9 GB unless the stored HTML is compressed first (health note, fix 2 compresses it about 7x). Do compression before warming at scale.
- Concurrency: SQLite with a bot and a warm job writing at once; use a lock file, or run warming only when the bot is stopped.
- Staleness: pages of unfinished threads go stale; only warm finished threads, and re-check `last_post_date`.
- Rules/etiquette: crawling more of the forum than people ask for needs a conscious decision (the robots.txt fixture exists in `fixtures/`; check it before widening).

## Effort
Planner (offline, tested with a fake database) 1 day; runner with budget/stop rules 1.5 days; lock file + scheduler script + docs 1 day; tests 1 day. About 4-5 days. Page compression first (1.5 days, separate) is strongly advised.
Expected gain: the 3.5% of games hidden by the page cap (cache-gap note) is a different problem (middle pages of long threads); warming helps cold-player speed, not that gap.
