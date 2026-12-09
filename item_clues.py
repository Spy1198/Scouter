"""Items a Pokemon can NOT have been holding, from what did not happen in a replay.

One pass over one log, pure. A clue is only taken while nothing has touched the Pokemon's item (Knock Off, Trick, a
berry eaten...), and every rule is skipped when an ability or the field could explain the silence.
"""
from __future__ import annotations

import re
from typing import Dict, Optional, Set

from team_reveals import family, strip_battle_forme, to_id

_SLOT = re.compile(r"^(p[12])([a-d])?: (.*)$")
CHOICE = ("Choice Band", "Choice Specs", "Choice Scarf")
_STINT_ITEMS = frozenset(("airballoon", "booster", "ejectbutton", "redcard"))     # not moves
_ACTION_OVER = frozenset(("", "move", "cant", "turn", "upkeep", "win", "tie", "switch"))


class _Mon:
    def __init__(self, species: str):
        self.species = strip_battle_forme(species)
        self.side = "p1"
        self.not_items: Set[str] = set()
        self.ability: Optional[str] = None
        self.touched = False            # its item moved or was used up: later silence says nothing
        self.hp = 1.0
        self.stint: Set[str] = set()    # moves picked since it came in, and items it showed
        self.hurt_at_turn = False
        self.leftovers = False          # healed by Leftovers / Black Sludge this turn
        self.blocked = False            # Heal Block or Embargo
        self.status = ""

    def rule_out(self, *items: str) -> None:
        if not self.touched and not self.blocked:
            self.not_items.update(items)


def _hp(text: str) -> Optional[float]:
    head = (text or "").split(" ")[0]
    if head == "0":
        return 0.0
    now, _, full = head.partition("/")
    try:
        return int(now) / int(full)
    except (ValueError, ZeroDivisionError):
        return None


def _could_have(gen: int, mon: _Mon, *abilities: str) -> bool:
    """Might one of these abilities be what it has?"""
    import ev_infer
    if mon.ability:
        return mon.ability in abilities
    possible = ev_infer.species_abilities(max(gen, 6), mon.species)
    return not possible or any(a in possible for a in abilities)


def _move(gen: int, name: str) -> Optional[dict]:
    import ev_infer
    try:
        return ev_infer.move_info(max(gen, 6), name)
    except ev_infer.Unsupported:
        return None


def _pads(gen: int, mon: _Mon) -> bool:
    """Is Protective Pads a thing this Pokemon runs? Then a silent Rocky Helmet proves nothing."""
    import paste_fill
    return "Protective Pads" in (paste_fill.usage_row(gen, mon.species, f"gen{gen}ou").get("i") or {})


def not_items(log_text: str) -> Dict[str, Dict[str, Set[str]]]:
    """{"p1": {family: {item names ruled out}}, "p2": {...}}"""
    mons: Dict[str, Dict[str, _Mon]] = {"p1": {}, "p2": {}}
    active: Dict[str, _Mon] = {}
    gen, magic_room, sun, electric, gas = 0, False, False, False, False
    berries = not any(a in log_text for a in ("|Unnerve", "|As One"))     # either stops the foe eating
    fainted = {"p1": 0, "p2": 0}
    entered: list = []                  # switched in, entry effects still to be printed
    action: Optional[dict] = None       # the damaging move being resolved

    def slot_of(text: str) -> str:
        m = _SLOT.match((text or "").strip())
        return m.group(1) + (m.group(2) or "a") if m else ""

    def entry_over() -> None:
        for mon in entered:
            if gen >= 5 and not magic_room:
                if "airballoon" not in mon.stint:
                    mon.rule_out("Air Balloon")
            if gen == 9 and not magic_room and not gas and "booster" not in mon.stint:
                if (_could_have(gen, mon, "Protosynthesis") and not sun) or \
                        (_could_have(gen, mon, "Quark Drive") and not electric):
                    mon.rule_out("Booster Energy")
        entered.clear()

    def berries_over() -> None:
        """Whoever should have eaten one by now and did not."""
        if not berries or magic_room:
            return
        for other in active.values():
            if other.hp <= 0 or _could_have(gen, other, "Klutz"):
                continue
            if gen >= 4 and other.hp < 0.5:
                other.rule_out("Sitrus Berry")
            if gen >= 3 and other.status:
                other.rule_out("Lum Berry", *(["Chesto Berry"] if other.status == "slp" else []))

    def action_over() -> None:
        if not action or not action["hit"] or magic_room:
            return
        user = action["user"]
        if gen >= 6:
            for target in action["weak"]:
                if target.hp > 0 and target in action["targets"] and not _could_have(gen, target, "Klutz"):
                    target.rule_out("Weakness Policy")        # it would have been used up (and so "touched")
        if gen >= 5 and not _could_have(gen, user, "Sheer Force"):     # it stops both of these
            for target in action["targets"]:
                if target.hp <= 0 or target.blocked or _could_have(gen, target, "Klutz"):
                    continue
                if "ejectbutton" not in target.stint and fainted[target.side] < 5:     # someone to switch to
                    target.rule_out("Eject Button")
                if "redcard" not in target.stint and user.hp > 0 and fainted[user.side] < 5:
                    target.rule_out("Red Card")
        if gen >= 4 and not action["orb"] and user.hp > 0 and not _could_have(gen, user, "Magic Guard", "Sheer Force"):
            user.rule_out("Life Orb")
        if gen >= 4 and action["contact"] and not action["helmet"] and user.hp > 0 \
                and not _could_have(gen, user, "Magic Guard", "Long Reach") and not _pads(gen, user):
            for target in action["targets"]:
                target.rule_out("Rocky Helmet")

    for line in log_text.split("\n"):
        if not line.startswith("|"):
            continue
        parts = line.rstrip("\r").split("|")
        cmd, args = parts[1] if len(parts) > 1 else "", parts[2:]
        if cmd in _ACTION_OVER:
            action_over()
            action = None
        if cmd == "turn":                # not "upkeep": end-of-turn damage is eaten for right after that line
            berries_over()
        if cmd in ("move", "turn", "upkeep", "cant", "win", "tie"):
            entry_over()
        source = next((a[len("[from] "):] for a in args if a.startswith("[from] ")), "")
        from_id = to_id(source.split(":")[-1])
        slot = slot_of(args[0]) if args else ""
        mon = active.get(slot)

        if cmd == "gen" and args and args[0].isdigit():
            gen = int(args[0])
        elif cmd == "-weather" and args:
            sun = to_id(args[0]) in ("sunnyday", "desolateland")
        elif cmd in ("-fieldstart", "-fieldend") and args:
            what, on = to_id(args[0].split(":")[-1]), cmd == "-fieldstart"
            magic_room = on if what == "magicroom" else magic_room
            electric = on if what == "electricterrain" else electric
        elif cmd in ("switch", "drag", "replace") and slot and len(args) >= 2:
            if cmd == "drag" and action and action["slot"] == slot:
                action = None            # forced out before the move's recoil (Red Card)
            species = args[1].split(",")[0].strip()
            mon = mons[slot[:2]].setdefault(family(species), _Mon(species))
            mon.side = slot[:2]
            active[slot] = mon
            hp = _hp(args[2]) if len(args) > 2 else None
            mon.hp, mon.stint, mon.hurt_at_turn, mon.blocked = hp if hp is not None else mon.hp, set(), False, False
            fields = args[2].split() if len(args) > 2 else []
            mon.status = fields[1] if len(fields) > 1 and fields[1] != "fnt" else ""
            entered.append(mon)
        elif cmd == "turn":
            for other in active.values():
                other.hurt_at_turn, other.leftovers = 0 < other.hp < 1, False
        elif cmd == "upkeep":
            for other in active.values():
                if other.hurt_at_turn and 0 < other.hp < 1 and not other.leftovers and not magic_room:
                    other.rule_out("Leftovers", "Black Sludge")
        elif mon is None:
            continue
        elif cmd == "-status" and len(args) >= 2:
            mon.status = args[1].strip()
        elif cmd == "-curestatus":
            mon.status = ""
        elif cmd == "-supereffective" and action and not magic_room:
            action["weak"].append(mon)
        elif cmd == "faint":
            mon.hp = 0.0
            fainted[slot[:2]] += 1
        elif cmd == "move" and len(args) >= 2:
            name = args[1].strip()
            called = source and source != "lockedmove" and from_id != to_id(name)
            info = _move(gen, name)
            if not called and name != "Struggle" and not name.startswith(("Max ", "G-Max ")):
                mon.stint.add(to_id(name))
                if len(mon.stint - _STINT_ITEMS) > 1 and not magic_room:
                    mon.rule_out(*CHOICE)
                if info and info["cat"] == "N" and to_id(name) != "mefirst":
                    mon.rule_out("Assault Vest")
            if info and info["cat"] != "N" and name not in ("Future Sight", "Doom Desire"):
                contact = "contact" in info["flags"] and "Punch" not in name
                action = {"user": mon, "slot": slot, "hit": False, "orb": False, "helmet": False,
                          "contact": contact, "targets": [], "weak": []}
        elif cmd == "-zpower":
            mon.touched = True
        elif cmd in ("-damage", "-heal", "-sethp") and len(args) >= 2:
            hp = _hp(args[1])
            if hp is None:
                continue
            before, mon.hp = mon.hp, hp
            if cmd == "-heal":
                if from_id in ("leftovers", "blacksludge"):
                    mon.leftovers = True
                if hp >= 1:
                    mon.hurt_at_turn = False
            elif from_id == "lifeorb" and action:
                action["orb"] = True
            elif from_id == "rockyhelmet" and action:
                action["helmet"] = True
            elif not source and action and slot[:2] != action["slot"][:2]:
                action["hit"] = True
                action["targets"].append(mon)
                if gen >= 4 and before >= 1 and hp == 0 and not magic_room:
                    mon.rule_out("Focus Sash")
        elif cmd == "-ability" and len(args) >= 2 and not source:
            mon.ability = mon.ability or args[1].strip()
            gas = gas or to_id(args[1]) == "neutralizinggas"
        elif cmd in ("-item", "-enditem") and len(args) >= 2:
            if to_id(args[1]) == "airballoon":
                mon.stint.add("airballoon")
            if to_id(args[1]) == "boosterenergy":
                mon.stint.add("booster")
            if to_id(args[1]) in ("ejectbutton", "redcard"):
                mon.stint.add(to_id(args[1]))
            if not (cmd == "-item" and to_id(args[1]) == "airballoon" and not source):
                mon.touched = True
        elif cmd == "-start" and len(args) >= 2 and to_id(args[1].split(":")[-1]) in ("healblock", "embargo"):
            mon.blocked = True

    # on a side with an Illusion user, what was seen may belong to another Pokemon
    return {side: {fam: m.not_items for fam, m in table.items() if m.not_items}
            if not any(fam.startswith(("zoroark", "zorua")) for fam in table) else {} for side, table in mons.items()}


def _outran(gen: int, me: dict, other: dict, snap: dict, side: str, foe: str, event: dict) -> bool:
    """Did `me` move first although even its fastest self is slower than an uninvested `other`?"""
    import ev_infer as E
    if event["first_side"] != side or snap.get("trick_room") or snap.get("weather_unknown"):
        return False
    mine, theirs = E.move_info(gen, event["moves"][side]), E.move_info(gen, event["moves"][foe])
    if mine["priority"] != theirs["priority"] or "prio" in mine["flags"] or "prio" in theirs["flags"]:
        return False
    my_options = E._speed_options(gen, me, snap, side, mine["cat"], mine["type"], False)
    their_options = E._speed_options(gen, other, snap, foe, theirs["cat"], theirs["type"], False)
    fastest = E._raw_speed_range(gen, me["species"], me.get("level", 100))[1]
    plain = E.calc_stat(E.species_info(gen, other["species"])[0][5], 0, 31, other.get("level", 100), 1.0)
    return max(E._eff_speed(fastest, me["boosts"].get("spe", 0), m) for m, _ in my_options) < \
        min(E._eff_speed(plain, other["boosts"].get("spe", 0), m) for m, _ in their_options)


def scarf_seen(log_text: str, reveals: dict) -> Dict[str, Set[str]]:
    """{"p1": {families that can only have moved that early with a Choice Scarf}, "p2": ...}. reveals: what
    team_reveals.extract_reveals read from the same log. Gens 6-9; every other source of Speed rules a turn out."""
    import ev_infer
    import ev_log
    found: Dict[str, Set[str]] = {"p1": set(), "p2": set()}
    mons = {(side, family(m["species"])): m for side in found for m in reveals[side]}
    for event in ev_log.parse_game(log_text).speed_events:
        if event["gen"] not in ev_infer.SUPPORTED_GENS:
            break
        for side, foe in (("p1", "p2"), ("p2", "p1")):
            snap = event["snap"]
            me, other = snap[side], snap[foe]
            key = family(me["species"])
            known = mons.get((side, key)) or {}
            theirs = mons.get((foe, family(other["species"]))) or {}
            if me.get("item") or me.get("item_gone") or known.get("item") not in (None, "Choice Scarf") \
                    or any(f.startswith(("zoroark", "zorua", "ditto")) for s, f in mons if s == side):
                continue
            me = dict(me, item=None, item_gone=True, ability=me.get("ability") or known.get("ability"))
            item = other.get("item") or theirs.get("item")
            other = dict(other, item=item, item_gone=other.get("item_gone") or not item,
                         ability=other.get("ability") or theirs.get("ability"))
            try:
                if _outran(event["gen"], me, other, snap, side, foe, event):
                    found[side].add(key)
            except ev_infer.Unsupported:
                continue
    return found
