import http.client
import sqlite3
from functools import partial

import httplib2
import pytest
from google.auth.exceptions import RefreshError, TransportError
from googleapiclient.errors import HttpError

from perch import config, db, gmail, poll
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


# ---- label changes on messages we do not have ------------------------------

SINCE_MS = config.SYNC_SINCE * 1000


def poll_not_spam(conn, message):
    """One poll that only reports SPAM removed from a message we never stored."""
    seed(conn, {"m1": raw_message("m1")})
    box = {"x": message}
    pages = [{"historyId": "101", "history": [
        {"labelsRemoved": [{"message": {"id": "x"}, "labelIds": ["SPAM"]}]},
        {"labelsAdded": [{"message": {"id": "x"}, "labelIds": ["INBOX"]}]},
    ]}]
    return poll.poll_once(FakeGmail(box, history_pages=pages), conn,
                          fetch=fake_fetch(box), sleep=nosleep)


def test_message_moved_out_of_spam_is_stored(conn):
    stats = poll_not_spam(conn, raw_message("x", date=SINCE_MS, labels=("INBOX",)))
    assert db.known_message_ids(conn) == {"m1", "x"}
    assert db.labels_of(conn, "x") == {"INBOX"}
    assert stats["added"] == 1


@pytest.mark.parametrize("date, labels", [
    (SINCE_MS - 1, ("INBOX",)),
    (SINCE_MS, ("SPAM",)),
    (SINCE_MS, ("TRASH", "STARRED")),
])
def test_label_change_does_not_store_old_spam_or_trash(conn, date, labels):
    stats = poll_not_spam(conn, raw_message("x", date=date, labels=labels))
    assert db.known_message_ids(conn) == {"m1"}
    assert stats["added"] == 0
    assert db.get_sync_state(conn)["last_history_id"] == "101"


def test_label_change_then_delete_is_not_fetched(conn):
    seed(conn, {"m1": raw_message("m1")})
    pages = [{"historyId": "101", "history": [
        {"labelsRemoved": [{"message": {"id": "x"}, "labelIds": ["TRASH"]}]},
        {"messagesDeleted": [{"message": {"id": "x"}}]},
    ]}]
    calls = []
    fetch = lambda s, ids: calls.append(ids) or {}
    poll.poll_once(FakeGmail({}, history_pages=pages), conn, fetch=fetch, sleep=nosleep)
    assert calls == []


# ---- interrupted full resync -----------------------------------------------

class Crash(Exception):
    pass


def resync_boxes(conn):
    """Stored: m1 and m3 with old labels, plus one that Gmail no longer has."""
    seed(conn, {"m1": raw_message("m1"), "m3": raw_message("m3"), "old": raw_message("old")})
    return {"m1": raw_message("m1", labels=("INBOX", "STARRED")),
            "m2": raw_message("m2"),
            "m3": raw_message("m3", labels=("INBOX", "STARRED"))}


def run_one_loop(monkeypatch, conn, box):
    for name in ("backfill", "poll_once", "full_resync"):
        monkeypatch.setattr(poll, name, partial(getattr(poll, name), fetch=fake_fetch(box),
                                                sleep=nosleep))
    svc = FakeGmail(box, history_id="900", history_pages=[{"historyId": "901"}])
    poll.run_forever(lambda: svc, conn, sleep=nosleep, max_loops=1)


def assert_resync_finished(conn):
    assert db.known_message_ids(conn) == {"m1", "m2", "m3"}
    assert db.labels_of(conn, "m1") == db.labels_of(conn, "m3") == {"INBOX", "STARRED"}
    state = db.get_sync_state(conn)
    assert state["resync_in_progress"] == 0
    assert state["last_history_id"] == "901"


def interrupt_resync_on_second_page(conn, box):
    def crashing_fetch(service, ids):
        if "m3" in ids:
            raise Crash
        return fake_fetch(box)(service, ids)

    with pytest.raises(Crash):
        poll.full_resync(FakeGmail(box, history_id="900"), conn, fetch=crashing_fetch, sleep=nosleep)
    conn.rollback()


def test_resync_interrupted_while_fetching_is_resumed(conn, monkeypatch):
    box = resync_boxes(conn)
    interrupt_resync_on_second_page(conn, box)
    run_one_loop(monkeypatch, conn, box)
    assert_resync_finished(conn)


def test_resync_interrupted_before_stale_delete_is_resumed(conn, monkeypatch):
    box = resync_boxes(conn)

    def crashing_list(service):
        raise Crash

    with monkeypatch.context() as m:
        m.setattr(poll.gmail, "list_all_message_ids", crashing_list)
        with pytest.raises(Crash):
            poll.full_resync(FakeGmail(box, history_id="900"), conn,
                             fetch=fake_fetch(box), sleep=nosleep)
    conn.rollback()
    run_one_loop(monkeypatch, conn, box)
    assert_resync_finished(conn)


def test_manual_backfill_during_interrupted_resync_still_refreshes(conn, monkeypatch):
    box = resync_boxes(conn)
    interrupt_resync_on_second_page(conn, box)
    backfill(FakeGmail(box), conn, fetch=fake_fetch(box), sleep=nosleep)  # `perch backfill`
    run_one_loop(monkeypatch, conn, box)
    assert_resync_finished(conn)


# ---- daemon error paths ----------------------------------------------------

def run_with_first_poll_failing(conn, error):
    """Two loops. The first history call raises error. Returns (sleeps, clients built)."""
    seed(conn, {"m1": raw_message("m1")})
    svc = FakeGmail({}, history_pages=[{"historyId": "101"}], history_error=error)
    sleeps, built = [], []

    def get_service():
        built.append(1)
        return svc

    def sleep(seconds):
        sleeps.append(seconds)
        svc.history_error = None

    poll.run_forever(get_service, conn, interval=1, sleep=sleep, max_loops=2)
    assert db.get_sync_state(conn)["last_history_id"] == "101"
    return sleeps, len(built)


@pytest.mark.parametrize("error", [
    httplib2.ServerNotFoundError("Unable to find the server"),
    TransportError("offline"),
    http.client.IncompleteRead(b"half an answer"),
])
def test_run_forever_backs_off_when_offline(conn, error):
    sleeps, built = run_with_first_poll_failing(conn, error)
    assert sleeps == [1, 1]
    assert built == 1


def test_run_forever_refresh_error_waits_for_login_with_new_client(conn):
    sleeps, built = run_with_first_poll_failing(conn, RefreshError("invalid_grant"))
    assert sleeps == [poll.AUTH_RETRY_INTERVAL, 1]
    assert built == 2


def test_run_forever_backs_off_when_fetch_gives_up(conn, monkeypatch):
    seed(conn, {"m1": raw_message("m1")})

    def offline(service, ids):
        raise OSError("network down")

    monkeypatch.setattr(poll, "poll_once", partial(poll.poll_once, fetch=offline, sleep=nosleep))
    pages = [{"historyId": "200", "history": [{"messagesAdded": [{"message": {"id": "m2"}}]}]}]
    sleeps = []
    poll.run_forever(lambda: FakeGmail({}, history_pages=pages), conn, interval=1,
                     sleep=sleeps.append, max_loops=2)
    assert sleeps == [1, 2]
    assert db.get_sync_state(conn)["last_history_id"] == "100"


def test_run_forever_does_not_hide_other_runtime_errors(conn):
    with pytest.raises(RuntimeError, match="a bug"):
        run_with_first_poll_failing(conn, RuntimeError("a bug"))


def test_temporary_refresh_failure_at_startup_backs_off_and_keeps_token(conn, tmp_path, monkeypatch):
    from perch import auth
    from tests.test_auth import FakeCreds, patch_token, temporary_failure

    seed(conn, {"m1": raw_message("m1")})
    token = tmp_path / "token.json"
    token.write_text("old")
    creds = FakeCreds()
    creds.refresh = temporary_failure
    patch_token(monkeypatch, creds)
    sleeps = []
    poll.run_forever(lambda: auth.get_credentials(False, tmp_path / "c.json", token), conn,
                     interval=1, sleep=sleeps.append, max_loops=2)
    assert sleeps == [1, 2]
    assert token.read_text() == "old"


def test_poll_does_not_lock_the_database_while_it_waits_for_gmail(conn, tmp_path):
    box = {"m1": raw_message("m1", labels=("INBOX", "UNREAD")), "m2": raw_message("m2")}
    seed(conn, box)
    del box["m2"]
    box["m3"] = raw_message("m3")
    pages = [
        {"historyId": "101", "nextPageToken": "1", "history": [
            {"labelsRemoved": [{"message": {"id": "m1"}, "labelIds": ["UNREAD"]}]},
            {"messagesDeleted": [{"message": {"id": "m2"}}]},
        ]},
        {"historyId": "102", "history": [{"messagesAdded": [{"message": {"id": "m3"}}]}]},
    ]
    waits = []

    def another_program_writes(where):
        other = sqlite3.connect(tmp_path / "t.db", timeout=0)
        try:
            other.execute("BEGIN IMMEDIATE")  # "database is locked" if the poll holds the lock
            other.rollback()
            waits.append(where)
        finally:
            other.close()

    class Service(FakeGmail):
        def history(self):
            another_program_writes("history")
            return super().history()

    def fetch(service, ids):
        another_program_writes("fetch")
        return fake_fetch(box)(service, ids)

    stats = poll.poll_once(Service(box, history_pages=pages), conn, fetch=fetch, sleep=nosleep)
    assert waits == ["history", "history", "fetch"]
    assert stats == {"added": 1, "deleted": 1, "label_changes": 1}
    assert db.known_message_ids(conn) == {"m1", "m3"}
    assert db.labels_of(conn, "m1") == {"INBOX"}


def test_label_change_after_delete_in_same_poll_stays_deleted(conn):
    box = {"m1": raw_message("m1")}
    seed(conn, box)
    pages = [{"historyId": "101", "history": [
        {"messagesDeleted": [{"message": {"id": "m1"}}]},
        {"labelsAdded": [{"message": {"id": "m1"}, "labelIds": ["STARRED"]}]},
    ]}]
    poll.poll_once(FakeGmail({}, history_pages=pages), conn, fetch=fake_fetch({}), sleep=nosleep)
    assert db.known_message_ids(conn) == set()
    assert conn.execute("SELECT COUNT(*) FROM label_events").fetchone()[0] == 0


# ---- new mail in spam or trash ---------------------------------------------

def poll_history(conn, box, history_id, *records):
    pages = [{"historyId": history_id, "history": list(records)}]
    return poll.poll_once(FakeGmail(box, history_pages=pages), conn,
                          fetch=fake_fetch(box), sleep=nosleep)


def added(mid):
    return {"messagesAdded": [{"message": {"id": mid}}]}


@pytest.mark.parametrize("label", ["SPAM", "TRASH"])
def test_new_mail_in_spam_or_trash_is_stored_only_when_moved_out(conn, label):
    seed(conn, {"m1": raw_message("m1")})
    box = {"x": raw_message("x", date=SINCE_MS, labels=(label, "UNREAD"))}
    stats = poll_history(conn, box, "101", added("x"))
    assert db.known_message_ids(conn) == {"m1"}
    assert stats["added"] == 0
    assert db.get_sync_state(conn)["last_history_id"] == "101"

    box["x"] = raw_message("x", date=SINCE_MS, labels=("INBOX", "UNREAD"))
    stats = poll_history(conn, box, "102",
                         {"labelsRemoved": [{"message": {"id": "x"}, "labelIds": [label]}]})
    assert db.known_message_ids(conn) == {"m1", "x"}
    assert db.labels_of(conn, "x") == {"INBOX", "UNREAD"}
    assert stats["added"] == 1


def test_new_mail_with_an_old_date_is_stored(conn):
    seed(conn, {"m1": raw_message("m1")})
    stats = poll_history(conn, {"x": raw_message("x", date=SINCE_MS - 1)}, "101", added("x"))
    assert db.known_message_ids(conn) == {"m1", "x"}
    assert stats["added"] == 1


def test_stored_mail_reported_as_new_again_still_gets_its_spam_label(conn):
    # Mail that arrives while the backfill runs is stored by it, then reported by the first poll.
    seed(conn, {"m1": raw_message("m1", labels=("INBOX", "UNREAD"))})
    stats = poll_history(conn, {"m1": raw_message("m1", labels=("SPAM",))}, "101", added("m1"))
    assert db.labels_of(conn, "m1") == {"SPAM"}
    assert stats["added"] == 1


# ---- full resync: stored mail that the listing leaves out ------------------

def listed(box):
    """What Gmail's listing returns: no spam, no trash, nothing before SYNC_SINCE."""
    return {i: m for i, m in box.items()
            if not {"SPAM", "TRASH"} & set(m["labelIds"]) and int(m["internalDate"]) >= SINCE_MS}


def unlisted_boxes(conn):
    """Stored: six messages, all in the inbox. Returns the mailbox as it is now."""
    before = {i: raw_message(i, date=SINCE_MS) for i in ("gone1", "gone2", "m1", "spam", "trash")}
    before["old"] = raw_message("old", date=SINCE_MS - 1)
    seed(conn, before)
    db.change_labels(conn, "trash", ["TRASH"], "added")
    conn.commit()
    return {"m1": before["m1"],
            "old": raw_message("old", date=SINCE_MS - 1, labels=("STARRED",)),
            "spam": raw_message("spam", date=SINCE_MS, labels=("SPAM",)),
            "trash": raw_message("trash", date=SINCE_MS, labels=("TRASH", "STARRED"))}


def assert_unlisted_mail_is_right(conn, box):
    assert db.known_message_ids(conn) == set(box)
    for mid, raw in box.items():
        assert db.labels_of(conn, mid) == set(raw["labelIds"])
    events = conn.execute("SELECT message_id, label_id FROM label_events").fetchall()
    assert [tuple(e) for e in events] == [("trash", "TRASH")]  # history of kept mail is kept
    assert db.get_sync_state(conn)["resync_in_progress"] == 0


def test_full_resync_deletes_only_mail_that_gmail_no_longer_has(conn):
    box = unlisted_boxes(conn)
    stats = poll.full_resync(FakeGmail(listed(box), page_size=10), conn,
                             fetch=fake_fetch(box), sleep=nosleep)
    assert_unlisted_mail_is_right(conn, box)
    assert stats["removed_stale"] == 2


def test_full_resync_deletes_nothing_when_a_candidate_fetch_fails_and_is_resumed(conn, monkeypatch):
    monkeypatch.setattr(gmail, "BATCH_SIZE", 3)
    box = unlisted_boxes(conn)
    everything = db.known_message_ids(conn)

    def fetch(service, ids):
        if "spam" in ids:  # second batch: gone1, gone2 and old were already answered
            raise OSError("network down")
        return fake_fetch(box)(service, ids)

    svc = FakeGmail(listed(box), page_size=10)
    with pytest.raises(gmail.FetchGaveUp):
        poll.full_resync(svc, conn, fetch=fetch, sleep=nosleep)
    conn.rollback()
    assert db.known_message_ids(conn) == everything
    assert db.labels_of(conn, "old") == {"STARRED"}  # already refreshed
    assert db.get_sync_state(conn)["resync_in_progress"] == 1

    stats = poll.full_resync(svc, conn, fetch=fake_fetch(box), sleep=nosleep)
    assert_unlisted_mail_is_right(conn, box)
    assert stats["removed_stale"] == 2


def test_full_resync_does_not_lock_or_delete_while_it_waits_for_gmail(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(poll, "RESYNC_CHUNK", 2)
    box = unlisted_boxes(conn)
    asked, stored = [], []

    def another_program_writes():
        other = sqlite3.connect(tmp_path / "t.db", timeout=0)
        try:
            other.execute("BEGIN IMMEDIATE")  # "database is locked" if the resync holds the lock
            stored.append(other.execute("SELECT COUNT(*) FROM messages").fetchone()[0])
            assert other.execute("SELECT resync_in_progress FROM sync_state").fetchone()[0] == 1
            other.rollback()
        finally:
            other.close()

    class Service(FakeGmail):
        def messages(self):
            another_program_writes()
            return super().messages()

    def fetch(service, ids):
        another_program_writes()
        asked.append(ids)
        return fake_fetch(box)(service, ids)

    stats = poll.full_resync(Service(listed(box), page_size=10), conn, fetch=fetch,
                             sleep=lambda s: another_program_writes())
    assert asked == [["m1"], ["gone1", "gone2"], ["old", "spam"], ["trash"]]
    assert len(stored) == 10 and set(stored) == {6}  # 2 listings, 4 fetches, 4 waits
    assert_unlisted_mail_is_right(conn, box)
    assert stats["removed_stale"] == 2
