"""Runtime configuration, all from environment variables."""

import os
import secrets
from pathlib import Path

CONFIG_DIR = Path(os.environ.get("DEEPCUT_CONFIG", "/config"))
CONFIG_DIR.mkdir(parents=True, exist_ok=True)

# Accounts and sign-in sessions. Each account's own data (deepcut.db, browser.json, cookies.txt)
# lives in its own folder: see spaces.py. The first account's folder is CONFIG_DIR itself.
SERVER_DB = CONFIG_DIR / "server.db"
VERSION = os.environ.get("DEEPCUT_VERSION", "dev")  # set when the Docker image is built

DEMO = os.environ.get("DEEPCUT_DEMO", "") == "1"
# Before accounts, one shared password guarded the server. If it's still set, it also works as the
# first-time setup code, so an existing install can be claimed without reading the logs.
PASSWORD = os.environ.get("DEEPCUT_PASSWORD", "")

_secret_file = CONFIG_DIR / ".secret"
if not _secret_file.exists():
    _secret_file.write_text(secrets.token_hex(32))
SECRET = _secret_file.read_text().strip()

# Defaults for the sync job; editable from the UI (stored in the kv table).
DEFAULT_SETTINGS = {
    "expand_artists": 40,  # how many of your library artists to pull full catalogs for
    "catalog_depth": 100,  # songs per artist catalog (ordered by popularity)
    "related_per_artist": 3,  # related artists to explore per library artist
    "radio_seeds": 10,  # liked tracks to pull a YT Music radio for, per sync
    "sync_ratings": True,  # thumbs up/down also likes/dislikes in YouTube Music
    "report_history": False,  # add finished plays to your YouTube Music history
    "hide_ai": True,  # never queue songs YouTube labels as made with generative AI
    "auto_sync": True,  # library sync daily, full sync weekly, in the background
    "normalize_volume": True,  # turn loud songs down to YouTube's loudness target
    "crossfade": 0,  # seconds of overlap between songs; 0 = gapless
    "release_days": 60,  # how long an album or single counts as a new release
    "blend_ok": False,  # others on this server may mix your library into their queue (Blend)
    "buffer_ahead": True,  # download the next songs while one plays, so a lost signal doesn't stop the music
}
