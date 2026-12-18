"""Command line entry point.

    python -m perch auth       log in to Gmail in the browser (also after 7 day expiry)
    python -m perch backfill   copy all existing mail into SQLite, prints timing
    python -m perch run        daemon: backfill if needed, then poll forever
    python -m perch verify     compare Gmail ids with the database (missed emails)
    python -m perch status     counts and sync state
"""

import argparse
import logging
import sys
import time
from logging.handlers import RotatingFileHandler

from perch import auth, config, db, gmail, poll
from perch.backfill import backfill


def setup_logging() -> None:
    config.ensure_dirs()
    handlers = [
        logging.StreamHandler(sys.stderr),
        RotatingFileHandler(config.LOG_DIR / "perch.log", maxBytes=5_000_000, backupCount=3),
    ]
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
    )
    logging.getLogger("googleapiclient.discovery_cache").setLevel(logging.ERROR)


def service(interactive: bool):
    return gmail.build_service(auth.get_credentials(interactive=interactive))


def cmd_auth(_):
    service(interactive=True)
    print(f"Logged in. Token saved to {config.TOKEN_PATH}")


def cmd_backfill(_):
    conn = db.connect(config.DB_PATH)
    stats = backfill(service(interactive=True), conn)
    print(f"Backfill: {stats['fetched']} fetched, {stats['skipped']} already stored, "
          f"{stats['gone']} deleted mid-run, {stats['seconds']}s wall clock")


def cmd_run(_):
    conn = db.connect(config.DB_PATH)
    logging.info("daemon starting, db=%s", config.DB_PATH)
    poll.run_forever(lambda: service(interactive=False), conn)


def cmd_verify(_):
    conn = db.connect(config.DB_PATH)
    t0 = time.monotonic()
    remote = set(gmail.list_all_message_ids(service(interactive=True)))
    local = db.known_message_ids(conn)
    missing = remote - local
    print(f"Gmail (excl. spam/trash): {len(remote)}")
    print(f"Database:                 {len(local)}")
    print(f"Missed (in Gmail, not in DB): {len(missing)}")
    print(f"Extra (in DB, not in Gmail list, e.g. spam/trash): {len(local - remote)}")
    print(f"Listed in {time.monotonic() - t0:.1f}s")
    for mid in sorted(missing)[:20]:
        print("  missing:", mid)


def cmd_status(_):
    conn = db.connect(config.DB_PATH)
    s = db.get_sync_state(conn)
    count = lambda sql: conn.execute(sql).fetchone()[0]
    print(f"messages:        {count('SELECT COUNT(*) FROM messages')}")
    print(f"threads:         {count('SELECT COUNT(*) FROM threads')}")
    sent = count("SELECT COUNT(*) FROM message_labels WHERE label_id = 'SENT'")
    print(f"sent messages:   {sent}")
    print(f"label events:    {count('SELECT COUNT(*) FROM label_events')}")
    print(f"backfill done:   {bool(s['backfill_done'])}")
    print(f"history cursor:  {s['last_history_id']}")
    last = s["last_sync_at"]
    print(f"last sync:       {time.ctime(last / 1000) if last else 'never'}")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="perch")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name, fn in [("auth", cmd_auth), ("backfill", cmd_backfill), ("run", cmd_run),
                     ("verify", cmd_verify), ("status", cmd_status)]:
        sub.add_parser(name).set_defaults(fn=fn)
    args = parser.parse_args(argv)
    setup_logging()
    try:
        args.fn(args)
    except auth.AuthRequired as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
