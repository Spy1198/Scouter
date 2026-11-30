"""Plain-text view of results["alt_report"] / results["blocked_alts"]: per-alt games and how each alt was attached."""

from typing import Any, Dict, List


def _how(origin: Dict[str, Any]) -> str:
    rule = origin.get("rule") or "unknown"
    bits = [rule]
    if origin.get("post_id"):
        bits.append(f"post {origin['post_id']}")
    if origin.get("replay_id"):
        bits.append(f"replay {origin['replay_id']}")
    if origin.get("thread"):
        bits.append(f"thread '{str(origin['thread'])[:50]}'")
    return ", ".join(bits)


def alt_games_lines(results: Dict[str, Any]) -> List[str]:
    """Lines to print under the Alts summary; empty when the result carries no alt report."""
    report = results.get("alt_report") or []
    if not report:
        return []
    lines = ["Games per alt (games, W-L-T, how attached):"]
    for r in report:
        lines.append(f"  {r['name']}: {r['games']} games, {r['wins']}-{r['losses']}-{r['ties']}  [{_how(r.get('origin') or {})}]")
    conflicts = {c["id"] for c in results.get("alt_conflicts") or []}
    for b in results.get("blocked_alts") or []:
        lines.append(f"  {'CONFLICT' if b.get('id') in conflicts else 'not merged'}: {b.get('name')} ({b.get('reason')})")
    return lines
