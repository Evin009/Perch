"""Thin layer over the Gmail API: build the client, fetch in batches, parse."""

import base64
import http.client
import json
import logging
import random
import time
from email.utils import getaddresses, parseaddr
from html.parser import HTMLParser

import httplib2
from google.auth.exceptions import TransportError
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from perch import config

log = logging.getLogger(__name__)

BATCH_SIZE = 25          # 25 gets x 5 units = 125 units/s, half the 250/s per-user limit.
                         # Smaller batches also mean smaller parallel bursts.
MIN_BATCH_INTERVAL = 1.0  # seconds between batches on the first pass
RETRY_INTERVAL = 2.0      # seconds between batches on retry passes: go slower after a 429
MAX_RETRIES = 6           # passes in a row with NO progress before giving up
API_RETRIES = 6           # retries for single calls (list, profile, history); the client
                          # library backs off itself on 429, 5xx and 403 rateLimitExceeded


def build_service(creds):
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


# ---- parsing --------------------------------------------------------------

class _TextFromHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    p = _TextFromHTML()
    p.feed(html)
    return " ".join(" ".join(p.parts).split())


def _decode(data: str) -> str:
    padded = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")


def _find_body(part: dict, mime: str) -> str | None:
    """Depth-first search for the first part of the given MIME type."""
    if part.get("mimeType") == mime and part.get("body", {}).get("data"):
        return _decode(part["body"]["data"])
    for child in part.get("parts", []) or []:
        found = _find_body(child, mime)
        if found is not None:
            return found
    return None


def extract_body(payload: dict) -> str:
    text = (_find_body(payload, "text/plain") or "").strip()
    if text:  # some senders add a blank plain part next to the real HTML
        return text
    html = _find_body(payload, "text/html")
    if html is not None:
        return html_to_text(html)
    return ""


def parse_message(raw: dict) -> dict:
    """Gmail messages.get(format=full) response -> row for db.upsert_message."""
    payload = raw.get("payload", {})
    headers = {h["name"].lower(): h["value"] for h in payload.get("headers", [])}
    _, from_addr = parseaddr(headers.get("from", ""))
    from_addr = from_addr.lower()
    to_addrs = ", ".join(addr for _, addr in getaddresses([headers.get("to", "")]) if addr)
    return {
        "id": raw["id"],
        "thread_id": raw["threadId"],
        "internal_date": int(raw["internalDate"]),
        "from_addr": from_addr,
        "from_domain": from_addr.rsplit("@", 1)[1] if "@" in from_addr else None,
        "to_addrs": to_addrs,
        "subject": headers.get("subject", ""),
        "snippet": raw.get("snippet", ""),
        "body_text": extract_body(payload),
        "raw_json": json.dumps(raw),
        "label_ids": raw.get("labelIds", []),
    }


def in_spam_or_trash(msg: dict) -> bool:
    """Perch does not store mail it first sees in spam or trash."""
    return bool({"SPAM", "TRASH"} & set(msg["label_ids"]))


# ---- fetching -------------------------------------------------------------

# Errors below HTTP: the request never got an answer. TimeoutError, ssl errors and
# "Can't assign requested address" are all OSError subclasses. TransportError is
# the same thing raised while google-auth refreshes the access token. HTTPException
# covers a connection cut in the middle of an answer, such as IncompleteRead.
NETWORK_ERRORS = (OSError, http.client.HTTPException, httplib2.HttpLib2Error, TransportError)


class FetchGaveUp(RuntimeError):
    """Retries made no progress. Temporary: try again later."""


def _status(err: Exception) -> int | None:
    # A BatchError can come without a response.
    return err.resp.status if isinstance(err, HttpError) and err.resp is not None else None


def _is_retryable(err: Exception) -> bool:
    status = _status(err)
    if status in (429, 500, 502, 503, 504):
        return True
    if status == 403:  # Gmail reports per-user rate limits as 403 too
        reason = str(getattr(err, "reason", "")) + str(getattr(err, "content", b""))
        return "rateLimitExceeded" in reason or "userRateLimitExceeded" in reason
    return False


def fetch_batch(service, ids: list[str]) -> dict[str, dict | Exception]:
    """One HTTP batch request. Returns id -> message dict or the error."""
    results: dict[str, dict | Exception] = {}

    def callback(request_id, response, exception):
        results[request_id] = exception if exception is not None else response

    batch = service.new_batch_http_request(callback=callback)
    for mid in ids:
        batch.add(service.users().messages().get(userId="me", id=mid, format="full"),
                  request_id=mid)
    batch.execute()
    return results


def fetch_messages(service, ids: list[str], fetch=fetch_batch, sleep=time.sleep,
                   store=None):
    """Fetch messages with exponential backoff. Rate limits, 5xx and network errors are
    retried, for single messages and for whole batches.

    Returns (messages, gone_ids). gone_ids were deleted before we fetched them (404).
    Any other error is raised. store, if given, is called with the messages of each batch
    as they arrive, before any wait or error, so they are kept if a later fetch fails.
    """
    messages: list[dict] = []
    gone: list[str] = []
    pending = list(ids)
    attempt = 0
    interval = MIN_BATCH_INTERVAL
    while pending:
        retry: list[str] = []
        for start in range(0, len(pending), BATCH_SIZE):
            chunk = pending[start:start + BATCH_SIZE]
            t0 = time.monotonic()
            try:
                results = fetch(service, chunk)
            except NETWORK_ERRORS as e:
                # Wi-Fi drop, sleep, timeout: the whole batch failed, so retry all of it.
                log.warning("network error on batch of %d: %s", len(chunk), e)
                retry.extend(chunk)
                continue
            except HttpError as e:
                # Gmail refused the batch request itself. A 404 here is not a deleted message.
                if not _is_retryable(e):
                    raise
                log.warning("error on batch of %d: %s", len(chunk), e)
                results = dict.fromkeys(chunk, e)
            arrived: list[dict] = []
            error = None
            for mid, result in results.items():
                if isinstance(result, Exception):
                    if _status(result) == 404:
                        gone.append(mid)
                    elif _is_retryable(result):
                        retry.append(mid)
                    else:
                        error = error or result
                else:
                    arrived.append(result)
            messages.extend(arrived)
            if store and arrived:
                store(arrived)
            if error:
                raise error
            spare = interval - (time.monotonic() - t0)
            if spare > 0:
                sleep(spare)
        if retry:
            interval = RETRY_INTERVAL
            # Only a pass that made no progress counts toward giving up.
            attempt = attempt + 1 if len(retry) == len(pending) else 1
            if attempt > MAX_RETRIES:
                raise FetchGaveUp(f"gave up on {len(retry)} messages after {MAX_RETRIES} retries")
            # Gmail's quota is counted per minute, so short waits just retry inside
            # the same exhausted window. Wait 15s, 30s, then 60s.
            wait = min(60, 15 * 2 ** (attempt - 1)) + random.random()
            log.warning("retrying %d messages (retry %d) in %.1fs", len(retry), attempt, wait)
            sleep(wait)
        pending = retry
    return messages, gone


def get_profile_history_id(service) -> str:
    return service.users().getProfile(userId="me").execute(num_retries=API_RETRIES)["historyId"]


def list_message_ids_page(service, page_token: str | None):
    """One page of message ids since config.SYNC_SINCE (except spam and trash, Sent included)."""
    resp = service.users().messages().list(
        userId="me", maxResults=500, pageToken=page_token, includeSpamTrash=False,
        q=f"after:{config.SYNC_SINCE}",
    ).execute(num_retries=API_RETRIES)
    ids = [m["id"] for m in resp.get("messages", [])]
    return ids, resp.get("nextPageToken")


def list_all_message_ids(service) -> list[str]:
    ids, token = list_message_ids_page(service, None)
    while token:
        more, token = list_message_ids_page(service, token)
        ids.extend(more)
    return ids
