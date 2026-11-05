"""Configuration settings for ScoutCore."""

import os

# Smogon-approved User-Agent
USER_AGENT = "ScoutCore/1.0 (Smogon user: SorRel)"

# Base URLs
SMOGON_BASE_URL = "https://www.smogon.com"
ROBOTS_TXT_URL = "https://www.smogon.com/robots.txt"

# Polite crawling defaults
DEFAULT_MIN_DELAY = 1.0
DEFAULT_MAX_DELAY = 2.0
DEFAULT_DELAY = 1.5

# Max retries on transient network errors
MAX_RETRIES = 3

# Stop crawling on repeated 403 or 429 responses
MAX_CONSECUTIVE_RATE_LIMITS = 3

# Default SQLite database path
DEFAULT_DB_PATH = "scout.db"

# Default tournament subforums to crawl
DEFAULT_TOURNAMENT_SUBFORUMS = [
    "/forums/forums/official-smogon-tournament.463/",
    "/forums/forums/official-ladder-tournament.465/",
    "/forums/forums/smogon-premier-league.130/",
    "/forums/forums/world-cup-of-pokemon.234/",
    "/forums/forums/smogon-tour.49/",
    "/forums/forums/smogon-classic.334/",
    "/forums/forums/smogon-grand-slam.208/",
    "/forums/forums/smogon-champions-league.453/",
    "/forums/forums/circuit-tournaments.351/",
]

# Path to subforums config file
SUBFORUMS_CONFIG_FILE = os.path.join(os.path.dirname(__file__), "subforums.json")
