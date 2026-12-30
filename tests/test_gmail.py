import http.client
import json

import pytest
from googleapiclient.errors import BatchError, HttpError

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


def test_blank_plain_part_falls_back_to_html():
    raw = raw_message("m1")
    raw["payload"] = {
        "mimeType": "multipart/alternative",
        "headers": [],
        "parts": [
            {"mimeType": "text/plain", "body": {"data": b64(" \r\n\u00a0\r\n")}},
            {"mimeType": "text/html", "body": {"data": b64("<p>Interview <b>Friday</b></p>")}},
        ],
    }
    assert gmail.parse_message(raw)["body_text"] == "Interview Friday"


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


def test_fetch_splits_into_batches():
    sizes = []

    def fetch(service, ids):
        sizes.append(len(ids))
        return {i: {"id": i} for i in ids}

    n = gmail.BATCH_SIZE
    gmail.fetch_messages(None, [str(i) for i in range(2 * n + 5)], fetch=fetch, sleep=lambda s: None)
    assert sizes == [n, n, 5]


def test_fetch_keeps_retrying_while_making_progress():
    # Each pass, one fewer message is rate limited. Takes more passes than MAX_RETRIES.
    ids = [str(i) for i in range(gmail.MAX_RETRIES + 3)]
    state = {"limited": len(ids)}

    def fetch(service, chunk):
        out = {}
        for i in chunk:
            if int(i) < state["limited"] - 1:
                out[i] = HttpError(Resp(429), b"slow down")
            else:
                out[i] = {"id": i}
        state["limited"] -= 1
        return out

    msgs, gone = gmail.fetch_messages(None, ids, fetch=fetch, sleep=lambda s: None)
    assert sorted(m["id"] for m in msgs) == sorted(ids)


def test_fetch_gives_up_when_no_progress():
    fetch = lambda s, ids: {i: HttpError(Resp(429), b"slow down") for i in ids}
    with pytest.raises(RuntimeError, match="gave up"):
        gmail.fetch_messages(None, ["a", "b"], fetch=fetch, sleep=lambda s: None)


def test_list_only_asks_for_mail_since_sync_start():
    from perch import config
    from tests.fakes import FakeGmail

    svc = FakeGmail({})
    gmail.list_message_ids_page(svc, None)
    assert svc.list_queries == [f"after:{config.SYNC_SINCE}"]


def test_fetch_retries_batch_after_network_error():
    calls = {"n": 0}

    def fetch(service, ids):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError(49, "Can't assign requested address")
        return {i: {"id": i} for i in ids}

    msgs, gone = gmail.fetch_messages(None, ["a", "b"], fetch=fetch, sleep=lambda s: None)
    assert sorted(m["id"] for m in msgs) == ["a", "b"]


def test_fetch_retries_batch_after_google_auth_transport_error():
    from google.auth.exceptions import TransportError
    calls = {"n": 0}

    def fetch(service, ids):
        calls["n"] += 1
        if calls["n"] == 1:
            raise TransportError("offline while refreshing the access token")
        return {i: {"id": i} for i in ids}

    msgs, gone = gmail.fetch_messages(None, ["a"], fetch=fetch, sleep=lambda s: None)
    assert [m["id"] for m in msgs] == ["a"]


@pytest.mark.parametrize("error", [
    http.client.IncompleteRead(b"half an answer"),
    http.client.BadStatusLine(""),
])
def test_fetch_retries_batch_when_connection_is_cut_mid_response(error):
    calls = {"n": 0}

    def fetch(service, ids):
        calls["n"] += 1
        if calls["n"] == 1:
            raise error
        return {i: {"id": i} for i in ids}

    msgs, gone = gmail.fetch_messages(None, ["a", "b"], fetch=fetch, sleep=lambda s: None)
    assert sorted(m["id"] for m in msgs) == ["a", "b"]


@pytest.mark.parametrize("error", [
    HttpError(Resp(429), b"slow down"),
    HttpError(Resp(503), b"unavailable"),
    HttpError(Resp(403), b'{"error": {"errors": [{"reason": "userRateLimitExceeded"}]}}'),
])
def test_fetch_retries_when_the_whole_batch_request_fails(error):
    n = gmail.BATCH_SIZE
    ids = [str(i) for i in range(n + 1)]
    chunks, sleeps = [], []

    def fetch(service, chunk):
        chunks.append(chunk)
        if len(chunks) == 1:
            raise error
        return {i: {"id": i} for i in chunk}

    msgs, gone = gmail.fetch_messages(None, ids, fetch=fetch, sleep=sleeps.append)
    assert sorted(m["id"] for m in msgs) == sorted(ids)
    assert gone == []
    assert chunks == [ids[:n], ids[n:], ids[:n]]  # only the failed batch is sent again
    # paced after the failed batch too, then a backoff, then the slower retry pace
    paced, paced_too, backoff, slower = sleeps
    assert 0.5 < paced <= gmail.MIN_BATCH_INTERVAL
    assert 0.5 < paced_too <= gmail.MIN_BATCH_INTERVAL
    assert 15 <= backoff <= 16
    assert gmail.MIN_BATCH_INTERVAL < slower <= gmail.RETRY_INTERVAL


def test_fetch_gives_up_when_the_whole_batch_request_keeps_failing():
    calls = []

    def fetch(service, ids):
        calls.append(ids)
        raise HttpError(Resp(503), b"unavailable")

    with pytest.raises(gmail.FetchGaveUp):
        gmail.fetch_messages(None, ["a", "b"], fetch=fetch, sleep=lambda s: None)
    assert len(calls) == gmail.MAX_RETRIES + 1


@pytest.mark.parametrize("error", [
    HttpError(Resp(401), b"login"),
    HttpError(Resp(403), b"forbidden"),
    HttpError(Resp(404), b"no such endpoint"),  # not the same as a deleted message
    BatchError("Invalid value for Content-ID"),  # carries no response
])
def test_fetch_raises_other_errors_on_the_whole_batch_request(error):
    calls = []

    def fetch(service, ids):
        calls.append(ids)
        raise error

    with pytest.raises(HttpError) as raised:
        gmail.fetch_messages(None, ["a"], fetch=fetch, sleep=lambda s: None)
    assert raised.value is error
    assert len(calls) == 1
