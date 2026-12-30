import sqlite3

import pytest
from googleapiclient.errors import HttpError

from perch import db, gmail
from perch.backfill import backfill
from tests.fakes import FakeGmail, fake_fetch, raw_message

nosleep = lambda s: None


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


def mailbox(n):
    return {f"m{i}": raw_message(f"m{i}", thread=f"t{i % 2}", date=i) for i in range(n)}


def test_backfill_stores_everything_and_records_cursor(conn):
    box = mailbox(5)
    stats = backfill(FakeGmail(box, history_id="777"), conn, fetch=fake_fetch(box), sleep=nosleep)
    assert stats["fetched"] == 5
    assert db.known_message_ids(conn) == set(box)
    state = db.get_sync_state(conn)
    assert state["last_history_id"] == "777"
    assert state["backfill_done"] == 1
    assert state["backfill_page_token"] is None


def test_backfill_resumes_from_saved_page(conn):
    box = mailbox(6)
    # pretend we crashed after the first page (page_size=2)
    db.update_sync_state(conn, backfill_page_token="2", last_history_id="50")
    conn.commit()
    svc = FakeGmail(box)
    stats = backfill(svc, conn, fetch=fake_fetch(box), sleep=nosleep)
    assert stats["fetched"] == 4
    assert svc.list_calls == 2
    assert db.get_sync_state(conn)["last_history_id"] == "50"  # kept, not overwritten


def test_backfill_skips_messages_already_stored(conn):
    box = mailbox(3)
    svc = FakeGmail(box, page_size=10)
    backfill(svc, conn, fetch=fake_fetch(box), sleep=nosleep)
    db.update_sync_state(conn, backfill_done=0)
    stats = backfill(svc, conn, fetch=fake_fetch(box), sleep=nosleep)
    assert stats == {**stats, "fetched": 0, "skipped": 3}


def test_backfill_counts_messages_deleted_mid_run(conn):
    box = mailbox(3)
    svc = FakeGmail(box, page_size=10)
    fetchable = {k: v for k, v in box.items() if k != "m1"}
    stats = backfill(svc, conn, fetch=fake_fetch(fetchable), sleep=nosleep)
    assert stats["gone"] == 1 and stats["fetched"] == 2


@pytest.mark.parametrize("label", ["SPAM", "TRASH"])
def test_backfill_skips_mail_moved_to_spam_or_trash_after_the_listing(conn, label):
    box = mailbox(3)
    moved = {**box, "m1": {**box["m1"], "labelIds": [label]}}
    backfill(FakeGmail(box, page_size=10), conn, fetch=fake_fetch(moved), sleep=nosleep)
    assert db.known_message_ids(conn) == {"m0", "m2"}


@pytest.mark.parametrize("label", ["SPAM", "TRASH"])
def test_resync_backfill_refreshes_stored_mail_moved_to_spam_or_trash_after_the_listing(conn, label):
    box = mailbox(3)
    backfill(FakeGmail(box, page_size=10), conn, fetch=fake_fetch(box), sleep=nosleep)
    db.update_sync_state(conn, backfill_done=0, resync_in_progress=1)
    conn.commit()
    moved = {**box, "m1": {**box["m1"], "labelIds": [label]}}
    backfill(FakeGmail(box, page_size=10), conn, fetch=fake_fetch(moved), sleep=nosleep)
    assert db.labels_of(conn, "m1") == {label}


# ---- a fetch that fails in the middle of a page ----------------------------

class Resp(dict):
    def __init__(self, status):
        super().__init__()
        self.status = status
        self.reason = ""


def two_batch_page(monkeypatch):
    """Five messages on one page, fetched as [m0, m1, m2] and [m3, m4]."""
    monkeypatch.setattr(gmail, "BATCH_SIZE", 3)
    return mailbox(5)


def interrupt_on_second_batch(conn, box):
    def fetch(service, ids):
        if "m3" in ids:
            raise OSError("network down")
        return fake_fetch(box)(service, ids)

    with pytest.raises(gmail.FetchGaveUp):
        backfill(FakeGmail(box, page_size=10), conn, fetch=fetch, sleep=nosleep)
    conn.rollback()  # what the daemon does after an error


def test_backfill_keeps_fetched_messages_when_a_later_batch_fails(conn, monkeypatch):
    box = two_batch_page(monkeypatch)
    db.update_sync_state(conn, backfill_page_token="0", last_history_id="50")
    conn.commit()
    interrupt_on_second_batch(conn, box)
    assert db.known_message_ids(conn) == {"m0", "m1", "m2"}
    state = db.get_sync_state(conn)
    assert state["backfill_page_token"] == "0"  # the page is not finished
    assert state["backfill_done"] == 0

    asked = []

    def fetch(service, ids):
        asked.extend(ids)
        return fake_fetch(box)(service, ids)

    stats = backfill(FakeGmail(box, page_size=10), conn, fetch=fetch, sleep=nosleep)
    assert asked == ["m3", "m4"]
    assert stats == {**stats, "fetched": 2, "skipped": 3, "gone": 0}
    assert db.known_message_ids(conn) == set(box)


def test_backfill_keeps_the_rest_of_a_batch_when_one_message_fails(conn):
    box = mailbox(3)

    def fetch(service, ids):
        return {**fake_fetch(box)(service, ids), "m1": HttpError(Resp(400), b"bad")}

    with pytest.raises(HttpError):
        backfill(FakeGmail(box, page_size=10), conn, fetch=fetch, sleep=nosleep)
    conn.rollback()
    assert db.known_message_ids(conn) == {"m0", "m2"}


def test_resync_refetches_the_whole_page_after_a_failed_batch(conn, monkeypatch):
    box = two_batch_page(monkeypatch)
    backfill(FakeGmail(box, page_size=10), conn, fetch=fake_fetch(box), sleep=nosleep)
    db.update_sync_state(conn, backfill_done=0, resync_in_progress=1)
    conn.commit()
    starred = {i: {**m, "labelIds": ["STARRED"]} for i, m in box.items()}
    interrupt_on_second_batch(conn, starred)
    assert [db.labels_of(conn, i) for i in sorted(box)] == [{"STARRED"}] * 3 + [{"INBOX"}] * 2
    stats = backfill(FakeGmail(starred, page_size=10), conn, fetch=fake_fetch(starred), sleep=nosleep)
    assert stats == {**stats, "fetched": 5, "skipped": 0, "gone": 0}
    assert all(db.labels_of(conn, i) == {"STARRED"} for i in box)


def test_backfill_commits_before_every_wait_and_keeps_the_backoff(conn, tmp_path, monkeypatch):
    box = two_batch_page(monkeypatch)
    del box["m4"]
    asked, waits, stored = [], [], []

    def another_program_writes():
        other = sqlite3.connect(tmp_path / "t.db", timeout=0)
        try:
            other.execute("BEGIN IMMEDIATE")  # "database is locked" if backfill holds the lock
            stored.append(other.execute("SELECT COUNT(*) FROM messages").fetchone()[0])
            other.rollback()
        finally:
            other.close()

    def fetch(service, ids):
        another_program_writes()
        asked.append(ids)
        out = fake_fetch(box)(service, ids)
        if len(asked) == 1:
            out["m1"] = HttpError(Resp(429), b"slow down")
        return out

    def sleep(seconds):
        another_program_writes()
        waits.append(seconds)

    svc = FakeGmail({**box, "m4": None}, page_size=10)  # m4 is deleted after the listing
    stats = backfill(svc, conn, fetch=fetch, sleep=sleep)
    assert asked == [["m0", "m1", "m2"], ["m3", "m4"], ["m1"]]
    assert stored == [0, 2, 2, 3, 3, 3, 4]  # fetch, pace, fetch, pace, backoff, fetch, pace
    assert len(waits) == 4 and 15 <= waits[2] <= 16
    assert stats == {**stats, "fetched": 4, "skipped": 0, "gone": 1}
