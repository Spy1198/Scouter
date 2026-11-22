# Design: readable Usage Stats sheets

Status: design only, no code.

## Goal
The "Player Usage Stats" and "Opponent Usage Stats" sheets (built by `excel_writer.build_usage_stats`) should answer, at a glance: what does this player bring, how often, how do they win with it, and what do they run?
Today they are long tables per species; the user has to read rows to see the pattern. A good sheet needs about 20 seconds to read for a player with 100 games.

## Data needed (all already in the results dict; nothing new to fetch)
- Per game: `target_team` (brought Pokemon, revealed moves/items/abilities/tera), `result`, date, round label, format, opponent.
- From logs (optional, cached): who led (first switch), who was brought but never used, who got the KO / was the last one standing. Leads are the one new field (cheap: `|switch|` at turn 0 in `ev_log`).
- Existing sprites (`sprites.py`) for the species column.

## Proposed layout
1. **Summary strip** (top): games, win rate, date range, formats, top 3 Pokemon, top lead, most common team, "teams are stable / vary".
2. **Usage table**, one row per species, sorted by games: sprite, species, games brought, usage % (of games), win % when brought, lead %, top 3 moves (with %), top item (with %), top ability, tera types (gen 9). Conditional formatting: data bars on usage, colour scale on win rate with a minimum-games threshold (grey out under 5 games).
3. **Cores**: the most common pairs/triples brought together, with counts and win rate.
4. **Trend** (small): usage per month for the top 6 species (so a change of team is visible).
5. **Notes line**: how percentages are computed (denominator = games with a known team), and the number of games without team data.
Keep the old sheets as they are (advanced users rely on them) and add the new one as "Usage Summary", or put a switch in the writer; decide with the user.

## Steps
1. Define the aggregates in one pure function (`usage_summary(results) -> dict`), tested with hand-made games (counts, percentages, thresholds, ties).
2. Add lead extraction to `ev_log` (first `switch` per side at turn 1) and a cache-reading helper like `ev_report.collect` (read-only).
3. Write the sheet builder: openpyxl styles, data bars / colour scales, freeze panes, column widths, print setup; sprites only for the top N species to keep the workbook small.
4. Render check: the bot already renders sheets to PNG for the Discord picker (`sheet_render.py`); use it to eyeball the layout.
5. Tests: builder produces the sheet, correct numbers for a fixed fixture, no sheet change when the new option is off.

## Risks
- **Workbook size**: the current workbook is already about 23 MB because every Pokemon gets an embedded sprite image (`excel_writer` embeds one per cell); the new sheet must reuse sprites only for few rows, or the Discord upload limit and Drive upload time get worse.
- Small samples: with 5 games a percentage is meaningless; show counts next to percentages and grey out small samples.
- Missing team data (games whose log was not cached): the denominators differ per column; the notes line must say so.
- Format differences: gen 9 has Tera; gens 6-7 have megas/Z-moves (forme names): group formes under one species (`ev_log.base_species` already does).
- Scope creep into charts: native Excel charts via openpyxl are possible but do not survive the PNG renderer reliably; keep to cell formatting first.

## Effort
Aggregates + tests 1 day; lead extraction 0.5 day; sheet builder with formatting 1.5 days; render check and polish 0.5 day; docs 0.25 day. About 3.5-4 days; a first useful version (summary strip + usage table, no cores/trend) about 2 days.
