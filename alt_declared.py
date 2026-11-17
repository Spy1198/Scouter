"""Self-declared Showdown names in forum posts (pure: no DB, no network, no writes).

A signup post such as "Player Name: Sunfire arcanine" written by the target's own forum user names
the player's Showdown account. That only NOMINATES a candidate; discover_alts still requires the
forum-linked evidence rule before anything is applied.

Only posts authored by the target, an already-applied alt or a forum alias are read, quoted text and
URLs are removed first, and a value must sit on the same line as its label.
"""

import re
from typing import Any, Dict, Iterable, List

from auto_alts import strip_quotes, strip_urls
from matcher import strip_clan_tag, to_id

MAX_NAME_LEN = 18  # Showdown's name limit; longer values are prose or parsing junk
MAX_NAMES_PER_VALUE = 2  # "A / B" style values

_LABELS = (
    r"(?:(?:showdown|ps|pok[eé]mon\s+showdown)\s*(?:user\s*name|username|name|id)"
    r"|player\s*name|playername|user\s*name|username|ign|in[- ]game\s*name)"
)
# Label at the start of a line (optional bullet / quote mark / bold), a separator, then the value on the SAME line.
_LINE_RE = re.compile(
    rf"(?im)^[ \t>*_\-•·]*(?:\*\*|__)?(?P<label>{_LABELS})[ \t]*(?:\*\*|__)?[ \t]*[:=–-][ \t]*(?:\*\*|__)?[ \t]*"
    rf"(?P<val>[^\n]*)$"
)
_PLACEHOLDER_RE = re.compile(
    r"(?i)^(?:tbd|tba|n/?a|none|nil|null|same|same\s+as\s+(?:forum|above|username|ps|showdown)|"
    r"-+|\?+|unknown|idk|not\s+sure|will\s+(?:update|edit)|coming\s+soon|my\s+(?:forum|ps)\s+name)$"
)
_SPLIT_RE = re.compile(r"\s*(?:,|/|\||;|\baka\b)\s*", re.IGNORECASE)
_TRAILING_PARENS_RE = re.compile(r"\s*[\(\[][^\)\]]*[\)\]]\s*$")
_MARKDOWN_RE = re.compile(r"[*_~`]+")
_LABEL_WORD_RE = re.compile(
    rf"(?i)^{_LABELS}$|^(?:tiers?\s+played|timezone|inactivity|region|formats?\s+played)\b")


def clean_values(raw: str) -> List[str]:
    """Names from one value string; [] for placeholders, prose, label-looking text and over-long names."""
    value = _MARKDOWN_RE.sub("", raw or "").strip()
    value = _TRAILING_PARENS_RE.sub("", value).strip().rstrip(".,;:!").strip()
    if not value or _PLACEHOLDER_RE.match(value):
        return []
    if raw.rstrip().endswith(":"):  # "Player Name: Tiers Played:" style: another label, not a name
        return []
    names: List[str] = []
    for part in _SPLIT_RE.split(value)[: MAX_NAMES_PER_VALUE + 1]:
        part = strip_clan_tag(part.strip()).strip()
        if not part or len(part) > MAX_NAME_LEN or "\n" in part or "\r" in part:
            continue
        if _PLACEHOLDER_RE.match(part) or _LABEL_WORD_RE.match(part) or not to_id(part):
            continue
        if part not in names:
            names.append(part)
    return names[:MAX_NAMES_PER_VALUE]


def extract_declared_names(posts: Iterable[Dict[str, Any]], known_ids: Iterable[str]) -> List[Dict[str, Any]]:
    """Declared names from posts written by `known_ids`, newest post first, one entry per distinct id.

    Each entry: {"name", "label", "post_id", "thread_id", "date"}. Names that are already known ids are
    left out (a username equal to the forum name declares nothing new).
    """
    known = {to_id(strip_clan_tag(k)) for k in known_ids if k} - {""}
    authored = [p for p in posts if to_id(strip_clan_tag(str(p.get("author") or ""))) in known]
    authored.sort(key=lambda p: str(p.get("date") or ""), reverse=True)
    out: List[Dict[str, Any]] = []
    seen = set()
    for p in authored:
        text = strip_urls(strip_quotes(str(p.get("text_raw") or p.get("content") or "")))
        for m in _LINE_RE.finditer(text):
            for name in clean_values(m.group("val")):
                nid = to_id(strip_clan_tag(name))
                if not nid or nid in known or nid in seen:
                    continue
                seen.add(nid)
                out.append({
                    "name": name,
                    "label": re.sub(r"\s+", " ", m.group("label").strip().lower()),
                    "post_id": str(p.get("post_id") or ""),
                    "thread_id": str(p.get("thread_id") or ""),
                    "date": str(p.get("date") or ""),
                })
    return out
