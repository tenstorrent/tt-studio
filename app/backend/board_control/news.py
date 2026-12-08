# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""What's new: Tenstorrent ecosystem news from the tt-awesome feed.

The backend fetches the public JSON Feed 1.1 (new releases, new projects and
articles, each with a short written summary) so the browser never loads remote
pages, keeps the last good copy on the persistent volume so the page still
works offline (marked ``stale``), and marks TT-Studio's own releases that are
newer than the running build.

Only plain text leaves here: the feed's HTML (``content_html``) is never passed
on, titles and summaries are stripped of markup and trimmed, and only https
links are kept.

Set ``TT_NEWS_FEED_URL`` to point at a mirror, or to an empty value to turn the
feed off (air-gapped installs).
"""

import json
import os
import re
import threading
import time
from html import unescape
from html.parser import HTMLParser
from pathlib import Path

import requests
from shared_config.logger_config import get_logger

logger = get_logger(__name__)

DEFAULT_FEED_URL = "https://docs.tenstorrent.com/tt-awesome/feeds/feed.json"
FEED_URL_ENV = "TT_NEWS_FEED_URL"

# The feed is rebuilt a few times a day.
FRESH_SECONDS = 30 * 60
# After a failed fetch, serve the last good copy for a while before trying
# again, so an offline box doesn't wait on the timeout for every page load.
RETRY_SECONDS = 5 * 60
TIMEOUT_SECONDS = 10
# Wall-clock limit for one download, from connecting to the last byte (the
# timeout above is per connect / per read).
DEADLINE_SECONDS = 30
# A refresh asked for by the page (?refresh=1) at most this often.
FORCE_MIN_SECONDS = 60
# A refresh still "running" after this long is assumed stuck and replaced.
STUCK_SECONDS = 120
MAX_BODY_BYTES = 2 * 1024 * 1024
MAX_ITEMS = 500

TITLE_CHARS = 140
SUMMARY_CHARS = 600
MAX_TOPICS = 8
MAX_TOPIC_CHARS = 40
MAX_ID_CHARS = 300
MAX_URL_CHARS = 2048

# The repo whose releases are this app's own.
TT_STUDIO_REPO = "tenstorrent/tt-studio"

KINDS = ("release", "entry", "article")
# Tags that describe an item rather than its topic.
NON_TOPIC_TAGS = set(KINDS) | {"official", "community", "affiliated"}

_TOPIC_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}([T ][0-9:.]+(Z|[+-]\d{2}:?\d{2})?)?$")
_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)\s]*\)")
_RELEASE_RE = re.compile(
    r"^https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/releases/tag/([^/?#\s]+)/?$"
)
# A whole pre-release suffix: `rc1`, `rc.1`, `beta`, `dev3`, `a2`. Anything else
# after the version (`-build1`, `-hotfix`) is not a pre-release.
_PRERELEASE_RE = re.compile(
    r"^(?:(rc|alpha|beta|dev|pre)[.-]?(\d*)|(a|b)[.-]?(\d+))$", re.IGNORECASE
)


class FeedError(Exception):
    """The feed couldn't be fetched or isn't a JSON Feed."""


def feed_url() -> str:
    """The configured feed URL; empty when the feed is turned off."""
    value = os.environ.get(FEED_URL_ENV)
    if value is None:
        return DEFAULT_FEED_URL
    return value.strip()


def running_version() -> str:
    """TT-Studio's running release tag ("" for unofficial builds).

    run.py writes the build's release tag to .env as VITE_APP_VERSION (empty
    unless HEAD sits exactly on a tag, or the pip package is a release), and
    docker compose passes it to the backend as well as the frontend.
    """
    return (os.environ.get("VITE_APP_VERSION") or "").strip()


def cache_file() -> Path:
    base = os.environ.get(
        "INTERNAL_PERSISTENT_STORAGE_VOLUME", "/tt_studio_persistent_volume"
    )
    return Path(base) / "backend_volume" / "news" / "feed.json"


# ---------------------------------------------------------------------------
# Text and versions
# ---------------------------------------------------------------------------


class _TextOnly(HTMLParser):
    """Collects text content, dropping tags, scripts and styles."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in ("br", "p", "div", "li"):
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def strip_html(value: str) -> str:
    if "<" not in value:
        return unescape(value)
    parser = _TextOnly()
    parser.feed(value)
    parser.close()
    return "".join(parser.parts)


def unlink(value: str) -> str:
    """Markdown links ``[text](url)`` -> ``text`` (items link out on their own)."""
    return _MD_LINK_RE.sub(r"\1", value)


def _plain(value: str) -> str:
    """Markup stripped outside `code` spans; code spans are kept verbatim
    (the page shows them as text, so `<tensor>` in code stays readable)."""
    parts = value.split("`")
    # an unmatched backtick: the text after it is not code
    code = set(range(1, len(parts) - (len(parts) % 2 == 0), 2))
    return "`".join(
        part if i in code else unlink(strip_html(part)) for i, part in enumerate(parts)
    )


def tidy(value, limit: int) -> str:
    """Plain text, whitespace collapsed, at most ``limit`` characters.

    The feed's light Markdown (`code`, **bold**) is left as is; the page shows
    it as text.
    """
    if not isinstance(value, str):
        return ""
    flat = " ".join(_plain(value).split())
    if len(flat) <= limit:
        return flat
    cut = flat[:limit]
    head, sep, _ = cut.rpartition(" ")
    return (head if sep and head else cut).rstrip() + "…"


def release_of(url: str) -> tuple | None:
    """``(owner/repo, tag)`` from a GitHub release URL, else None."""
    if not isinstance(url, str):
        return None
    match = _RELEASE_RE.match(url)
    if not match:
        return None
    owner, repo, tag = match.groups()
    return f"{owner}/{repo}", tag.replace("%2B", "+").replace("%2b", "+")


def version_key(value) -> tuple | None:
    """A sortable key for a version string, tolerant of how tags are written.

    ``v2.13.0``, ``2.13.0``, ``ttkmd-2.11.0`` -> numeric parts from the first
    digit on. A pre-release suffix (``-rc1``, ``.dev3``, ``b2``) sorts before
    the release itself; a local build suffix (``+g1234``) is ignored. Returns
    None when the string has no version in it.
    """
    if not isinstance(value, str):
        return None
    match = re.search(r"\d+(?:\.\d+)*", value)
    if not match:
        return None
    nums = [int(p) for p in match.group(0).split(".")]
    while len(nums) > 1 and nums[-1] == 0:
        nums.pop()
    rest = value[match.end() :].split("+", 1)[0].lstrip("-._")
    pre = _PRERELEASE_RE.match(rest) if rest else None
    if pre:
        digits = pre.group(2) or pre.group(4) or "0"
        return tuple(nums), 0, int(digits)
    return tuple(nums), 1, 0


def is_behind(current: str, latest: str) -> bool | None:
    """Is ``current`` older than ``latest``? None when either isn't a version."""
    a, b = version_key(current), version_key(latest)
    if a is None or b is None:
        return None
    return a < b


# ---------------------------------------------------------------------------
# Feed shaping
# ---------------------------------------------------------------------------


def _https(url) -> str | None:
    if not isinstance(url, str):
        return None
    url = url.strip()
    if not url.lower().startswith("https://") or len(url) > MAX_URL_CHARS:
        return None
    if any(c.isspace() or ord(c) < 0x20 for c in url):
        return None
    return url


def validate_feed(feed) -> dict:
    """A JSON Feed: an object with an ``items`` list."""
    if not isinstance(feed, dict) or not isinstance(feed.get("items"), list):
        raise FeedError("The news feed isn't in the expected format.")
    return feed


def shape(feed: dict, current_version: str = "") -> list:
    """Feed items as the page shows them: plain text, https links only."""
    items = []
    seen = set()
    for raw in feed.get("items", [])[:MAX_ITEMS]:
        try:
            item = _shape_item(raw, current_version)
        except Exception as exc:  # one odd item never hides the rest
            logger.debug(f"Skipping a news item that couldn't be read: {exc}")
            continue
        if item and item["id"] not in seen:
            seen.add(item["id"])
            items.append(item)
    return items


def _shape_item(raw, current_version: str) -> dict | None:
    if not isinstance(raw, dict):
        return None
    url = _https(raw.get("url"))
    if not url:
        return None  # links open outside the app: https only
    item_id = raw.get("id") if isinstance(raw.get("id"), str) else url
    item_id = item_id[:MAX_ID_CHARS]
    raw_tags = raw.get("tags")
    if not isinstance(raw_tags, list):
        raw_tags = []
    tags = [t for t in raw_tags if isinstance(t, str)]
    tags = [t.strip().lower() for t in tags]
    kind = next((k for k in KINDS if k in tags), "entry")
    topics = []
    for tag in tags:
        if (
            tag not in NON_TOPIC_TAGS
            and len(tag) <= MAX_TOPIC_CHARS
            and _TOPIC_RE.match(tag)
            and tag not in topics
        ):
            topics.append(tag)

    release = release_of(url) if kind == "release" else None
    project, version = release if release else (None, None)
    update = None
    if project and project.lower() == TT_STUDIO_REPO and current_version:
        update = is_behind(current_version, version)

    date = raw.get("date_published")
    if not (isinstance(date, str) and _DATE_RE.match(date.strip())):
        date = None

    title = tidy(raw.get("title"), TITLE_CHARS)
    if not title:
        return None
    return {
        "id": item_id,
        "url": url,
        "kind": kind,
        "title": title,
        "summary": tidy(raw.get("summary"), SUMMARY_CHARS),
        "date": date.strip() if date else None,
        "official": "official" in tags,
        "topics": topics[:MAX_TOPICS],
        "project": project,
        "version": version,
        # A TT-Studio release newer than the build running here.
        "update": update,
    }


def source_of(feed: dict, url: str) -> str | None:
    """The feed's home page (for a "view all" link), else the feed itself."""
    return _https(feed.get("home_page_url")) or _https(url)


# ---------------------------------------------------------------------------
# Fetching and caching
# ---------------------------------------------------------------------------


def fetch_feed(url: str) -> dict:
    """GET the feed: https only, no redirects, time-limited, size-capped."""
    if not _https(url):
        raise FeedError("The news feed URL must be an https URL.")
    start = time.monotonic()
    deadline = start + DEADLINE_SECONDS
    # Neither the connect nor any single read may outlast the whole budget.
    timeout = min(TIMEOUT_SECONDS, DEADLINE_SECONDS)
    try:
        with requests.get(
            url,
            timeout=(timeout, timeout),
            stream=True,
            allow_redirects=False,
            headers={"Accept": "application/feed+json, application/json"},
        ) as response:
            if response.status_code != 200:
                raise FeedError(f"The news feed returned HTTP {response.status_code}.")
            declared = response.headers.get("Content-Length")
            if declared and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
                raise FeedError("The news feed is too large.")
            if time.monotonic() > deadline:
                raise FeedError("The news feed took too long to download.")
            body = bytearray()
            for chunk in response.iter_content(16 * 1024):
                body.extend(chunk)
                if len(body) > MAX_BODY_BYTES:
                    raise FeedError("The news feed is too large.")
                if time.monotonic() > deadline:
                    raise FeedError("The news feed took too long to download.")
    except requests.RequestException as exc:
        raise FeedError("Couldn't reach the news feed.") from exc
    try:
        feed = json.loads(bytes(body))
    except ValueError as exc:
        raise FeedError("The news feed isn't valid JSON.") from exc
    return validate_feed(feed)


def _save(feed: dict, url: str) -> None:
    path = cache_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        # Remember where the copy came from, so a changed TT_NEWS_FEED_URL
        # never serves the old source's feed.
        tmp.write_text(json.dumps({"url": url, "feed": feed}))
        os.replace(tmp, path)
    except OSError as exc:
        logger.warning(f"Couldn't save the news feed copy: {exc}")


def _load(url: str) -> tuple:
    """The last good copy of ``url`` on disk and when it was saved.

    ``(None, None)`` when there is no copy, it's unreadable, or it came from a
    different feed URL.
    """
    path = cache_file()
    try:
        if path.stat().st_size > MAX_BODY_BYTES:
            return None, None
        saved = json.loads(path.read_text())
        if not isinstance(saved, dict) or saved.get("url") != url:
            return None, None
        feed = validate_feed(saved.get("feed"))
        return feed, int(path.stat().st_mtime)
    except (OSError, ValueError, FeedError):
        return None, None


# The request path never waits on the network: requests are answered from
# memory (or the disk copy) at once, and a stale copy is refreshed by a single
# background thread. Under ASGI every sync view shares one thread, so a fetch
# in the request would stall the rest of the API while the feed is slow.
_lock = threading.Lock()
_state: dict = {}


def _clear_cache() -> None:
    with _lock:
        _state.clear()


def _payload(feed, updated, stale, url, error=None) -> dict:
    current = running_version()
    payload = {
        "items": shape(feed, current) if feed else [],
        "updated": updated,
        "stale": stale,
        "source": source_of(feed, url) if feed else _https(url),
        "current_version": current or None,
    }
    if error:
        payload["error"] = error
    return payload


def _spawn(target, *args) -> None:
    threading.Thread(target=target, args=args, daemon=True, name="news-feed").start()


def _refresh(url: str) -> None:
    """Fetch the feed and swap in the result; on failure keep the last copy."""
    try:
        try:
            feed = fetch_feed(url)
            _save(feed, url)
            payload = _payload(feed, int(time.time()), False, url)
            ok = True
        except FeedError as exc:
            logger.info(f"News feed unavailable: {exc}")
            feed, updated = _load(url)
            payload = _payload(feed, updated, True, url, str(exc))
            ok = False
    except Exception as exc:  # never leave the refresh marked as running
        logger.error(f"Error refreshing the news feed: {exc}")
        payload, ok = None, False
    with _lock:
        if _state.get("url") != url:
            return  # the feed URL changed meanwhile
        if payload is not None:
            _state["payload"] = payload
        _state["ok"] = ok
        _state["checked_at"] = time.monotonic()
        _state["refreshing_since"] = None


def get_news(force: bool = False) -> dict:
    """``{items, updated, stale, source, refreshing}``; on failure, ``error``.

    Never blocks on the network. ``force`` asks for a refresh now (at most
    once every ``FORCE_MIN_SECONDS``); the answer carries ``refreshing: true``
    until the new copy is in, so the page knows to ask again shortly.
    """
    url = feed_url()
    if not url:
        return {
            "items": [],
            "updated": None,
            "stale": False,
            "source": None,
            "refreshing": False,
            "disabled": True,
        }
    disk = None
    with _lock:
        loaded = _state.get("url") == url
    if not loaded:
        # The disk copy (a local read) answers until the first fetch is done.
        feed, updated = _load(url)
        disk = _payload(feed, updated, False, url)
    now = time.monotonic()
    start = False
    with _lock:
        if _state.get("url") != url:
            _state.clear()
            _state.update(
                url=url,
                payload=disk or _payload(None, None, False, url),
                ok=False,
                checked_at=None,
                refreshing_since=None,
                forced_at=None,
            )
        checked = _state["checked_at"]
        ttl = FRESH_SECONDS if _state["ok"] else RETRY_SECONDS
        due = checked is None or now - checked >= ttl
        forced_at = _state["forced_at"]
        if force and (forced_at is None or now - forced_at >= FORCE_MIN_SECONDS):
            _state["forced_at"] = now
            due = True
        running = _state["refreshing_since"]
        if running is not None and now - running < STUCK_SECONDS:
            due = False
        if due:
            _state["refreshing_since"] = now
            start = True
        payload = dict(_state["payload"])
        payload["refreshing"] = _state["refreshing_since"] is not None
    if start:
        _spawn(_refresh, url)
    return payload
