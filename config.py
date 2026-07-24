"""Load settings from environment."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

BASE_URL = "https://recreation.utoronto.ca/"

STORAGE_STATE_PATH = Path(os.getenv("STORAGE_STATE_PATH", "state.json"))

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN", "")
DISCORD_GUILD_ID = os.getenv("DISCORD_GUILD_ID")
NOTIFY_CHANNEL_ID = os.getenv("NOTIFY_CHANNEL_ID")
ADMIN_USER_ID = os.getenv("ADMIN_USER_ID")

POLL_INTERVAL_SECONDS = max(60, int(os.getenv("POLL_INTERVAL_SECONDS", "120")))
SCRAPER_HEADLESS = os.getenv("SCRAPER_HEADLESS", "true").lower() in (
    "1",
    "true",
    "yes",
)

TZ_NAME = os.getenv("TZ", "America/Toronto")

DATA_DB_PATH = Path(os.getenv("DATA_DB_PATH", "badminton_stalker.db"))

# Mention everyone when slots open (set MENTION_EVERYONE=false to disable)
MENTION_EVERYONE = os.getenv("MENTION_EVERYONE", "true").lower() in (
    "1",
    "true",
    "yes",
)
