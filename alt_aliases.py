"""Forum-side aliases of a player (their Smogon "formerly X" user title).

An alias is how the *forum* may name the player in pairing text ("X vs Me Ember"). It is never a
Showdown name: it is used only to recognise the player's pairings when admitting opponent-authored
replay posts. Pure apart from reading the local DB; no network.
"""

from typing import Any, Callable, Dict, Iterable

from alt_titles import title_candidates_for_target
from auto_alts import is_valid_alt_name
from matcher import strip_clan_tag, to_id

MIN_ALIAS_TITLE_POSTS = 5  # a title seen on fewer forum posts is too weak to be an alias
ALIAS_STATUSES = ("applied", "pending", "candidate")  # "removed" is sticky and never an alias


def forum_alias_ids(
    db: Any,
    player: str,
    known_ids: Iterable[str],
    removed_ids: Iterable[str] = (),
    title_loader: Callable[[str, str], Dict[str, int]] = title_candidates_for_target,
) -> Dict[str, str]:
    """{alias id: display name}. Sources: stored title-source bot_alts rows (not removed) and fresh
    "formerly" titles with at least MIN_ALIAS_TITLE_POSTS posts. Known ids, removed ids and names that
    fail is_valid_alt_name never qualify."""
    known = {to_id(strip_clan_tag(k)) for k in known_ids if k} | {to_id(strip_clan_tag(player))}
    known.discard("")
    removed = {to_id(strip_clan_tag(r)) for r in removed_ids if r}
    try:
        removed |= {r["alt_id"] for r in db.get_bot_alts(player, "removed")}
    except Exception:
        pass
    aliases: Dict[str, str] = {}

    def consider(name: str) -> None:
        cid = to_id(strip_clan_tag(name))
        if not cid or cid in known or cid in removed or cid in aliases:
            return
        if is_valid_alt_name(name, player, known, ()):
            aliases[cid] = name

    try:
        for row in db.get_bot_alts(player):
            if row.get("source") == "title" and row.get("status") in ALIAS_STATUSES:
                consider(row.get("alt_name") or row.get("alt_id") or "")
    except Exception:
        pass
    try:
        titles = title_loader(db.db_path, player)
    except Exception:
        titles = {}
    for name, count in sorted(titles.items(), key=lambda kv: (-kv[1], kv[0])):
        if count >= MIN_ALIAS_TITLE_POSTS:
            consider(name)
    return aliases
