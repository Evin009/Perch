"""Thin layer over the Gmail API: build the client, fetch in batches, parse."""

import base64
import json
import logging
import random
import time
from email.utils import getaddresses, parseaddr
from html.parser import HTMLParser

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

log = logging.getLogger(__name__)

BATCH_SIZE = 50          # Gmail suggests at most 50 calls per batch request
MIN_BATCH_INTERVAL = 1.0  # seconds; messages.get costs 5 quota units, limit is 250/s per user
MAX_RETRIES = 6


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
    text = _find_body(payload, "text/plain")
    if text is not None:
        return text.strip()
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


# ---- fetching -------------------------------------------------------------

def _status(err: Exception) -> int | None:
    return err.resp.status if isinstance(err, HttpError) else None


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


def fetch_messages(service, ids: list[str], fetch=fetch_batch, sleep=time.sleep):
    """Fetch messages, retrying rate-limited ones with exponential backoff.

    Returns (messages, gone_ids). gone_ids were deleted before we fetched them (404).
    Any other error is raised.
    """
    messages: list[dict] = []
    gone: list[str] = []
    pending = list(ids)
    attempt = 0
    while pending:
        retry: list[str] = []
        for start in range(0, len(pending), BATCH_SIZE):
            chunk = pending[start:start + BATCH_SIZE]
            t0 = time.monotonic()
            for mid, result in fetch(service, chunk).items():
                if isinstance(result, Exception):
                    if _status(result) == 404:
                        gone.append(mid)
                    elif _is_retryable(result):
                        retry.append(mid)
                    else:
                        raise result
                else:
                    messages.append(result)
            spare = MIN_BATCH_INTERVAL - (time.monotonic() - t0)
            if spare > 0:
                sleep(spare)
        if retry:
            attempt += 1
            if attempt > MAX_RETRIES:
                raise RuntimeError(f"gave up on {len(retry)} messages after {MAX_RETRIES} retries")
            wait = min(60, 2 ** attempt) + random.random()
            log.warning("rate limited on %d messages, retry %d in %.1fs", len(retry), attempt, wait)
            sleep(wait)
        pending = retry
    return messages, gone


def get_profile_history_id(service) -> str:
    return service.users().getProfile(userId="me").execute()["historyId"]


def list_message_ids_page(service, page_token: str | None):
    """One page of message ids (all mail except spam and trash, Sent included)."""
    resp = service.users().messages().list(
        userId="me", maxResults=500, pageToken=page_token, includeSpamTrash=False
    ).execute()
    ids = [m["id"] for m in resp.get("messages", [])]
    return ids, resp.get("nextPageToken")


def list_all_message_ids(service) -> list[str]:
    ids, token = list_message_ids_page(service, None)
    while token:
        more, token = list_message_ids_page(service, token)
        ids.extend(more)
    return ids
