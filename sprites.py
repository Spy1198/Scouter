"""
Showdown Pokémon sprite downloader, identifier normalization, and local caching.
"""

import logging
import os
import re
import time
import requests

from config import USER_AGENT

logger = logging.getLogger("scout.sprites")

# Base URL for Showdown sprites
SHOWDOWN_SPRITES_BASE_URL = "https://play.pokemonshowdown.com/sprites"

# Base species whose hyphen is part of their name (hyphen is dropped in sprite IDs)
HYPHENATED_BASE_SPECIES: list[str] = [
    "Porygon-Z",
    "Ho-Oh",
    "Wo-Chien",
    "Chien-Pao",
    "Ting-Lu",
    "Chi-Yu",
    "Jangmo-o",
    "Hakamo-o",
    "Kommo-o",
    "Nidoran-F",
    "Nidoran-M",
]

# Valid 1x1 transparent RGBA PNG bytes
BLANK_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc````\x00"
    b"\x00\x00\x05\x00\x01\xa5\xf6E@\x00\x00\x00\x00IEND\xaeB`\x82"
)


def split_species_forme(species: str) -> tuple[str, str]:
    """
    Splits a species name into (base, forme).
    Handles base species with intrinsic hyphens defined in HYPHENATED_BASE_SPECIES.
    """
    species = (species or "").strip()
    if not species:
        return "", ""

    species_lower = species.lower()
    for exc in HYPHENATED_BASE_SPECIES:
        exc_lower = exc.lower()
        if species_lower == exc_lower:
            return exc, ""
        if species_lower.startswith(exc_lower + "-"):
            forme = species[len(exc) + 1 :].strip()
            return exc, forme

    if "-" in species:
        parts = species.split("-", 1)
        return parts[0].strip(), parts[1].strip()

    return species, ""


def base_species_id(species: str) -> str:
    """
    Returns the cleaned alphanumeric lowercase ID for the base species.
    """
    base, _ = split_species_forme(species)
    return re.sub(r"[^a-zA-Z0-9]", "", base).lower()


def sprite_id(species: str) -> str:
    """
    Computes Showdown sprite ID for a species:
    lowercase base species ID (letters and digits only) + '-' + forme ID with punctuation removed.
    Base names whose hyphen is part of the name drop it.
    """
    base, forme = split_species_forme(species)
    base_id = re.sub(r"[^a-zA-Z0-9]", "", base).lower()
    if not base_id:
        return ""
    if forme:
        forme_id = re.sub(r"[^a-zA-Z0-9]", "", forme).lower()
        if forme_id:
            return f"{base_id}-{forme_id}"
    return base_id


def get_candidate_urls(species: str) -> list[str]:
    """
    Returns candidate sprite URLs in fallback order:
    1. dex/<id>.png
    2. gen5/<id>.png
    3. dex/<base>.png (if base != id)
    4. gen5/<base>.png (if base != id)
    """
    sid = sprite_id(species)
    if not sid:
        return []
    base_id = base_species_id(species)
    urls = [
        f"{SHOWDOWN_SPRITES_BASE_URL}/dex/{sid}.png",
        f"{SHOWDOWN_SPRITES_BASE_URL}/gen5/{sid}.png",
    ]
    if base_id and base_id != sid:
        urls.append(f"{SHOWDOWN_SPRITES_BASE_URL}/dex/{base_id}.png")
        urls.append(f"{SHOWDOWN_SPRITES_BASE_URL}/gen5/{base_id}.png")
    return urls


def _ensure_placeholder(cache_dir: str) -> str:
    """
    Ensures that placeholder.png exists in cache_dir and returns its path.
    """
    os.makedirs(cache_dir, exist_ok=True)
    placeholder_path = os.path.join(cache_dir, "placeholder.png")
    if not os.path.exists(placeholder_path):
        with open(placeholder_path, "wb") as f:
            f.write(BLANK_PNG_BYTES)
    return placeholder_path


def get_sprite_path(
    species: str,
    cache_dir: str = "sprites_cache",
    delay: float = 1.0,
    max_retries: int = 3,
    session: requests.Session | None = None,
) -> str:
    """
    Returns the local path to the sprite PNG for the given species.
    Checks cache_dir first; if missing, attempts to download using candidate URLs
    in order:
      1. dex/<id>.png
      2. gen5/<id>.png
      3. dex/<base>.png (if base != id)
      4. gen5/<base>.png (if base != id)
    If all candidate URLs fail, falls back to a blank placeholder PNG.
    """
    sid = sprite_id(species)
    if not sid:
        return _ensure_placeholder(cache_dir)

    cache_path = os.path.join(cache_dir, f"{sid}.png")
    if os.path.exists(cache_path):
        return cache_path

    os.makedirs(cache_dir, exist_ok=True)
    headers = {"User-Agent": USER_AGENT}
    candidate_urls = get_candidate_urls(species)
    req_get = session.get if session else requests.get

    for url in candidate_urls:
        logger.info(f"Attempting to download sprite: {url}")
        for attempt in range(max_retries):
            try:
                resp = req_get(url, headers=headers, timeout=10)
                if resp.status_code == 200:
                    with open(cache_path, "wb") as f:
                        f.write(resp.content)
                    if delay > 0:
                        time.sleep(delay)
                    return cache_path
                if resp.status_code == 404:
                    logger.debug(f"Sprite not found (404): {url}")
                    if delay > 0:
                        time.sleep(delay)
                    break
                if resp.status_code == 429:
                    sleep_time = (attempt + 1) * 2
                    logger.warning(
                        f"Rate limited (429) fetching {url}. Backing off {sleep_time}s..."
                    )
                    time.sleep(sleep_time)
                    continue
                if 500 <= resp.status_code < 600:
                    sleep_time = (attempt + 1) * 2
                    logger.warning(
                        f"Server error ({resp.status_code}) fetching {url}. Retrying in {sleep_time}s..."
                    )
                    time.sleep(sleep_time)
                    continue
                logger.warning(
                    f"Unexpected status code {resp.status_code} fetching {url}"
                )
                if delay > 0:
                    time.sleep(delay)
                break
            except requests.RequestException as e:
                sleep_time = (attempt + 1) * 2
                logger.warning(
                    f"Request error fetching {url} (attempt {attempt + 1}): {e}"
                )
                time.sleep(sleep_time)

    logger.warning(
        f"All sprite candidate URLs failed for {species}, using placeholder"
    )
    return _ensure_placeholder(cache_dir)
