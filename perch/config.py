"""Where Perch keeps its files.

Everything private (OAuth secrets, token, database, logs) lives outside the
repo and outside iCloud, in ~/Library/Application Support/Perch by default.
Override with the PERCH_HOME environment variable.
"""

import os
from pathlib import Path

PERCH_HOME = Path(
    os.environ.get("PERCH_HOME", Path.home() / "Library" / "Application Support" / "Perch")
)

CREDENTIALS_PATH = PERCH_HOME / "credentials.json"  # OAuth client, downloaded from Google Cloud
TOKEN_PATH = PERCH_HOME / "token.json"  # written after you log in
DB_PATH = PERCH_HOME / "perch.db"
LOG_DIR = Path.home() / "Library" / "Logs" / "Perch"

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]

# Only mail on or after this moment is synced (2024-01-01 00:00 UTC, Unix seconds).
# Used as Gmail search "after:<seconds>"; seconds avoid Gmail's timezone guess for dates.
SYNC_SINCE = 1704067200


def ensure_dirs() -> None:
    PERCH_HOME.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
