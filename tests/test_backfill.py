import pytest

from perch import db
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
