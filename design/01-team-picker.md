# Design: Team Picker from the Paste data

Status: design only, no code. Depends on the `ev-infer` branch (Paste sheet, `ev_infer` damage engine).

## Goal
Given a scouted opponent, help the user decide **what to bring**: which 6 of their own Pokemon (or which of their saved teams), and which lead, with the reasoning shown.
The user already gets, per opponent: the most-used team (or core), every set seen (items/abilities/moves as revealed) and inferred HP/Def/SpD/Speed (wide, labelled INFERRED).
The picker turns that into a ranked suggestion, always labelled as a suggestion based on inference.

## Data needed
- Opponent: the Paste output (`ev_report.EvReport`: species, games brought, revealed sets, most-used team, per-game teams) plus **lead data** (who started each game: `|switch|` at turn 0 in the cached logs; not collected yet).
- The user's pool: one or more teams as Showdown pastes (the same format the Paste sheet writes and the Showdown teambuilder exports). Parse with a small paste parser (species, item, ability, EVs, nature, moves).
- Calculator: `ev_infer.damage_rolls` (already validated against the real sim for gens 6-9) to turn "my set vs their set" into damage ranges; speed from `species_info` + nature/EVs; type chart from `ev_data.json`.
- Opponent's likely spreads: the `likely` ranking from `ev_infer` (bulk) and standard spreads (offence is not inferred, so offence assumptions come from standard spreads for the species, marked as such).

## Steps
1. Paste parser (new `paste_parse.py`): paste text -> list of sets; round-trip test against what `ev_report.set_paste` writes.
2. Opponent model: for each opponent Pokemon (weighted by usage), build 1-3 plausible sets: revealed item/ability/moves + inferred bulk + standard offence. Keep the uncertainty: store a (low, high) bulk and use both ends.
3. Matchup matrix: for each (my Pokemon, their Pokemon): best damage % each way (their strongest known move vs my set at likely bulk, my best move vs theirs), who outspeeds (with the speed range, "unknown" when the range straddles), and a simple win-condition flag (OHKO / 2HKO / hazards).
4. Scoring: expected value over the opponent's usage (usage weights per Pokemon, and per-lead probability); pick the 6 that maximise coverage of their top threats, with a penalty for stacked weaknesses. Start with a transparent greedy rule, not a black box.
5. Output: a "Team Picker" sheet or a text block: suggested 6, suggested leads, a matchup table with the numbers, and for every row the reason ("Heatran OHKOs Ferrothorn with Magma Storm (60-72%?)"), plus a banner "based on inferred sets; offence not inferred".
6. CLI: `./scout-cli PLAYER FORMAT --pick my_team.txt` (default off, reads the user's paste file; no network).

## Risks
- Inferred spreads are wide (HP exact, Def/SpD about 7-10% off, Speed mostly unknown), so close calls (2HKO vs 3HKO) will flip; the picker must show ranges, not single numbers, and say "unclear" instead of picking a side.
- Offence is not inferred at all: their damage output is a standard-spread assumption. This is the weakest input.
- Usage statistics for one player over about 100 games are noisy; lead probabilities even more.
- Generation coverage follows `ev_infer` (gens 6-9, singles only; no Tera/Dynamax modelling): suggestions for gen 9 ignore Tera.
- Over-trust: people may read "suggested" as "correct". Keep the INFERRED label on everything.

## Effort (one developer, with the existing engine)
Paste parser 0.5 day; lead extraction 0.5 day; opponent model + matrix 2 days; scoring + output sheet 1.5 days; tests (hand-made matchups with known answers) 1.5 days; CLI flag + docs 0.5 day.
Total about 6-7 days; a useful first version (matrix + top 6 by threat coverage, no lead advice) about 3 days.
