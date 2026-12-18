import pytest
from googleapiclient.errors import HttpError

from perch import db, poll
from perch.auth import AuthRequired
from perch.backfill import backfill
from tests.fakes import FakeGmail, fake_fetch, raw_message

nosleep = lambda s: None


class Resp(dict):
    def __init__(self, status):
        super().__init__()
        self.status = status
        self.reason = ""


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


def seed(conn, box, history_id="100"):
    backfill(FakeGmail(box, page_size=10, history_id=history_id), conn,
             fetch=fake_fetch(box), sleep=nosleep)


def test_poll_adds_new_message_and_moves_cursor(conn):
    box = {"m1": raw_message("m1")}
    seed(conn, box)
    box["m2"] = raw_message("m2")
    pages = [{"historyId": "105", "history": [{"messagesAdded": [{"message": {"id": "m2"}}]}]}]
    stats = poll.poll_once(FakeGmail(box, history_pages=pages), conn,
                           fetch=fake_fetch(box), sleep=nosleep)
    assert stats["added"] == 1
    assert db.known_message_ids(conn) == {"m1", "m2"}
    assert db.get_sync_state(conn)["last_history_id"] == "105"


def test_poll_applies_label_changes_as_events(conn):
    box = {"m1": raw_message("m1", labels=("INBOX", "UNREAD"))}
    seed(conn, box)
    pages = [{"historyId": "101", "history": [
        {"labelsAdded": [{"message": {"id": "m1"}, "labelIds": ["STARRED"]}]},
        {"labelsRemoved": [{"message": {"id": "m1"}, "labelIds": ["UNREAD"]}]},
    ]}]
    poll.poll_once(FakeGmail(box, history_pages=pages), conn, fetch=fake_fetch(box), sleep=nosleep)
    assert db.labels_of(conn, "m1") == {"INBOX", "STARRED"}
    events = conn.execute("SELECT label_id, action FROM label_events ORDER BY rowid").fetchall()
    assert [tuple(e) for e in events] == [("STARRED", "added"), ("UNREAD", "removed")]


def test_poll_deletes(conn):
    box = {"m1": raw_message("m1")}
    seed(conn, box)
    pages = [{"historyId": "101", "history": [{"messagesDeleted": [{"message": {"id": "m1"}}]}]}]
    poll.poll_once(FakeGmail(box, history_pages=pages), conn, fetch=fake_fetch(box), sleep=nosleep)
    assert db.known_message_ids(conn) == set()


def test_added_then_deleted_in_same_poll_is_not_fetched(conn):
    box = {"m1": raw_message("m1")}
    seed(conn, box)
    pages = [{"historyId": "102", "history": [
        {"messagesAdded": [{"message": {"id": "m9"}}]},
        {"messagesDeleted": [{"message": {"id": "m9"}}]},
    ]}]
    calls = []
    fetch = lambda s, ids: calls.append(ids) or {}
    poll.poll_once(FakeGmail(box, history_pages=pages), conn, fetch=fetch, sleep=nosleep)
    assert calls == []


def test_poll_follows_history_pages(conn):
    box = {"m1": raw_message("m1")}
    seed(conn, box)
    box["m2"] = raw_message("m2")
    box["m3"] = raw_message("m3")
    pages = [
        {"historyId": "110", "nextPageToken": "1",
         "history": [{"messagesAdded": [{"message": {"id": "m2"}}]}]},
        {"historyId": "120", "history": [{"messagesAdded": [{"message": {"id": "m3"}}]}]},
    ]
    poll.poll_once(FakeGmail(box, history_pages=pages), conn, fetch=fake_fetch(box), sleep=nosleep)
    assert db.known_message_ids(conn) == {"m1", "m2", "m3"}
    assert db.get_sync_state(conn)["last_history_id"] == "120"


def test_failed_poll_does_not_move_cursor(conn):
    box = {"m1": raw_message("m1")}
    seed(conn, box)
    pages = [{"historyId": "200", "history": [{"messagesAdded": [{"message": {"id": "m2"}}]}]}]

    def broken_fetch(s, ids):
        raise OSError("network down")

    # Network errors are retried; when they never stop, fetch gives up.
    with pytest.raises(RuntimeError, match="gave up"):
        poll.poll_once(FakeGmail(box, history_pages=pages), conn, fetch=broken_fetch, sleep=nosleep)
    conn.rollback()
    assert db.get_sync_state(conn)["last_history_id"] == "100"


def test_404_raises_history_too_old(conn):
    seed(conn, {"m1": raw_message("m1")})
    svc = FakeGmail({}, history_error=HttpError(Resp(404), b""))
    with pytest.raises(poll.HistoryTooOld):
        poll.poll_once(svc, conn, sleep=nosleep)


def test_full_resync_refreshes_labels_and_drops_stale(conn):
    seed(conn, {"m1": raw_message("m1", labels=("INBOX",)),
                "old": raw_message("old")})
    box = {"m1": raw_message("m1", labels=("INBOX", "STARRED")),
           "m2": raw_message("m2")}
    stats = poll.full_resync(FakeGmail(box, page_size=10, history_id="900"), conn,
                             fetch=fake_fetch(box), sleep=nosleep)
    assert db.known_message_ids(conn) == {"m1", "m2"}
    assert db.labels_of(conn, "m1") == {"INBOX", "STARRED"}
    assert stats["removed_stale"] == 1
    assert db.get_sync_state(conn)["last_history_id"] == "900"


def test_run_forever_survives_auth_and_network_errors(conn):
    seed(conn, {"m1": raw_message("m1")})
    outcomes = iter([AuthRequired("expired"), OSError("offline"), "ok"])
    sleeps = []

    def get_service():
        o = next(outcomes)
        if isinstance(o, Exception):
            raise o
        return FakeGmail({}, history_pages=[{"historyId": "101"}])

    poll.run_forever(get_service, conn, interval=1, sleep=sleeps.append, max_loops=3)
    assert sleeps == [poll.AUTH_RETRY_INTERVAL, 1, 1]
    assert db.get_sync_state(conn)["last_history_id"] == "101"
