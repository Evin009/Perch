"""Thread queries. Sent mail is a normal message with the SENT label.

Backfill and polling list all mail (Sent included, spam and trash excluded),
so every reply lands in the same thread as the message it answers.
"""

import sqlite3

_LAST_SENT = """
    SELECT MAX(m.internal_date) FROM messages m
    JOIN message_labels l ON l.message_id = m.id AND l.label_id = 'SENT'
    WHERE m.thread_id = ?
"""

_LAST_RECEIVED = """
    SELECT MAX(m.internal_date) FROM messages m
    WHERE m.thread_id = ?
      AND NOT EXISTS (SELECT 1 FROM message_labels l
                      WHERE l.message_id = m.id
                        AND l.label_id IN ('SENT', 'DRAFT', 'SPAM', 'TRASH'))
"""


def last_sent_at(conn: sqlite3.Connection, thread_id: str) -> int | None:
    return conn.execute(_LAST_SENT, (thread_id,)).fetchone()[0]


def last_received_at(conn: sqlite3.Connection, thread_id: str) -> int | None:
    return conn.execute(_LAST_RECEIVED, (thread_id,)).fetchone()[0]


def did_i_reply(conn: sqlite3.Connection, thread_id: str) -> bool:
    """True if I sent something after the latest message I received in the thread."""
    sent = last_sent_at(conn, thread_id)
    received = last_received_at(conn, thread_id)
    if sent is None:
        return False
    return received is None or sent > received


def waiting_on_them(conn: sqlite3.Connection, thread_id: str) -> bool:
    """I wrote last. Useful later for 'ghosted for 14 days'."""
    return did_i_reply(conn, thread_id)


def thread_messages(conn: sqlite3.Connection, thread_id: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM messages WHERE thread_id = ? ORDER BY internal_date", (thread_id,)
    ).fetchall()
