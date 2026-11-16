# HANDOFF.md — Scout Core Project Note

## 1. What Scout Core Does
Scout Core correlates Pokémon Showdown replays and Smogon tournament threads for a given player, format tier, since-date filter, and tournament subforum list:
`player + format + since-date + subforums -> Showdown replays + Smogon tournament threads -> Excel workbook with 9 sheets`

The output is an Excel workbook containing 9 sheets:
1. **Player Resume**
2. **Replay Summary**
3. **Replay Links**
4. **Teams Used**
5. **Teams Details**
6. **Opponent Teams Details**
7. **Player Usage Stats**
8. **Opponent Usage Stats**
9. **Unconfirmed**

---

## 2. How to Run

### Live Crawl Command Shape
Run with polite caps and without `--yes` so prompts require manual confirmation:
```bash
python scout.py --player <target> --format <format> --since <date> --subforums <ids> --max-requests 25 --max-replay-fetches 25
```

### Cached Rerun Command Shape
```bash
python scout.py --player <target> --format <format> --since <date> --subforums 959,864,474,739 --no-format-filter --max-requests 1
```
Answer `n` at every interactive prompt. Note that a cached rerun makes exactly **ONE** forum request (a different page each run, with a proof-of-work solve).

---

## 3. What Each Sheet Shows

- **Player Resume**: High-level match record overview, overall win/loss counts, win rate, and identified alts.
- **Replay Summary**: Comprehensive match-by-match breakdown.
  - **Source column**: Displays `Forum`, `Showdown-only`, or `Both`. Note: `"Showdown-only"` means found by the Showdown search pass (record source `"search"`); it does **NOT** mean "no forum label".
  - **Why it counts**: Contains a clickable hyperlink directly to the Smogon forum post when one exists.
- **Replay Links**: Direct URLs to each battle replay alongside basic identifiers for easy navigation.
- **Teams Used**: Summary of Pokemon species brought by the target player in each game.
- **Teams Details**: In-depth breakdown of target player's Pokemon including moves, abilities, items, and tera types revealed in logs.
- **Opponent Teams Details**: In-depth breakdown of opposing Pokemon, moves, abilities, items, and tera types.
- **Player Usage Stats**: Aggregated Pokemon usage counts, win rates per species, and move frequencies for the target player.
- **Opponent Usage Stats**: Aggregated Pokemon usage counts and frequencies faced across matches.
- **Unconfirmed**: Lists forum replays that did not match the target player. Columns `Date` and `Forum Text Said` are filled where a snippet exists.

---

## 4. Latest Verified Result (run17, cached)
- **Run**: run17 (cached rerun)
- **Target / Alts**: alts `[sapling]`
- **Games**: 66 games
- **Record**: 40W 26L
- **Unknown**: 0 unknown
- **Labelled**: 39 labelled
- **Unconfirmed**: 24 unconfirmed
- **Showdown-only**: 44
- **Verification scope**: The 'Why it counts' hyperlinks were clicked by the owner and the target (the forum post) opens correctly. The other six sheets were only checked visually. Nothing was marked verified that was not checked.

---

## 5. Known Limitations
- **7 friend-only replays unreachable**: IDs `940209`, `952769`, `963555`, `970931`, `971025`, `973665`, `976961` (940209 has a forum snippet but no log).
- **Showdown search instability**: Showdown search is not perfectly stable so totals can drift by a few games.
- **Conflicting result in 982396**: The set-level claim contradicts the replay winner so it stays unlabelled.
- **Ladder games**: Ladder games stay unlabelled.
- **Missing forum snippets on Unconfirmed**: 10 of 24 unconfirmed rows have no forum text (3 "format unknown", 1 log missing, 6 NPL rows with differently spelled names).
- **Label formatting**: A `[W-L]` suffix on Replay Summary labels was deliberately skipped.
- **Alt names**: Alt names only via `--alt`; no inferred alts copied from another tool.
- **Cosmetic logging**: Skipped replays are logged twice and dry-run estimates print twice.

---

## 6. Rules for Contributors
- **Run tests**: Run tests via `python -m unittest discover`.
- **Preserve assertions**: Never edit existing assertions.
- **No network in tests**: Zero network requests permitted in test suites.
- **Do not commit artifacts**: Never commit `scout.db`, `scout.db.bak`, `sapling_*.json`, or `output/`. Never push the repository.


## 2026-11-09 update: opponent-authored forum replays

- Commit 9c90950 fetches opponent-authored forum replays when a pairing involves a known alt. 271 tests OK, no existing assertions removed.
- Sapling run17 vs run18: same 66 games, 40W 26L. The only difference is smogtours-gen8ou-982396 gaining "Round 7". Run18 matched it to the forum thread "Smogon Masters IV - Round 7 [4-2]" (source search -> both). Labelling fix a80d720 (Nov 7) predates run17 and is not the cause.
- Unconfirmed rose from 24 to 33. All 9 new rows are "Replay log missing or empty" (gen8ou forum replays from SS OU Global Championships and OU Stour Tour, plus one from search). They were left unfetched because the fetch prompt was answered n. Rerun and answer y to fetch them.
- Embery run9: 27 games, 15W 12L, 1 unconfirmed. The unconfirmed row is ladder replay gen9ou-2616360112-..., reason "Neither player matches target player or known alts". Review it for an unlisted alt.
- Embery games smogtours-gen9ou-976917 and -976901 (vs LTX Nerwick, Round 1) are losses found by the new rule.
- 987582 now has label Week 2 via the forum rule. No labelling code was changed.
- Run outputs (youember_run*.json, sapling_*.json) and scout.db.bak are gitignored.

### Still open
- Sonnet audit.
- Optional suggest-only alt printout.
- More Embery forums, on approval.


## 2026-11-12 update: auto-alts, page cap, truncation marker, title-exclude

- Commit 2cb430b: --auto-alts promotes STRONG Showdown alts from forum perspective and pairing evidence. Default off.
- Commit 34a2c73: --max-thread-pages (default 5, behavior unchanged).
- Commit fe15b5b: threads that hit the page cap are marked (truncated_threads in the output JSON and a "Truncated Threads" line in the summary). Not shown when no thread hit the cap.
- Commit 7717941: --title-exclude skips forum threads whose title contains any excluded term. It is applied after --title-contains. Default off.
- 372 tests OK. All four commits are local and not pushed.
- Flag-OFF baselines after the changes, unchanged: lulikumu (alt "aasu hug", gen9ou) 44 games, 24W 20L, 8 unconfirmed, missing_log 0, other_format 53, alts 2. Wi Fihec Tuceg (subforum 726, "OUPL X - Week 3", since 2026-11-01) 17 games, 12W 5L, 3 unconfirmed, missing_log 0, other_format 20, alts 1.
- Replay 987582: closed. It already has label Week 2 via the forum rule (see 2026-11-09 update). No code fix needed.
- Discord bot and team picker: design only, after the scout test.


## 14 Nov 2026: SorRel coverage findings

- Final run: sorrel_final, output/SorRel_gen9ou_20261114_195606.xlsx. 77 games, 48 W / 29 L, missing_log 0, total_replays 408, other_format 1144, unconfirmed 331 (all "Neither player matches target player or known alts"; 315 from 2026, 16 from 2025).
- Tours with games: ADPL IX 5 (Weeks 1, 2, 6, 7, Semifinals); OU circuit 37 (Spring Seasonal 21, Fall Seasonal 14, Last Chance Qualifier R2 2); Dynasty Premier League I 2 (Week 1 vs 3 blades, Week 3 vs tujasowakafo; both from thread 3780768 "Replays & Usage Stats", subforum 468; the Week 1 pairing reads "mamape vs SorRel", so 3 blades is probably mamape's Showdown name: inference); $500 Goblin Gauntlet Live Tour 1 (2026-03-15 vs Puse, loss; the opening post lists "Round 2 ... Puse vs. SorRel"; his Round 1 vs Aawip has no replay in the DB).
- OST XXII: 0 games. Cause not confirmed (inference): OST XXII Round 1-A and 1-B are stored with 118 and 101 posts against about 143 and 151 live; those counts equal pages 1-3 plus the last two pages (25 posts per page assumed), so pages 4 and 5 were probably never fetched. The earlier guess that his Round 1 replay was never posted is unverified.
- Unlabelled games: 32 (12 ladder, 9 melifib friendlies, 11 with no pairing post and no explanation). None of their replay ids appears in any stored post (checked in content, text_raw and replay_links; a positive control passed).
- Subforums: 468 paged back to 2025-05-22 (pages 1-3). 726 only page 1 cached. 49 (Smogon Tour) has no cached listing page; a run with --subforums 49 fetched only tournaments-archive.940 and found no new games (inference: 49 redirects to 940; the code was not checked).
- Alts: player_alts holds sorrel and 1-0. No confirmed game uses the 1-0 alt (verified from sorrel_final). Where the 1-0 row came from is unknown.
- Truncated threads in the final run (5): OUFL III signups, OUPL X signups, OU Team Up free agent signups, OU + Solgaleo discussion, Goblin Gauntlet (page 5 of 6 not cached; it only holds the 16:03-16:09 UTC signup posts: inference).
- Corrections: my earlier gate "if confirmed_count is unchanged, stop crawling" was too coarse, because two DPL games gained a thread label while the count stayed 77. The earlier "no pairing post" claim for those two games was wrong.
- Audit of commits 2cb430b, 34a2c73, fe15b5b, 7717941, 09feb59 (Gemini, 14 Nov, read-only, line numbers unverified): flags default OFF except --max-thread-pages (default 5). Edge cases: --auto-alts needs cached replays for STRONG, so it fails on a cold crawl and writes player_alts permanently on a non-dry run; --max-thread-pages uses 5 as a sentinel, so an explicit 5 can be overridden by an instance value; a thread stored truncated is not re-fetched until a new post appears; the truncation marker is skipped when 3 or more pages fail and is empty on cached runs; --title-exclude is substring-based ("Round 1" also excludes "Round 10") and does not apply to threads already in the DB.
- Matcher: label_pairing_matches in matcher.py compares the replay's opponent with forum pairings first, then applies a date window; the "(Signups)" text is the round label of the post (extract_round_label in crawler.py).
- Still open: more Embery forums (on approval), optional suggest-only alt printout, Discord bot and team picker (design only).


## 14 Nov 2026 (late): page-sampling follow-up and OST result

- Correction: the OST XXII bullet above says its pages are "pages 1-3 plus the last two pages". That is wrong. Verified in cached_pages: the crawler only follows links in the XenForo page-nav bar, and only on page 1 and on the last fetched page, so a 7-page thread caches pages 1, 2, 3, 5 and 7 (4 and 6 missing). Gemini's code read-through (crawler.py extract_thread_pagination and crawl_thread, line numbers unverified) explains every gap pattern seen in the DB.
- Gap survey of scout_sorrel.db (14 Nov): 3,119 threads have cached pages; 285 have gaps (3,558 missing pages); 125 round or week threads have gaps (438 pages); 38 gap threads mention "sorrel" in a stored post; 7 of those are plausibly gen9ou (11 missing pages).
- Manual check of those 11 pages in the browser (14 Nov): only two hold SorRel text. OST XXII Round 1-B page 4: post #80 (27 Jan) "Jago5234 vs SorRel, yaculi subbed out"; post #89 (28 Jan) Jago5234 "Won vs SorRel, ggs", no replay link. OU Stour Tour Round 1 page 6: post #139 (15 May) loguw "won in 2 vs SorRel", no replay link. The other nine pages (Goblin Gauntlet p5, OST 1-B p6, OU Fall Seasonal R2 p5, OU Spring Seasonal R1 p4 and p6, Stour Tour p4, Masters IV R3 p4 and p6, Masters IV R4 p5) have no SorRel text. No new replay was found.
- OST XXII: closed. He lost Round 1-B to Jago5234; the result post carries no replay link. This is not a scout bug. The Goblin Gauntlet Round 1 vs Aawip replay is still not found (it is not on page 5, which holds signup posts).
- Re-run limits (Gemini, line numbers unverified): a stored thread is re-crawled only when a new post appears (thread_needs_recheck in db.py); there is no override flag; raising --max-thread-pages does not re-fetch stored threads; even after deleting its rows, a middle page that is not linked from page 1 or the last page is not discovered. The default gen9ou format filter needs "SV OU" in the title, so --subforums 463 needs --no-format-filter.
- Possible fix, not built: fetch every page number up to a cap, and a flag to force a re-check of stored threads (both default OFF). Not needed for SorRel; keep for the Discord bot work.

## 15 Nov 2026: Discord bot design and next steps

- Status: the Discord /scout bot design is finished and committed as DISCORD_BOT_DESIGN.md (revised 5, commit 5c06222, not pushed). The bot has since been built (see the 16 Nov section at the end). This section supersedes the 'Discord bot and team picker (design only)' bullet above.
- Decisions: the bot runs scout.py as a subprocess (list form, cwd = Scouter dir, stdin=DEVNULL, stdout and stderr captured) with --crawl-approved --no-format-filter --since --max-requests 400|50 --max-replay-fetches 200|25 --yes --excel --output /tmp/scout_<jobid>.json --db <per-player db>. --yes is essential: without it a non-TTY run skips ALL replay-log fetches (pipeline.py:531-533); with it and missing <= cap there is no prompt (pipeline.py:522-523).
- Decisions: /scout slash command (player, format=gen9ou, tour, since=2026-01-01, format_filter off); defer() plus a background task with wait_for 840 s; Semaphore(1); per-player DB ./scout_<player_lower>.db with a marker file ./scout_<player_lower>.done written only after a clean run (exit 0, xlsx path in stdout, no 'skipping replay log fetch', no 'Aborting crawl'); xlsx to PDF (LibreOffice) to PNG (pdftoppm -r 150, Pillow cap 1600 px); a dropdown with the 9 sheets; summary text with the page-sampling caveat.
- Open decisions: shared vs per-player DB; the --subforums list (the 28 IDs of the SorRel run vs all 60); Discord upload limit (design target 10 MiB, the SorRel xlsx is 16 MB, actual limit unverified); sprite deduplication (the 16 MB xlsx has 2461 xl/media entries but only 85 unique by CRC; the about 0.6 MB figure is inference); the --since default of 2026-01-01.
- Unverified (marked in the design): the exit code of a rate-limited run (RateLimitError is raised at crawler.py:664 and re-raised at 698; no except RateLimitError was found in scout.py or pipeline.py); that the 'skipping replay log fetch' warning goes to stderr (only Python's basicConfig default, scout.py:320); that LibreOffice and pdftoppm are installed; sprite rendering in LibreOffice. (Resolved since: the rate-limited exit code is 1, the tools are installed, sprites render; see the 16 Nov section. The warning stream stays an inference, and the bot reads stdout and stderr combined anyway.)
- Related, from the late 14 Nov section: a flag to force a re-check of stored threads and a fetch-all-pages option are not built; the bot may need them.
- Order of work: build the bot first (estimate 11-12 h; done, see the 16 Nov section at the end). The team picker is designed and built only AFTER the bot is done and can give out scouts. The picker has no spec yet. No code has been written for either.

## 15 Nov 2026 (follow-up): Design decisions settled & Step 0 tools check

All six open design decisions from the earlier 15 Nov section are now settled and committed in `DISCORD_BOT_DESIGN.md` (`acce1cd`):
1. **Shared DB**: Single shared `--db scout.db` for all players. Cache detection uses per-player `./scout_<player_lower>.done` markers written only after a clean run (if `scout.db` is deleted, delete all `.done` markers).
2. **Subforums**: `--subforums` passes all 60 IDs explicitly embedded in the bot config (including the 6 hand-added IDs from uncommitted `subforums.json`). Caps remain `--max-requests 400|50` and `--max-replay-fetches 200|25`.
3. **Excel delivery via Google Drive (`gdrive:Scouter/`) + rclone**: The `.xlsx` is not attached to Discord. After a clean run, the bot uploads it to Google Drive (`gdrive:Scouter/`) via `rclone copy`, creates an open share link via `rclone link`, and posts the link. PNG sheet previews stay in Discord. Fallback if upload fails: post PNGs only and note the local path `output/{filename}`. Credentials stay out of git.
4. **Sprites**: No sprite deduplication needed.
5. **Default `since` window**: Rolling last 12 months (today minus 12 months, calculated per run); explicit `since` parameter remains supported.
6. **Clean-run detection**: Independent of exit code alone — clean only if exit code is `0`, the `.xlsx` path appears in stdout, and combined stdout+stderr contains none of `skipping replay log fetch`, `Aborting crawl`, or `RateLimitError`. Otherwise treat as failed/incomplete (no upload, no `.done` marker).

### Step 0 Host Tools Status
- Installed (`/usr/bin`): `libreoffice`, `soffice`, `pdftoppm`.
- Installed and verified (`rclone v1.76.0`): `gdrive:` remote configured (`scope = drive`), `rclone copy` + `rclone link` to `gdrive:Scouter/` verified (`stdout.strip()` yields the open `https://drive.google.com/open?id=...` link; stderr has a shared-client_id deprecation notice to ignore).

## 16 Nov 2026: Discord bot built, settled decisions and live results

The bot is built (bot.py, bot_config.py, scout_runner.py, drive_upload.py, sheet_menu.py, sheet_render.py, summary.py, validation.py, plus their tests). These files are still uncommitted. 617 tests, no existing assertions edited. Nothing was pushed.

### Settled decisions
- **--truncate-to-cap** (scout.py): a new flag, off by default. When the missing replay logs exceed --max-replay-fetches, it fetches up to the cap instead of skipping all fetches. The bot passes it on both tiers (400/200 cold, 50/25 cached) via scout_runner.build_argv.
- **--subforums ID-first fix** (scout.py): a numeric value is now matched as an exact subforum ID first and only then as a 1-based list position. Before, "34" and "49" were read as list positions, so IDs 34 and 49 selected the wrong subforums. Both now select by ID.
- **subforums.json is not committed** (it carries the 6 hand-added IDs). The bot passes `--subforums all`, which reads that file, so it checks at startup (check_subforums_file in bot_config.py) that the file holds exactly 60 entries (EXPECTED_SUBFORUM_COUNT = 60) and raises ConfigError otherwise. This replaces the 15 Nov plan to embed the 60 IDs in the bot config. A clean checkout needs the file copied in by hand.
- **Gitignored:** bot.env (token, allow-list) and scout_*.done (clean-run markers). Both are in .gitignore.
- **Late-post fallback:** Discord interaction tokens last 15 minutes. After 14 minutes (TOKEN_SWITCH_AFTER) the bot sends its remaining messages with channel.send instead of the interaction followup. It pings only the requester, on the first message only. Ephemeral messages are dropped once the token has expired.
- **Unconfirmed sheet:** the PNG render is capped at 2 pages (SHEET_PAGE_CAPS in sheet_render.py).

### Live results
- Cold run: about 9 minutes, clean.
- Cached run: about 2 minutes, clean.
- Google Drive upload and the share link work. The sheet dropdown menu works. Sprites render in the PNGs.

### Untested
- Classification of a request-capped run (a run that hits --max-requests).
- Several users queued at once (Semaphore(1) and the queue-position message under load).
- A real 14-minute timeout (kill of the subprocess, semaphore release, channel.send fallback in a live run).
- Wide Usage Stats sheets (legibility at 150 and 200 DPI).
- Discord invite scopes (which scopes and permissions the bot needs when invited to a new server).

### Known harmless warning
- "could not disable expired sheet menu: HTTPException" is logged by SheetSelectView.on_timeout (sheet_menu.py) when editing the message to grey out the menu fails with an HTTPException. The reason it fails was not investigated. It has no effect on results.

### Still open
- Team picker: no spec, build only now that the bot can give out scouts.
- Commit the bot files (on approval; never push).
