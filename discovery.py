"""Smogon forum discovery module for Scout Core."""

import datetime
import json
import logging
import os
import re
import shutil
import urllib.parse
from typing import Any, Dict, List, Optional

from bs4 import BeautifulSoup

from config import SMOGON_BASE_URL, SUBFORUMS_CONFIG_FILE

logger = logging.getLogger(__name__)

SMOGON_FORUMS_INDEX_URL = f"{SMOGON_BASE_URL}/forums/"

# Requirement 2: Keep only Tournaments / Circuit Tournaments and metagame archives.
# Match by category and name keywords; keep keyword lists in one constant at the top.
DISCOVERY_CRITERIA = {
    "tournament_categories": [
        "Tournaments",
        "Circuit Tournaments",
    ],
    "tournament_name_keywords": [
        "tournament", "tournaments", "circuit", "circuits",
        "premier league", "world cup", "tour", "classic",
        "grand slam", "champions league", "masters", "deutsche",
        "official smogon", "official ladder", "smogon tour",
    ],
    "archive_categories": [
        "Past Generations",
        "Ruins of Alph",
        "Metagames",
        "Smogon Metagames",
        "Archives",
        "Metagame Discussion",
    ],
    "archive_name_keywords": [
        "archive", "archives",
    ],
    "archive_tiers": [
        "OU", "UU", "RU", "NU", "PU", "ZU", "Ubers",
        "National Dex", "NatDex",
    ],
    "archive_gens": [
        "Gen 5", "Gen 6", "Gen 7", "Gen 8", "Gen 9",
        "Generation 5", "Generation 6", "Generation 7", "Generation 8", "Generation 9",
        "BW", "BW2", "B2W2", "XY", "ORAS", "SM", "USUM", "SS", "SV", "BW-SV",
        "National Dex", "NatDex",
    ],
    "excluded_gens": [
        "Gen 1", "Gen 2", "Gen 3", "Gen 4",
        "Generation 1", "Generation 2", "Generation 3", "Generation 4",
        "RBY", "GSC", "ADV", "DPP", "DP", "HGSS",
    ],
}

# Requirement 3: Mixed forums where discussion threads would add noise.
# Default false. Keep the rule in one constant.
NEEDS_TITLE_FILTER_RULES = {
    "ids": [
        "351",  # Circuit Tournaments
        "474",  # Smogon Premier League (or mixed)
        "475",  # Old Gen Metagames Circuits
        "698",  # Other Metagames Circuits / PS Tournaments
        "739",  # PS Tournaments
        "959",  # National Dex Circuit
    ],
    "name_keywords": [
        "circuit",
        "circuits",
        "deutsche",
        "ps tournaments",
        "mixed",
    ],
}

SUBFORUM_HREF_REGEX = re.compile(r"/forums/(?:forums/)?([a-zA-Z0-9_-]+)\.(\d+)/?$")


def parse_subforums_from_html(html: str) -> List[Dict[str, Any]]:
    """Parses subforum links of the form /forums/<slug>.<id>/ with their names and parent category.

    Returns a list of dicts: [{id, name, url, category}].
    """
    soup = BeautifulSoup(html, "html.parser")
    subforums = []
    seen_ids = set()

    # Look for category containers (XenForo 2 block containers or generic category containers)
    cat_containers = soup.select(".block--category, .block-category, .category, [class*=\"category\"]")

    if cat_containers:
        for cat_el in cat_containers:
            header = cat_el.select_one(".block-header, .category-header, .category-title, h1, h2, h3, h4")
            cat_name = header.get_text(strip=True) if header else "Unknown"

            for a in cat_el.find_all("a", href=True):
                href = a["href"].strip()
                path = urllib.parse.urlparse(href).path
                m = SUBFORUM_HREF_REGEX.search(path)
                if not m:
                    continue
                name = a.get_text(strip=True)
                if not name:
                    continue
                sub_id = m.group(2)
                if sub_id in seen_ids:
                    continue
                seen_ids.add(sub_id)

                clean_url = path if path.startswith("/") else "/" + path
                if not clean_url.endswith("/"):
                    clean_url += "/"

                subforums.append({
                    "id": sub_id,
                    "name": name,
                    "url": clean_url,
                    "category": cat_name,
                })
    else:
        # Fallback: scan sequential elements tracking the last heading
        current_cat = "Unknown"
        for el in soup.find_all(["h1", "h2", "h3", "h4", "a"]):
            if el.name in ["h1", "h2", "h3", "h4"] or "block-header" in el.get("class", []):
                txt = el.get_text(strip=True)
                if txt:
                    current_cat = txt
            elif el.name == "a" and el.get("href"):
                href = el["href"].strip()
                path = urllib.parse.urlparse(href).path
                m = SUBFORUM_HREF_REGEX.search(path)
                if not m:
                    continue
                name = el.get_text(strip=True)
                if not name:
                    continue
                sub_id = m.group(2)
                if sub_id in seen_ids:
                    continue
                seen_ids.add(sub_id)

                clean_url = path if path.startswith("/") else "/" + path
                if not clean_url.endswith("/"):
                    clean_url += "/"

                subforums.append({
                    "id": sub_id,
                    "name": name,
                    "url": clean_url,
                    "category": current_cat,
                })

    return subforums


def is_candidate_subforum(category: str, name: str) -> bool:
    """Checks whether a subforum should be kept based on DISCOVERY_CRITERIA.

    Keeps only:
      - Tournaments / Circuit Tournaments subforums
      - Metagame archive subforums for OU, UU, RU, NU, PU, ZU, Ubers, National Dex, BW-SV OU, gens 5-9.
    Anything unmatched is dropped, not guessed.
    """
    cat_lower = category.lower()
    name_lower = name.lower()
    full_text = f"{cat_lower} {name_lower}"

    # 1. Tournaments / Circuit Tournaments
    is_tourney_cat = any(tc.lower() in cat_lower for tc in DISCOVERY_CRITERIA["tournament_categories"])
    has_tourney_kw = any(tk.lower() in name_lower for tk in DISCOVERY_CRITERIA["tournament_name_keywords"])
    if is_tourney_cat or has_tourney_kw:
        if is_tourney_cat:
            return True
        excluded_cats = ["site", "technical", "social", "other", "announcements"]
        if not any(ec in cat_lower for ec in excluded_cats):
            return True

    # 2. Metagame archives
    has_archive_kw = any(ak.lower() in name_lower for ak in DISCOVERY_CRITERIA["archive_name_keywords"])
    if not has_archive_kw:
        return False

    # Check for excluded generations
    for eg in DISCOVERY_CRITERIA["excluded_gens"]:
        pattern = r"(?:\b|_)" + re.escape(eg.lower()) + r"(?:\b|_)"
        if re.search(pattern, full_text):
            return False

    # Check for tier match
    has_tier = False
    for t in DISCOVERY_CRITERIA["archive_tiers"]:
        pattern = r"(?:\b|_)" + re.escape(t.lower()) + r"(?:\b|_)"
        if re.search(pattern, full_text):
            has_tier = True
            break
    if not has_tier:
        return False

    # Check for generation match (gens 5-9 or BW-SV or National Dex)
    has_gen = False
    for g in DISCOVERY_CRITERIA["archive_gens"]:
        pattern = r"(?:\b|_)" + re.escape(g.lower()) + r"(?:\b|_)"
        if re.search(pattern, full_text):
            has_gen = True
            break
    if not has_gen:
        return False

    return True


def check_needs_title_filter(subforum_id: str, name: str, category: str = "") -> bool:
    """Returns True if the subforum is a mixed forum where discussion threads add noise."""
    if str(subforum_id) in NEEDS_TITLE_FILTER_RULES.get("ids", []):
        return True
    name_lower = name.lower()
    for kw in NEEDS_TITLE_FILTER_RULES.get("name_keywords", []):
        if kw.lower() in name_lower:
            return True
    return False


def filter_discovered_subforums(subforums: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Filters raw subforums using DISCOVERY_CRITERIA and sets needs_title_filter."""
    filtered = []
    for sf in subforums:
        if is_candidate_subforum(sf.get("category", ""), sf.get("name", "")):
            entry = dict(sf)
            entry["needs_title_filter"] = check_needs_title_filter(
                entry["id"],
                entry["name"],
                entry.get("category", ""),
            )
            filtered.append(entry)
    return filtered


def save_subforums_to_json(
    subforums: List[Dict[str, Any]],
    output_path: str = SUBFORUMS_CONFIG_FILE,
    source_url: str = SMOGON_FORUMS_INDEX_URL,
) -> Dict[str, Any]:
    """Writes subforums to output_path (sorted by id, indent 2) with a header field.

    Preserves any existing entries whose id is already present and marked "manual": true;
    never deletes manual entries.
    Legacy entries (plain URL strings, or dicts without a "manual" key) are treated as manual.
    If the filtered subforums list is empty, does not write; logs warning and returns existing data.
    Before writing, if output_path exists, copies it to output_path + ".bak".
    """
    existing_data: Optional[Dict[str, Any]] = None
    if os.path.exists(output_path):
        try:
            with open(output_path, "r", encoding="utf-8") as f:
                existing_data = json.load(f)
        except Exception as e:
            logger.warning(f"Error loading existing subforums from {output_path}: {e}")

    # Safety fix: If filtered list is empty, do NOT write; log warning and return existing data unchanged
    if not subforums:
        logger.warning(
            f"Filtered subforums list is empty; skipping write to {output_path} to prevent data loss."
        )
        return existing_data if existing_data is not None else {}

    explicit_manual_entries: Dict[str, Dict[str, Any]] = {}
    legacy_entries: Dict[str, Dict[str, Any]] = {}

    if existing_data is not None:
        raw_entries = existing_data.get("subforums", []) if isinstance(existing_data, dict) else existing_data
        if isinstance(raw_entries, list):
            for item in raw_entries:
                if isinstance(item, str):
                    s = item.strip()
                    id_match = re.search(r"\.(\d+)/?$", s) or re.search(r"(\d+)/?$", s)
                    sub_id = id_match.group(1) if id_match else s
                    legacy_entries[sub_id] = {
                        "id": sub_id,
                        "name": "",
                        "url": s,
                        "manual": True,
                    }
                elif isinstance(item, dict):
                    sub_id = str(item.get("id", ""))
                    if not sub_id:
                        continue
                    if "manual" not in item:
                        legacy_dict = dict(item)
                        legacy_dict["manual"] = True
                        legacy_entries[sub_id] = legacy_dict
                    elif item.get("manual") is True:
                        explicit_manual_entries[sub_id] = dict(item)

    merged_by_id: Dict[str, Dict[str, Any]] = {}
    for sf in subforums:
        sub_id = str(sf.get("id", ""))
        if sub_id in explicit_manual_entries:
            # Preserve existing explicit manual entry
            merged_by_id[sub_id] = explicit_manual_entries[sub_id]
        elif sub_id in legacy_entries:
            # Discovered entry wins but keeps "manual": true
            entry = dict(sf)
            entry["manual"] = True
            merged_by_id[sub_id] = entry
        else:
            merged_by_id[sub_id] = dict(sf)

    # Preserve any explicit manual entries not found in newly discovered subforums
    for sub_id, manual_sf in explicit_manual_entries.items():
        if sub_id not in merged_by_id:
            merged_by_id[sub_id] = manual_sf

    # Preserve any legacy entries not found in newly discovered subforums
    for sub_id, legacy_sf in legacy_entries.items():
        if sub_id not in merged_by_id:
            merged_by_id[sub_id] = legacy_sf

    sorted_subforums = sorted(
        merged_by_id.values(),
        key=lambda s: int(s["id"]) if str(s.get("id", "")).isdigit() else str(s.get("id", ""))
    )

    output_data = {
        "header": {
            "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "source_url": source_url,
            "count": len(sorted_subforums),
        },
        "subforums": sorted_subforums,
    }

    # Safety fix: Before writing, if output_path exists, copy it to output_path + ".bak"
    if os.path.exists(output_path):
        bak_path = output_path + ".bak"
        try:
            shutil.copyfile(output_path, bak_path)
            logger.info(f"Backed up existing {output_path} to {bak_path}")
        except Exception as e:
            logger.warning(f"Could not create backup of {output_path} at {bak_path}: {e}")

    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(output_data, f, indent=2)

    logger.info(f"Saved {len(sorted_subforums)} subforums to {output_path}")
    return output_data


def discover_subforums(
    crawler,
    save_to_file: bool = True,
    output_path: str = SUBFORUMS_CONFIG_FILE,
) -> List[Dict[str, Any]]:
    """Fetches Smogon forum index ONCE through crawler.fetch_url, parses and filters candidate subforums.

    Respects crawler delay, robots check, SQLite caching, dry_run, and max_requests.
    """
    logger.info(f"Discovering subforums from {SMOGON_FORUMS_INDEX_URL}")
    content, from_network = crawler.fetch_url(SMOGON_FORUMS_INDEX_URL)
    if not content:
        if crawler.dry_run:
            logger.debug("Dry-run mode and index page not cached. Zero requests made.")
        else:
            logger.warning(f"Could not fetch index page from {SMOGON_FORUMS_INDEX_URL}")
        return []

    raw_subforums = parse_subforums_from_html(content)
    filtered = filter_discovered_subforums(raw_subforums)

    if save_to_file and not crawler.dry_run:
        save_subforums_to_json(filtered, output_path=output_path)

    return filtered
