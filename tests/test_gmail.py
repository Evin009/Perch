import json

import pytest
from googleapiclient.errors import HttpError

from perch import gmail
from tests.fakes import b64, raw_message


class Resp(dict):
    def __init__(self, status):
        super().__init__()
        self.status = status
        self.reason = ""


def test_parse_plain_message():
    m = gmail.parse_message(raw_message("m1", frm="Jane Doe <Jane@Acme.com>", body="Hi there"))
    assert m["from_addr"] == "jane@acme.com"
    assert m["from_domain"] == "acme.com"
    assert m["to_addrs"] == "me@gmail.com"
    assert m["body_text"] == "Hi there"
    assert m["internal_date"] == 1000
    assert json.loads(m["raw_json"])["id"] == "m1"


def test_multipart_prefers_plain_text():
    raw = raw_message("m1")
    raw["payload"] = {
        "mimeType": "multipart/alternative",
        "headers": raw["payload"]["headers"],
        "parts": [
            {"mimeType": "text/html", "body": {"data": b64("<p>html</p>")}},
            {"mimeType": "text/plain", "body": {"data": b64("plain")}},
        ],
    }
    assert gmail.parse_message(raw)["body_text"] == "plain"


def test_html_only_is_stripped():
    raw = raw_message("m1")
    raw["payload"] = {
        "mimeType": "text/html",
        "headers": [],
        "body": {"data": b64("<style>x{}</style><p>Hello <b>you</b></p>")},
    }
    assert gmail.parse_message(raw)["body_text"] == "Hello you"


def test_fetch_retries_rate_limited_then_succeeds():
    calls = {"n": 0}

    def fetch(service, ids):
        calls["n"] += 1
        if calls["n"] == 1:
            return {i: HttpError(Resp(429), b"slow down") for i in ids}
        return {i: {"id": i} for i in ids}

    msgs, gone = gmail.fetch_messages(None, ["a", "b"], fetch=fetch, sleep=lambda s: None)
    assert sorted(m["id"] for m in msgs) == ["a", "b"]
    assert gone == []


def test_fetch_404_is_reported_as_gone():
    fetch = lambda s, ids: {i: HttpError(Resp(404), b"") for i in ids}
    msgs, gone = gmail.fetch_messages(None, ["a"], fetch=fetch, sleep=lambda s: None)
    assert msgs == [] and gone == ["a"]


def test_fetch_other_error_raises():
    fetch = lambda s, ids: {i: HttpError(Resp(400), b"bad") for i in ids}
    with pytest.raises(HttpError):
        gmail.fetch_messages(None, ["a"], fetch=fetch, sleep=lambda s: None)


def test_fetch_splits_into_batches_of_50():
    sizes = []

    def fetch(service, ids):
        sizes.append(len(ids))
        return {i: {"id": i} for i in ids}

    gmail.fetch_messages(None, [str(i) for i in range(120)], fetch=fetch, sleep=lambda s: None)
    assert sizes == [50, 50, 20]
