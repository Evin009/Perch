"""Incremental sync with the Gmail History API.

Each poll asks Gmail "what changed since history X?" and applies it:
new messages, deletions, label changes. All network calls come first, then one
short transaction writes everything, so the database is never locked while we
wait for Gmail. The cursor only moves forward on commit. A crash mid-poll
replays the same changes next time, and every step is idempotent, so nothing is
lost or doubled.

Gmail keeps history for roughly a week. An older cursor returns 404, and we
fall back to a full resync.
"""

import logging
import time

from google.auth.exceptions import RefreshError
from googleapiclient.errors import HttpError

from perch import config, db, gmail
from perch.auth import AuthRequired
from perch.backfill import backfill

log = logging.getLogger(__name__)

POLL_INTERVAL = 45           # seconds between polls
MAX_ERROR_BACKOFF = 300      # cap on wait after network errors
AUTH_RETRY_INTERVAL = 600    # how often the daemon re-checks for a fresh token
RESYNC_CHUNK = 500           # unlisted messages held in memory at once during a full resync


class HistoryTooOld(Exception):
    pass


def _history_pages(service, start_history_id):
    token = None
    while True:
        try:
            resp = service.users().history().list(
                userId="me", startHistoryId=start_history_id, pageToken=token
            ).execute(num_retries=gmail.API_RETRIES)
        except HttpError as e:
            if e.resp.status == 404:
                raise HistoryTooOld(start_history_id) from e
            raise
        yield resp
        token = resp.get("nextPageToken")
        if not token:
            return


def _should_store(msg: dict, is_new: bool) -> bool:
    """Same rule as the backfill listing: since SYNC_SINCE, not in spam or trash.

    New mail is kept whatever its date says. Skipped spam or trash is fetched
    again, and stored, when a label change moves it out.
    Accepted limit: if it is dated before SYNC_SINCE, it is not stored when moved out.
    """
    if gmail.in_spam_or_trash(msg):
        return False
    return is_new or msg["internal_date"] >= config.SYNC_SINCE * 1000


def poll_once(service, conn, fetch=gmail.fetch_batch, sleep=time.sleep) -> dict:
    start = db.get_sync_state(conn)["last_history_id"]
    if start is None:
        raise RuntimeError("no history cursor; run backfill first")

    to_fetch: dict[str, None] = {}  # ordered set
    new_ids: set[str] = set()       # reported as added, not only as a label change
    changes: list[tuple] = []       # (message id, label ids, action), in Gmail's order
    deleted_ids: set[str] = set()
    deleted = label_changes = 0
    new_history_id = start

    for page in _history_pages(service, start):
        new_history_id = page.get("historyId", new_history_id)
        for record in page.get("history", []):
            for item in record.get("messagesAdded", []):
                mid = item["message"]["id"]
                to_fetch[mid] = None
                new_ids.add(mid)
            for item in record.get("messagesDeleted", []):
                mid = item["message"]["id"]
                to_fetch.pop(mid, None)
                changes.append((mid, None, "deleted"))
                deleted_ids.add(mid)
                deleted += 1
            for key, action in (("labelsAdded", "added"), ("labelsRemoved", "removed")):
                for item in record.get(key, []):
                    # Messages not stored yet (new, or moved out of spam or trash)
                    # are fetched below, which returns the final labels anyway.
                    mid = item["message"]["id"]
                    if mid in deleted_ids or not db.message_exists(conn, mid):
                        to_fetch[mid] = None
                    changes.append((mid, item["labelIds"], action))
                    label_changes += 1

    messages, gone = gmail.fetch_messages(service, list(to_fetch), fetch=fetch, sleep=sleep)

    # Writes start here. No network calls from here to the commit.
    for mid, label_ids, action in changes:
        if action == "deleted":
            db.delete_message(conn, mid)
        else:
            db.change_labels(conn, mid, label_ids, action)
    added = 0
    for raw in messages:
        msg = gmail.parse_message(raw)
        # A message we already have is always refreshed, even if it is now in spam or trash.
        if db.message_exists(conn, msg["id"]) or _should_store(msg, msg["id"] in new_ids):
            db.upsert_message(conn, msg)
            added += 1
    for mid in gone:
        db.delete_message(conn, mid)

    db.update_sync_state(conn, last_history_id=str(new_history_id), last_sync_at=db.now_ms())
    conn.commit()
    return {"added": added, "deleted": deleted + len(gone), "label_changes": label_changes}


def full_resync(service, conn, fetch=gmail.fetch_batch, sleep=time.sleep) -> dict:
    """Cursor too old: take a fresh cursor, refetch everything, drop what Gmail no longer has.

    The listing leaves out spam, trash and mail before SYNC_SINCE, so a stored message
    missing from it may still exist. Each one is fetched: a 404 means it is really gone,
    any other is refreshed and kept. Deletes wait until every one has an answer.

    resync_in_progress stays set until the stale delete commits, so an interrupted
    resync continues here instead of ending as a plain backfill.
    """
    conn.rollback()
    if db.get_sync_state(conn)["resync_in_progress"]:
        log.info("continuing interrupted full resync")
    else:
        log.warning("history cursor too old, running full resync")
        db.update_sync_state(conn, last_history_id=None, backfill_done=0,
                             backfill_page_token=None, resync_in_progress=1)
        conn.commit()
    stats = backfill(service, conn, fetch=fetch, sleep=sleep)

    def refresh(messages):
        for raw in messages:
            db.upsert_message(conn, gmail.parse_message(raw))
        conn.commit()

    remote = set(gmail.list_all_message_ids(service))
    unlisted = sorted(db.known_message_ids(conn) - remote)
    stale: list[str] = []
    for start in range(0, len(unlisted), RESYNC_CHUNK):
        _, gone = gmail.fetch_messages(service, unlisted[start:start + RESYNC_CHUNK],
                                       fetch=fetch, sleep=sleep, store=refresh)
        stale.extend(gone)

    # Deletes start here. No network calls from here to the commit.
    for mid in stale:
        db.delete_message(conn, mid)
    db.update_sync_state(conn, resync_in_progress=0)
    conn.commit()
    return {**stats, "removed_stale": len(stale)}


def run_forever(get_service, conn, interval=POLL_INTERVAL, sleep=time.sleep, max_loops=None):
    """Daemon loop. get_service() builds an authorized client (may raise AuthRequired).

    Mac sleep just pauses this loop. On wake the next poll asks for everything
    since the saved cursor, so nothing is missed; the network may be down for a
    few seconds, which the error backoff covers.
    """
    service = None
    errors = 0
    loops = 0
    last_tick = time.time()
    while max_loops is None or loops < max_loops:
        loops += 1
        gap = time.time() - last_tick
        if gap > interval * 4:
            log.info("resumed after %.0fs gap (sleep?)", gap)
        last_tick = time.time()
        try:
            if service is None:
                service = get_service()
            state = db.get_sync_state(conn)
            if state["resync_in_progress"]:
                full_resync(service, conn)
            elif not state["backfill_done"]:
                backfill(service, conn)
            try:
                stats = poll_once(service, conn)
            except HistoryTooOld:
                conn.rollback()
                stats = full_resync(service, conn)
            if any(stats.values()):
                log.info("poll: %s", stats)
            errors = 0
            sleep(interval)
        except (AuthRequired, RefreshError) as e:
            conn.rollback()
            service = None
            log.error("%s (retrying in %ds)", e, AUTH_RETRY_INTERVAL)
            sleep(AUTH_RETRY_INTERVAL)
        except (HttpError, gmail.FetchGaveUp, *gmail.NETWORK_ERRORS) as e:
            conn.rollback()
            errors += 1
            wait = min(MAX_ERROR_BACKOFF, interval * 2 ** (errors - 1))
            log.warning("poll failed (%s), retry in %ds", e, wait)
            if isinstance(e, HttpError) and e.resp.status == 401:
                service = None  # rebuild client, forces token refresh
            sleep(wait)
