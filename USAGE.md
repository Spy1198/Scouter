# Scouter: how to use it

Plain-language guide. It covers the terminal tool (`scout-cli`), the Discord bot and its roles, the **EV Inference** sheet, and the Warp rule.
Some parts describe features that live on branches not merged yet; each of those is marked **(branch ...)**.

## 1. Scouting a player from the terminal: `scout-cli`

```fish
cd ~/Desktop/Scouter
./scout-cli MazedireguKafaf4 gen8ou --since 2023-10-01
```

- `PLAYER` is the Smogon or Showdown name. `FORMAT` is the Showdown format id (`gen6ou`, `gen7ou`, `gen8ou`, `gen9ou`...); the default is `gen9ou`.
- It runs the same long job as the bot's "Until done" option: several runs in a row, continuing from the cache, until the result is complete, converges or something blocks it.
  Safety limits: 12 runs (`--max-runs`) and 8 hours.
- It always runs from the Scouter folder with its own `.venv`, whatever folder you start it from.

Useful options:

| option | meaning |
|---|---|
| `--since YYYY-MM-DD` | first date to look at (default: the last 12 months) |
| `--subforums all` or `49,463` | which forum areas to crawl (default `all`; uses `subforums.json`, which must have 60 entries) |
| `--no-format-filter` | do not filter thread titles by format |
| `--cache-only` | no forum requests and no replay fetches: builds the report from what is cached |
| `--ev-infer` | **(branch ev-infer)** also write the EV Inference + Paste sheets and a paste text file (section 4) |
| `--max-runs N` | stop after N runs |

What you get:
- The Excel report in `output/`, for example `output/Player_gen8ou_20261123_020000.xlsx`, and a full log `output/Player_gen8ou_cli.log`.
- A summary block at the end: games, wins, losses, ties, unconfirmed games, alts found.
- Exit code 0 = complete, 1 = incomplete (the numbers are a lower bound), 2 = bad input or settings, 130 = you pressed Ctrl+C.

Stopping and resuming:
- Ctrl+C stops the running scout. Run **the same command again** to resume: the cache keeps all progress.
- `touch scout_stop` in the Scouter folder stops a running job after its current run (the file is removed when used).
- A player gets a `scout_<name>.done` marker once a run finished cleanly; without it the first run is a "cold" run with larger caps.

**Tier forums:** the forums of single tiers (Ubers, UnderUsed, RarelyUsed, NeverUsed, PU, Little Cup, Doubles OU, Monotype) hold the tier's own tournaments next to its discussion threads (for example `PUWC VII` is in the PU forum, not in a tournament subforum). They are built in (not in `subforums.json`), a scout reads only the one that matches its format (a `gen7pu` scout reads the PU forum) and only its threads with the **Tournament** prefix. Without them a thread like that is never crawled, its replays are found only by the Showdown search and show up as "Ladder".

**How the forum is read:** every thread in scope (not usage-stats, roundup or general discussion threads, not off-format subforums; general discussion = metagame discussion, simple questions, Q&A, suggestions, feedback, suspect discussion, viability, rate my team, unless the title also has a week, round, replays, sign-ups or tournament marker; skipped threads are logged and counted in the report) is read to its **last page**, middle pages included; there is no page cap and no request cap. A page already cached is never fetched again, except the last page of a thread that has a newer post. The first scout of a format therefore pays for the whole forum (about 4 to 5 hours of requests from an empty cache at the usual 1 to 2 s pacing, split over runs; use the "Until done" time limit for it), every later scout only for what is new. Each run reads for a time slice that fits its timeout, then the next run continues from the cache; an interrupted scout resumes where it stopped. The report warns only about pages Smogon would not serve after the retries (thread and page numbers) or a scout that ended before every thread was read.

When Smogon blocks it (HTTP 403/429 or the proof-of-work challenge) the tool waits 5 minutes and tries again, and gives up after 3 blocks in a row. See the Warp rule below before trying again.

Settings: only five crawl settings are read from `bot.env` (`SCOUT_BOT_ALTS`, `SCOUT_SKIP_OFFFORMAT`, `SCOUT_REPLAY_WORKERS`, `SCOUT_PAIRING_FIRST`, and the adaptive-rate pair below). The token and every other value are discarded and never printed or logged.

Optional adaptive rate limiter (off by default): `SCOUT_ADAPTIVE_RATE=1` and `SCOUT_SMOGON_MAX_RPS=1.0` slow down by itself when Smogon pushes back.
**(branch limiter-tune)** A burst of 429s then counts as one throttle and the saved cap lasts one hour.

## Keep scouting more players: `scout-loop`

```bash
./scout-loop --until "2026-12-10 14:30" [--format gen9ou] [--players more_players.txt] [--dry-run]
```

Scouts player after player until the deadline, one at a time, through `./scout-cli` with `--use-team-library` (same caps, Smogon rate limits and block handling). Next in line follows the chain: the opponents of a scouted player's known teams (all six Pokemon seen in a game) who were not scouted yet; for a player scouted because they met A, only the team they used against A is followed. The queue is rebuilt after every scout. When the chain has nobody left: the names in `--players`, then the opponents the earlier scouts met most often. Names `scout-cli` refuses (such as ones with `~`) are skipped. Players with a `scout_<name>.done` marker, or scouted before by the loop, are skipped. Every report's teams are added to `teams_library/teams_master.xlsx` (private, never committed); a team already there is updated, not repeated, unless the new scout saw fewer games of it (the richer row stays). A second sheet, "95% sure", lists teams whose EV spreads and natures the evidence pins (95% or more of the 42 EV and nature slots); replays only bound EVs, so it is usually empty.

**Discord goes first.** `scout_turns/` holds two small files: the bot writes whether a Discord job is running or waiting, the loop writes while it scouts. The loop never starts a scout while the bot has one running or waiting; a Discord request that arrives during a loop scout waits for that scout to end and then runs before the loop's next one ("A scout started from the terminal is running. Yours starts as soon as it ends."). This needs the bot restarted once (`systemctl --user restart scouter-bot`); until then the loop starts nothing. At the deadline a running scout is stopped like Ctrl+C (start the loop again to resume). Three Smogon blocks in a row end it.

In the private report (`--use-team-library`), a team whose opponents the library identifies is solved again with those opponents' exact spreads, which tightens its EV ranges ("re-solved with the exact spreads of opponents your library identified").

EV solving assumes an opponent's Attack or Special Attack is 252 EVs (natures as the usage statistics list them) only when that format's usage statistics show it nearly always is (listed spreads cover 80% of its use and 90% of that is 252), it shows an attack using that stat, and nothing about it looks bulky (Leftovers, Rocky Helmet, Black Sludge, or a utility move). Otherwise its whole range is allowed.

## 2. The Warp rule

- **Before any live crawl, check that Cloudflare Warp is connected:** `warp-cli status` must say Connected. Without it Smogon is likely to block the crawler.
- `./scout-cli warm FORMAT [--since YYYY-MM-DD] [--no-format-filter]`: the same incremental forum crawl as a scout (same crawler, same scope, same cache; use `--no-format-filter` when you scout with it, otherwise a scout reads thousands of threads the warm-up left alone; a subforum listing fetched less than 15 minutes ago is not asked for again), for every subforum that can hold FORMAT, without scouting a player. Run it once per format to warm the cache; it works in time slices until everything is read, resumes from the cache after a stop (`touch scout_stop` stops it after the current slice) and never refetches cached pages. A daily systemd user timer is described in `deploy/warm-timer.md` (nothing is installed or enabled).
- `scout-cli` and `scouter-start` only *check* Warp and print a warning; they never change network settings.
- **Run live crawls yourself, with Claude's auto mode off.** The assistant must not start live crawls, scouts or the bot on its own; `--cache-only` runs are fine.
- A blocked run shows as `rate_limited` or `pow_gate`. Wait a while and run the same command again. Never hammer it.
- Never push the repository (`git push` is not used in this project).

## Team Finder and the private team library

Every Excel report has a **Team Finder** sheet: one row per distinct team (same six species), with games, W-L, sprites, what the replays revealed, variants, and which Pokemon the player led with and Terastallized (counts of that team's games). "paste (importable)" is filled only when at least 80% of the team's moves, items and Tera types were revealed. Pokemon Champions formats get no paste: their stats work differently, so only what was revealed is shown.

That paste is a complete team you can import into Showdown. What the replays showed is kept; everything else is the likeliest choice from published Smogon sets and sample teams that agree with it (`paste_sets.json`; National Dex formats also use National Dex sets and sample teams), the tier's usage statistics (`paste_usage.json`), and the items, moves and abilities the same player gave that Pokemon on other teams. The bot and these reports' public pastes never use your library. Gens 1-5 get pastes too (no EVs or natures in gens 1-2). "filled in / EV evidence" lists what was filled, so treat those parts as guesses.

An item is also never filled when the replays rule it out: no Leftovers healing while hurt, no Life Orb recoil, no Rocky Helmet damage, no Air Balloon or Booster Energy on entry, knocked out from full HP (no Focus Sash), two different moves without switching (no Choice item), hit and stayed in (no Eject Button or Red Card), a turn ended under half HP (no Sitrus Berry) or with a status (no Lum Berry), survived a super effective hit without a boost (no Weakness Policy). A Z-move gives away the exact Z-Crystal.

Each filled item, Tera type and move is marked `sure`, `likely` or `toss-up` with two backups, in the evidence column and the paste's notes (on held-out sample teams "sure" items were right 95% of the time, "toss-up" about 40%).

**Posted teams:** `python posted_teams.py` fetches the pokepast.es teams players linked in cached forum posts (once each, 1 per second; never from usage or replay-dump threads) into `posted_teams/` (not committed). When a scouted team has the same six as a posted one that fits the replays, its sets fill the gaps and the sheet links it; the player's own posts come first. Run it again after a crawl to pick up new links.

**Choice Scarf** is inferred when a Pokemon moves before something it could not outrun without one (gens 6-9).

**Heavy-Duty Boots** are inferred when a Pokemon switches into Stealth Rock (or Spikes, if it is certainly grounded) and takes no damage. If it can have Magic Guard, only once a different ability has been seen.

The EVs are worked out from all of the team's games: HP lost to hits (replays show HP in percent, so as ranges), damage dealt, who moved first, and recovery / chip damage. In the evidence column, under each set:

- `// feasible:` the EV range per stat that fits everything seen. "locked" means narrow, "constrained" means limited but wide. The `EVs:` line is the most likely choice inside those ranges, not a fact.
- `// no evidence (left blank):` stats nothing limits. The importable paste still gets a full spread (a published one that fits the evidence, where there is one).
- The most likely EVs prefer a published Smogon spread of that Pokemon (`ev_spreads.json`, from the public sets and sample teams at pkmn.github.io/smogon) that fits all the evidence; otherwise common EV values. This never changes a feasible range. To refresh it and `paste_sets.json`: download `sets/gen1..9.json`, `teams/<format>.json` and `stats/<format>.json` into a folder with `sets/`, `teams/` and `stats/`, then `.venv/bin/python tools/build_ev_spreads.py FOLDER`.
- A nature is printed when the evidence allows no other. Otherwise, when the published spreads that fit the evidence agree on one (at least 90% of their weight), it is printed and marked `// nature: a guess from published sets`; on held-out sample teams in simulator battles about 9 in 10 such guesses were right. Else no nature line.

**pokepaste column:** reports from the bot and `scout-cli` upload each team's importable paste to pokepast.es and link it next to the team (what was filled in goes in the paste's notes). **Those pastes are public to anyone with the link**; they carry no player name, and nothing from the team library is ever uploaded. An unchanged paste keeps its link (`solver_cache/pokepaste_links.json`). If pokepast.es cannot be reached the report is written without links. `scout.py` run directly uploads only with `--pokepaste`.

The solver reads hits with Tera, Protosynthesis / Quark Drive, Flash Fire, Supreme Overlord, the Ruin abilities, Ogerpon's masks and Mold Breaker as the replay shows them (Stellar Tera attackers are left out), and works out moves whose power or type depends on the situation (Low Kick, Heavy Slam, Hex, Pursuit, Hidden Power on the receiving end, and others).

EVs are calculated for gens 6-9 only. Up to 8 teams are solved at once (half the CPU cores). Solving adds at most about 30 s to a report, and stops as soon as every team is done; solved teams are cached in `solver_cache/` (safe to delete), so a team skipped for time is picked up by a later run. To score the solver on simulator battles with known spreads: `.venv/bin/python tools/ev_solve_eval.py`.

The library is your own teams, in `teams_library/` (never committed; the bot cannot read it):

- `./scout-cli library-import`: reads `.txt`/`.md`/`.json` files there (Showdown pastes or "Backup all teams") and the links in `teams_library/links.txt` (`https://pokepast.es/<id> | format`; each is fetched once and cached) into `teams_library/library.db`.
- `./scout-cli library-stats`: distinct teams per format and per source file or link.
- Adding a format (say gen8ou): add lines like `https://pokepast.es/<id> | gen8ou` to `teams_library/links.txt`, then run `library-import`. Only new links are fetched. `gen8ou`, `[Gen 8] OU` and `Gen8OU` mean the same.
- `./scout-cli library-scan <folder>`: lists pastes found in a folder and copies them in only after you answer `y`. Originals are not changed.
- `./scout-cli library-scan <folder> --in-place`: copies nothing. The folder is remembered in `teams_library/folders.txt`, and every `library-import` reads it where it is: any text file, with or without an extension (packed backups, pastes, exports), skipping hidden files, binaries and files over 50 MB.
- A single `.xlsx` works the same way (`library-scan <file.xlsx> --in-place`): a sheet with "Cleaned" (the paste) and "Format" columns gives one team per row, in that format; a paste that lost its "EVs:", "IVs:" and "Tera Type:" labels gets them back. The workbook is only read, never copied or changed.
- `./scout-cli PLAYER FORMAT --use-team-library`: also writes a second report under `output/private_library/` with a "library match" column. One match fills the paste, marking what came from the library; several matches are listed and nothing is filled. Do not share that file.

With `--use-team-library`, teams that do not match exactly one library team get an importable team in that private report whose missing items, moves, abilities and Tera types come from your library sets that fit what was seen (at least 2 teams agreeing; marked PRIVATE, never uploaded), and typical spreads in the evidence column: what library teams of the same format give a set that fits everything revealed, with spreads the replays rule out removed. A spread is shown only when at least 5 library teams have it, with that number (`n=12`); otherwise the solver's own EVs (or none) stay. Each EV / nature line says `proven`, `constrained` or `typical (not proven)`. If no library set holds every move a Pokemon showed, sets with its four most-used moves are used and everything from them says `library guess`. Boxes (more than six sets) are not counted. No library teams for the format: `no library data for <format>`.

## 3. The Discord bot

Start it with `./scouter-start` (it refuses to start a second copy and keeps the machine awake). `./scouter-start --dry-run` only shows what it would run.
Stop the bot before running tests that touch `scout.db`, and never run two bots on the same database.

**Boot service:** the bot also runs as a systemd user service (`docs/scouter-bot.service`), which starts at boot, connects Warp and restarts after a crash. While it runs, `./scouter-start` refuses to start a second copy.

- Status and logs: `systemctl --user status scouter-bot`, `journalctl --user -u scouter-bot -f`
- Run by hand instead: `systemctl --user stop scouter-bot` (add `disable` to keep it off after reboots)

Commands (all answer privately to the person who used them, except the report itself):

| command | who | what |
|---|---|---|
| `/scout player [format] [tour] [since] [format_filter] [time_limit] [alts] [probable]` | owners and the scout role | scouts a player and posts a summary, an Excel link and a sheet picker (including Team Finder) |
| `/teams player [format] [since] [alts] [probable]` | owners and the scout role | the player's distinct teams (Team Finder) as images plus the Excel link; reuses a clean result for the same player, format and date from the last 24 h |
| `/scout-status` | owners and the scout role | shows the running job's progress |
| `/scout-stop` | owners: any job. Role members: **their own job only** | stops after the current run and posts what is cached |
| `/scout-alt-remove player alt` | **owners only** | removes a wrongly auto-found alt |

**Manual alts:** `alts` takes comma-separated Showdown names you know are the player's (scout-cli: `--alt NAME`, repeatable). Their games count as confirmed, labelled `manual alt` in "Why it counts". This also works for a name the scouter otherwise refuses to merge because it was scouted as its own player. It applies to that run only (nothing is stored), and a report made without the same alts is not reused.

**Guard override:** a name that was once scouted on its own is normally never merged into another player. It is merged, without `alts`, only when that earlier record holds nothing but the name, it passes the forum pairing rule below (one thread is enough), and no other player has it as an alt. Its games say `inferred (guard override)` in "Why it counts" and it is marked in Player Resume. Nothing is stored. `scout-cli --exclude-alt NAME` keeps it out, and a manual alt takes precedence.

**Forum pairing alts:** a name is counted when, in at least one thread, a replay linked there is between the name and a player whom that thread pairs with the target and with nobody else. A player paired with several entrants in one thread (many weeks or a team tour in one thread) says nothing about whom a replay was against, and a replay's opponent is matched to a paired entrant with look-alike spellings treated as one (0/o, 1/l/I, 3/e, 4/a, 5/s), the same normalisation the conflict check uses, and a time written in a scheduling line ("Saturday 5pm -4 vs X") is not an entrant. Its games say `inferred (forum pairing)`. It is not counted if another entrant's pairing claims it by the same reading (so a name two players claim counts for neither), if it is paired as an entrant of its own in any thread (look-alike spellings such as 0 for o included), plays the target, belongs to another player, or was excluded or removed. Those are listed in Player Resume under "Probable alts (not counted)" with the reason, except names that play against the target: these are only counted in one line, never named. Team overlap is shown there for information only. `probable:true` (scout-cli `--include-probable`) also counts the listed names that are not ruled out by the last three of those (play against the target, another player's, excluded or removed), as `probable alt (unconfirmed)`; that includes names two players claim. Cached data only, nothing is stored. **Poster and result (fallback):** when the thread pairs the target but a replay's opponent cannot be matched to the paired entrant, a replay the target's own forum name posted names the target's Showdown name: the poster is the winner, or the loser in a thread titled "Losers Only". Counted as `inferred (poster and result)`; skipped when the post's replays disagree on that side or the post is by anyone else, and every conflict above still applies.

**Who is an owner:** the Discord user IDs in `SCOUT_ALLOWED_USER_IDS` in `bot.env`. **Who is a role member:** anyone with the role whose ID is in `SCOUT_ROLE_ID` (the Scouter role) **(branch bot-roles)**.

Limits for role members (owners are exempt from all of them) **(branch bot-roles)**:
- time limit at most **1 hour** (no "Until done");
- **one** running-or-queued job at a time;
- a **10 minute cooldown** after a job that finished and was published (a failed, refused or stopped job does not start it); setting `SCOUT_USER_COOLDOWN_MINUTES`;
- at most `SCOUT_MAX_QUEUE` jobs waiting (default 5): "The queue is full";
- the queue message reads "You are #N in line. Estimated wait: up to X": an upper bound (what is left of the running job plus the time limits of the jobs ahead).

**Several servers.** `SCOUT_GUILD_ID` is the default server; `SCOUT_GUILD_IDS` (comma-separated server IDs) adds more. The five commands are registered in every listed server (a server that fails to sync, for example because the bot is not invited yet, is logged and skipped; the others still work), and a command from any other server is refused. `SCOUT_GUILD_ROLES` sets who may run `/scout`, `/teams` and `/scout-status` per server: `guild_id=role;guild_id=role`, where role is a role **ID** or a role **name** (case-insensitive). `SCOUT_ROLE_ID` still works as before (a role ID, in whichever server has that role). Owners (`SCOUT_ALLOWED_USER_IDS`) work in every listed server. Someone without the role is told which role they need in that server. Every request is logged as `scout request guild=<server name> user_id=... accepted=...`.

**Inviting the bot to another server:** `https://discord.com/oauth2/authorize?client_id=1217537651586895873&scope=bot%20applications.commands&permissions=274877942784`. The permissions are View Channels, Send Messages, Send Messages in Threads and Attach Files (nothing else: no embeds, history, emojis, mentions of everyone or admin rights). After inviting, add the server ID to `SCOUT_GUILD_IDS`, create the role, set `SCOUT_GUILD_ROLES`, and restart the bot (`systemctl --user restart scouter-bot`; look for `synced 5 command(s) for guild <id>`).

The bot runs **one scout at a time** for everybody (one Smogon connection, one database writer). Queue and cooldowns are in memory and reset when the bot restarts. The queue is one for all servers.
A default (15 minute) job is one run; **(branch bot-timeout)** if that run times out, one cache-only report run still publishes what was cached.

`bot.env` settings used by the bot (names only; the file is secret and is never printed): `SCOUT_BOT_TOKEN`, `SCOUT_GUILD_ID`, `SCOUT_GUILD_IDS`, `SCOUT_GUILD_ROLES`, `SCOUT_ALLOWED_USER_IDS`, `SCOUT_ROLE_ID`, `SCOUT_MAX_QUEUE`,
`SCOUT_USER_COOLDOWN_MINUTES`, `SCOUT_BOT_ALTS`, `SCOUT_SKIP_OFFFORMAT`, `SCOUT_REPLAY_WORKERS`, `SCOUT_PAIRING_FIRST`, `SCOUT_DISCORD_ATTACH_MAX_MB`, `SCOUT_ADAPTIVE_RATE`, `SCOUT_SMOGON_MAX_RPS`.

## 4. The EV Inference sheet **(branch ev-infer)**

Replays never show EVs or natures. This feature **infers** them from the logs already in the cache. It is always labelled INFERENCE, never fact.

```fish
./scout-cli MazedireguKafaf4 gen8ou --since 2023-10-01 --cache-only --ev-infer
```

It reads cached logs from `scout.db` read-only (nothing is cached, nothing is fetched) and writes, next to the normal report:
- a second workbook with two extra sheets, **EV Inference** and **Paste**;
- `output/<player>_<format>_paste.txt`, headed `INFERRED - best guess, not exact`.
If the normal run found no games, or inference fails, the scout result is unaffected and the tool just says so.

**What the EV Inference sheet shows, per Pokemon the player brought:**
- *Possible*: every Def / Sp. Def EV (per nature kind: boosting, neutral, hindering) that is consistent with the hits taken. It is built never to exclude the truth, so it is usually wide.
- *HP*: exact when the log shows exact HP (about 30% of cached games). Percent-only logs give separate **LOOSE** rows: HP unknown, wide ranges.
- *Speed*: the Speed stat range left by turn order (priority, Trick Room, paralysis, Tailwind, boosts, Choice Scarf and speed abilities allowed for). It rarely narrows much; the sheet says so.
- *Likely*: a ranking inside the possible set (how well each candidate explains the hits under common attacker spreads). Typically 7-10% off in the real stat: a ranking, not a claim.
- *Evidence*: each hit used (game, turn, move, attacker, damage) and how much it narrowed things; and a *Skipped* list with counts and reasons.
- Attack and Sp. Attack are **not** inferred. IVs are assumed 31 (Speed also tried at 0). Gens 6 to 9; Tera and Dynamax turns, multi-hit and variable-power moves, KOs, and abilities/items the calculator does not model are skipped, never guessed.

**The Paste sheet and text file** hold Showdown-importable sets: one per Pokemon, one team per game, and the most-used team (or core) with usage counts. Each set has the item, ability and up to four moves **only if the logs revealed them**
(otherwise a `// ... ? (not revealed)` comment), the best-ranked HP/Def/SpD (and Speed) EVs with a nature, and a note that offence is not inferred.
Pokemon with only percent-only logs or too few usable hits get a standard spread marked `(guess)`. Copy a cell into the Showdown teambuilder (Import); lines starting with `//` are comments.

How accurate? Checked on real Showdown-simulated battles with known spreads (thousands of Pokemon, gens 6-9): the true spread was inside the possible set every time and HP was exact, but the possible Def/SpD sets keep about 95% of the range, and the best guess is typically 7-10% off in Def/Sp. Def and about 25% off in Speed. Treat the sheet as "HP exact, bulk roughly".

## 5. Data and safety basics
- `scout.db` (about 2.8 GB) is the cache of forum pages, posts and replay logs. Back it up before long jobs (`backups/`, the bot does it automatically before long jobs). Never edit it by hand.
- Analysis tools in `tools/` are read-only and take a **copy** of the database: for example `tools/cache_gap_report.py backups/scout.db.<date>` and `tools/ev_skip_report.py PLAYER FORMAT`.
- Running the tests: `.venv/bin/python -m unittest discover -p "test_*.py"` from the Scouter folder. **(branch test-speed)** After that change the tests never open the real `scout.db`; before it, run them from a copy of the project without the database.
- Reports go to `output/` (git-ignored). `bot.env`, `scout.db`, `backups/` and `.venv/` are git-ignored too.
- The repo rules: never push; commits only on feature branches, with files staged by name.

## 6. Troubleshooting
| you see | what it means / what to do |
|---|---|
| `Warp does not look connected` | connect Warp, then run again |
| `rate_limited` / `pow_gate` | Smogon blocked the crawler; wait, then run the same command again |
| result marked INCOMPLETE | the numbers are a lower bound; run the same command again to continue |
| "You already have a scout running or queued." | role members: one job at a time |
| "You can scout again in N min." | the 10 minute cooldown after a finished job |
| EV sheet says "insufficient data" | no usable hit for that Pokemon (all hits were KOs, multi-hit or unmodelled); the paste shows a standard spread marked (guess) |
