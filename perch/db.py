"""SQLite storage: schema and the small helpers the sync code needs."""

import sqlite3
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS threads (
    id              TEXT PRIMARY KEY,          -- Gmail threadId
    last_message_at INTEGER                    -- ms since epoch
);

CREATE TABLE IF NOT EXISTS messages (
    id            TEXT PRIMARY KEY,            -- Gmail message id
    thread_id     TEXT NOT NULL REFERENCES threads(id),
    internal_date INTEGER NOT NULL,            -- ms since epoch, from Gmail
    from_addr     TEXT,
    from_domain   TEXT,
    to_addrs      TEXT,
    subject       TEXT,
    snippet       TEXT,
    body_text     TEXT,
    raw_json      TEXT NOT NULL,               -- full Gmail response
    fetched_at    INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_thread ON messages(thread_id);
CREATE INDEX IF NOT EXISTS idx_messages_date   ON messages(internal_date);

CREATE TABLE IF NOT EXISTS message_labels (
    message_id TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    label_id   TEXT NOT NULL,
    PRIMARY KEY (message_id, label_id)
);
CREATE INDEX IF NOT EXISTS idx_labels_label ON message_labels(label_id);

CREATE TABLE IF NOT EXISTS label_events (
    message_id TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    label_id   TEXT NOT NULL,
    action     TEXT NOT NULL CHECK (action IN ('added', 'removed')),
    at         INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_label_events_msg ON label_events(message_id);

CREATE TABLE IF NOT EXISTS sync_state (
    id                  INTEGER PRIMARY KEY CHECK (id = 1),
    last_history_id     TEXT,
    backfill_page_token TEXT,
    backfill_done       INTEGER NOT NULL DEFAULT 0,
    last_sync_at        INTEGER,
    resync_in_progress  INTEGER NOT NULL DEFAULT 0  -- full resync started, not finished
);
INSERT OR IGNORE INTO sync_state (id) VALUES (1);

CREATE TABLE IF NOT EXISTS classifications (
    message_id     TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    model_version  TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    category       TEXT,
    fields_json    TEXT,
    raw_output     TEXT,
    created_at     INTEGER NOT NULL,
    PRIMARY KEY (message_id, model_version, prompt_version)
);
"""


def now_ms() -> int:
    return int(time.time() * 1000)


def connect(path: Path | str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")   # off by default in SQLite
    conn.execute("PRAGMA journal_mode = WAL")  # readers do not block the writer
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """Add columns that databases created with an older schema do not have."""
    columns = {r["name"] for r in conn.execute("PRAGMA table_info(sync_state)")}
    if "resync_in_progress" not in columns:
        conn.execute(
            "ALTER TABLE sync_state ADD COLUMN resync_in_progress INTEGER NOT NULL DEFAULT 0"
        )


# ---- sync state -----------------------------------------------------------

def get_sync_state(conn: sqlite3.Connection) -> sqlite3.Row:
    return conn.execute("SELECT * FROM sync_state WHERE id = 1").fetchone()


def update_sync_state(conn: sqlite3.Connection, **fields) -> None:
    allowed = {"last_history_id", "backfill_page_token", "backfill_done", "last_sync_at",
               "resync_in_progress"}
    bad = set(fields) - allowed
    if bad:
        raise ValueError(f"unknown sync_state fields: {bad}")
    cols = ", ".join(f"{k} = ?" for k in fields)
    conn.execute(f"UPDATE sync_state SET {cols} WHERE id = 1", list(fields.values()))


# ---- messages -------------------------------------------------------------

def upsert_message(conn: sqlite3.Connection, msg: dict) -> None:
    """Store one parsed message (see gmail.parse_message) and its labels.

    Labels are replaced with Gmail's current set. This is not a label change
    the user made, so no label_events are written here.
    """
    conn.execute(
        """
        INSERT INTO threads (id, last_message_at) VALUES (?, ?)
        ON CONFLICT(id) DO UPDATE SET
            last_message_at = MAX(COALESCE(last_message_at, 0), excluded.last_message_at)
        """,
        (msg["thread_id"], msg["internal_date"]),
    )
    conn.execute(
        """
        INSERT INTO messages (id, thread_id, internal_date, from_addr, from_domain,
                              to_addrs, subject, snippet, body_text, raw_json, fetched_at)
        VALUES (:id, :thread_id, :internal_date, :from_addr, :from_domain,
                :to_addrs, :subject, :snippet, :body_text, :raw_json, :fetched_at)
        ON CONFLICT(id) DO UPDATE SET
            thread_id = excluded.thread_id,
            internal_date = excluded.internal_date,
            from_addr = excluded.from_addr,
            from_domain = excluded.from_domain,
            to_addrs = excluded.to_addrs,
            subject = excluded.subject,
            snippet = excluded.snippet,
            body_text = excluded.body_text,
            raw_json = excluded.raw_json,
            fetched_at = excluded.fetched_at
        """,
        {**msg, "fetched_at": now_ms()},
    )
    conn.execute("DELETE FROM message_labels WHERE message_id = ?", (msg["id"],))
    conn.executemany(
        "INSERT INTO message_labels (message_id, label_id) VALUES (?, ?)",
        [(msg["id"], label) for label in msg["label_ids"]],
    )


def message_exists(conn: sqlite3.Connection, message_id: str) -> bool:
    row = conn.execute("SELECT 1 FROM messages WHERE id = ?", (message_id,)).fetchone()
    return row is not None


def known_message_ids(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT id FROM messages")}


def delete_message(conn: sqlite3.Connection, message_id: str) -> None:
    conn.execute("DELETE FROM messages WHERE id = ?", (message_id,))


def change_labels(
    conn: sqlite3.Connection, message_id: str, label_ids: list[str], action: str
) -> None:
    """Apply a label change seen in Gmail history and log it as an event."""
    if not message_exists(conn, message_id):
        return
    at = now_ms()
    for label in label_ids:
        if action == "added":
            cur = conn.execute(
                "INSERT OR IGNORE INTO message_labels (message_id, label_id) VALUES (?, ?)",
                (message_id, label),
            )
        elif action == "removed":
            cur = conn.execute(
                "DELETE FROM message_labels WHERE message_id = ? AND label_id = ?",
                (message_id, label),
            )
        else:
            raise ValueError(action)
        if cur.rowcount:  # only log real changes
            conn.execute(
                "INSERT INTO label_events (message_id, label_id, action, at) VALUES (?, ?, ?, ?)",
                (message_id, label, action, at),
            )


def labels_of(conn: sqlite3.Connection, message_id: str) -> set[str]:
    rows = conn.execute(
        "SELECT label_id FROM message_labels WHERE message_id = ?", (message_id,)
    )
    return {r[0] for r in rows}
