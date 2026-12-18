"""Fake Gmail service for tests. Mimics the call chains the code uses."""

import base64


def b64(s: str) -> str:
    return base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")


def raw_message(id, thread="t1", date=1000, labels=("INBOX",), frm="Jane <jane@acme.com>",
                subject="Hello", body="Body text"):
    return {
        "id": id,
        "threadId": thread,
        "internalDate": str(date),
        "labelIds": list(labels),
        "snippet": body[:20],
        "payload": {
            "mimeType": "text/plain",
            "headers": [
                {"name": "From", "value": frm},
                {"name": "To", "value": "Me <me@gmail.com>"},
                {"name": "Subject", "value": subject},
            ],
            "body": {"data": b64(body)},
        },
    }


class _Exec:
    def __init__(self, fn):
        self._fn = fn

    def execute(self, num_retries=0):
        return self._fn()


class FakeGmail:
    """mailbox: dict id -> raw message. history_pages: list of history.list responses."""

    def __init__(self, mailbox, page_size=2, history_id="100", history_pages=None,
                 history_error=None):
        self.mailbox = mailbox
        self.page_size = page_size
        self.history_id = history_id
        self.history_pages = history_pages or []
        self.history_error = history_error
        self.list_calls = 0
        self.list_queries = []

    # service.users()
    def users(self):
        return self

    def messages(self):
        return _Messages(self)

    def history(self):
        return _History(self)

    def getProfile(self, userId):
        return _Exec(lambda: {"historyId": self.history_id})


class _Messages:
    def __init__(self, svc):
        self.svc = svc

    def list(self, userId, maxResults, pageToken, includeSpamTrash, q=None):
        def run():
            self.svc.list_calls += 1
            self.svc.list_queries.append(q)
            ids = sorted(self.svc.mailbox)
            start = int(pageToken or 0)
            page = ids[start:start + self.svc.page_size]
            resp = {"messages": [{"id": i} for i in page]}
            if start + self.svc.page_size < len(ids):
                resp["nextPageToken"] = str(start + self.svc.page_size)
            return resp
        return _Exec(run)


class _History:
    def __init__(self, svc):
        self.svc = svc

    def list(self, userId, startHistoryId, pageToken=None, **kw):
        def run():
            if self.svc.history_error:
                raise self.svc.history_error
            idx = int(pageToken or 0)
            return self.svc.history_pages[idx]
        return _Exec(run)


def fake_fetch(mailbox):
    """Replacement for gmail.fetch_batch that reads from the fake mailbox."""
    from googleapiclient.errors import HttpError

    class Resp(dict):
        status = 404
        reason = "Not Found"

    def fetch(service, ids):
        out = {}
        for i in ids:
            out[i] = mailbox[i] if i in mailbox else HttpError(Resp(), b"not found")
        return out
    return fetch
