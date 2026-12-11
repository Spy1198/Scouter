# Scouter

**Scouting tournament opponents from public battle logs.**

Competitive Pokémon players prepare for tournament matches by studying their opponent's past games: which teams
they bring, how they play, and how their Pokémon are built. That history is spread across thousands of forum posts
and replay links, often under several account names. Scouter collects it automatically, links a player's accounts,
and turns their games into a report: every game, the teams used, and estimates of the hidden stat investments
behind each Pokémon.

<!-- Screenshot 1: a /scout result in Discord -->
![A /scout result in Discord](docs/screenshots/discord-scout-result.png)

## What it does

- **Polite crawler.** Reads Smogon's tournament forums and Pokémon Showdown replays with an adaptive rate
  limiter: at least a second between requests (about one every two seconds by default), slowing down further
  whenever the server pushes back. Every page and replay is cached in SQLite and never fetched twice. Crawling is used with Smogon
  staff approval.
- **Alt-account detection.** Players often compete under several names. Scouter links them from evidence on the
  forum: who posted which replay, tournament pairings ("A vs B"), "formerly X" renames, and declared alts.
  Conservative rules refuse a link the evidence doesn't support, such as a teammate's game or a name that belongs
  to another scouted player.
- **Reverse stat (EV) inference.** Each Pokémon has hidden "EVs", training points that raise its stats, and
  opponents never see them. Scouter works backwards from what a replay does show (damage dealt, HP lost to
  hazards and items, move order) with a damage engine checked against the official game simulator. It reports, per
  stat, the range of EVs consistent with every game and the most likely spread.
- **Discord bot.** `/scout player format` runs a scout from Discord: a queue with per-user cooldowns and
  role-based access, live progress, and the finished report uploaded to Google Drive/Sheets with selected sheets
  rendered as images.

## Architecture

```mermaid
flowchart LR
    S[Smogon forums] --> C[Crawler<br/>rate limiter + page cache]
    R[Showdown replays<br/>and search] --> C
    C --> DB[(SQLite<br/>posts, threads, replays)]
    DB --> P[Parsers<br/>replay logs, forum pairings]
    P --> A[Alt detection]
    P --> E[EV inference<br/>damage engine + solver]
    A --> M[Match classifier]
    E --> X
    M --> X[Excel report<br/>Google Sheets]
    M --> D[Discord bot<br/>/scout]
    X --> D
```

## EV inference accuracy

Measured offline on my own tournament and ladder games: 129 games from the local replay cache, matched to the
spreads I actually used (41 teams, 187 Pokémon). No network requests. A stat gets a range only when the games
contain evidence for it. Ranges were shown for 263 of 1,122 stats; the rest had no evidence and show nothing rather
than a guess.

| Stat | Ranges shown | True EV inside the range | Mean range width (EVs, of 0–252) | "Most likely" exactly right | Mean error of "most likely" (EVs) |
|---|---|---|---|---|---|
| HP | 71 | 69 (97%) | 206 | 73% | 24 |
| Attack | 32 | 32 (100%) | 225 | 88% | 10 |
| Defense | 67 | 67 (100%) | 221 | 58% | 14 |
| Sp. Attack | 32 | 32 (100%) | 228 | 72% | 14 |
| Sp. Defense | 52 | 52 (100%) | 226 | 62% | 8 |
| Speed | 9 | 9 (100%) | 232 | 78% | 2 |
| **All** | **263** | **261 (99%)** | **220** | **69%** | **15** (median 0) |

The ranges are deliberately wide: they hold every spread no game rules out. The "most likely" spread then picks,
within that range, the spread that best fits the evidence and published competitive spreads.

## How to run it

Requires Python 3 (developed and tested on 3.14, Linux).

```bash
python -m venv .venv
.venv/bin/pip install requests beautifulsoup4 lxml openpyxl
.venv/bin/pip install -r requirements-bot.txt   # only for the Discord bot
```

Scout a player from the terminal. `--cache-only` builds the report from data already cached, with no network
requests:

```bash
./scout-cli SomePlayer gen9ou --since 2026-01-01
```

The report is written to `output/` as an Excel workbook.

<!-- Screenshot 2: the Excel report -->
![The Excel report](docs/screenshots/excel-report.png)

**Discord bot (optional).** The bot reads its settings from a `bot.env` file that is never committed. Variable
names:

- Required: `SCOUT_BOT_TOKEN`, `SCOUT_GUILD_ID`, `SCOUT_ALLOWED_USER_IDS`
- Optional: `SCOUT_GUILD_IDS`, `SCOUT_GUILD_ROLES`, `SCOUT_ROLE_ID`, `SCOUT_MAX_QUEUE`,
  `SCOUT_USER_COOLDOWN_MINUTES`, `SCOUT_BOT_ALTS`, `SCOUT_SKIP_OFFFORMAT`, `SCOUT_REPLAY_WORKERS`,
  `SCOUT_PAIRING_FIRST`, `SCOUT_DISCORD_ATTACH_MAX_MB`, `SCOUT_ADAPTIVE_RATE`, `SCOUT_SMOGON_MAX_RPS`

Start it with `./scouter-start` (or as the systemd user service in `docs/scouter-bot.service`). Uploading reports to
Google Drive needs `rclone` with a remote named `gdrive`. Rendering sheets as images needs LibreOffice (`soffice`)
and `pdftoppm`.

**Tests.** 1,788 unit tests, all passing. They use temporary databases and fixtures. The first run downloads a
few Pokémon sprite images from Pokémon Showdown into `sprites_cache/` (placeholders are used if it is
unreachable); after that the tests need no network access:

```bash
.venv/bin/python -m unittest discover -q
```

## Tech

Python, SQLite, Node.js (fixtures generated with the Pokémon Showdown simulator; damage engine cross-checked
against @smogon/calc), Discord (discord.py), openpyxl / Google Sheets.

## License

MIT for the code (see [LICENSE](LICENSE)). Data files derived from Smogon and Pokémon Showdown (`ev_data.json`,
`ev_spreads.json`, `paste_sets.json`, `paste_usage.json`) and the forum pages in `fixtures/` remain under their
owners' terms. Pokémon is a trademark of Nintendo, Creatures and Game Freak; this project is not affiliated with
them or with Smogon.
