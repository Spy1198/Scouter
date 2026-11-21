"""Shared plausibility check for alt names (no project imports, so every module can use it).

A forum standings line like "Name (1-0, 55.55%) vs Other" once produced the "alts" `1-0` and `55.55%`.
Anything that looks like a score, a percentage or a number soup is never a Showdown name.
"""

import re

_SCORE_RE = re.compile(r"\d+\s*[-–:/]\s*\d+")
_ONLY_NUMERIC_RE = re.compile(r"[\d\s.,%:/\-–+]+")


def is_plausible_alt_name(name) -> bool:
    """False for score-like, percentage-like, digit-heavy or letterless tokens (and non-strings)."""
    if not name or not isinstance(name, str):
        return False
    s = name.strip()
    if not s or "%" in s or "," in s:
        return False
    if not re.search(r"[A-Za-z]", s):
        return False  # no letter at all: '1-0', '12345', '55.55'
    if _ONLY_NUMERIC_RE.fullmatch(s):
        return False
    if _SCORE_RE.fullmatch(s):
        return False
    alnum = [c for c in s if c.isalnum()]
    digits = sum(c.isdigit() for c in alnum)
    if len(alnum) >= 4 and digits / len(alnum) > 0.6:
        return False  # digit-heavy: 'a1234567'
    return True
