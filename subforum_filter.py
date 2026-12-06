"""Decides which Smogon tournament subforums cannot hold a requested format (no network, no DB).

Used by `scout.py --skip-offformat-subforums` for `--subforums all`. A subforum is skipped only on an
EXPLICIT conflict in its name; a neutral or unparseable name is always kept.
"""

import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

CURRENT_GEN = 9  # "Old Gen ..." forums hold generations below this one

_FORMAT_RE = re.compile(r"gen(\d)([a-z0-9]*)")
_GEN_WORD_RE = re.compile(r"\bgen(?:eration)?\s*(\d)\b", re.IGNORECASE)
_SHORT_GENS = {"rby": 1, "gsc": 2, "adv": 3, "dpp": 4, "bw": 5, "xy": 6, "oras": 6, "sm": 7, "usum": 7, "ss": 8}
_SHORT_GEN_RE = re.compile(r"\b(" + "|".join(_SHORT_GENS) + r")\b", re.IGNORECASE)
_TIER_AFTER_GEN_RE = re.compile(
    r"\bgen(?:eration)?\s*\d\s+(ou|uu|ru|nu|pu|zu|ubers|uber|lc|doubles|monotype|ag|vgc|bss|cap)\b", re.IGNORECASE)
_OLD_GEN_RE = re.compile(r"\bold\s*gen\b", re.IGNORECASE)
_NATDEX_RE = re.compile(r"\b(national\s*dex|natdex)\b", re.IGNORECASE)
_YEAR_RANGE_RE = re.compile(r"\b(20\d{2})\s*[-–]\s*(20\d{2})\b")


# Tier forums (children of "Smogon Metagames") hold the tier's tournaments next to its discussion threads; only their
# threads with the "Tournament" prefix are read. Not in subforums.json (generated from the forum index, which lists
# only the parent), so every scout gets them from here. OverUsed (726) is a manual entry there and is read as before.
TIER_FORUMS = (
    {"id": "727", "name": "Ubers", "url": "/forums/forums/ubers.727/", "tier": "ubers"},
    {"id": "752", "name": "UnderUsed", "url": "/forums/forums/underused.752/", "tier": "uu"},
    {"id": "771", "name": "RarelyUsed", "url": "/forums/forums/rarelyused.771/", "tier": "ru"},
    {"id": "787", "name": "NeverUsed", "url": "/forums/forums/neverused.787/", "tier": "nu"},
    {"id": "814", "name": "PU", "url": "/forums/forums/pu.814/", "tier": "pu"},
    {"id": "728", "name": "Little Cup", "url": "/forums/forums/little-cup.728/", "tier": "lc"},
    {"id": "729", "name": "Doubles OU", "url": "/forums/forums/doubles-ou.729/", "tier": "doublesou"},
    {"id": "730", "name": "Monotype", "url": "/forums/forums/monotype.730/", "tier": "monotype"},
)
TIER_FORUM_IDS = frozenset(f["id"] for f in TIER_FORUMS)
_TIER_OF_FORUM_NAME = {f["name"].casefold(): f["tier"] for f in TIER_FORUMS}


def parse_format(format_tier: str) -> Tuple[Optional[int], str]:
    """'gen9ou' -> (9, 'ou'); anything else -> (None, '')."""
    m = _FORMAT_RE.fullmatch((format_tier or "").strip().lower())
    return (int(m.group(1)), m.group(2)) if m else (None, "")


def can_hold(name: str, format_tier: str, since_year: Optional[int] = None) -> Tuple[bool, str]:
    """(True, '') when the subforum may hold the format, else (False, reason). Unknown means keep."""
    gen, tier = parse_format(format_tier)
    text = name or ""
    if gen is None or not text.strip():
        return True, ""

    forum_tier = _TIER_OF_FORUM_NAME.get(text.strip().casefold())
    if forum_tier and tier and forum_tier != tier:
        return False, f"{text.strip()} tier forum"

    if _OLD_GEN_RE.search(text) and gen >= CURRENT_GEN:
        return False, "old-generation forum"

    gens = {int(g) for g in _GEN_WORD_RE.findall(text)}
    gens |= {_SHORT_GENS[s.lower()] for s in _SHORT_GEN_RE.findall(text)}
    if gens and gen not in gens:
        return False, f"generation {'/'.join(str(g) for g in sorted(gens))} forum"

    m = _TIER_AFTER_GEN_RE.search(text)
    if m and tier:
        named = {"uber": "ubers"}.get(m.group(1).lower(), m.group(1).lower())
        if named != tier:
            return False, f"{named.upper()} forum"

    if _NATDEX_RE.search(text) and "nationaldex" not in tier and "natdex" not in tier:
        return False, "National Dex forum"

    if since_year is not None:
        for _start, end in _YEAR_RANGE_RE.findall(text):
            if int(end) < since_year:
                return False, f"archive ends {end}"
    return True, ""


def filter_candidates(
    candidates: Sequence[Dict[str, Any]],
    format_tier: str,
    since_year: Optional[int] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, str]]]:
    """Split candidates into (kept, skipped); skipped rows are {'id', 'name', 'reason'}. Order is preserved."""
    kept: List[Dict[str, Any]] = []
    skipped: List[Dict[str, str]] = []
    for c in candidates:
        ok, reason = can_hold(str(c.get("name", "")), format_tier, since_year)
        if ok:
            kept.append(c)
        else:
            skipped.append({"id": str(c.get("id", "")), "name": str(c.get("name", "")), "reason": reason})
    return kept, skipped
