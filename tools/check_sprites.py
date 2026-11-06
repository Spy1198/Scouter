"""
Offline utility script to verify sprite availability against Pokémon Showdown.
Reads a results JSON, collects unique species, requests candidate sprite URLs
with a 1-second delay, and prints any non-200 responses.
"""

import json
import os
import sys
import time
import requests

# Add parent directory to path to import config and sprites
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import USER_AGENT
from sprites import get_candidate_urls, sprite_id


def extract_unique_species(data: object) -> list[str]:
    """
    Recursively extracts all unique Pokémon species names from a results JSON structure.
    """
    species_set: set[str] = set()

    def _walk(obj: object) -> None:
        if isinstance(obj, dict):
            if "species" in obj and isinstance(obj["species"], str):
                sp = obj["species"].strip()
                if sp:
                    species_set.add(sp)
            for v in obj.values():
                _walk(v)
        elif isinstance(obj, list):
            for item in obj:
                _walk(item)

    _walk(data)
    return sorted(species_set)


def check_sprites(json_path: str, delay: float = 1.0) -> None:
    """
    Reads results JSON, requests candidate sprite URLs in order,
    and prints any non-200 responses.
    """
    if not os.path.exists(json_path):
        print(f"Error: file not found: {json_path}", file=sys.stderr)
        sys.exit(1)

    with open(json_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    species_list = extract_unique_species(data)
    print(f"Loaded {len(species_list)} unique species from {json_path}")
    headers = {"User-Agent": USER_AGENT}

    for idx, species in enumerate(species_list, 1):
        candidates = get_candidate_urls(species)
        if not candidates:
            print(f"[{idx}/{len(species_list)}] No candidate URLs for species: {species}")
            continue

        resolved = False
        for url in candidates:
            time.sleep(delay)
            try:
                resp = requests.get(url, headers=headers, timeout=10)
                if resp.status_code == 200:
                    resolved = True
                    break
                else:
                    print(f"[{resp.status_code}] {url} ({species})")
            except requests.RequestException as e:
                print(f"[ERROR] {url} ({species}): {e}")

        if not resolved:
            print(f"[FAILED] No sprite found for {species} across all candidate URLs")


def main() -> None:
    if len(sys.argv) < 2:
        print("Usage: python tools/check_sprites.py <results.json>")
        sys.exit(1)

    json_path = sys.argv[1]
    check_sprites(json_path)


if __name__ == "__main__":
    main()
