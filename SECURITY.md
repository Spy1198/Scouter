# Security policy

Scouter is a hobby project maintained by one person, so reports are handled on a best-effort basis. There is no
guaranteed response time.

## Reporting a vulnerability

Please report privately, not in a public issue or pull request:

1. Open the **Security** tab of this repository.
2. Click **Report a vulnerability** and describe the problem, how to reproduce it, and what it affects.

If that button is not available, open a public issue that asks for a private way to get in touch, without any details
of the problem.

## In scope

- The forum crawler (request handling, rate limiting, caching).
- The Discord bot (commands, permissions, how it starts and talks to scout jobs).
- Report generation (the Excel and other output files built from scouted data).

Examples: a way to make the bot run commands it should not, leaking a token or local file, writing outside the output
folders, or crashing the crawler with crafted forum or replay data.

## Out of scope

- Problems in Smogon, Pokémon Showdown or Discord themselves.
- Findings that need access to the machine the bot already runs on.

Thank you for taking the time to report responsibly.
