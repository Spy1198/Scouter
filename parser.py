import re


FORME_ALIASES = {
    "Aegislash-Blade": "Aegislash",
    "Aegislash-Shield": "Aegislash",
    "Darmanitan-Zen": "Darmanitan",
    "Darmanitan-Galar-Zen": "Darmanitan-Galar",
    "Meloetta-Pirouette": "Meloetta",
    "Mimikyu-Busted": "Mimikyu",
    "Minior-Meteor": "Minior",
    "Palafin-Hero": "Palafin",
    "Wishiwashi-School": "Wishiwashi",
    "Zygarde-Complete": "Zygarde",
    "Morpeko-Hangry": "Morpeko",
    "Eiscue-Noice": "Eiscue",
    "Cramorant-Gorging": "Cramorant",
    "Cramorant-Gulping": "Cramorant",
    "Cherrim-Sunshine": "Cherrim",
    "Castform-Rainy": "Castform",
    "Castform-Snowy": "Castform",
    "Castform-Sunny": "Castform",
}


def normalize_forme(name):
    name = name.strip()
    if name.endswith("-*"):
        name = name[:-2]
    return FORME_ALIASES.get(name, name)


def _parse_pokemon_slot(slot_str):
    m = re.match(r"(p[12])[a-z]?: (.+)", slot_str)
    if m:
        return m.group(1), m.group(2)
    return None, None


def _parse_species_from_details(details):
    parts = details.split(",")
    species = parts[0].strip()
    return normalize_forme(species)


def parse_replay_log(replay_data):
    if not replay_data:
        return None

    if isinstance(replay_data, str):
        log_text = replay_data
        uploadtime = None
        formatid = ""
    elif isinstance(replay_data, dict):
        log_text = replay_data.get("log")
        if not log_text and "log_data" in replay_data:
            ld = replay_data["log_data"]
            if isinstance(ld, dict):
                log_text = ld.get("log", "")
            elif isinstance(ld, str):
                log_text = ld
        if isinstance(log_text, dict):
            log_text = log_text.get("log", "")
        uploadtime = replay_data.get("uploadtime")
        formatid = replay_data.get("formatid") or replay_data.get("format") or ""
    else:
        return None

    if not log_text:
        return None

    lines = log_text.split("\n")

    players = {}
    teams = {"p1": [], "p2": []}
    brought = {"p1": set(), "p2": set()}
    nickname_map = {"p1": {}, "p2": {}}
    moves = {"p1": {}, "p2": {}}
    abilities = {"p1": {}, "p2": {}}
    items = {"p1": {}, "p2": {}}
    tera = {"p1": {}, "p2": {}}
    winner = None
    is_tie = False
    turn_count = 0

    for line in lines:
        if not line.startswith("|"):
            continue
        parts = line.split("|")
        if len(parts) < 2:
            continue
        cmd = parts[1]

        if cmd == "player" and len(parts) >= 4:
            side = parts[2]
            name = parts[3]
            if side in ("p1", "p2") and name:
                players[side] = name

        elif cmd == "poke" and len(parts) >= 4:
            side = parts[2]
            details = parts[3]
            species = _parse_species_from_details(details)
            if side in teams and species not in teams[side]:
                teams[side].append(species)

        elif cmd in ("switch", "drag") and len(parts) >= 4:
            slot_str = parts[2]
            details = parts[3]
            side, nickname = _parse_pokemon_slot(slot_str)
            if side:
                species = _parse_species_from_details(details)
                nickname_map[side][nickname] = species
                if side in brought:
                    brought[side].add(species)

        elif cmd == "move" and len(parts) >= 4:
            slot_str = parts[2]
            move_name = parts[3]
            side, nickname = _parse_pokemon_slot(slot_str)
            if side and nickname:
                species = nickname_map[side].get(nickname, nickname)
                if species not in moves[side]:
                    moves[side][species] = set()
                moves[side][species].add(move_name)

        elif cmd == "-ability" and len(parts) >= 4:
            slot_str = parts[2]
            ability = parts[3]
            side, nickname = _parse_pokemon_slot(slot_str)
            if side and nickname:
                species = nickname_map[side].get(nickname, nickname)
                base = normalize_forme(species)
                if base not in abilities[side]:
                    abilities[side][base] = ability

        elif cmd in ("-item", "-enditem") and len(parts) >= 4:
            slot_str = parts[2]
            item_name = parts[3]
            side, nickname = _parse_pokemon_slot(slot_str)
            if side and nickname:
                species = nickname_map[side].get(nickname, nickname)
                base = normalize_forme(species)
                if base not in items[side]:
                    items[side][base] = item_name

        elif cmd == "-terastallize" and len(parts) >= 4:
            slot_str = parts[2]
            tera_type = parts[3]
            side, nickname = _parse_pokemon_slot(slot_str)
            if side and nickname:
                species = nickname_map[side].get(nickname, nickname)
                base = normalize_forme(species)
                tera[side][base] = tera_type

        elif cmd == "-formechange" and len(parts) >= 4:
            slot_str = parts[2]
            new_forme = parts[3]
            side, nickname = _parse_pokemon_slot(slot_str)
            if side and nickname:
                base = normalize_forme(new_forme)
                old = nickname_map[side].get(nickname)
                if old:
                    base_old = normalize_forme(old)
                    if base == base_old:
                        continue
                nickname_map[side][nickname] = base

        elif cmd == "win" and len(parts) >= 3:
            winner = parts[2].strip()

        elif cmd == "tier" and len(parts) >= 3:
            if not formatid:
                formatid = to_id(parts[2])

        elif cmd == "tie":
            is_tie = True

        elif cmd == "turn" and len(parts) >= 3:
            try:
                turn_count = int(parts[2])
            except ValueError:
                pass

    def _build_team_details(side):
        result = []
        for species in teams[side]:
            is_brought = (
                species in brought[side]
                or any(
                    b == species
                    or b.startswith(species + "-")
                    or species.startswith(b + "-")
                    for b in brought[side]
                )
            )
            entry = {"species": species, "brought": is_brought}
            if species in moves[side]:
                entry["moves"] = sorted(moves[side][species])
            if species in abilities[side]:
                entry["ability"] = abilities[side][species]
            if species in items[side]:
                entry["item"] = items[side][species]
            if species in tera[side]:
                entry["tera_type"] = tera[side][species]
            result.append(entry)
        return result

    return {
        "players": [players.get("p1", ""), players.get("p2", "")],
        "winner": winner,
        "is_tie": is_tie,
        "turn_count": turn_count,
        "uploadtime": uploadtime,
        "formatid": formatid,
        "p1_team": _build_team_details("p1"),
        "p2_team": _build_team_details("p2"),
    }


# Re-export name resolution symbols from matcher
from matcher import (  # noqa: E402
    to_id,
    extract_replay_id,
    extract_declared_alts,
    extract_matchup_players,
    MatchRecord,
    UnconfirmedMatchRecord,
    MatchClassifier,
    resolve_player_matches,
)

