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
from urllib.parse import urlencode, urljoin, urlsplit

import requests

from api.hf_access import HF_ENDPOINT, check_hf_repos
from shared_config.backend_config import backend_config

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


# Every bundle tt-model-manager publishes carries this tag on the Hub; tt-cli's
# `tt model list` finds community bundles the same way.
TT_MODEL_CATALOG_TAG = "tt-model-catalog"
MAX_BUNDLES = 20
TT_CLI_TIMEOUT_S = 15
# Hub tags that name a board or mesh, e.g. p150, p300x2, n300, t3k.
_BOARD_TAG_RE = re.compile(r"^(?:p\d+[a-z]?|n\d+|t3k|galaxy)(?:x\d+)?$")


def _bundle_row(meta: dict, linked: bool) -> dict | None:
    repo = meta.get("id") or meta.get("modelId")
    if not isinstance(repo, str) or not _valid_repo(repo):
        return None
    tags = [t for t in meta.get("tags") or [] if isinstance(t, str)]
    return {
        "repo": repo,
        "url": hf_page_url(repo),
        "boards": [t for t in tags if _BOARD_TAG_RE.match(t)],
        # Only a vLLM bundle may run on the other four-chip Blackhole mesh; most
        # bundles don't tag their engine, so unknown stays unknown.
        "vllm": True if "vllm" in (t.lower() for t in tags) else None,
        # The bundle's card names this repo as its base model. Otherwise it was
        # only found by name, which may be a different model with a similar one.
        "linked": linked,
    }


def fetch_community_bundles(repo: str, token: str | None) -> tuple[list[dict], str | None]:
    """tt-model-manager bundles on the Hub for ``repo``: built from it (their card
    says so) first, then ones named like it. Never raises.

    The Hub's ``base_model:`` filter is case-sensitive, so ``repo`` must be the
    canonical id (as the Hub spells it), not whatever casing was pasted.
    """
    name = repo.split("/", 1)[1]
    queries = [
        (True, [("filter", TT_MODEL_CATALOG_TAG), ("filter", f"base_model:{repo}")]),
        (False, [("filter", TT_MODEL_CATALOG_TAG), ("search", name)]),
    ]
    rows: dict[str, dict] = {}
    try:
        for linked, params in queries:
            params = params + [("limit", str(MAX_BUNDLES))]
            code, found = _get_json(f"{HF_ENDPOINT}/api/models?{urlencode(params)}", token)
            if code != 200 or not isinstance(found, list):
                return list(rows.values())[:MAX_BUNDLES], (
                    "Couldn't search Hugging Face for community builds."
                )
            for meta in found:
                row = _bundle_row(meta, linked) if isinstance(meta, dict) else None
                if row and row["repo"].lower() not in rows:
                    rows[row["repo"].lower()] = row
    except Exception as e:  # noqa: BLE001 - never fail the lookup over this
        logger.warning(f"hf-lookup: community search failed: {e}")
        return list(rows.values())[:MAX_BUNDLES], (
            "Couldn't search Hugging Face for community builds."
        )
    return list(rows.values())[:MAX_BUNDLES], None


def fetch_tt_cli_matches(repo: str) -> dict:
    """tt-cli's released-catalog models built from ``repo``, asked of inference-api on
    the host (tt-cli isn't in this container). Never raises.

    ``available`` is True when tt-cli answered, False when inference-api says it
    isn't installed, and None when that couldn't be found out.
    """
    url = f"{backend_config.tt_inference_api_url.rstrip('/')}/tt-cli/catalog"
    unknown = {"available": None, "models": []}
    try:
        resp = requests.get(url, params={"repo": repo}, timeout=TT_CLI_TIMEOUT_S)
        if resp.status_code == 404:  # an older inference-api without the endpoint
            return unknown
        resp.raise_for_status()
        body = resp.json()
    except Exception as e:  # noqa: BLE001 - tt-cli is a hint; never fail the lookup
        logger.warning(f"hf-lookup: could not ask inference-api about tt-cli: {e}")
        return unknown
    if not isinstance(body, dict):
        return unknown
    models = body.get("models")
    available = body.get("available")
    return {
        "available": available if available in (True, False) else None,
        "models": [m for m in models if isinstance(m, dict)] if isinstance(models, list) else [],
    }


def _community_repo(row: dict) -> str | None:
    """The bundle repo a community catalog row deploys, from its model id."""
    from shared_config.community_model_config import (
        is_community_model_id,
        parse_community_model_id,
    )

    model_id = row.get("id")
    if row.get("source") != "community" or not is_community_model_id(model_id):
        return None
    return parse_community_model_id(model_id)[0]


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
    # How the Hub spells the id (a pasted `qwen/qwen3-32b` is `Qwen/Qwen3-32B`).
    # Used inside the lookup only; lookup() takes it out of the answer.
    canonical = meta.get("id")
    if isinstance(canonical, str) and _valid_repo(canonical):
        facts["canonical_repo"] = canonical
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


def _board_fit(fits, boards: list[str], current_board, vllm: bool | None) -> bool | None:
    if fits is None or not boards:
        return None
    try:
        return fits(boards, current_board, vllm)
    except Exception as e:  # noqa: BLE001 - a fit is a hint, never worth failing over
        logger.warning(f"hf-lookup: could not judge board fit: {e}")
        return None


# tt-cli's rule: a copy in this org (tt-model-manager's `verify` makes those) or a
# bundle in the curated catalog, case-insensitively.
VERIFIED_ORG = "tenstorrent"


def _verified(repos: list[str]) -> dict[str, bool]:
    """Whether tt-cli treats each bundle as verified, keyed by lowercased repo."""
    from shared_config.community_model_config import verified_bundle_repos

    curated = verified_bundle_repos()
    return {
        repo.lower(): repo.split("/", 1)[0].lower() == VERIFIED_ORG
        or repo.lower() in curated
        for repo in repos
    }


async def lookup(
    text,
    catalog_rows: Callable[[], list[dict]],
    token: str | None,
    deadline_s: float = LOOKUP_DEADLINE_S,
    fits: Callable[[list[str], str | None, bool | None], bool | None] | None = None,
) -> tuple[int, dict]:
    """HTTP status and body for ``GET hf-lookup/?repo=<text>``.

    ``catalog_rows`` lists the deployable models as ContainersView does. Both it and
    the Hub calls block, so they run in worker threads, side by side, under one
    wall-clock deadline: the event loop serving every other request never waits on
    them. The token is only passed on to Hugging Face; nothing here puts it in the
    body.

    Beyond the catalog, ``elsewhere`` says how else the model runs on Tenstorrent
    hardware: tt-cli's released catalog (which may be newer than TT Studio's) and
    tt-model-manager community bundles on the Hub. ``fits(boards, current_board,
    vllm)`` judges whether hardware labels fit this board (``vllm`` says whether the
    model is served by vLLM, None when unknown); None when it can't tell.
    """
    repo = parse_model_input(text)
    if repo is None:
        return 400, {"error": "Paste a Hugging Face model link or an owner/name id."}

    async def catalog():
        try:
            rows = await asyncio.wait_for(asyncio.to_thread(catalog_rows), deadline_s)
            return rows, None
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

    async def tt_cli():
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(fetch_tt_cli_matches, repo), deadline_s
            )
        except TimeoutError:
            return {"available": None, "models": []}

    async def bundles(canonical: str, budget: float):
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(fetch_community_bundles, canonical, token),
                max(budget, 0.1),
            )
        except TimeoutError:
            return [], "Searching Hugging Face for community builds took too long."

    loop = asyncio.get_running_loop()
    started = loop.time()
    side = asyncio.gather(catalog(), tt_cli())
    hf = await facts()
    # The Hub's base_model filter wants the id as the Hub spells it.
    canonical = hf.pop("canonical_repo", None) or repo
    (found_bundles, bundles_error), ((rows, catalog_error), cli) = await asyncio.gather(
        bundles(canonical, deadline_s - (loop.time() - started)), side
    )
    found = match_catalog(repo, rows)
    current_board = next(
        (r.get("current_board") for r in rows if r.get("current_board")), None
    )

    # A bundle TT Studio already offers (verified) is a Deploy match when its card
    # says it was built from this repo, even if its weights repo is a derivative.
    # One only named like it may be another model, so it stays a hint below.
    by_bundle = {}
    for row in rows:
        bundle_repo = _community_repo(row)
        if bundle_repo:
            by_bundle.setdefault(bundle_repo.lower(), row)
    seen = {row.get("id") for row in found}
    others = []
    for bundle in found_bundles:
        row = by_bundle.get(bundle["repo"].lower()) if bundle["linked"] else None
        if row is None:
            others.append(bundle)
        elif row.get("id") not in seen:
            found.append(row)
            seen.add(row.get("id"))
    try:
        verified = await asyncio.to_thread(_verified, [b["repo"] for b in others])
    except Exception as e:  # noqa: BLE001 - unknown reads as not verified
        logger.warning(f"hf-lookup: could not read the verified catalog: {e}")
        verified = {}
    community = [
        {
            **{k: v for k, v in bundle.items() if k != "vllm"},
            "verified": verified.get(bundle["repo"].lower(), False),
            "fits": _board_fit(fits, bundle["boards"], current_board, bundle["vllm"]),
            "serve_command": f"tt serve {bundle['repo']}",
        }
        for bundle in others
    ]

    # The same model in TT Studio's catalog already says everything tt-cli would.
    official = [r for r in found if r.get("source") != "community"]
    cli_models = [] if official else [
        {
            "name": m.get("name"),
            "boards": [b for b in m.get("boards") or [] if isinstance(b, str)],
            "status": m.get("status"),
            "fits": _board_fit(
                fits,
                [b for b in m.get("boards") or [] if isinstance(b, str)],
                current_board,
                m.get("vllm") if isinstance(m.get("vllm"), bool) else None,
            ),
            "serve_command": f"tt serve {m.get('name')}",
        }
        for m in cli["models"]
        if isinstance(m.get("name"), str)
    ]

    return 200, {
        "repo": repo,
        "hf_url": hf_page_url(repo),
        "matches": found,
        "catalog_error": catalog_error,
        "hf": hf,
        "elsewhere": {
            "tt_cli_available": cli["available"],
            "tt_cli": cli_models,
            "community": community,
            "community_error": bundles_error,
        },
    }
