import time
import requests
import logging

logger = logging.getLogger("scout.fetcher")

USER_AGENT = "ScoutCore/1.0 (educational Showdown & Smogon scouting tool)"
HEADERS = {"User-Agent": USER_AGENT}

SEARCH_PAGE_SIZE = 51

def fetch_replay_search(player: str, format_tier: str, since_timestamp: int = 0, delay: float = 1.0) -> list:
    """
    Fetches all public Showdown replays for a given player and format,
    handling pagination via the 'before' parameter.
    Stops when no more replays are returned or when replay uploadtime < since_timestamp.
    """
    all_replays = []
    before = None

    while True:
        url = f"https://replay.pokemonshowdown.com/search.json?user={requests.utils.quote(player)}&format={requests.utils.quote(format_tier)}"
        if before:
            url += f"&before={before}"

        logger.info(f"Fetching replay search: {url}")
        try:
            response = requests.get(url, headers=HEADERS, timeout=15)
            if response.status_code == 429:
                logger.warning("Rate limited (429). Backing off for 10 seconds...")
                time.sleep(10)
                continue
            response.raise_for_status()
            data = response.json()
        except Exception as e:
            logger.error(f"Error fetching replay search for {player} ({format_tier}): {e}")
            break

        if not data or not isinstance(data, list):
            break

        batch_replays = []
        oldest_time = None
        for item in data:
            uploadtime = item.get("uploadtime", 0)
            if oldest_time is None or uploadtime < oldest_time:
                oldest_time = uploadtime

            # Filter out if older than since_timestamp
            if since_timestamp and uploadtime < since_timestamp:
                continue

            batch_replays.append(item)

        all_replays.extend(batch_replays)

        # If fewer than expected or oldest replay is older than since_timestamp, or no new oldest time, break
        if len(data) < SEARCH_PAGE_SIZE or (since_timestamp and oldest_time and oldest_time < since_timestamp):
            break

        # Avoid infinite loop if before doesn't change
        if before == oldest_time:
            break
        before = oldest_time

        time.sleep(delay)

    return all_replays

def fetch_replay_log(replay_id: str, delay: float = 0.5) -> dict:
    """
    Fetches the JSON log for a given replay ID (supports standard and smogtours-<format>-<id> IDs).
    """
    url = f"https://replay.pokemonshowdown.com/{replay_id}.json"
    logger.info(f"Fetching replay log: {url}")

    for attempt in range(3):
        try:
            response = requests.get(url, headers=HEADERS, timeout=15)
            if response.status_code == 404:
                logger.warning(f"Replay log not found: {replay_id}")
                return {}
            if response.status_code == 429:
                sleep_time = (attempt + 1) * 5
                logger.warning(f"Rate limited. Sleeping {sleep_time}s...")
                time.sleep(sleep_time)
                continue
            response.raise_for_status()
            time.sleep(delay)
            return response.json()
        except Exception as e:
            logger.error(f"Attempt {attempt+1} failed for replay {replay_id}: {e}")
            time.sleep(2 * (attempt + 1))

    return {}
