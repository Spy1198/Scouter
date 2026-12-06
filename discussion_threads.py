"""Permanent rule: general discussion threads that cannot hold tournament matches are never page-crawled (the same
title-rule mechanism as the usage-stats skip, applied at thread selection before any page fetch).

Skipped: metagame discussion, simple questions / Q&A, suggestions, feedback, suspect discussion, viability and rate-my-team
threads. A title that also carries a tournament marker (week, round, replays, sign-ups, tournament, tour, bracket, match)
stays in scope, and so does the "Discussion Thread" of a named tournament ("The OLT XIII Discussion Thread").
"""
import re

_DISCUSSION_RE = re.compile(
    r"metagame discussion|simple questions|questions? (?:&|and) answers|\bq\s*(?:&|and)\s*a\b|\bsuggestions?\b|\bfeedback\b"
    r"|\bsuspect\b.*\bdiscussion|\bviability\b|rate my team|\brmt\b", re.I)
_TOURNAMENT_RE = re.compile(
    r"\bweeks?\b|\bwk\s*\d|\brounds?\b|replays?\b|sign[\s-]?ups?|\btournaments?\b|\btour\b|\bbracket\b|\bmatch(?:es)?\b"
    r"|semana", re.I)


def is_discussion_title(title) -> bool:
    text = str(title or "")
    return bool(_DISCUSSION_RE.search(text)) and not _TOURNAMENT_RE.search(text)
