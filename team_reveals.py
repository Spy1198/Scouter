"""What one replay log actually shows about each side's team, and species-name helpers for team grouping.

Pure functions, no network, no database. Only what the log shows is recorded: a move called by another move or
ability, an item handed over by Trick, an ability copied by Trace and so on are never credited to the wrong set.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional


def to_id(text: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


# Bases whose formes are one team member for matching: cosmetic formes, battle formes, and formes team preview hides.
_COLLAPSE = frozenset("""alcremie arceus burmy castform cherrim cramorant deerling dudunsparce eiscue florges flabebe
furfrou gastrodon genesect gourgeist greninja keldeo magearna maushold meloetta mimikyu minior morpeko pikachu
polteageist poltchageist pumpkaboo sawsbuck shellos silvally sinistea sinistcha squawkabilly tatsugiri unown
urshifu vivillon wishiwashi xerneas zacian zamazenta zarude aegislash palafin""".split())
# Of those, formes that are really different sets: once a log shows the forme, a different one does not match.
STRICT_FORMES = frozenset(("urshifu",))
_BATTLE_SUFFIX = re.compile(r"-(mega(-[xy])?|primal|tera|stellar|terastal|crowned|zen|hero|school|busted|blade)$", re.I)
_HYPHEN_NAMES = ("porygonz", "hooh", "wochien", "chienpao", "tinglu", "chiyu", "jangmoo", "hakamoo", "kommoo")


def strip_battle_forme(name: str) -> str:
    name = (name or "").strip()
    if name.endswith("-*"):
        name = name[:-2]
    while True:
        short = _BATTLE_SUFFIX.sub("", name)
        if short == name:                    # "Ogerpon-Teal" is how the log names plain Ogerpon after Tera
            return "Ogerpon" if name == "Ogerpon-Teal" else name
        name = short


def family(name: str) -> str:
    """Id under which two spellings of one team member are the same ('Urshifu-Rapid-Strike' and 'Urshifu-*')."""
    name = strip_battle_forme(name)
    if "-" not in name or to_id(name).startswith(_HYPHEN_NAMES):
        return to_id(name)
    base = to_id(name.split("-", 1)[0])
    return base if base in _COLLAPSE else to_id(name)


def move_id(name: str) -> str:
    mid = to_id(name)
    return "hiddenpower" if mid.startswith("hiddenpower") else "return" if mid.startswith("return") else mid


_SLOT = re.compile(r"^(p[12])([a-d])?: (.*)$")
_OF_HOLDS = ("-damage", "-status", "-weather", "-fieldstart")  # "[from] ability/item: X|[of] mon": that mon has it


# Lines by which a switch-in is over: any entry-hazard damage it was going to take has been printed.
_ENTRY_OVER = frozenset(("move", "cant", "turn", "upkeep", "win", "tie"))
_BOOTS_GEN = 8
# abilities a Pokemon only gets during the battle, never the set's own
_BATTLE_ABILITIES = ("Embody Aspect", "Tera Shell", "Teraform Zero")

# The attack a Z-Crystal turns a move into, and the crystal that gives away.
_Z_TYPES = {"Normal": ("Normalium Z", "Breakneck Blitz"), "Fighting": ("Fightinium Z", "All-Out Pummeling"),
            "Flying": ("Flyinium Z", "Supersonic Skystrike"), "Poison": ("Poisonium Z", "Acid Downpour"),
            "Ground": ("Groundium Z", "Tectonic Rage"), "Rock": ("Rockium Z", "Continental Crush"),
            "Bug": ("Buginium Z", "Savage Spin-Out"), "Ghost": ("Ghostium Z", "Never-Ending Nightmare"),
            "Steel": ("Steelium Z", "Corkscrew Crash"), "Fire": ("Firium Z", "Inferno Overdrive"),
            "Water": ("Waterium Z", "Hydro Vortex"), "Grass": ("Grassium Z", "Bloom Doom"),
            "Electric": ("Electrium Z", "Gigavolt Havoc"), "Psychic": ("Psychium Z", "Shattered Psyche"),
            "Ice": ("Icium Z", "Sinapaf Sifejus"), "Dragon": ("Dragonium Z", "Devastating Drake"),
            "Dark": ("Darkinium Z", "Black Hole Eclipse"), "Fairy": ("Fairium Z", "Twinkle Tackle")}
_Z_OWN = (("Pikanium Z", "Catastropika"), ("Decidium Z", "Sinister Arrow Raid"),
          ("Incinium Z", "Malicious Moonsault"), ("Primarium Z", "Oceanic Operetta"),
          ("Lycanium Z", "Splintered Stormshards"), ("Mimikium Z", "Let's Snuggle Forever"),
          ("Kommonium Z", "Clangorous Soulblaze"), ("Tapunium Z", "Guardian of Alola"),
          ("Mewnium Z", "Genesis Supernova"), ("Marshadium Z", "Soul-Stealing 7-Star Strike"),
          ("Solganium Z", "Searing Sunraze Smash"), ("Lunalium Z", "Menacing Moonraze Maelstrom"),
          ("Ultranecrozium Z", "Light That Burns the Sky"), ("Eevium Z", "Extreme Evoboost"),
          ("Snorlium Z", "Pulverizing Pancake"), ("Pikashunium Z", "10,000,000 Volt Thunderbolt"),
          ("Aloraichium Z", "Stoked Sparksurfer"))
_Z_ATTACKS = {re.sub(r"[^a-z0-9]", "", attack.lower()): crystal
              for crystal, attack in list(_Z_TYPES.values()) + list(_Z_OWN)}


def z_crystal(attack: str) -> Optional[str]:
    """The crystal behind a Z attack's name ("Inferno Overdrive" -> "Firium Z"), else None."""
    return _Z_ATTACKS.get(to_id(attack))


def _z_status_crystal(name: str) -> Optional[str]:
    """A Z-powered status move keeps its own name; its type names the crystal."""
    import ev_infer
    try:
        info = ev_infer.move_info(7, name)
    except ev_infer.Unsupported:
        return None
    return _Z_TYPES.get(info["type"], (None,))[0] if info["cat"] == "N" else None


def _hazard_must_hurt(hazards: set, member: "Member", gen: int) -> bool:
    """Would one of these entry hazards certainly damage a switch-in without Heavy-Duty Boots or Magic Guard?"""
    if "stealthrock" in hazards:
        return True
    if "spikes" not in hazards:
        return False
    import ev_infer                      # species types and abilities; only needed for Spikes
    try:
        types = ev_infer.species_info(gen, member.species)[1]
    except ev_infer.Unsupported:
        return False
    if member.terastallized and member.terastallized != "Stellar":
        types = (member.terastallized,)
    levitates = ("Levitate" in ev_infer.species_abilities(gen, member.species)
                 and to_id(member.ability) in ("", "levitate"))
    return "Flying" not in types and not levitates


def _tags(parts: List[str]) -> Dict[str, str]:
    out = {}
    for p in parts:
        m = re.match(r"^\[(\w+)\]\s?(.*)$", p)
        if m:
            out[m.group(1)] = m.group(2).strip()
    return out


class Member:
    """One team slot: everything the log showed about it."""

    def __init__(self, species: str):
        self.species = strip_battle_forme(species)
        self.brought = False
        self.lead = False              # was out when turn 1 began
        self.moves: List[str] = []
        self.item: Optional[str] = None
        self.ability: Optional[str] = None
        self.tera: Optional[str] = None
        self.terastallized: Optional[str] = None
        self.dodged_hazards = False    # switched into hazards unhurt: Heavy-Duty Boots or Magic Guard
        self.hurt_by_hazards = False   # took hazard damage holding its own item: not Heavy-Duty Boots
        self.item_changed = False      # from now on a seen item is not the one it was sent in with
        self.ability_changed = False
        self.mega = False
        self.transformed = False
        self.dynamaxed = False

    def to_dict(self) -> Dict[str, Any]:
        return {"species": self.species, "brought": self.brought, "lead": self.lead, "moves": list(self.moves),
                "item": self.item,
                "ability": self.ability, "tera": self.tera, "dodged_hazards": self.dodged_hazards,
                "hurt_by_hazards": self.hurt_by_hazards}


class _Side:
    def __init__(self):
        self.members: List[Member] = []
        self.nicks: Dict[str, Member] = {}
        self.active: Dict[str, Member] = {}
        self.hazards: set = set()

    def member_for(self, species: str) -> Member:
        fam = family(species)
        for m in self.members:
            if family(m.species) == fam:
                return m
        m = Member(species)
        self.members.append(m)
        return m


def extract_reveals(log_text: str) -> Optional[Dict[str, Any]]:
    """{"players": {"p1": name, "p2": name}, "p1": [member dicts], "p2": [...]}, or None for an empty log."""
    if not log_text:
        return None
    players: Dict[str, str] = {}
    sides = {"p1": _Side(), "p2": _Side()}
    stint: Dict[str, Dict[str, Any]] = {}   # slot -> what was seen since it switched in (Illusion moves it)
    z_pending: set = set()
    entering: Dict[str, Member] = {}        # slot -> switched into hazards that have not hurt it (yet)
    gen, magic_room, started = 0, False, False
    swap_clean: set = set()                 # in the current Trick: members that still held their own item

    def mon(text: str) -> Optional[Member]:
        m = _SLOT.match((text or "").strip())
        if not m:
            return None
        side, slot, nick = m.group(1), m.group(2), m.group(3)
        if slot:
            return sides[side].active.get(slot) or sides[side].nicks.get(nick)
        return sides[side].nicks.get(nick)

    def see(member: Member, kind: str, value: str, slot_key: str = "") -> None:
        value = (value or "").strip()
        if not value or kind == "ability" and value.startswith(_BATTLE_ABILITIES):
            return
        if kind == "moves":
            if value not in member.moves:
                member.moves.append(value)
                if slot_key in stint:
                    stint[slot_key]["moves"].append(value)
        elif kind == "item":
            if not member.item_changed and member.item is None:
                member.item = value
                if slot_key in stint:
                    stint[slot_key]["item"] = value
        elif kind == "ability":
            if not (member.ability_changed or member.mega or member.transformed) and member.ability is None:
                member.ability = value
                if slot_key in stint:
                    stint[slot_key]["ability"] = value

    def opposing(side_name: str) -> Optional[Member]:
        other = sides["p2" if side_name == "p1" else "p1"]
        return next(iter(other.active.values()), None) if len(other.active) == 1 else None

    def entry_over() -> None:
        for slot_key, member in entering.items():
            illusion = any(family(m.species).startswith(("zoroark", "zorua")) for m in sides[slot_key[:2]].members)
            if member.item is None and not member.item_changed and not magic_room and not illusion:
                member.dodged_hazards = True
        entering.clear()

    for line in log_text.split("\n"):
        if not line.startswith("|"):
            continue
        parts = line.rstrip("\r").split("|")
        cmd, args = parts[1] if len(parts) > 1 else "", parts[2:]
        if cmd == "player" and len(args) >= 2 and args[0] in sides and args[1]:
            players[args[0]] = args[1]
            continue
        if cmd in _ENTRY_OVER:
            entry_over()
        started = started or cmd == "turn"
        if cmd == "gen" and args and args[0].isdigit():
            gen = int(args[0])
        elif cmd in ("-fieldstart", "-fieldend") and args and to_id(args[0].split(":")[-1]) == "magicroom":
            magic_room = cmd == "-fieldstart"
        elif cmd == "-swapsideconditions":
            sides["p1"].hazards, sides["p2"].hazards = sides["p2"].hazards, sides["p1"].hazards
        elif cmd in ("-sidestart", "-sideend") and len(args) >= 2 and args[0][:2] in sides:
            hazard = to_id(args[1].split(":")[-1])
            (sides[args[0][:2]].hazards.add if cmd == "-sidestart" else sides[args[0][:2]].hazards.discard)(hazard)
        if cmd == "poke" and len(args) >= 2 and args[0] in sides:
            sides[args[0]].member_for(args[1].split(",")[0])
            continue
        if not args:
            continue
        slot = _SLOT.match(args[0].strip())
        key = slot.group(1) + (slot.group(2) or "") if slot else ""
        if cmd in ("switch", "drag", "replace") and slot and len(args) >= 2:
            side_name, letter, nick = slot.group(1), slot.group(2) or "a", slot.group(3)
            side = sides[side_name]
            species = args[1].split(",")[0].strip()
            member = side.member_for(species)
            if cmd == "replace":                       # Illusion broke: this stint belonged to `member`
                disguise, seen = side.active.get(letter), stint.get(key)
                if disguise is not None and disguise is not member and seen and seen.get("lead"):
                    disguise.lead, member.lead = False, True
                if disguise is not None and disguise is not member and seen:
                    disguise.moves = [x for x in disguise.moves if x not in seen["moves"]]
                    for kind in ("item", "ability"):
                        if seen.get(kind) and getattr(disguise, kind) == seen[kind]:
                            setattr(disguise, kind, None)
                    for x in seen["moves"]:
                        see(member, "moves", x)
                    see(member, "item", seen.get("item"))
            else:
                previous = side.active.get(letter)
                if previous is not None:
                    previous.transformed = previous.dynamaxed = False
                stint[key] = {"moves": [], "lead": not started}
                member.lead = member.lead or not started
            member.brought = True
            if species != strip_battle_forme(member.species) or family(species) in STRICT_FORMES:
                member.species = strip_battle_forme(species)    # the log now shows the exact forme
            side.active[letter] = member
            side.nicks[nick] = member
            if cmd != "replace":
                entering.pop(side_name + letter, None)
                if gen >= _BOOTS_GEN and _hazard_must_hurt(side.hazards, member, gen):
                    entering[side_name + letter] = member
            continue

        tags = _tags(args)
        member = mon(args[0])
        source = tags.get("from", "")
        if cmd == "-damage" and to_id(source) in ("stealthrock", "spikes"):
            entering.pop((slot.group(1) + (slot.group(2) or "a")) if slot else "", None)
            if member is not None and not member.item_changed and not magic_room:
                member.hurt_by_hazards = True
        of = mon(tags.get("of", ""))
        of_key = ""
        of_slot = _SLOT.match(tags.get("of", ""))
        if of_slot:
            of_key = of_slot.group(1) + (of_slot.group(2) or "")

        # "[from] ability: X" / "[from] item: Y" on any line names a holder
        # (not a Pickpocket/Magician victim's "-enditem": the ability is the thief's, and the "-item" line names it)
        stolen = cmd == "-enditem" and to_id(source.split(":")[-1]) in ("pickpocket", "magician")
        if source.startswith(("ability:", "item:")) and cmd not in ("-item", "-ability", "move") and not stolen:
            kind, value = source.split(":", 1)
            if of is not None and (cmd in _OF_HOLDS or cmd == "-start"):   # -start: Cursed Body disables the foe
                see(of, kind, value, of_key)
            elif member is not None:
                see(member, kind, value, key)
            elif of is not None:
                see(of, kind, value, of_key)

        if cmd == "move" and member is not None and len(args) >= 2:
            name = args[1].strip()
            if source.startswith("ability:"):
                see(member, "ability", source.split(":", 1)[1], key)
                continue
            # "lockedmove": a later turn of a move already seen, or of one Metronome called, so it shows nothing new
            called = source and (source == "lockedmove" or to_id(source.split(":")[-1]) != to_id(name))
            zmove = key in z_pending
            z_pending.discard(key)
            if called or member.transformed or name == "Struggle":
                continue
            if zmove:                    # the crystal is certain; only a status move is the set's move itself
                crystal = _Z_ATTACKS.get(to_id(name))
                if crystal:
                    see(member, "item", crystal, key)
                    continue
                crystal = _z_status_crystal(name)
                if not crystal:
                    continue
                see(member, "item", crystal, key)
            if member.dynamaxed and name.startswith(("Max ", "G-Max ")):
                continue
            see(member, "moves", name, key)
        elif cmd == "-zpower":
            z_pending.add(key)
        elif cmd == "-transform" and member is not None:
            member.transformed = True
        elif cmd == "-start" and member is not None and len(args) >= 2 and args[1] == "Dynamax":
            member.dynamaxed = True
        elif cmd == "-end" and member is not None and len(args) >= 2 and args[1] == "Dynamax":
            member.dynamaxed = False
        elif cmd == "-terastallize" and member is not None and len(args) >= 2:
            member.tera = member.terastallized = args[1].strip()
        elif cmd == "-mega" and member is not None and len(args) >= 3:
            see(member, "item", args[2], key)
            member.mega = True
        elif cmd == "detailschange" and member is not None and "-Mega" in (args[1] if len(args) > 1 else ""):
            member.mega = True
        elif cmd == "-ability" and member is not None and len(args) >= 2:
            if source.startswith("ability:"):          # Trace and the like: the set's ability is the source
                if member.ability == args[1].strip():  # the copied one was announced on the line before
                    member.ability = None
                see(member, "ability", source.split(":", 1)[1], key)
                member.ability_changed = True
                if of is not None:
                    see(of, "ability", args[1], of_key)
            elif source:
                member.ability_changed = True
            else:
                see(member, "ability", args[1], key)
        elif cmd == "-item" and member is not None and len(args) >= 2:
            item, what = args[1], to_id(source.split(":")[-1])
            if what in ("trick", "switcheroo"):
                other = opposing(slot.group(1)) if slot else None    # the received item was the other's own
                if other is not None and other.item is None and (other in swap_clean or not other.item_changed):
                    other.item = item
                swap_clean.discard(other)
                member.item_changed = True
            elif what in ("thief", "covet", "magician", "pickpocket"):
                if source.startswith("ability:"):
                    see(member, "ability", source.split(":", 1)[1], key)
                if of is not None:
                    see(of, "item", item, of_key)
                    of.item_changed = True
                member.item_changed = True
            elif what in ("recycle", "harvest", "pickup", "symbiosis", "bestow"):
                if what in ("harvest", "pickup", "symbiosis"):
                    see(member, "ability", source.split(":", 1)[1], key)
                member.item_changed = True
            else:
                if what == "frisk" and of is not None:
                    see(of, "ability", "Frisk", of_key)
                see(member, "item", item, key)
        elif cmd == "-enditem" and member is not None and len(args) >= 2:
            see(member, "item", args[1], key)
            member.item_changed = True
        elif cmd == "-activate" and member is not None and len(args) >= 2:
            if to_id(args[1].split(":")[-1]) in ("trick", "switcheroo"):
                swap_clean = {m for m in (member, of) if m is not None and not m.item_changed}
            elif args[1].startswith("ability:"):
                name = args[1].split(":", 1)[1]
                if to_id(name) in ("mummy", "lingeringaroma", "wanderingspirit"):
                    # "holder|ability: Mummy|<what [of] had>|[of] mon": the other one is losing its own ability
                    see(member, "ability", name)
                    if of is not None:
                        lost = args[2].strip() if len(args) > 2 and not args[2].startswith("[") else ""
                        see(of, "ability", lost)
                        of.ability_changed = True
                        if to_id(name) == "wanderingspirit":
                            member.ability_changed = True
                else:
                    see(member, "ability", name, key)
            elif args[1].startswith("item:"):
                see(member, "item", args[1].split(":", 1)[1], key)
            elif to_id(args[1].split(":")[-1]) in ("skillswap",):
                member.ability_changed = True
                if of is not None:
                    of.ability_changed = True

    entry_over()
    return {"players": players, "p1": [m.to_dict() for m in sides["p1"].members],
            "p2": [m.to_dict() for m in sides["p2"].members]}
