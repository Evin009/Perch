import pytest

from perch import db, threads
from perch.backfill import backfill
from tests.fakes import FakeGmail, fake_fetch, raw_message


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


def load(conn, *raws):
    box = {r["id"]: r for r in raws}
    backfill(FakeGmail(box, page_size=10), conn, fetch=fake_fetch(box), sleep=lambda s: None)


def test_sent_mail_is_synced_into_same_thread(conn):
    load(conn,
         raw_message("in1", thread="t", date=1, labels=("INBOX",)),
         raw_message("out1", thread="t", date=2, labels=("SENT",)))
    assert [r["id"] for r in threads.thread_messages(conn, "t")] == ["in1", "out1"]


def test_replied_when_sent_after_received(conn):
    load(conn,
         raw_message("in1", thread="t", date=1, labels=("INBOX",)),
         raw_message("out1", thread="t", date=2, labels=("SENT",)))
    assert threads.did_i_reply(conn, "t")


def test_not_replied_when_they_wrote_last(conn):
    load(conn,
         raw_message("out1", thread="t", date=1, labels=("SENT",)),
         raw_message("in1", thread="t", date=2, labels=("INBOX",)))
    assert not threads.did_i_reply(conn, "t")


def test_not_replied_when_nothing_sent(conn):
    load(conn, raw_message("in1", thread="t", date=1))
    assert not threads.did_i_reply(conn, "t")


def test_thread_i_started_counts_as_waiting_on_them(conn):
    load(conn, raw_message("out1", thread="t", date=1, labels=("SENT",)))
    assert threads.waiting_on_them(conn, "t")


@pytest.mark.parametrize("label", ["DRAFT", "SPAM", "TRASH"])
def test_draft_spam_and_trash_do_not_count_as_received(conn, label):
    load(conn,
         raw_message("in1", thread="t", date=1, labels=("INBOX",)),
         raw_message("out1", thread="t", date=2, labels=("SENT",)),
         raw_message("x1", thread="t", date=3, labels=(label,)))
    assert threads.last_received_at(conn, "t") == 1
    assert threads.did_i_reply(conn, "t")
    assert threads.waiting_on_them(conn, "t")
