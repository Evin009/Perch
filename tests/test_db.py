import sqlite3

import pytest

from perch import db


def make_msg(id="m1", thread="t1", date=1000, labels=("INBOX", "UNREAD")):
    return {
        "id": id,
        "thread_id": thread,
        "internal_date": date,
        "from_addr": "a@x.com",
        "from_domain": "x.com",
        "to_addrs": "me@y.com",
        "subject": "hi",
        "snippet": "hi",
        "body_text": "hi",
        "raw_json": "{}",
        "label_ids": list(labels),
    }


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


def test_schema_is_idempotent(tmp_path):
    db.connect(tmp_path / "t.db").close()
    db.connect(tmp_path / "t.db").close()  # second run must not fail


def test_sync_state_has_one_row(conn):
    assert conn.execute("SELECT COUNT(*) FROM sync_state").fetchone()[0] == 1
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO sync_state (id) VALUES (2)")


def test_upsert_twice_keeps_one_row_and_latest_labels(conn):
    db.upsert_message(conn, make_msg(labels=("INBOX", "UNREAD")))
    db.upsert_message(conn, make_msg(labels=("INBOX",)))
    assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 1
    assert db.labels_of(conn, "m1") == {"INBOX"}


def test_thread_last_message_at_only_moves_forward(conn):
    db.upsert_message(conn, make_msg(id="m2", date=5000))
    db.upsert_message(conn, make_msg(id="m1", date=1000))
    row = conn.execute("SELECT last_message_at FROM threads WHERE id = 't1'").fetchone()
    assert row[0] == 5000


def test_label_change_logs_event_only_when_real(conn):
    db.upsert_message(conn, make_msg(labels=("INBOX",)))
    db.change_labels(conn, "m1", ["STARRED"], "added")
    db.change_labels(conn, "m1", ["STARRED"], "added")  # no-op, already there
    db.change_labels(conn, "m1", ["INBOX"], "removed")
    events = conn.execute("SELECT label_id, action FROM label_events").fetchall()
    assert [tuple(e) for e in events] == [("STARRED", "added"), ("INBOX", "removed")]
    assert db.labels_of(conn, "m1") == {"STARRED"}


def test_delete_cascades_to_labels(conn):
    db.upsert_message(conn, make_msg())
    db.delete_message(conn, "m1")
    assert conn.execute("SELECT COUNT(*) FROM message_labels").fetchone()[0] == 0


def test_label_change_on_unknown_message_is_ignored(conn):
    db.change_labels(conn, "nope", ["STARRED"], "added")
    assert conn.execute("SELECT COUNT(*) FROM label_events").fetchone()[0] == 0


OLD_SYNC_STATE = """
CREATE TABLE sync_state (
    id                  INTEGER PRIMARY KEY CHECK (id = 1),
    last_history_id     TEXT,
    backfill_page_token TEXT,
    backfill_done       INTEGER NOT NULL DEFAULT 0,
    last_sync_at        INTEGER
);
INSERT INTO sync_state VALUES (1, '555', NULL, 1, 42);
"""


def test_old_database_gains_resync_column_and_keeps_data(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    # The old schema: today's other tables plus the old sync_state.
    old.executescript(OLD_SYNC_STATE + db.SCHEMA)
    old.execute("INSERT INTO threads VALUES ('t1', 1000)")
    old.execute("INSERT INTO messages (id, thread_id, internal_date, raw_json, fetched_at) "
                "VALUES ('m1', 't1', 1000, '{}', 1)")
    old.commit()
    old.close()

    for _ in range(2):  # the second connect must not migrate again
        conn = db.connect(path)
        assert dict(db.get_sync_state(conn)) == {
            "id": 1, "last_history_id": "555", "backfill_page_token": None,
            "backfill_done": 1, "last_sync_at": 42, "resync_in_progress": 0,
        }
        assert db.known_message_ids(conn) == {"m1"}
        conn.close()
