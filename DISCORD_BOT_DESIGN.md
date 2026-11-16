# Discord Bot `/scout` — Design (revised 6; bot built 16 Nov, see the final section for settled decisions and live results)

## Context

The Scouter CLI (`scout.py`) produces a 9-sheet Excel workbook for a given player. The goal is a Discord bot with a `/scout <player>` slash command that (a) posts the xlsx as an attachment with a text summary, and (b) lets the user pick sheets to view as PNG images via a dropdown. This document began as design only. The bot is now built (16 Nov); where the build differs from the design, the final section ("Addendum: decisions settled 16 Nov 2026 and live results") wins.

---

## Real Sheet Names

Defined at `excel_writer.py:1142-1152`, passed verbatim to `wb.create_sheet()` at line 1172:

| # | Sheet name |
|---|---|
| 1 | `Player Resume` |
| 2 | `Replay Summary` |
| 3 | `Replay Links` |
| 4 | `Teams Used` |
| 5 | `Teams Details` |
| 6 | `Opponent Teams Details` |
| 7 | `Player Usage Stats` |
| 8 | `Opponent Usage Stats` |
| 9 | `Unconfirmed` |

---

## 1. Slash Command Shape

```
/scout player:<str>  [format:<str>=gen9ou]  [tour:<str>]  [since:<str>=last 12 months]  [format_filter:<bool>=off]
```

- `player` — required. `scout.py:41-44`.
- `format` — optional, default `gen9ou`. `scout.py:46-50`.
- `tour` — optional. Maps to `--subforums`. See §6.
- `since` — optional, default: the last 12 months, worked out as today's date minus 12 months each time the command runs (decided 15 Nov). Maps to `--since`. `scout.py:65-69`.
- `format_filter` — optional boolean, default off (i.e. `--no-format-filter` is passed by default). See §5.

**Allow-list**: Only approved Discord user IDs (or a configured role ID) may invoke `/scout`. Checked at the top of the command handler before `defer()`. Unapproved users receive an ephemeral "Not authorised." response. Store the allow-list in a config file or env var.

**Input sanitisation**: Strip `player` and reject strings containing `;|&&><` or backtick. Use `subprocess.run([...])` list form — never `shell=True`.

---

## 2. How the Bot Calls Scout

**Method: CLI subprocess with `--output` JSON.**

Calling `main()` directly is unsafe because argparse reads `sys.argv` (`scout.py:35`), `logging.basicConfig()` is called unconditionally (`scout.py:320`), and in-process DB connections can collide with the subprocess writer.

**Command the bot invokes** (cwd = Scouter project dir):

```
.venv/bin/python scout.py \
  --player <player> \
  --format <format> \
  --subforums <ids> \
  --crawl-approved \
  --no-format-filter \
  --since <since> \
  --max-requests <400|50> \
  --max-replay-fetches <200|25> \
  --yes \
  --truncate-to-cap \
  --excel \
  --output /tmp/scout_<jobid>.json \
  --db scout.db
```

**Python-side note (not CLI flags):** the bot starts this command in list form with `cwd` = the Scouter directory, `stdin=subprocess.DEVNULL`, and both stdout and stderr captured. `stdin=subprocess.DEVNULL` is an argument of the Python `subprocess` call, not a scout.py option (see the paragraph below).

**`--truncate-to-cap` (added 16 Nov, off by default in scout.py, always passed by the bot on both tiers).** When more replay logs are missing than `--max-replay-fetches`, scout fetches up to the cap instead of skipping all fetches. It changes the cap behaviour described in §7 below.

**`--subforums` is always included.** When omitted, `selected_subforum_urls = []` and the crawl is silently skipped (`pipeline.py:285`: `if subforums and crawl_approved:`).

**`--crawl-approved`**: the `input()` at `scout.py:545` is guarded by `sys.stdin.isatty()` at `scout.py:541`. A subprocess **inherits the bot's stdin by default** — if the bot is launched from a terminal, `isatty()` is True and that `input()` would block. Passing `--crawl-approved` prevents the prompt from ever being reached, so it is required regardless of the launch context.

**`stdin=subprocess.DEVNULL` is required.** A subprocess inherits the parent's stdin. If the bot runs from a terminal, `sys.stdin.isatty()` returns True inside the subprocess, and any unguarded `input()` call would block until the 14-minute timeout fires. Redirecting stdin to `/dev/null` makes `isatty()` return False unconditionally. The replay-fetch `input()` at `pipeline.py:527` is guarded by `isatty()` at `pipeline.py:526`, so with `DEVNULL` the else branch fires:

```python
# pipeline.py:531-533
else:
    logger.warning("Non-interactive mode without --yes (or fetch count exceeds cap); skipping replay log fetch.")
    missing_replay_ids = []
```

This warning is emitted via `logger.warning`. `scout.py:320` calls `logging.basicConfig(level=log_level, format=...)` with no `stream=` argument, so by Python's default it goes to stderr (inference: the default behaviour was not run here). Either way, the bot captures both stdout and stderr and searches the combined text for `skipping replay log fetch`. Note that the message wording says "without --yes (or fetch count exceeds cap)", even when `--yes` was passed.

**`--yes` is essential.** With `--yes` and `len(missing) <= --max-replay-fetches`, `should_prompt` is False (`pipeline.py:522-523`), so no prompt is shown and the replay-log fetches run, whether or not stdin is a TTY. Without `--yes`, a non-TTY run (which `stdin=DEVNULL` guarantees) skips ALL replay-log fetches every time, however few are missing (`pipeline.py:531-533`). Only when `len(missing)` exceeds the cap is `should_prompt` forced True even with `--yes`; see §7.

**Exit codes**: 0 on success, 1 on argument errors (`scout.py:357-425`). Excel/JSON write failures print to stderr but still exit 0 (`scout.py:613-614`). The bot checks both exit code and stderr.

**xlsx path**: the subprocess prints `"Excel workbook written to: {excel_path}"` to stdout (`scout.py:612`). Parse this line for the actual path.

**HTTP 403/429 handling**: `crawler.py:657-670` raises `RateLimitError` after 3 consecutive 403/429 responses (`MAX_CONSECUTIVE_RATE_LIMITS = 3`, `config.py:21`). The message text "Aborting crawl: hit N consecutive rate limit errors" is verified at `crawler.py:665`; the exit code of such a run is 1, verified offline on 16 Nov (see §8). The bot checks both exit code and the combined stdout+stderr for `"RateLimitError"` or `"Aborting crawl"` and tells the user: "Smogon rate-limited the crawler. Try again later."

---

## 3. The 3-Second Discord Limit

Discord requires an acknowledgement within 3 seconds. A scout run is 5 s (cached) to ~7 min (live crawl at 400 × 1 s/request).

**Pattern: `defer()` + background task + `followup.send()`.**

1. Within 3 s: `await interaction.response.defer()` → spinner, 15-minute followup window.
2. `asyncio.Task` calling `run_in_executor(None, subprocess_blocking_call)`.
3. After subprocess exits: parse JSON, send xlsx + summary, post select menu.
4. `asyncio.wait_for(timeout=840)` (14 min) stays inside the 15-min window.

**Late posts (built 16 Nov)**: interaction tokens last 15 minutes. After 14 minutes (`TOKEN_SWITCH_AFTER` in `bot.py`) the bot sends its remaining messages with `channel.send`, pinging only the requester on the first message. Ephemeral messages are dropped once the token has expired. Not yet exercised by a real 14-minute run (see the final section).

**On timeout**: cancel the task, **kill the subprocess** (store the `Popen` handle), **release the semaphore in `finally`**, then `followup.send` an ephemeral error.

---

## 4. One-at-a-Time Queue

`asyncio.Semaphore(1)` gates all scout jobs. This prevents:
- Concurrent SQLite writers: WAL mode is not enabled (`db.py:22-69`); two simultaneous crawling subprocesses will produce `OperationalError: database is locked`.
- Double-stacking HTTP traffic: two 400-request crawls simultaneously.

Semaphore is always released in `finally`, including on timeout and crash. Post an ephemeral interim message after `defer()`: "Queued at position N."

---

## 5. Format Filter: Default Off (`--no-format-filter`)

The real 77-game SorRel run used `--no-format-filter`. The reason: the default filter only matches thread titles containing `"SV OU"` (the `gen9ou` mapping at `crawler.py:440-471`), skipping OST, ADPL, and most tour threads.

**Bot default**: always pass `--no-format-filter`. Expose an optional `format_filter=on` slash param for users who want strict title filtering.

---

## 6. `--subforums`: The 28-ID List vs "all"

**"all" behaviour** (`scout.py:387`): the string `"all"` (case-insensitive) expands to all entries in `subforums.json`. The header at `subforums.json:5` says `"count": 60`; a programmatic count of the `"subforums"` array confirms **60 entries** (both match).

**Note**: IDs 939, 943, 961, 971, 973, and 1039 (Français, Español, Português, Italiano, 中文, हिन्दी) were added to `subforums.json` by hand and the file has uncommitted changes (`subforums.json` appears as `M` in `git status`). A clean checkout of the repo may lack these 6 IDs. The bot's default list should not depend on the local uncommitted file state; either commit the file or embed the IDs explicitly in the bot's config.

The real SorRel run passed these **28 explicit IDs**, all confirmed present in `subforums.json`:

| ID | Name in subforums.json |
|---|---|
| 49 | Smogon Tour |
| 130 | Smogon Premier League |
| 208 | Smogon Grand Slam |
| 234 | World Cup of Pokemon |
| 334 | Smogon Classic |
| 351 | Circuit Tournaments |
| 453 | Smogon Champions League |
| 463 | Official Smogon Tournament |
| 465 | Official Ladder Tournament |
| 468 | Unofficial Team Tournaments |
| 473 | Other Circuits |
| 474 | Smogon Metagames Circuits |
| 475 | Old Gen Metagames Circuits |
| 663 | Official Smogon Doubles Tournament |
| 665 | Unofficial Circuits |
| 666 | Unofficial Tournaments |
| 698 | PS! Tournaments |
| 726 | OverUsed |
| 841 | Gen 9 OU Archive |
| 864 | Smogon Masters |
| 939 | Français (uncommitted — may not exist on a clean checkout) |
| 940 | Tournaments Archive |
| 943 | Español (uncommitted) |
| 959 | Deutsche |
| 961 | Português (uncommitted) |
| 971 | Italiano (uncommitted) |
| 973 | 中文 (uncommitted) |
| 1039 | हिन्दी (uncommitted) |

**Decided 15 Nov: the bot uses all 60 subforums (`--subforums all`), not the 28-ID list.** The extra requests are bounded by `--max-requests` (400 cold, 50 cached), so coverage per subforum may be thinner than in the SorRel run (inference). Because 6 of the 60 IDs exist only in the uncommitted `subforums.json`, the 15 Nov plan was to embed all 60 IDs in the bot config. **As built (16 Nov), this was replaced:** the bot passes `--subforums all`, which reads `subforums.json`, and checks at startup (`check_subforums_file` in `bot_config.py`) that the file holds exactly 60 entries, raising `ConfigError` otherwise. `subforums.json` is not committed, so a clean checkout needs the file copied in by hand.

**`--subforums` ID-first fix (16 Nov, scout.py):** a numeric value is now matched as an exact subforum ID first and only then as a 1-based list position. Before the fix, IDs 34 and 49 were read as list positions and selected the wrong subforums.

---

## 7. `--max-requests` and `--max-replay-fetches` Values

**`--max-requests`** caps HTTP requests for Smogon forum crawling (`scout.py:144-149`). Default is `None` (unlimited). HANDOFF.md line 25 (verbatim):
> `python scout.py --player <target> --format <format> --since <date> --subforums <ids> --max-requests 25 --max-replay-fetches 25`

The bot uses a tiered approach:

| Run type | `--max-requests` | `--max-replay-fetches` | Rationale |
|---|---|---|---|
| Cached player (see §8) | `50` | `25` | Enough for new thread checks; run finishes in <1 min |
| Cold player | `400` | `200` | ~6-7 min at 1 s/req; within 15-min window |
| Hard ceiling | cap at `400` / `200` | — | Prevents runaway even if a user passes an optional param |

**Critical: when `missing_replay_ids > --max-replay-fetches` in a non-TTY**, `should_prompt` is forced True (`pipeline.py:522-523`), `isatty()` is False (due to `DEVNULL`), and the else branch fires (`pipeline.py:531-533`): **all** fetches are skipped (`missing_replay_ids = []`), not just the extras. This is because the truncation path (`pipeline.py:535-540`) is only reached after a TTY confirmation of "y". A cold player with more missing replays than the cap (200) will get a report built from cached log data only, with only a `logger.warning` as the signal. The xlsx is still generated (`scout.py:609-614` guards on `--excel` and `--dry-run` only, not on fetch count).

**Superseded for the bot by `--truncate-to-cap` (16 Nov):** the bot always passes this flag, so a cold player with more missing replays than the cap now gets a fetch of up to the cap, not a skip of everything. The scout summary prints a `Replay Fetches: truncated to cap (...)` line in that case (scout.py:242-244). The paragraph above still describes scout without the flag.

**Bot detection**: capture the logger output. If `"skipping replay log fetch"` appears in captured output, include a warning in the Discord summary: "Replay logs were not fetched (too many missing for the cap). The report may be incomplete — game count is a lower bound."

**Open question — `--dry-run` pre-flight**: `print_dry_run_estimate` (`scout.py:185-201`) prints an estimated missing-replay-log count (`estimate['replay_log_requests']`, computed at `pipeline.py:205` as `est_search_requests * 5`). This is a heuristic estimate, not the real count of cache misses. A `--dry-run` pre-flight would not give a reliable cap-selection signal. Mark as low value; the tiered cap (200 for cold) is simpler and covers most cases.

---

## 8. Cache Detection and DB Sharing

### replays.players holds opponents too — a hit ≠ scouted

The `replays` table schema (`db.py:22-32`):
```sql
CREATE TABLE IF NOT EXISTS replays (
    id TEXT PRIMARY KEY,
    format TEXT,
    uploadtime INTEGER,
    players TEXT,       -- JSON list, e.g. ["SorRel", "cuj.ribaku"], original case
    winner TEXT,
    log_data TEXT,
    fetched_at TIMESTAMP
)
```
`players` stores both sides of the match. A query `lower(players) LIKE '%"sorrel"%'` will hit any replay where SorRel appeared as player or opponent. A hit does not prove SorRel was ever the scouted target.

The `threads` and `posts` tables have no `target_player` column (`db.py:34-54`). There is no way to determine from the shared DB alone whether a specific player was ever the scouting target.

### Recommended fix: per-player DBs

Use `--db scout.db` (one shared DB for all players, decided 15 Nov). Cache detection uses the per-player marker file `./scout_<player_lower>.done`, not the DB file. If that marker exists, use the cached path (`--max-requests 50`, `--max-replay-fetches 25`); if not, use the cold path.

**Caveat**: the DB file may exist after a failed or timed-out first run, leaving a thin cache. A file-existence check would then take the 50-request tier on incomplete data.

**Mitigation**: write a small marker file (e.g. `./scout_<player_lower>.done`) only after a CLEAN run, meaning all of: the subprocess exits 0; stdout contains the xlsx path; the combined stdout+stderr does NOT contain `skipping replay log fetch` (a run that skipped all fetches would otherwise get a marker and the thin cache would never fill); and it does NOT contain `Aborting crawl` or `RateLimitError`. The cache check uses the marker file, not the DB file. A failed or partial run leaves no marker; the next run takes the cold path.

**Rate-limit handling (exit code verified 16 Nov)**: `RateLimitError` is raised at `crawler.py:664` with the text "Aborting crawl: hit N consecutive rate limit errors" and re-raised at `crawler.py:698`. Nothing catches it: `scout.py` and `pipeline.py` have no `except RateLimitError`, and in `crawler.py` the only handlers are `fetch_url`'s (which re-raises it first) and `crawl()` has just a `finally`.

**Verified 16 Nov, offline (no network, temp DB and cwd, sockets blocked):** scout.py's real entry point, run as a subprocess with the crawl forced to hit a rate limit, exits with code **1**. It prints a Python traceback ending in `crawler.RateLimitError: Aborting crawl: hit 3 consecutive rate limit errors (429).`, writes no `--output` JSON and no xlsx, and prints no "Excel workbook written to" line. This was checked two ways, with the same result: `SmogonCrawler.crawl` patched to raise, and every HTTP GET patched to return 429 so the real `fetch_url` raised it. Run through `scout_runner.run_scout` with the real flags, the result was `clean=False`, problems `nonzero_exit`, `rate_limited`, `no_xlsx`, `no_output_json`, and no `.done` marker. Through `ScoutService.handle` the bot posted exactly "Smogon rate-limited the crawler. Try again later.", called neither the upload nor the sheet menu, and released the semaphore.

**Decided 15 Nov:** the bot does not depend on the exit code. A run is clean only if the exit code is 0, the xlsx path is in stdout, and the combined output contains none of `skipping replay log fetch`, `Aborting crawl`, `RateLimitError`. Anything else is a failed run: the bot posts a rate-limited or incomplete message, uploads no file and writes no marker. The exit code is now known (1), but still nothing depends on it.

**Decided 15 Nov: shared `scout.db`.** Earlier question: shared `scout.db` vs per-player DBs. Shared DB gives cross-player cache benefits (opponent replays cached when scouting player A help player B). Per-player DBs make cache detection reliable and isolate state. The existing `scout_sorrel.db` file suggests per-player DBs have been used manually. Decided: shared DB, with cache detection on per-player marker files (see above).

---

## 9. Summary Text

`results["stats"]` (`pipeline.py:687-699`): `total_games`, `wins`, `losses`, `ties`, `unconfirmed_count`. `truncated_threads` at `results` top level (`pipeline.py:705`).

**No `last_crawl_date` in the results dict** (`pipeline.py:676-706`). The bot derives:
- **Crawl date**: parse the xlsx filename timestamp (`{player}_{fmt}_{YYYYMMDD_HHMMSS}.xlsx`, `excel_writer.py:1162`).
- **Thread freshness**: `SELECT MAX(last_checked_at) FROM threads` on the DB, **read after the subprocess exits** (not before — the subprocess updates `last_checked_at` during the run). `last_checked_at` is a `TIMESTAMP` column in the `threads` table (`db.py:39`). On a shared DB this reflects the most recent check for any player; label it "threads last checked (this DB)."

Summary template:
```
Scout results for **{player}** [{format}] since {since}
Games: {total_games} ({wins}W / {losses}L)  |  Unconfirmed: {unconfirmed_count}
Crawled: {crawl_date} UTC  |  Threads last checked (this DB): {max_last_checked_at}
⚠ Longer threads lose middle pages (e.g. a 7-page thread loses pages 4 and 6 —
  only pages 1, 2, 3, 5, 7 are cached), so the game count is a lower bound.
```

(Source: HANDOFF.md:130. No code constant defines the threshold; the HANDOFF gives a 7-page example.)

If `truncated_threads` is non-empty: "N thread(s) hit the page cap and may be incomplete."

If `"skipping replay log fetch"` appears in captured output: "Replay logs were not fetched (too many missing for the cap). Report may be incomplete."

If using the cached path: "from cached data — stored threads are re-crawled only after a new post appears (`db.py:126-130`)."

---

## 10. Sheet Select Dropdown

After posting the xlsx followup, post a second followup with a `discord.ui.View` containing a `discord.ui.Select` menu. 9 options, well within the 25-option limit.

- `min_values=1`, `max_values=9`.
- `timeout=300` (5-minute window; Discord auto-greys the menu on expiry).
- Callback: `defer()` → iterate `self.values` → render PNG pipeline (§11) → `followup.send(file=discord.File(png))` for each page.
- Select menu state is in-memory; non-functional after a bot restart. Acceptable for an internal tool.

---

## 11. Sheet-to-PNG Rendering

### Installed tools

Step 0 (15 Nov) confirmed `libreoffice`, `soffice` and `pdftoppm` in `/usr/bin`; the live runs of 16 Nov used them, and sprites render in the PNGs. The "unverified" markers in the table below predate that check; `gs` and `convert` were not re-checked and the bot does not use them.

| Tool | Reported status | Reported path/version |
|---|---|---|
| `openpyxl 3.1.5` | installed (venv) | `excel_writer.py:13` |
| `Pillow 13.0.0` | installed (venv) | Tests only; available for post-processing |
| `LibreOffice` | installed (system) — **unverified** | `/usr/bin/libreoffice`, reported 26.8.1 |
| `pdftoppm` | installed (system) — **unverified** | `/usr/bin/pdftoppm` |
| `gs` (Ghostscript) | installed (system) — **unverified** | `/usr/bin/gs` |
| `convert` (ImageMagick) | installed (system) — **unverified** | `/usr/bin/convert` |
| `mutool` | not installed | — |
| `discord.py` | **needs install** | `pip install "discord.py[speed]"` — the only new venv package required |
| `matplotlib` | system-level only, not in venv | Must not be used |
| `playwright`, `selenium` | not installed | Would require Chromium download; skip |

### Rendering pipeline: xlsx → PDF → PNG per page

**Step 1 — Prepare a single-sheet workbook with print settings**

Use openpyxl to load the full workbook. **Do not use `copy_worksheet()`** — it cannot copy between workbooks (`copier.py:31-32`: `ValueError('Cannot copy between worksheets from different workbooks')`) and even within the same workbook it silently drops embedded images (`copier.py:35-44` never touches `_images`).

Instead: load the workbook, **delete all sheets except the target** (modifying in-place), set landscape orientation and fit-to-width (`ws.page_setup.orientation = "landscape"`, `ws.page_setup.fitToPage = True`, `ws.page_setup.fitToWidth = 1`, `ws.page_setup.fitToHeight = 0`), save to a temp file. This preserves `ws._images` because the sheet is modified in-place, not copied.

**What happens to embedded sprites**: openpyxl embeds image bytes directly in the xlsx zip (`xl/media/`). LibreOffice reads these from the zip and renders them. This should work correctly, but **must be verified empirically before shipping** (build step 9).

**Step 2 — LibreOffice headless: xlsx → PDF**

```bash
libreoffice --headless \
  --convert-to pdf \
  --infilter="Calc MS Excel 2007 XML" \
  <tmp_sheet.xlsx> \
  --outdir <tmp_dir>
```

Produces `<tmp_sheet.pdf>`.

**Step 3 — PDF → PNG via `pdftoppm`**

```bash
pdftoppm -r 150 -png <tmp_sheet.pdf> <tmp_dir>/page
```

`-r 150` = 150 DPI. Produces one PNG per PDF page. If LibreOffice paginates a tall sheet, multiple PNGs are produced and each is posted as a separate Discord attachment (up to 10 per message).

**Step 4 — Width-capping via Pillow**

After `pdftoppm`, load each PNG with Pillow. If width > 1600 px, scale to 1600 px wide (preserve aspect ratio). Post each page as a separate `discord.File` attachment.

For sheets with `ws.max_column > 15` (detected via openpyxl before export), increase DPI to 200.

**Unconfirmed page cap (built 16 Nov):** the `Unconfirmed` sheet is rendered to at most 2 pages (`SHEET_PAGE_CAPS = {"Unconfirmed": 2}` in `sheet_render.py`), because it can run to hundreds of rows.

For sheets still illegible at 1600 px: post "This sheet is wide — download the xlsx for best readability."

---

## 12. File Sizes and Discord Upload Limit

**Observed xlsx sizes** from `output/` directory:

| Player / run | Size (ls -h) | Note |
|---|---|---|
| SorRel_gen9ou_20261114 (77 games, final run) | 16M | |
| SorRel_gen9ou_20261112_195149 | 13M | |
| SorRel_gen9ou_20261112_220120 | 7.2M | |
| SorRel_gen9ou_20261112_224309 | 12M | |
| Embery_gen9ou (large runs) | 7.4–8.0M | agent-reported |
| Wi Fihec Tuceg_gen9ou (latest) | 4.5M | an earlier `ls` showed 4.5M for the two files dated 11 Nov; the earlier 4.3M was unverified |
| sapling_gen8ou (large runs) | 13M | agent-reported |

**Discord upload limit**: 10 MiB per file is the design target (conservative; the actual platform limit for unbooted servers is reported to be 25 MiB as of 2023 but is **unverified** until `discord.py` is installed and the guild's boost level is known). **Decided 15 Nov: the xlsx is no longer attached to Discord.** After a clean run the bot uploads the xlsx to Google Drive (`gdrive:Scouter/`) with rclone, creates a share link and posts the link (rclone copy, then rclone link; inference, not yet tested). The PNG pages stay inside Discord. If the upload fails, the bot posts the PNGs only and says the file stays on the host at `output/{filename}`. rclone v1.76.0 is installed with a `gdrive:` remote, and copy + link were verified (15 Nov); the upload and share link work in live runs (16 Nov). The link is open to anyone who has it. Credentials stay out of git.

**Consequence**: the SorRel final xlsx at 16M may exceed the limit.

**Root cause of large xlsx size — measured**: `SorRel_gen9ou_20261114_195606.xlsx` has 2498 zip entries, 2461 in `xl/media/`, only 85 unique by CRC, totalling 15.38 MB of the 16 MB. The sprite insertion code at `excel_writer.py:126-138` creates one new `OpenpyxlImage` object per cell (`excel_writer.py:133`: `img = OpenpyxlImage(path)`) with no deduplication, and `ws.add_image()` is called at 10 sites (`excel_writer.py:335, 354, 584, 750, 1011, 1052, 1053, 1090, 1091, 1092`). The same species PNG is embedded once per cell in which it appears across all sheets. **The cause (one openpyxl `Image` object per `add_image()` call writes a separate media entry even for the same source file) is confirmed by the zip analysis; the specific openpyxl internals are not read but the effect is unambiguous.**

**Fallback if the cloud upload fails** (this list was written for the Discord limit):
1. Post the sheet PNGs instead of the xlsx (the PNG pipeline runs regardless; skip the xlsx attachment with a note: "Report is {size} MiB — too large to upload. PNGs are posted below; the file is on the host at `output/{filename}`.")
2. **Dropped 15 Nov (not needed now that the xlsx goes out as a link)**: Deduplicating the 2461 `xl/media/` entries down to 85 unique PNGs (via post-processing the xlsx zip with Python's `zipfile` module) could reduce the 16 MB to roughly 16 MB × (85/2461) ≈ 0.6 MB (inference: assumes all sprite PNGs are about the same size) — a dramatic reduction without changing `excel_writer.py`. This would require reading and rewriting the zip's internal references. Feasibility and correctness with LibreOffice rendering are unverified.

---

## 13. Risks and Open Questions

### Risks

| Risk | Severity | Mitigation |
|---|---|---|
| SorRel xlsx is 16M — too big for a Discord attachment (now sent as a Google Drive (`gdrive:Scouter/`) link) | High | Fallback: post PNGs only + on-disk path message |
| **Cold player with missing replays > cap: ALL fetches skipped, xlsx built from cached data only, only a logger.warning** (`pipeline.py:531-533`) | **High** | Bot detects `"skipping replay log fetch"` in captured log output and flags it in the Discord summary |
| Scout exits 0 even on xlsx/JSON write failure (`scout.py:613-614`) | Medium | Bot checks stderr in addition to exit code |
| subprocess inherits bot's stdin — if bot runs from a terminal, `isatty()` is True and `input()` blocks | High | `stdin=subprocess.DEVNULL` is required (see §2) |
| ~~LibreOffice/pdftoppm presence unverified~~ — resolved 15 Nov: both installed | — | — |
| ~~LibreOffice sprite rendering in modified-in-place xlsx~~ — resolved 16 Nov: sprites render in the live runs | — | — |
| SQLite not in WAL mode; semaphore is the sole concurrency guard | Low | `Semaphore(1)` is sufficient; WAL mode easy to add to `db.py` if needed |
| 15-min followup window for very long crawls | Medium | `asyncio.wait_for(timeout=840)` + subprocess `.kill()` + semaphore released in `finally` |
| Shared DB holds partial data for a player after a failed run → thin cache treated as warm | Medium | Marker file written only after a clean run: exit 0, xlsx path in stdout, no `skipping replay log fetch`, no `Aborting crawl` (see §8) |
| Temp file leakage on crash | Low | `tempfile.TemporaryDirectory()` as context manager |
| Bot token exposure | High | Read from env var only; never log or commit |
| Rate-limit errors after 3 consecutive 403/429 (`crawler.py:657-670`) | Medium | Detect in stderr, tell user "Try again later" |
| 6 subforum IDs in `subforums.json` are uncommitted — a clean checkout may lack them | Medium | As built: the bot passes `--subforums all` and checks at startup that `subforums.json` has exactly 60 entries (`ConfigError` otherwise); copy the file in by hand on a new checkout |

### Open Questions

*Revised 5 notes, all unverified unless stated: (a) the exit code of a rate-limited run: resolved 16 Nov, it is 1 (see §8); (b) the warning stream is stderr only by Python's default (inference); (c) Wi Fihec Tuceg size 4.5M from an earlier `ls`; (d) the dedup estimate of about 0.6 MB is inference.*

1. **DECIDED 15 Nov: shared `scout.db`.** Original question: `scout.db` (shared cache) or `--db ./scout_<player_lower>.db` (per-player, marker-file cache detection)? Shared is richer for cross-player cache; per-player is more reliable.
2. **DECIDED 15 Nov: all 60 subforums.** Original question: use the 28-ID list as the bot default, or `--subforums all` (60 IDs, includes casual/cold-storage)? Inspect the remaining 32 IDs before deciding.
3. **DECIDED 15 Nov: xlsx goes out as a Google Drive (`gdrive:Scouter/`) link via rclone, not as a Discord attachment.** Original question: actual limit for the server's boost level — verify once `discord.py` is installed.
4. **DROPPED 15 Nov (not needed with a link).** Original question: sprite deduplication via zip post-processing: rewriting the xlsx zip's `xl/media/` to deduplicate 2461 entries down to 85 unique PNGs could cut the file from 16 MB to ~0.6 MB. Feasibility and LibreOffice compatibility are unverified.
5. **DECIDED 15 Nov: the default is the last 12 months, rolling.** Original question: `--since` default: 2026-01-01 matches the SorRel run; confirm this is the right default for other players.
6. **Guild-scoped vs global command registration**: guild-scoped for a private team tool (appears instantly).
7. **Public vs ephemeral replies**: public is fine for a private team channel.
8. **Allow-list storage**: env var, config file, or hardcoded?
9. **`python-dotenv`**: not in venv. Use `os.environ` directly or add as a second small install.

---

## 14. Build Order with Time Estimates

| Step | Work | Estimate |
|---|---|---|
| 0 | Verify installed tools: `libreoffice --version; pdftoppm -v; gs --version; convert --version`. Confirm all are present before proceeding with the rendering pipeline. | 0.25 h |
| 1 | `pip install "discord.py[speed]"` in venv; `bot.py` skeleton with token from env var; allow-list check; register guild-scoped slash command; verify it appears in Discord. | 1 h |
| 2 | Cache detection: marker-file existence check for `./scout_<player_lower>.done` (shared `scout.db`; the marker files are per-player clean-scout flags); tiered `--max-requests` / `--max-replay-fetches` selection. | 0.5 h |
| 3 | `scout_command` handler: allow-list check → `defer()` + ephemeral queue-position message → semaphore gate → subprocess (list form, cwd=Scouter dir, `stdin=subprocess.DEVNULL`, capture stdout+stderr+log). | 2 h |
| 4 | Parse `--output` JSON + stdout for xlsx path; build summary string with page-sampling caveat + cache-age note + skipped-fetch warning if detected; `followup.send` with `discord.File(xlsx)` or fallback message if over limit. | 1 h |
| 5 | Timeout + kill: `asyncio.wait_for(timeout=840)` around the executor call; store `Popen` handle; `.kill()` on timeout; release semaphore in `finally`; write marker file only on success. | 1 h |
| 6 | `SheetSelectView` / `SheetSelectMenu` with 9 options; post after xlsx followup. | 1 h |
| 7 | `render_sheet_to_png`: load xlsx with openpyxl → delete other sheets in-place → set landscape/fit-to-width → save temp xlsx → LibreOffice `--convert-to pdf` → `pdftoppm -r 150 -png` → Pillow width-cap to 1600 px → return list of PNG paths. | 2.5 h |
| 8 | Error handling: non-zero exit, rate-limit detection in stderr, skipped-fetch detection in log, LibreOffice failure, file-size limit fallback, temp file cleanup via `TemporaryDirectory`, ephemeral error messages. | 1.5 h |
| 9 | Empirical tests: sprite rendering in PNG, xlsx file sizes vs limit, PNG file sizes, wide-sheet readability at 150 DPI and 200 DPI. | 1 h |
| **Total** | | **11-12 h** |

---

## Critical Files

- `scout.py` — CLI entry point, all flags, exit codes, TTY guards (`scout.py:541`), xlsx path print (`scout.py:612`), xlsx guard (`scout.py:609-614`)
- `excel_writer.py` — `build_workbook()`, sheet names, xlsx filename convention (`excel_writer.py:1162`), `embed_sprite()` (`excel_writer.py:126-138`), all 10 `add_image` sites
- `pipeline.py` — `run_pipeline()`, results dict (`pipeline.py:676-706`), replay-fetch prompt logic (`pipeline.py:522-533`)
- `crawler.py` — format filter mapping (`crawler.py:440-471`), 403/429 handling (`crawler.py:657-670`)
- `fetcher.py` — 429 handling on Showdown endpoints (`fetcher.py:29-32`, `fetcher.py:83-87`)
- `db.py` — `ScoutingDB`, table schemas (`db.py:22-69`), `thread_needs_recheck` (`db.py:126-130`)
- `config.py` — `DEFAULT_DB_PATH`, `MAX_CONSECUTIVE_RATE_LIMITS`
- `subforums.json` — 60 subforum entries (6 uncommitted); source for `--subforums all`

## Addendum: decisions settled 15 Nov 2026

- Shared `scout.db` for all players. Cache detection stays on per-player `./scout_<player_lower>.done` marker files, written only after a clean run. If `scout.db` is ever deleted, delete all `.done` markers too.
- `--subforums`: all 60 IDs, embedded explicitly in the bot config.
- The xlsx is uploaded to Google Drive (`gdrive:Scouter/`) with rclone and posted as a share link. PNG pages stay in Discord. Fallback: PNGs only.
- No sprite deduplication.
- `since` default: the last 12 months, rolling. The `since` parameter stays.
- A run is clean only if exit code 0, xlsx path in stdout, and no `skipping replay log fetch`, `Aborting crawl` or `RateLimitError` in the output. The real exit code of a rate-limited run was checked offline on 16 Nov: it is 1 (see §8); nothing depends on it.
- Build additions (done): rclone v1.76.0 installed and logged in to Google Drive (`gdrive:Scouter/`), upload step (copy, then link) built and tested. Step 0 result: libreoffice, soffice and pdftoppm are installed.
- Two entries above were changed at build time: `--subforums all` with a 60-entry startup check replaced embedding the IDs (§6), and `--truncate-to-cap` replaced skip-all behaviour (§7). See the final section.

## Addendum: decisions settled 16 Nov 2026 and live results

**Settled**
- `--truncate-to-cap`: off by default in scout.py; the bot passes it on both tiers (400/200 cold, 50/25 cached).
- `--subforums` ID-first fix: numeric values match an exact ID first, then a 1-based position (IDs 34 and 49 were affected).
- `subforums.json` is not committed. The bot passes `--subforums all` and checks for exactly 60 entries at startup.
- `bot.env` and `scout_*.done` are gitignored.
- Late posts: after 14 minutes the bot uses `channel.send` (pings the requester on the first message only).
- The `Unconfirmed` sheet PNG is capped at 2 pages.
- Tests: 617, no existing assertions edited.

**Live results (16 Nov)**
- Cold run: about 9 minutes, clean.
- Cached run: about 2 minutes, clean.
- Google Drive upload and share link work. The sheet dropdown menu works. Sprites render in the PNGs.

**Not tested yet**
- Classification of a request-capped run.
- Several users queued at once.
- A real 14-minute timeout (kill, semaphore release, `channel.send` fallback).
- Wide Usage Stats sheets (legibility at 150 and 200 DPI).
- Discord invite scopes.

**Known harmless warning:** `could not disable expired sheet menu: HTTPException` is logged by `SheetSelectView.on_timeout` (`sheet_menu.py`) when editing the message to grey out the menu fails. The cause was not investigated; it does not affect results.