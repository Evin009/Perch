"""Backfill: copy every existing message into SQLite. Resumable.

Order matters:
1. Record the mailbox historyId BEFORE listing. Anything that changes while the
   backfill runs is then picked up by polling afterwards. Taking it at the end
   would silently skip those changes.
2. List ids page by page. Save the page token once the whole page is stored, so a
   crash or sleep resumes from that page instead of from zero.
3. Skip ids already stored, fetch the rest in rate-limited batches. Each batch is
   committed as it arrives, so a failed fetch does not lose the ones before it.
"""

import logging
import time

from perch import db, gmail

log = logging.getLogger(__name__)


def backfill(service, conn, fetch=gmail.fetch_batch, sleep=time.sleep) -> dict:
    """During a full resync (resync_in_progress) stored messages are refetched too,
    to refresh their labels."""
    state = db.get_sync_state(conn)
    refetch_existing = state["resync_in_progress"]
    if state["backfill_done"]:
        log.info("backfill already done")
        return {"fetched": 0, "skipped": 0, "gone": 0, "seconds": 0.0}

    if state["last_history_id"] is None:
        db.update_sync_state(conn, last_history_id=gmail.get_profile_history_id(service))
        conn.commit()

    def store(messages):
        for raw in messages:
            msg = gmail.parse_message(raw)
            # The listing leaves out spam and trash, but a message can move there before
            # its fetch. One we already have is still refreshed.
            if db.message_exists(conn, msg["id"]) or not gmail.in_spam_or_trash(msg):
                db.upsert_message(conn, msg)
        conn.commit()

    t0 = time.monotonic()
    fetched = skipped = gone = 0
    page_token = state["backfill_page_token"]
    while True:
        ids, next_token = gmail.list_message_ids_page(service, page_token)
        new_ids = ids if refetch_existing else [i for i in ids if not db.message_exists(conn, i)]
        skipped += len(ids) - len(new_ids)

        messages, gone_ids = gmail.fetch_messages(service, new_ids, fetch=fetch, sleep=sleep,
                                                  store=store)
        fetched += len(messages)
        gone += len(gone_ids)

        db.update_sync_state(conn, backfill_page_token=next_token)
        conn.commit()
        log.info("backfill page done: +%d (total %d)", len(messages), fetched)

        if not next_token:
            break
        page_token = next_token

    seconds = time.monotonic() - t0
    db.update_sync_state(conn, backfill_done=1, backfill_page_token=None, last_sync_at=db.now_ms())
    conn.commit()
    stats = {"fetched": fetched, "skipped": skipped, "gone": gone, "seconds": round(seconds, 1)}
    log.info("backfill finished: %s", stats)
    return stats
