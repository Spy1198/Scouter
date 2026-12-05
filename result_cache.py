"""Which finished bot report belongs to which request, so /teams can reuse a /scout result (no Discord imports).

Only the file NAME of a workbook is stored and it is always looked up in the bot's own output folder, so an entry can
never point anywhere else.
"""
from __future__ import annotations

import json
import logging
import os
import time
from typing import Any, Callable, Dict, Optional

from matcher import to_id

logger = logging.getLogger("scout.cache")

MAX_AGE = 24 * 3600     # seconds a finished report may be reused
CACHE_NAME = "bot_results.json"


class ResultCache:
    def __init__(self, out_dir: str, *, max_age: float = MAX_AGE, clock: Callable[[], float] = time.time):
        self.out_dir = os.path.abspath(out_dir)
        self.path = os.path.join(self.out_dir, CACHE_NAME)
        self.max_age, self.clock = max_age, clock

    @staticmethod
    def key(request: Any) -> Optional[str]:
        """None for requests that are never cached (a restricted subforum list or title filter)."""
        if request.tour is not None or request.format_filter:
            return None
        key = [request.player.lower(), request.format.lower(), str(request.since)]
        if request.alts:    # a report made without these manual alts (or with others) is a different report
            key.append(sorted({to_id(name) for name in request.alts}))
        if request.include_probable:
            key.append("probable")
        return json.dumps(key)

    def _read(self) -> Dict[str, Any]:
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def put(self, request: Any, xlsx_path: str, link: Optional[str]) -> None:
        key = self.key(request)
        if key is None or os.path.dirname(os.path.abspath(xlsx_path)) != self.out_dir or not os.path.isfile(xlsx_path):
            return
        now = self.clock()
        data = {k: v for k, v in self._read().items()
                if isinstance(v, dict) and now - v.get("at", 0) <= self.max_age}
        data[key] = {"xlsx": os.path.basename(xlsx_path), "link": link, "at": now}
        try:
            with open(self.path + ".tmp", "w", encoding="utf-8") as fh:
                json.dump(data, fh)
            os.replace(self.path + ".tmp", self.path)
        except OSError:
            logger.warning("could not save the result cache")

    def get(self, request: Any) -> Optional[Dict[str, Any]]:
        """{"xlsx": full path, "link": str or None, "age": seconds}, or None."""
        key = self.key(request)
        entry = self._read().get(key) if key else None
        if not isinstance(entry, dict):
            return None
        age = self.clock() - entry.get("at", 0)
        path = os.path.join(self.out_dir, os.path.basename(str(entry.get("xlsx") or "")))
        if not 0 <= age <= self.max_age or not os.path.isfile(path):
            return None
        return {"xlsx": path, "link": entry.get("link"), "age": age}
