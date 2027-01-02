import csv
import gzip
import html
import http.client
import io
import os
import re
import urllib.error
import urllib.request
from datetime import UTC, datetime

from .links import SHARED, BadLink, read, shared
from .lookalikes import well_known

LIST = "https://data.phishtank.com/data/{key}online-valid.csv.gz"
WAIT = 2 * 3_600
RETRY = 3_600
MAX_DOWNLOAD = 32 * 1024 * 1024
MAX_LIST = 256 * 1024 * 1024
FEWEST = 1_000
SHRUNK = 0.5
UNREADABLE = 0.05


class FeedProblem(RuntimeError):
    pass


class OnlyPhishTank(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, url):
        if not re.match(r"https://([a-z0-9-]+\.)*phishtank\.(com|org)/", url):
            raise FeedProblem("PhishTank sent the download somewhere unexpected.")
        return super().redirect_request(request, response, code, message, headers, url)


def download(etag=None):
    key = os.environ.get("LINKTRACE_PHISHTANK_KEY", "").strip()
    if key and not re.fullmatch(r"[0-9A-Za-z]{16,128}", key):
        raise FeedProblem("LINKTRACE_PHISHTANK_KEY isn't in the expected format.")
    name = os.environ.get("LINKTRACE_PHISHTANK_USER", "").strip() or "linktrace"
    if not re.fullmatch(r"[\w.-]{1,64}", name, re.ASCII):
        raise FeedProblem("LINKTRACE_PHISHTANK_USER isn't in the expected format.")
    address = LIST.format(key=f"{key}/" if key else "")
    request = urllib.request.Request(address, headers={"User-Agent": f"phishtank/{name}"})  # noqa: S310
    if etag:
        request.add_header("If-None-Match", etag)
    try:
        with urllib.request.build_opener(OnlyPhishTank).open(request, timeout=60) as reply:
            data = reply.read(MAX_DOWNLOAD + 1)
            if len(data) > MAX_DOWNLOAD:
                raise FeedProblem("PhishTank's list was larger than expected.")
            return data, reply.headers.get("ETag")
    except urllib.error.HTTPError as problem:
        with problem:
            if problem.code == 304:
                return None
            limited = problem.code in (403, 429, 509)
        raise FeedProblem("PhishTank's download limit was reached. Try again later." if limited
                          else f"PhishTank answered with error {problem.code}.") from None
    except (OSError, http.client.HTTPException):
        raise FeedProblem("PhishTank couldn't be reached.") from None


def moment(text):
    try:
        when = datetime.fromisoformat(text or "")
    except ValueError:
        return None
    return (when if when.tzinfo else when.replace(tzinfo=UTC)).timestamp()


def understand(data):
    pages, newest, rows, unreadable = {}, None, 0, 0
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as packed:
            text = packed.read(MAX_LIST + 1)
        if len(text) > MAX_LIST:
            raise FeedProblem("PhishTank's list was larger than expected.")
        for row in csv.DictReader(io.StringIO(text.decode("utf-8", "replace"), newline="")):
            rows += 1
            if row["verified"] != "yes" or row["online"] != "yes":
                continue
            try:
                number, link = int(row["phish_id"]), read(row["url"])
            except (BadLink, TypeError, ValueError, AttributeError):
                unreadable += 1
                continue
            newest = max(filter(None, (newest, moment(row.get("verification_time") or row.get("submission_time")))), default=None)
            if link.path == "/" and well_known(link.host) and (not shared(link.host) or link.host in SHARED):
                continue
            if link.key not in pages:
                pages[link.key] = number, html.unescape(row["target"] or "").strip()[:80]
    except (OSError, EOFError, KeyError, TypeError, ValueError, csv.Error):
        raise FeedProblem("PhishTank's list couldn't be read.") from None
    if len(pages) < FEWEST:
        raise FeedProblem("PhishTank's list looks cut short, so it wasn't used.")
    if unreadable > rows * UNREADABLE:
        raise FeedProblem("Too much of PhishTank's list couldn't be read, so it wasn't used.")
    return pages, newest, unreadable


def update(store, *, force=False, fetch=download, wait=WAIT, retry=RETRY):
    state, now = store.feed(), store.clock()
    wait = retry if state["problem"] else wait
    if not force and state["tried"] is not None and 0 <= now - state["tried"] < wait:
        return False
    try:
        answer = fetch(state["etag"])
        if answer is None:
            store.note(fetched=now, tried=now, problem=None)
            return False
        data, etag = answer
        pages, newest, unreadable = understand(data)
        if store.fresh() and len(pages) < state["entries"] * SHRUNK:
            raise FeedProblem("PhishTank's list is much shorter than last time, so the one from before was kept.")
    except FeedProblem as problem:
        store.note(tried=now, problem=str(problem))
        raise
    store.replace_phish(((key, *rest) for key, rest in pages.items()))
    store.note(etag=etag, fetched=now, tried=now, problem=None, entries=len(pages), newest=newest, unreadable=unreadable)
    return True
