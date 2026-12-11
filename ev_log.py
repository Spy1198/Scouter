"""Replay log -> damage observations for ev_infer.

Pure functions, no network, no database. Singles only. Every hit that cannot be read reliably is
dropped and counted in `skips` with a reason; nothing is guessed here.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

STAT_KEYS = ("atk", "def", "spa", "spd", "spe")
WEATHER_MAP = {"RainDance": "rain", "SunnyDay": "sun", "Sandstorm": "sand", "Hail": "hail", "Snow": "snow", "Snowscape": "snow"}
TERRAIN_MAP = {"Electric Terrain": "electric", "Grassy Terrain": "grassy", "Misty Terrain": "misty",
               "Psychic Terrain": "psychic"}
_SLOT = re.compile(r"^(p[12])[a-z]?: (.*)$")
_HP = re.compile(r"^(\d+)/(\d+)(?: (\w+))?$")
_FNT = re.compile(r"^0 fnt$")
_FORME_SUFFIX_KEEP = ("Mega", "Mega-X", "Mega-Y", "Primal")


def _slot(text: str) -> Optional[Tuple[str, str]]:
    m = _SLOT.match(text.strip())
    return (m.group(1), m.group(2)) if m else None


def _tags(parts: List[str]) -> Dict[str, str]:
    out = {}
    for p in parts:
        if p.startswith("[") and "]" in p:
            k, _, v = p[1:].partition("]")
            out[k] = v.strip()
    return out


def _species(details: str) -> str:
    return details.split(",")[0].strip()


def _gender(details: str) -> Optional[str]:
    """M or F from a details string ("Nidoking, L84, M"); None for a genderless Pokemon (Showdown always shows one)."""
    return next((t.strip() for t in details.split(",")[1:] if t.strip() in ("M", "F")), None)


def _level(details: str) -> int:
    m = re.search(r", L(\d+)", details)
    return int(m.group(1)) if m else 100


def base_species(name: str) -> str:
    """Group key for 'the same Pokemon': strip battle-only formes that share one team slot."""
    try:
        from parser import normalize_forme
        name = normalize_forme(name)
    except Exception:       # pragma: no cover - parser import is optional for tests of this module
        pass
    for suffix in ("-Mega-X", "-Mega-Y", "-Mega", "-Primal", "-Blade", "-Shield"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


# moves that take half the target's current HP (rounded down, at least 1) whatever its stats
HALVING_MOVES = frozenset(("Super Fang", "Nature's Madness", "Ruination"))
# moves whose user pays a share of its max HP, logged as a plain -damage line on the user
SELF_COST_MOVES = frozenset(("Substitute", "Curse", "Belly Drum", "Fillet Away", "Clangorous Soul", "Shed Tail"))


def _may_have(gen: int, m, ability: str) -> bool:
    """Could this Pokemon have this ability (none other shown, and its species can)?"""
    if m.ability:
        return m.ability == ability
    import ev_infer
    try:
        return ability in ev_infer.species_abilities(gen, m.species)
    except ev_infer.Unsupported:
        return True


def _hides_toxic(gen: int, species: str) -> bool:
    import ev_infer
    try:
        return bool({"Magic Guard", "Poison Heal"} & set(ev_infer.species_abilities(gen, species)))
    except ev_infer.Unsupported:
        return True


def _forme_types(gen: int, species: str) -> Optional[List[str]]:
    import ev_infer
    try:
        return list(ev_infer.species_info(gen, species)[1])
    except ev_infer.Unsupported:
        return None


class Trail(list):
    """One Pokemon's HP readings in log order: {"shown": HP as logged, "via": None, or (kind, heal, types) when the
    change from the reading before is one whose size the max HP fixes (Stealth Rock, Leftovers, poison, Roost...)}.
    ev_solve follows exact HP through those changes (ev_solve.chain). memo: per-max-HP results, filled by ev_solve."""

    def __init__(self, species: str = ""):
        super().__init__()
        self.species = species                     # for its types when a change (Stealth Rock) depends on them
        self.memo: Dict[tuple, list] = {}


class _Mon:
    def __init__(self, side: str, nick: str, species: str, level: int):
        self.side, self.nick, self.species, self.level = side, nick, species, level
        self.item: Optional[str] = None            # revealed item (None = unknown)
        self.item_gone = False                     # known to hold nothing now
        self.items_seen: set = set()              # every item name the log showed it with
        self.ability: Optional[str] = None
        self.status: Optional[str] = None
        self.hp: Optional[int] = None
        self.gender: Optional[str] = None  # M / F; None when genderless (Rivalry)
        self.hurt = False                 # damaged since the turn began / it came in (Assurance)
        self.hurt_unsure = False          # only by its own move (Substitute's cost does not count): not known
        self.hp_garbled = False          # the last HP line was unreadable: hp is stale until the next one
        self.maxhp: Optional[int] = None
        self.trail = Trail(species)                       # every HP reading in order, with what changed it (see Trail)
        self.reset_volatile()
        self.transformed = False
        self.dynamaxed = False
        self.tera = False
        self.tera_type: Optional[str] = None
        self.no_choice = False        # picked two different moves in one stay: not holding a Choice item
        self.no_vest = False          # picked a status move: not holding an Assault Vest

    def reset_volatile(self):
        self.tox_stage = 0               # badly poisoned turns since it came in (Toxic's damage grows with it)
        self.boosts = {k: 0 for k in STAT_KEYS}
        self.boosts_known = True
        self.types: Optional[List[str]] = None     # None = species default
        self.roost = False
        self.glaive = False              # used Glaive Rush: takes double damage until it moves again
        self.forced_grounded = False     # Ingrain / Smack Down
        self.lifted = False              # Magnet Rise / Telekinesis
        self.paradox_spe = False         # Protosynthesis / Quark Drive is raising Speed (the log names the stat)
        self.paradox: Optional[str] = None   # the stat Protosynthesis / Quark Drive is raising
        self.flash_fire = False
        self.autotomized = False         # weight no longer the species' own
        self.fallen = 0                  # Supreme Overlord's count, fixed on switch-in
        self.last_move: Optional[str] = None
        self.stay_moves: set = set()
        self.repeat = 0                            # consecutive uses of last_move


class GameParse:
    def __init__(self):
        self.gen: Optional[int] = None
        self.players: Dict[str, str] = {}
        self.teams: Dict[str, List[str]] = {"p1": [], "p2": []}
        self.exact_hp = False
        self.singles = True
        self.observations: List[dict] = []
        self.speed_events: List[dict] = []     # who moved first in a turn, with both Pokemon as the turn began
        # for ev_solve only: every single hit (KOs and each hit of a multi-hit move included) and HP changes of a
        # known share of max HP (Leftovers, recovery moves, Stealth Rock...)
        self.hits: List[dict] = []
        self.passive: List[dict] = []
        self.skips: Counter = Counter()
        self.game_skip_reason: Optional[str] = None


def _is_status(gen: Optional[int], move: str) -> bool:
    import ev_infer
    if gen not in ev_infer.SUPPORTED_GENS:
        return False
    try:
        return ev_infer.move_info(gen, move)["cat"] == "N"
    except ev_infer.Unsupported:
        return False


# a game with any of these can move items around or hide who is who: nothing is deduced from the moves picked
_ITEM_SWAPS = ("|Trick|", "|Switcheroo|", "|Embargo|", "|Mimic|", "|Thief|", "|Covet|", "|Bestow|",
               "ability: Pickpocket", "ability: Magician", "Zoroark", "Zorua")


def parse_game(log_text: str, game_id: Optional[str] = None) -> GameParse:
    g = GameParse()
    if not log_text:
        g.game_skip_reason = "empty log"
        return g
    lines = log_text.split("\n")
    mons: Dict[Tuple[str, str], _Mon] = {}
    active: Dict[str, Optional[_Mon]] = {"p1": None, "p2": None}
    weather: Optional[str] = None
    weather_unknown = False
    terrain: Optional[str] = None
    pseudo = set()                          # Gravity, Wonder Room, Magic Room
    screens = {"p1": set(), "p2": set()}
    tailwind = {"p1": False, "p2": False}
    prev_cmd = ""
    spikes: Dict[str, int] = {}              # Spikes layers on each side (their damage depends on it)
    turn_snap: Optional[dict] = None         # both active Pokemon + field when the turn began
    turn_actions: List[dict] = []
    acted: set = set()                       # sides that have moved, switched or lost their go this turn
    switched_in: set = set()                 # sides whose Pokemon came in since the turn began (Bolt Beak)
    pursued: set = set()                     # sides whose switch Pursuit is catching
    turn_dirty = False                       # something happened that makes the move order unreadable
    stolen_eaters: set = set()               # mons that just ate a berry they stole (Bug Bite / Pluck): not their own item
    turn = 0
    ctx: Optional[dict] = None
    last_mover: Optional[Tuple[object, str]] = None    # (Pokemon, move) of the latest move line
    illusion_seen = False

    by_nick: Dict[Tuple[str, str], _Mon] = {}    # (side, nickname) -> the Pokemon last switched in under that name
    traps: List[tuple] = []     # (passive event, trail, index, trapper, its item then): partial-trap damage to size

    def get_mon(side: str, nick: str) -> Optional[_Mon]:
        cur = active.get(side)
        if cur is not None and cur.nick == nick:     # the active one wins: two team members may share a nickname
            return cur
        return by_nick.get((side, nick))

    def holder(slot_text: str, tags: Dict[str, str]) -> Optional[_Mon]:
        src = tags.get("of") or slot_text
        s = _slot(src)
        return get_mon(*s) if s else None

    views: List[Tuple[dict, _Mon]] = []

    def view(m: _Mon) -> dict:
        seen = {"species": m.species, "level": m.level, "item": m.item, "item_gone": m.item_gone,
                "ability": m.ability, "status": m.status, "boosts": dict(m.boosts), "types": list(m.types) if m.types else None,
                "hp": None if m.hp_garbled else m.hp, "maxhp": m.maxhp, "repeat": m.repeat,
                "forced_grounded": m.forced_grounded, "lifted": m.lifted, "paradox_spe": m.paradox_spe,
                "paradox": m.paradox, "flash_fire": m.flash_fire, "fallen": m.fallen, "autotomized": m.autotomized, "tera_type": m.tera_type,
                "boosts_known": m.boosts_known, "dynamaxed": m.dynamaxed, "transformed": m.transformed, "gender": m.gender}
        views.append((seen, m))
        return seen

    def close_ctx():
        nonlocal ctx
        c, ctx = ctx, None
        if not c:
            return
        att, dfn = c["att"], c["dfn"]
        plain = c["plain"]
        if not plain:
            return
        keep_hits(c)
        if len(plain) > 1 or c["hitcount"]:
            g.skips["multi-hit move"] += 1
            return
        dmg_mon, hp_after, maxhp_after = plain[0]
        if dmg_mon is not dfn and dmg_mon is not None:
            dfn = dmg_mon
        if att is None or dfn is None or att is dfn:
            return
        reasons = []
        if g.gen not in (6, 7, 8, 9):
            reasons.append(f"gen{g.gen} not supported yet")
        if c["substitute"]:
            reasons.append("substitute")
        if c["endure"]:
            reasons.append("sash/sturdy/endure")
        if c["weaken_berry"]:
            reasons.append("resist berry")
        if c["disguise"]:
            reasons.append("disguise/ice face")
        if hp_after <= 0:
            reasons.append("KO (damage capped by remaining HP)")
        elif hp_after == 1:
            reasons.append("left at 1 HP (False Swipe / Hold Back / Endure cap the damage)")
        if c["hp_before"] is None or maxhp_after is None:
            reasons.append("HP before hit unknown")
        if not att.boosts_known or not dfn.boosts_known:
            reasons.append("boosts unknown (swap/copy/baton pass)")
        if c["glaive"]:
            reasons.append("target is under Glaive Rush's drawback (double damage)")
        if att.transformed or dfn.transformed:
            reasons.append("transform")
        if att.dynamaxed or dfn.dynamaxed:
            reasons.append("dynamax")
        if att.tera or dfn.tera:
            reasons.append("tera")
        fld = c["field"]
        if fld["weather_unknown"]:
            reasons.append("unsupported weather")
        if c["wonder"] or fld["magic_room"]:
            reasons.append("wonder/magic room")
        if c["zoroark"]:
            reasons.append("illusion possible (Zoroark in a team)")
        if reasons:
            for r in reasons:
                g.skips[r] += 1
            return
        obs = {
            "gen": g.gen, "turn": turn, "att_side": att.side, "def_side": dfn.side,
            "att": c["att_view"], "dfn": c["dfn_view"],
            "move": c["move"], "crit": c["crit"],
            "weather": fld["weather"], "terrain": fld["terrain"], "gravity": fld["gravity"],
            "screens_def": fld["screens_def"],
            "dmg": c["hp_before"] - hp_after, "hp_before": c["hp_before"], "hp_after": hp_after,
            "maxhp": maxhp_after, "exact": g.exact_hp,
            "att_recoil_life_orb": c["life_orb_recoil"],
            "att_hp": c["att_hp0"], "att_maxhp": c["att_maxhp0"],
            "knock_off_item": c["knocked"], "sticky_hold": c["sticky"], "att_fainted": c.get("att_fainted", False),
        }
        obs["game"] = game_id
        g.observations.append(obs)

    def keep_hits(c):
        att, dfn, fld = c["att"], c["dfn"], c["field"]
        if att is None or dfn is None or att is dfn or g.gen not in (6, 7, 8, 9):
            return
        if (c["substitute"] or c["endure"] or c["weaken_berry"] or c["disguise"] or c["glaive"] or c["wonder"]
                or c["zoroark"] or fld["weather_unknown"] or fld["magic_room"] or not att.boosts_known
                or not dfn.boosts_known or att.transformed or dfn.transformed or att.dynamaxed or dfn.dynamaxed
                or att.tera_type == "Stellar" or "Terapagos" in att.species + dfn.species):
            return
        for number, h in enumerate(c["each"], 1):
            if h["hp0"] is None or h["maxhp"] is None or h["hp1"] == 1:
                continue
            g.hits.append({
                "gen": g.gen, "game": game_id, "turn": turn, "att_side": att.side, "def_side": dfn.side,
                "att": c["att_view"], "dfn": c["dfn_view"], "move": c["move"], "crit": h["crit"],
                "hit_no": number, "eff": c.get("eff", 0),
                "weather": fld["weather"], "terrain": fld["terrain"], "gravity": fld["gravity"],
                "screens_def": fld["screens_def"], "hp_before": h["hp0"], "hp_after": h["hp1"], "maxhp": h["maxhp"],
                "exact": g.exact_hp, "att_recoil_life_orb": c["life_orb_recoil"], "knock_off_item": c["knocked"],
                "att_fainted": c.get("att_fainted", False),
                "sticky_hold": c["sticky"], "trail": h["trail"], "at": h["at"]})

    for raw in lines:
        if not raw.startswith("|"):
            continue
        parts = raw.split("|")
        if len(parts) < 2:
            continue
        cmd = parts[1]
        before, prev_cmd = prev_cmd, cmd      # the line before this one (blank separator lines are skipped above)
        tags = _tags(parts[2:])
        if cmd == "-activate" and len(parts) > 3 and parts[3].strip() == "move: Court Change":
            # Court Change swaps the two sides' hazards and screens
            screens["p1"], screens["p2"] = screens["p2"], screens["p1"]
            tailwind["p1"], tailwind["p2"] = tailwind["p2"], tailwind["p1"]
            spikes["p1"], spikes["p2"] = spikes.get("p2", 0), spikes.get("p1", 0)
        if cmd in ("switch", "drag") and "from" not in tags:
            turn_dirty = True                # a voluntary switch / forced drag changes who acts
        elif cmd in ("cant", "detailschange", "-mega", "-burst", "replace"):
            turn_dirty = True
        elif cmd == "-activate" and len(parts) > 3 and any(k in parts[3] for k in (
                "Quick Claw", "Quick Draw", "Custap", "Quash", "After You", "Instruct", "Dancer")):
            turn_dirty = True

        # --- terminators for the current move context
        # a blank line or a timestamp marks the end of an action block (residual effects and future moves come after it)
        if ctx is not None and cmd in ("", "t:", "move", "switch", "drag", "turn", "upkeep", "cant", "win", "tie", "replace", "detailschange"):
            close_ctx()
        if cmd == "replace":
            illusion_seen = True     # Zoroark/Zorua dropped its disguise: earlier species names in this game were wrong

        if cmd == "gen" and len(parts) > 2:
            try:
                g.gen = int(parts[2])
            except ValueError:
                pass
        elif cmd == "gametype" and len(parts) > 2:
            if parts[2] != "singles":
                g.singles = False
                g.game_skip_reason = f"gametype {parts[2]} (singles only)"
        elif cmd == "player" and len(parts) > 3 and parts[2] in ("p1", "p2"):
            g.players[parts[2]] = parts[3]
        elif cmd == "poke" and len(parts) > 3:
            sp = _species(parts[3])
            if parts[2] in g.teams:
                g.teams[parts[2]].append(sp)
        elif cmd == "turn" and len(parts) > 2:
            try:
                turn = int(parts[2])
            except ValueError:
                pass
            for m in mons.values():
                m.roost = False
            turn_actions, turn_dirty = [], False
            acted, pursued, switched_in = set(), set(), set()
            for m in mons.values():
                m.hurt = m.hurt_unsure = False
            if active["p1"] is not None and active["p2"] is not None:
                turn_snap = {"p1": view(active["p1"]), "p2": view(active["p2"]), "tailwind": dict(tailwind),
                             "trick_room": "Trick Room" in pseudo, "weather": weather, "weather_unknown": weather_unknown,
                             "terrain": terrain, "gravity": "Gravity" in pseudo}
            else:
                turn_snap = None
        elif cmd in ("switch", "drag") and len(parts) > 4:
            s = _slot(parts[2])
            if not s:
                continue
            side, nick = s
            details = parts[3]
            sp = _species(details)
            key = (side, nick, base_species(sp))       # same nickname + different species = different Pokemon
            m = mons.get(key)
            if m is None:
                m = _Mon(side, nick, sp, _level(details))
                mons[key] = m
            else:
                m.species = sp
            m.gender = _gender(details)
            by_nick[(side, nick)] = m
            old = active.get(side)
            if old is not None and old is not m:
                old.reset_volatile() if False else None
            active[side] = m
            m.reset_volatile()
            acted.add(side)
            switched_in.add(side)
            m.hurt = m.hurt_unsure = False
            if ", tera:" in details:           # a terastallized Pokemon switching back in, maybe under a new forme name
                m.tera, m.tera_type = True, details.split(", tera:")[1].split(",")[0].strip()
            hm = _HP.match(parts[4].strip())
            if hm:
                m.hp, m.maxhp = int(hm.group(1)), int(hm.group(2))
                m.hp_garbled = False
                m.status = hm.group(3)
                # HP may have changed unseen while it was out (Regenerator); the same reading means it did not
                last = m.trail[-1]["shown"] if m.trail else None
                same = last is not None and last == m.hp and m.hp > 0
                # higher than when it left: nothing but Regenerator (1/3 of max HP, gen 5+) heals a Pokemon that is out
                regen = last is not None and 0 < last < m.hp and g.gen >= 5
                m.trail.append({"shown": m.hp, "via": ("unchanged", True, None) if same else
                                ("regenerator", True, None) if regen else None})
                if m.maxhp != 100:
                    g.exact_hp = True
            elif m is not None and len(parts) > 4 and parts[4].strip():
                m.trail.append({"shown": None, "via": None})    # a garbled HP ("50/100g"): the chain breaks here
            if side in screens and False:
                pass
        elif cmd in ("detailschange", "-formechange") and len(parts) > 3:
            s = _slot(parts[2])
            m = get_mon(*s) if s else None
            if m is not None:
                m.species = _species(parts[3])
                m.types = None
        elif cmd == "-transform" and len(parts) > 2:
            s = _slot(parts[2])
            m = get_mon(*s) if s else None
            if m is not None:
                m.transformed = True
        elif cmd == "-terastallize" and len(parts) > 2:
            s = _slot(parts[2])
            m = get_mon(*s) if s else None
            if m is not None:
                m.tera = True
                m.tera_type = parts[3].strip() if len(parts) > 3 else None
        elif cmd == "cant" and len(parts) > 2 and _slot(parts[2]):
            acted.add(_slot(parts[2])[0])
        elif cmd == "move" and len(parts) > 4:
            stolen_eaters.clear()
            s = _slot(parts[2])
            d = _slot(parts[4]) if parts[4] else None
            att = get_mon(*s) if s else None
            dfn = get_mon(*d) if d else None
            move = parts[3]
            last_mover = (att, move)
            if turn_snap is not None and len(turn_actions) < 2 and s:
                if "from" in tags and tags["from"] != "lockedmove":
                    turn_dirty = True        # a called / copied move: its priority is not the one on the move line
                elif not turn_dirty:
                    turn_actions.append({"side": s[0], "move": move})
                    if len(turn_actions) == 2:
                        a1, a2 = turn_actions
                        if a1["side"] != a2["side"]:
                            g.speed_events.append({
                                "game": game_id, "gen": g.gen, "turn": turn, "exact": g.exact_hp,
                                "first_side": a1["side"], "second_side": a2["side"],
                                "moves": {a1["side"]: a1["move"], a2["side"]: a2["move"]}, "snap": turn_snap})
            if att is not None and "from" not in tags and not (att.dynamaxed or att.transformed or att.item_gone) and move != "Struggle" and "Magic Room" not in pseudo:
                att.stay_moves.add(move)               # a move its player picked
                att.no_choice = att.no_choice or len(att.stay_moves) > 1
                att.no_vest = att.no_vest or _is_status(g.gen, move)
            if att is not None:
                att.glaive = False
                if move == "Glaive Rush":
                    att.glaive = True
                if att.last_move == move:
                    att.repeat += 1
                else:
                    att.last_move, att.repeat = move, 0
            moved_last = dfn is not None and dfn.side in acted
            # Bolt Beak / Fishious Rend double against a target that has not acted yet or came in this turn
            target_first = dfn is not None and (dfn.side not in acted or dfn.side in switched_in)
            target_hurt = None if dfn is None else True if dfn.hurt else None if dfn.hurt_unsure else False
            if s:
                acted.add(s[0])
            if att is None or dfn is None or att is dfn or "miss" in tags:
                ctx = None
                continue
            ctx = {"att": att, "dfn": dfn, "move": move, "plain": [], "each": [], "crit_next": False, "crit": False, "hitcount": False,
                   "substitute": False, "endure": False, "weaken_berry": False, "disguise": False,
                   "life_orb_recoil": False, "hp_before": None if dfn.hp_garbled else dfn.hp, "att_view": view(att), "dfn_view": view(dfn),
                   "glaive": dfn.glaive, "knocked": None, "sticky": False, "att_hp0": att.hp, "att_maxhp0": att.maxhp,
                   # field state NOW: end-of-turn lines (terrain/weather/screens ending) arrive before the block closes
                   "field": {"weather": weather, "weather_unknown": weather_unknown, "terrain": terrain,
                             "gravity": "Gravity" in pseudo, "magic_room": "Magic Room" in pseudo,
                             "screens_def": sorted(screens[dfn.side])},
                   "wonder": "Wonder Room" in pseudo,
                   "zoroark": any(t.startswith(("Zoroark", "Zorua")) for t in g.teams["p1"] + g.teams["p2"])}
            ctx["att_view"].update(moved_last=moved_last, target_first=target_first, target_hurt=target_hurt, pursuit=move == "Pursuit" and dfn.side in pursued)
        elif cmd in ("-supereffective", "-resisted") and ctx is not None:
            ctx["eff"] = 1 if cmd == "-supereffective" else -1
        elif cmd == "-crit" and ctx is not None:
            ctx["crit"] = ctx["crit_next"] = True
        elif cmd == "-hitcount" and ctx is not None:
            ctx["hitcount"] = True
        elif cmd == "-activate" and len(parts) > 3 and parts[3] == "move: Pursuit" and _slot(parts[2]):
            pursued.add(_slot(parts[2])[0])
        elif cmd == "-activate" and ctx is not None and len(parts) > 3:
            what = parts[3]
            if "Substitute" in what:
                ctx["substitute"] = True
            if "Endure" in what or "Sturdy" in what or "Focus Sash" in what or "Focus Band" in what:
                ctx["endure"] = True
            if "Disguise" in what or "Ice Face" in what:
                ctx["disguise"] = True
            if "Sticky Hold" in what:
                ctx["sticky"] = True
        elif cmd == "-end" and ctx is not None and len(parts) > 3 and "Substitute" in parts[3]:
            ctx["substitute"] = True
        elif cmd == "-end" and len(parts) > 3 and parts[3] in ("Protosynthesis", "Quark Drive"):
            s = _slot(parts[2])
            m = get_mon(*s) if s else None
            if m is not None:
                m.paradox_spe, m.paradox = False, None
        elif cmd == "-end" and len(parts) > 3 and parts[3] == "ability: Flash Fire":
            s = _slot(parts[2])
            m = get_mon(*s) if s else None
            if m is not None:
                m.flash_fire = False
        elif cmd == "-end" and len(parts) > 3 and ("Magnet Rise" in parts[3] or "Telekinesis" in parts[3]):
            s_ = _slot(parts[2])
            m_ = get_mon(*s_) if s_ else None
            if m_ is not None:
                m_.lifted = False
        elif cmd in ("-damage", "-heal", "-sethp") and len(parts) > 3:
            s = _slot(parts[2])
            m = get_mon(*s) if s else None
            hpf = parts[3].strip()
            fm = _FNT.match(hpf)
            hm = _HP.match(hpf)
            hp = maxhp = None
            if fm:
                hp = 0
            elif hm:
                hp, maxhp = int(hm.group(1)), int(hm.group(2))
                if m is not None:
                    m.status = hm.group(3) or m.status
            from_tag = tags.get("from")
            if m is not None and hm and from_tag in ("move: Healing Wish", "move: Lunar Dance"):
                m.status = hm.group(3)            # these cure status too (the log shows no -curestatus)
            if from_tag and from_tag.startswith(("item:", "ability:")):
                h = holder(parts[2], tags)
                name = from_tag.split(":", 1)[1].strip()
                if h is not None:
                    if from_tag.startswith("item:"):
                        # a berry's own heal line follows the line that says it was eaten: it is not held any more
                        if h not in stolen_eaters and not name.endswith("Berry"):
                            h.item, h.item_gone = name, False
                        h.items_seen.add(name)
                    else:
                        h.ability = name
            via = None
            badly = m is not None and from_tag == "psn" and cmd == "-damage" and (hm and hm.group(3) == "tox" or m.status == "tox")
            if badly:
                # badly poisoned: n/16 of max HP on its n-th turn in (the count restarts on switching in, gen 3+);
                # counted even when the HP line is garbled, or every later turn would be sized one short
                m.tox_stage = min(15, m.tox_stage + 1)
            if m is not None and m.hp is not None and hp is not None and m.maxhp and not m.dynamaxed:
                kind = from_tag
                if kind is None and cmd == "-heal" and "silent" not in tags and last_mover is not None and last_mover[0] is m:
                    # (a [silent] heal is a Leech Seed drain for the seeder, not its last move)
                    kind = "move: " + last_mover[1]
                if kind == "move: Wish" and g.gen >= 5 and tags.get("wisher") == m.nick:
                    kind = "selfwish"                    # half its own max HP (a teammate's Wish is unknown)
                trap = None
                if kind and "partiallytrapped" in tags and cmd == "-damage" and g.gen >= 6:
                    # 1/8 of max HP a turn, 1/6 if the trapper held Binding Band: sized at the end, once its item is known
                    trap = active.get("p2" if m.side == "p1" else "p1")
                if kind is None and cmd == "-damage" and last_mover is not None and last_mover[0] is m \
                        and last_mover[1] in SELF_COST_MOVES and before in ("move", "-start") \
                        and (last_mover[1] != "Curse" or before == "-start"):
                    # right after the move line (or its -start): not a Future Sight landing after a plain Curse
                    kind = "cost: " + last_mover[1]      # Substitute's quarter, Belly Drum's half... (ev_solve sizes it)
                if kind == "brn" and _may_have(g.gen, m, "Heatproof"):
                    kind = "brn (Heatproof?)"            # Heatproof halves it: size not known
                if badly:
                    # Magic Guard / Poison Heal hide Toxic's turns (the count still grows): after losing the ability
                    # the first damage is several sixteenths, so for those species the count is not known
                    hidden = _hides_toxic(g.gen, m.species) or _hides_toxic(g.gen, m.trail.species)   # (before a Mega)
                    kind = f"tox{m.tox_stage}" if g.gen >= 3 and not hidden else "tox"
                if kind in ("move: Synthesis", "move: Moonlight", "move: Morning Sun") and g.gen >= 3 \
                        and not weather_unknown and m.item != "Utility Umbrella":
                    kind += "@" + (weather or "none")      # the weather sets its size
                if kind == "Spikes" and spikes.get(m.side):
                    kind = f"spikes{spikes[m.side]}"     # its size depends on the layers
                if kind:
                    types = [m.tera_type] if m.tera_type not in (None, "Stellar") else list(m.types) if m.types else None
                    if types is None and m.species != m.trail.species:
                        types = _forme_types(g.gen, m.species)   # a Mega / forme change: not the trail's own types
                    g.passive.append({"gen": g.gen, "side": m.side, "species": m.species, "kind": kind,
                                      "heal": cmd == "-heal", "hp_before": m.hp, "hp_after": hp, "maxhp": m.maxhp,
                                      "exact": g.exact_hp, "types": types, "status": m.status,
                                      "trail": m.trail, "at": len(m.trail)})
                    if cmd in ("-damage", "-heal"):
                        via = (kind, cmd == "-heal", types)
                    if trap is not None:
                        traps.append((g.passive[-1], m.trail, len(m.trail), trap,
                                      "none" if trap.item_gone else trap.item))
            if cmd == "-damage" and m is not None:
                if from_tag is None and ctx is not None and m is ctx["att"]:
                    m.hurt_unsure = True          # its own move's cost (Substitute...) does not count; recoil would
                else:
                    m.hurt = True
            if cmd == "-damage" and ctx is not None:
                if from_tag is None and m is not None and m is ctx["dfn"] and hp is None:
                    ctx["crit_next"] = False      # a garbled HP ("50/100g"): not a KO, and its size is unknown
                elif from_tag is None and m is not None and m is ctx["dfn"]:
                    ctx["each"].append({"hp0": None if m.hp_garbled else m.hp, "hp1": hp if hp is not None else 0, "crit": ctx["crit_next"],
                                        "maxhp": maxhp or m.maxhp, "trail": m.trail, "at": len(m.trail)})
                    ctx["crit_next"] = False
                    ctx["plain"].append((m, hp if hp is not None else 0, maxhp or (m.maxhp if m else None)))
                elif from_tag == "item: Life Orb" and m is ctx["att"]:
                    ctx["life_orb_recoil"] = True
                if m is not None and m is ctx["att"] and hp == 0:
                    ctx["att_fainted"] = True      # (Rough Skin, Rocky Helmet...): Knock Off then removes nothing
            if cmd == "-damage" and via is None and from_tag is None and ctx is not None and m is ctx["dfn"] \
                    and ctx["move"] in HALVING_MOVES and m.hp is not None and m.maxhp and not m.dynamaxed:
                via = ("halved", False, None)     # half its current HP, rounded down (at least 1): chained exactly
            if m is not None and hp is not None:
                m.hp, m.hp_garbled = hp, False
                if maxhp is not None:
                    m.maxhp = maxhp
                if cmd in ("-damage", "-heal", "-sethp"):
                    m.trail.append({"shown": hp, "via": via})
            elif m is not None and cmd in ("-damage", "-heal", "-sethp"):
                m.trail.append({"shown": None, "via": None})    # an HP the log garbles ("50/100g"): the chain breaks
                m.hp_garbled = True                              # and the next hit's starting HP is unknown
            if cmd == "-sethp" and len(parts) > 5 and _slot(parts[4]):
                # old logs: |-sethp|TARGET|HP|USER|HP|[from] move: Pain Split sets both on one line
                m2 = get_mon(*_slot(parts[4]))
                h2 = _HP.match(parts[5].strip())
                if m2 is not None:
                    m2.trail.append({"shown": int(h2.group(1)) if h2 else None, "via": None})
                    if h2:
                        m2.hp, m2.hp_garbled = int(h2.group(1)), False
        elif cmd == "-enditem" and len(parts) > 3:
            s = _slot(parts[2])
            m = get_mon(*s) if s else None
            name = parts[3]
            if m is not None:
                m.item, m.item_gone = None, True
                m.items_seen.add(name)
                if tags.get("from") == "stealeat" and tags.get("of"):
                    so = _slot(tags["of"])
                    eater = get_mon(*so) if so else None
                    if eater is not None:
                        stolen_eaters.add(eater)
                if ctx is not None and m is ctx["dfn"]:
                    if tags.get("from") == "move: Knock Off":
                        ctx["knocked"] = name
                    elif ctx["move"] == "Knock Off" and ctx["knocked"] is None:
                        # used up by the hit itself (Weakness Policy, a berry): held when Knock Off's power was set
                        ctx["knocked"] = name
                    if "weaken" in tags:
                        ctx["weaken_berry"] = True
                    if name in ("Focus Sash", "Focus Band"):
                        ctx["endure"] = True
                if "Room" in name:
                    pass
        elif cmd == "-item" and len(parts) > 3:
            s = _slot(parts[2])
            m = get_mon(*s) if s else None
            if m is not None:
                m.item, m.item_gone = parts[3], False
                m.items_seen.add(parts[3])
        elif cmd in ("-ability", "-endability") and len(parts) > 2:
            s = _slot(parts[2])
            m = get_mon(*s) if s else None
            if m is not None:
                if cmd == "-ability" and len(parts) > 3:
                    m.ability = parts[3]
                else:
                    m.ability = "(suppressed)"
        elif cmd == "-status" and len(parts) > 3:
            s = _slot(parts[2])
            m = get_mon(*s) if s else None
            if m is not None:
                m.status = parts[3]
                m.tox_stage = 0
        elif cmd in ("-curestatus",) and len(parts) > 2:
            s = _slot(parts[2])
            m = get_mon(*s) if s else None
            if m is not None:
                m.status = None
        elif cmd == "-boost" and len(parts) > 4:
            _boost(get_mon, parts, +1)
        elif cmd == "-unboost" and len(parts) > 4:
            _boost(get_mon, parts, -1)
        elif cmd == "-setboost" and len(parts) > 4:
            s = _slot(parts[2])
            m = get_mon(*s) if s else None
            if m is not None and parts[3] in m.boosts:
                m.boosts[parts[3]] = int(parts[4])
        elif cmd in ("-clearboost", "-clearpositiveboost", "-clearnegativeboost") and len(parts) > 2:
            s = _slot(parts[2])
            m = get_mon(*s) if s else None
            if m is not None:
                for k in m.boosts:
                    if cmd == "-clearboost" or (cmd == "-clearpositiveboost" and m.boosts[k] > 0) or \
                            (cmd == "-clearnegativeboost" and m.boosts[k] < 0):
                        m.boosts[k] = 0
        elif cmd == "-clearallboost":
            for m in mons.values():
                for k in m.boosts:
                    m.boosts[k] = 0
        elif cmd in ("-swapboost", "-copyboost", "-invertboost", "-restoreboost") and len(parts) > 2:
            for i in (2, 3):
                if len(parts) > i:
                    s = _slot(parts[i])
                    m = get_mon(*s) if s else None
                    if m is not None:
                        m.boosts_known = False
        elif cmd == "-start" and len(parts) > 3:
            s = _slot(parts[2])
            m = get_mon(*s) if s else None
            what = parts[3]
            if m is not None:
                if what.lower() in ("dynamax",):
                    m.dynamaxed = True
                    turn_dirty = True
                elif what.startswith(("protosynthesis", "quarkdrive")):
                    m.paradox = what[-3:]
                    m.paradox_spe = what.endswith("spe")
                elif what == "Autotomize":
                    m.autotomized = True
                elif what == "ability: Flash Fire":
                    m.flash_fire = True
                elif what.startswith("fallen") and what[6:].isdigit():
                    m.fallen = int(what[6:])
                elif what == "typechange" and len(parts) > 4:
                    m.types = [t.strip() for t in parts[4].split("/")]
                    if ctx is not None and ctx["att"] is m:      # Protean / Libero: the new type counts for this very hit
                        ctx["att_view"]["types"] = list(m.types)
                elif what == "typeadd" and len(parts) > 4:
                    m.types = (m.types or []) + [parts[4].strip()]
                elif what in ("move: Ingrain", "Ingrain", "Smack Down", "move: Smack Down"):
                    m.forced_grounded = True
                elif what in ("Magnet Rise", "move: Magnet Rise", "Telekinesis", "move: Telekinesis"):
                    m.lifted = True
                elif what in ("move: Power Trick", "Power Trick", "move: Power Split", "move: Guard Split"):
                    m.boosts_known = False
        elif cmd == "-singleturn" and len(parts) > 3 and "Roost" in parts[3]:
            s = _slot(parts[2])
            m = get_mon(*s) if s else None
            if m is not None:
                m.roost = True
        elif cmd == "-weather" and len(parts) > 2:
            w = parts[2]
            if w == "none":
                weather, weather_unknown = None, False
            elif w in WEATHER_MAP:
                weather, weather_unknown = WEATHER_MAP[w], False
            else:
                weather, weather_unknown = None, True
        elif cmd == "-fieldstart" and len(parts) > 2:
            name = parts[2].replace("move: ", "").strip()
            if name in TERRAIN_MAP:
                terrain = TERRAIN_MAP[name]
            elif name in ("Gravity", "Wonder Room", "Magic Room", "Trick Room"):
                pseudo.add(name)
        elif cmd == "-fieldend" and len(parts) > 2:
            name = parts[2].replace("move: ", "").strip()
            if name in TERRAIN_MAP:
                terrain = None
            else:
                pseudo.discard(name)
        elif cmd == "-sidestart" and len(parts) > 3:
            side = parts[2].split(":")[0].strip()
            name = parts[3].replace("move: ", "").strip()
            if side in screens and name in ("Reflect", "Light Screen", "Aurora Veil"):
                screens[side].add(name)
            if side in tailwind and name == "Tailwind":
                tailwind[side] = True
            if name == "Spikes":
                spikes[side] = min(3, spikes.get(side, 0) + 1)
        elif cmd == "-sideend" and len(parts) > 3:
            side = parts[2].split(":")[0].strip()
            name = parts[3].replace("move: ", "").strip()
            if name == "Spikes":
                spikes[side] = 0
            if side in screens:
                screens[side].discard(name)
                if ctx is not None and ctx["dfn"].side == side and "[from]" not in raw:
                    # Brick Break / Psychic Fangs / Raging Bull break the screens before their damage
                    ctx["field"]["screens_def"] = sorted(screens[side])
            if side in tailwind and name == "Tailwind":
                tailwind[side] = False
        elif cmd == "-message":
            pass

        # roost / types adjust at context creation time: handled when building the views
        if cmd == "move" and ctx is not None:
            for key, mon in (("att_view", ctx["att"]), ("dfn_view", ctx["dfn"])):
                if mon.roost and ctx[key].get("types") is None:
                    ctx[key]["roost"] = True
        if cmd == "-activate" and ctx is not None:
            pass

    close_ctx()
    if illusion_seen and (g.observations or g.speed_events):
        g.skips["illusion (Zoroark/Zorua revealed)"] += len(g.observations)
        g.observations, g.speed_events, g.hits, g.passive = [], [], [], []
    swaps = any(word in log_text for word in _ITEM_SWAPS)
    if not swaps:
        for seen, m in views:
            seen["no_choice"], seen["no_vest"] = m.no_choice, m.no_vest
    for event, trail, index, trapper, item in traps:
        if item is None and not swaps and trapper.items_seen:
            # shown later on: with no item swaps it held that item all game (a restored berry is no Binding Band)
            item = "Binding Band" if "Binding Band" in trapper.items_seen else "other"
        if item is not None and index < len(trail) and trail[index].get("via"):
            event["kind"] = "trap6" if item == "Binding Band" else "trap8"
            trail[index]["via"] = (event["kind"],) + tuple(trail[index]["via"][1:])
    return g


def _boost(get_mon, parts, sign):
    s = _slot(parts[2])
    m = get_mon(*s) if s else None
    if m is None or parts[3] not in m.boosts:
        return
    try:
        n = int(parts[4])
    except ValueError:
        return
    m.boosts[parts[3]] = max(-6, min(6, m.boosts[parts[3]] + sign * n))
