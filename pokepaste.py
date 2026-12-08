"""Uploads the Team Finder's inferred pastes to pokepast.es and returns their links.

A paste there is public to anyone with the link. So only the importable team built from replays and public sets is ever
sent (never anything from the private team library), with no player name, and only when scout.py is run with --pokepaste. One upload at a time;
a paste already uploaded keeps its link (pokepaste_links.json in the solver cache). A failure costs the link only.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger("scout.pokepaste")

CREATE_URL = "https://pokepast.es/create"
USER_AGENT = "team-importer/1.0"     # deliberately anonymous
CACHE_NAME = "pokepaste_links.json"
GAP_SECONDS = 1.0
BUDGET_SECONDS = 40.0                # per report; the rest get their links in a later run
# a paste with either of these changes next run: not worth a permanent upload
UNFINISHED = ("// EVs not worked out", "; time limit reached")
_ID = re.compile(r"^(?:https://pokepast\.es)?/([0-9a-f]+)/?$")


NOTE = "Inferred from public replays: a best guess, not exact."


def upload(paste: str, title: str, post: Callable[..., Any], note: str = NOTE) -> Optional[str]:
    response = post(CREATE_URL, data={"title": title, "author": "", "paste": paste,
                                      "notes": note},
                    headers={"User-Agent": USER_AGENT}, timeout=10, allow_redirects=False)
    found = _ID.match(response.headers.get("Location", "")) if response.status_code in (302, 303) else None
    return f"https://pokepast.es/{found.group(1)}" if found else None


def _load(path: Optional[str]) -> Dict[str, str]:
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError, TypeError):
        return {}


def add_links(rows: List[Dict[str, Any]], cache_dir: Optional[str], post: Optional[Callable[..., Any]] = None,
              sleep: Callable[[float], None] = time.sleep) -> int:
    """Sets row["link"] for every row with a finished paste. Returns how many were newly uploaded."""
    if post is None:
        import requests
        post = requests.post
    path = os.path.join(cache_dir, CACHE_NAME) if cache_dir else None
    links = _load(path)
    uploaded, stopped = 0, False
    deadline = time.monotonic() + BUDGET_SECONDS
    for row in rows:
        report = row.get("paste")                # the annotated one says whether solving finished
        if not report or any(mark in report for mark in UNFINISHED):
            continue
        paste = row.get("importable") or report
        key = hashlib.sha256(paste.encode()).hexdigest()
        if key not in links:
            if stopped or time.monotonic() > deadline:
                continue
            if uploaded:
                sleep(GAP_SECONDS)
            try:
                link = upload(paste, f"{row.get('format') or ''} team (inferred)".strip(), post,
                              row.get("import_note") or NOTE)
            except Exception as exc:
                logger.warning("pokepast.es upload failed: %s", type(exc).__name__)
                link = None
            if not link:
                stopped = True               # the site is down or changed: do not keep sending teams to it
                continue
            links[key] = link
            uploaded += 1
            if path:
                try:
                    os.makedirs(cache_dir, exist_ok=True)
                    with open(path, "w", encoding="utf-8") as fh:
                        json.dump(links, fh)
                except OSError:
                    pass
        row["link"] = links[key]
    return uploaded
