# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Find a model to deploy from a Hugging Face link.

Someone pastes a Hugging Face link (or an ``owner/name`` id). This module turns that
into a repo id, finds the catalog models built from that repo, and describes the repo
from the Hub's API: whether it exists, whether it is gated and the saved token can
read it, how large it is, its task and its license.

The parsing rules match ``app/frontend/src/vesper/utils/hf-input.ts``; keep them in step.
The HF token is only ever sent to Hugging Face, never returned to the caller.
"""

import asyncio
import hashlib
import json
import logging
import re
import threading
import time
from collections.abc import Callable, Iterable
from urllib.parse import urljoin, urlsplit

import requests

from api.hf_access import HF_ENDPOINT, check_hf_repos

logger = logging.getLogger(__name__)

# Public page links handed to the browser: always the real Hub over https, whatever
# mirror the backend itself talks to.
HF_PAGE_BASE = "https://huggingface.co"

MAX_INPUT_LENGTH = 512
# Hugging Face caps owner and repo names at 96 characters each.
MAX_SEGMENT_LENGTH = 96
REQUEST_TIMEOUT_S = 10
# `?blobs=true` lists every file; a repo with tens of thousands of files is still
# well under this.
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_REDIRECTS = 3
# Wall-clock bound on one lookup (catalog listing and Hub calls run side by side).
LOOKUP_DEADLINE_S = 25
CACHE_TTL_S = 300
CACHE_MAX_ENTRIES = 128
MAX_TEXT_FIELD = 200

_LINK_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?(?:huggingface\.co|hf\.co)(?:/(.*))?$", re.IGNORECASE
)
_REPO_RE = re.compile(r"^[\w.-]+/[\w.-]+$", re.ASCII)
# Hub pages for things that are not models.
_NON_MODEL_PREFIXES = {"datasets", "spaces", "collections", "docs", "papers"}


def _valid_repo(repo: str) -> bool:
    if not _REPO_RE.match(repo) or ".." in repo:
        return False
    return all(
        0 < len(part) <= MAX_SEGMENT_LENGTH and part[0] not in "-."
        for part in repo.split("/")
    )


def parse_model_input(text) -> str | None:
    """``owner/name`` from a pasted Hugging Face link or id; None when it's neither.

    Accepts ``https://huggingface.co/[models/]owner/name[/tree/...][?...][#...]``,
    ``hf.co/owner/name`` and a bare ``owner/name``.
    """
    if not isinstance(text, str):
        return None
    t = text.strip()
    if not t or len(t) > MAX_INPUT_LENGTH:
        return None
    link = _LINK_RE.match(t)
    if link:
        path = re.split(r"[?#]", link.group(1) or "", maxsplit=1)[0]
        parts = [p for p in path.split("/") if p]
        if parts and parts[0] == "models":
            parts = parts[1:]
        if len(parts) < 2 or parts[0].lower() in _NON_MODEL_PREFIXES:
            return None
        t = f"{parts[0]}/{parts[1]}"
    t = t.rstrip("/")
    return t if _valid_repo(t) else None


def hf_page_url(repo: str) -> str:
    return f"{HF_PAGE_BASE}/{repo}"


def match_catalog(repo: str, rows: Iterable[dict]) -> list[dict]:
    """Catalog rows (official and community) built from ``repo``, case-insensitively."""
    want = repo.lower()
    return [
        row
        for row in rows
        if isinstance(row.get("hf_model_id"), str)
        and row["hf_model_id"].strip().lower() == want
    ]


class _TooLarge(Exception):
    pass


def _get_json(url: str, token: str | None):
    """GET ``url`` from the Hub, following same-host redirects only (renamed repos
    redirect to their new name). Returns ``(status, json_or_None)``."""
    headers = {"User-Agent": "tt-studio", "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    origin = urlsplit(url)[:2]
    for _ in range(MAX_REDIRECTS + 1):
        with requests.get(
            url,
            headers=headers,
            timeout=REQUEST_TIMEOUT_S,
            allow_redirects=False,
            stream=True,
        ) as resp:
            if resp.is_redirect:
                nxt = urljoin(url, resp.headers.get("Location", ""))
                if urlsplit(nxt)[:2] != origin:
                    # Never carry the token to, or trust, another host.
                    return resp.status_code, None
                url = nxt
                continue
            if resp.status_code != 200:
                return resp.status_code, None
            body = bytearray()
            for chunk in resp.iter_content(64 * 1024):
                body.extend(chunk)
                if len(body) > MAX_RESPONSE_BYTES:
                    raise _TooLarge()
            try:
                return 200, json.loads(bytes(body))
            except ValueError:
                return 200, None
    # Too many redirects: report it as the last redirect status.
    return resp.status_code, None


def _text(value) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()[:MAX_TEXT_FIELD]
    return None


def _license(meta: dict) -> str | None:
    card = meta.get("cardData")
    if isinstance(card, dict):
        lic = card.get("license")
        if isinstance(lic, list):
            lic = next((x for x in lic if isinstance(x, str)), None)
        if _text(lic):
            return _text(lic)
    for tag in meta.get("tags") or []:
        if isinstance(tag, str) and tag.startswith("license:"):
            return _text(tag[len("license:") :])
    return None


def _size_bytes(meta: dict) -> int | None:
    siblings = meta.get("siblings")
    if not isinstance(siblings, list):
        return None
    sizes = [
        s["size"]
        for s in siblings
        if isinstance(s, dict)
        and isinstance(s.get("size"), int)
        and not isinstance(s.get("size"), bool)
        and s["size"] >= 0
    ]
    return sum(sizes) if sizes else None


_ACCESS_FROM_STATUS = {
    "granted": True,
    "denied": False,
    "auth_failed": False,
    "no_token": False,
}


def _unknown_facts() -> dict:
    return {
        "exists": None,
        "gated": None,
        "has_access": None,
        "access_status": None,
        "size_bytes": None,
        "pipeline_tag": None,
        "license": None,
        "error": None,
    }


def fetch_hf_facts(repo: str, token: str | None) -> dict:
    """What the Hub says about ``repo``. Never raises; problems land in ``error``."""
    facts = _unknown_facts()
    try:
        code, meta = _get_json(f"{HF_ENDPOINT}/api/models/{repo}?blobs=true", token)
    except requests.Timeout:
        facts["error"] = "Hugging Face didn't respond in time. Try again shortly."
        return facts
    except _TooLarge:
        facts["error"] = "Hugging Face's description of this repo is too large to read."
        return facts
    except requests.RequestException:
        facts["error"] = (
            "Couldn't reach Hugging Face. Check this machine's internet connection."
        )
        return facts

    # The Hub answers 401 for a repo that doesn't exist (or is private) when the
    # caller can't see it, so both mean "no such model" from here.
    if code in (401, 404):
        facts["exists"] = False
        return facts
    if code != 200 or not isinstance(meta, dict):
        facts["error"] = f"Hugging Face answered with an unexpected status ({code})."
        return facts

    facts["exists"] = True
    facts["gated"] = meta.get("gated") not in (False, None)
    facts["size_bytes"] = _size_bytes(meta)
    facts["pipeline_tag"] = _text(meta.get("pipeline_tag"))
    facts["license"] = _license(meta)

    if not facts["gated"]:
        facts["has_access"] = True
        facts["access_status"] = "granted"
    else:
        row = check_hf_repos(token or "", [repo])[0]
        facts["access_status"] = row.get("status")
        facts["has_access"] = _ACCESS_FROM_STATUS.get(row.get("status"))
    return facts


_cache: dict[tuple, tuple] = {}
_cache_lock = threading.Lock()


def _token_key(token: str | None) -> str:
    # Access depends on the token, so a changed token must not reuse a cached
    # answer. Keyed by a digest so the token itself is never held here.
    return hashlib.sha256((token or "").encode()).hexdigest()[:16]


def cached_hf_facts(repo: str, token: str | None) -> dict:
    key = (repo.lower(), _token_key(token))
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < CACHE_TTL_S:
            return dict(hit[1])
    facts = fetch_hf_facts(repo, token)
    if facts["error"] is None:
        with _cache_lock:
            if len(_cache) >= CACHE_MAX_ENTRIES:
                for stale in [
                    k for k, v in _cache.items() if now - v[0] >= CACHE_TTL_S
                ]:
                    del _cache[stale]
                while len(_cache) >= CACHE_MAX_ENTRIES:
                    del _cache[next(iter(_cache))]
            _cache[key] = (now, dict(facts))
    return facts


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


async def lookup(
    text,
    catalog_rows: Callable[[], list[dict]],
    token: str | None,
    deadline_s: float = LOOKUP_DEADLINE_S,
) -> tuple[int, dict]:
    """HTTP status and body for ``GET hf-lookup/?repo=<text>``.

    ``catalog_rows`` lists the deployable models as ContainersView does. Both it and
    the Hub calls block, so they run in worker threads, side by side, under one
    wall-clock deadline: the event loop serving every other request never waits on
    them. The token is only passed on to Hugging Face; nothing here puts it in the
    body.
    """
    repo = parse_model_input(text)
    if repo is None:
        return 400, {"error": "Paste a Hugging Face model link or an owner/name id."}

    async def matches():
        try:
            rows = await asyncio.wait_for(asyncio.to_thread(catalog_rows), deadline_s)
            return match_catalog(repo, rows), None
        except TimeoutError:
            logger.warning("hf-lookup: listing the catalog timed out")
            return [], "Listing the model catalog took too long."
        except Exception as e:  # noqa: BLE001 - the catalog is best-effort here
            logger.warning(f"hf-lookup: could not list the catalog: {e}")
            return [], "Couldn't read the model catalog."

    async def facts():
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(cached_hf_facts, repo, token), deadline_s
            )
        except TimeoutError:
            out = _unknown_facts()
            out["error"] = "Hugging Face took too long to answer. Try again shortly."
            return out

    (found, catalog_error), hf = await asyncio.gather(matches(), facts())
    return 200, {
        "repo": repo,
        "hf_url": hf_page_url(repo),
        "matches": found,
        "catalog_error": catalog_error,
        "hf": hf,
    }
