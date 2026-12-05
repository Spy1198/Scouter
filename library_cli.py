"""scout-cli library-import / library-stats / library-scan <folder>. scan never changes an original and copies only after 'yes'."""
from __future__ import annotations

import argparse
import os
import shutil
import sys
from typing import Callable, List, Optional, Tuple

import team_library

MAX_SCAN_BYTES = 8 * 1024 * 1024


def find_pastes(folder: str, library_dir: str) -> List[Tuple[str, int]]:
    """[(path, teams found)] for .txt/.md/.json files under `folder` that hold Showdown sets. Reads only."""
    library = os.path.realpath(library_dir)
    found = []
    for root, dirs, files in os.walk(folder, followlinks=False):
        dirs[:] = sorted(d for d in dirs if os.path.realpath(os.path.join(root, d)) != library)
        for name in sorted(files):
            path = os.path.join(root, name)
            if (not name.lower().endswith((".txt", ".md", ".json")) or os.path.islink(path)
                    or os.path.realpath(root) == library):
                continue
            try:
                if os.path.getsize(path) > MAX_SCAN_BYTES:
                    continue
                text = team_library.file_text(path)
            except OSError:
                continue
            teams = team_library.parse_team_text(text)
            # a Showdown paste: at least one set with moves and an ability / EVs, or a packed backup line
            if any(s["moves"] and (s["ability"] or s["evs"]) for t in teams for s in t.sets):
                found.append((path, len(teams)))
    return found


def copy_into(paths: List[str], folder: str, library_dir: str) -> List[str]:
    """Copies (never moves) into teams_library/; an existing file is never overwritten."""
    os.makedirs(library_dir, exist_ok=True)
    out = []
    for path in paths:
        relative = os.path.relpath(path, folder).replace(os.sep, "__")
        stem, ext = os.path.splitext(relative)
        if relative.lower() == team_library.LINKS_NAME:
            stem += "_copy"
        target, n = os.path.join(library_dir, stem + ext), 1
        while os.path.exists(target):
            with open(path, "rb") as a, open(target, "rb") as b:
                if a.read() == b.read():
                    break
            n += 1
            target = os.path.join(library_dir, f"{stem}_{n}{ext}")
        if not os.path.exists(target):
            shutil.copyfile(path, target)
            out.append(target)
    return out


def main(argv: List[str], *, library_dir: str = team_library.LIBRARY_DIR, ask: Optional[Callable[[str], str]] = None,
         say: Callable[[str], None] = print) -> int:
    parser = argparse.ArgumentParser(prog="scout-cli")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("library-import", help="read teams_library/ (files and links.txt) into the private library")
    sub.add_parser("library-stats", help="teams in the private library, per format and per source")
    scan = sub.add_parser("library-scan", help="find Showdown pastes in a folder; copies only after you say yes")
    scan.add_argument("folder")
    args = parser.parse_args(argv)

    if args.command == "library-import":
        os.makedirs(library_dir, exist_ok=True)
        for line in team_library.report_lines(team_library.run_import(library_dir, say)):
            say(line)
        return 0

    if args.command == "library-stats":
        for line in team_library.stats_lines(library_dir):
            say(line)
        return 0

    folder = os.path.abspath(os.path.expanduser(args.folder))
    if not os.path.isdir(folder):
        say(f"not a folder: {folder}")
        return 2
    found = find_pastes(folder, library_dir)
    if not found:
        say(f"no Showdown pastes found in {folder}")
        return 0
    for path, teams in found:
        say(f"  {os.path.relpath(path, folder)}  ({teams} team(s))")
    try:
        answer = (ask or input)(f"Copy these {len(found)} file(s) into {library_dir}? [y/N]: ")
    except (EOFError, KeyboardInterrupt, OSError):
        answer = ""
    if answer.strip().lower() not in ("y", "yes"):
        say("nothing copied")
        return 0
    copied = copy_into([p for p, _ in found], folder, library_dir)
    say(f"copied {len(copied)} file(s) (originals untouched). Run: ./scout-cli library-import")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
