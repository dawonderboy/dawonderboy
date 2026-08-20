"""Configuration and constants for the morning-commute CLI."""
import os
from pathlib import Path

CLIENT_ID = os.environ.get("SPOTIFY_CLIENT_ID", "")
REDIRECT_URI = os.environ.get("SPOTIFY_REDIRECT_URI", "http://127.0.0.1:8888/callback")
REDIRECT_PORT = 8888

SCOPES = "user-modify-playback-state user-read-playback-state user-read-playback-position"

# Token + queue log live outside the repo by default. Override with
# SPOTIFY_COMMUTE_HOME for testing, but never point this at a tracked path.
CONFIG_DIR = Path(os.environ.get("SPOTIFY_COMMUTE_HOME", str(Path.home() / ".spotify-commute")))
TOKEN_PATH = CONFIG_DIR / "token.json"
QUEUE_LOG_PATH = CONFIG_DIR / "queue_log.jsonl"

MORNING_PLAYLIST_URI = "spotify:playlist:6qV72DoxdNxFkNdt1doml1"
NPR_SHOW_NAME = "NPR News Now"

# Optional target device (ID or name). The --device flag overrides this.
# Set it in the launchd plist / crontab so the scheduled run can wake a
# specific speaker or phone instead of depending on whatever Spotify
# happens to consider active at 7:45am.
DEFAULT_DEVICE = os.environ.get("SPOTIFY_DEVICE", "")

# weekday(): Monday=0 ... Sunday=6. Weekends are absent -> exit quietly.
SECOND_SHOW_BY_WEEKDAY = {
    0: "What A Day",   # Monday
    1: "Marketplace",  # Tuesday
    2: "What A Day",   # Wednesday
    3: "Marketplace",  # Thursday
    4: "What A Day",   # Friday
}

API_BASE = "https://api.spotify.com/v1"
ACCOUNTS_BASE = "https://accounts.spotify.com"
REQUEST_TIMEOUT = 10
QUEUE_SLEEP_SECONDS = 2
