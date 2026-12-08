# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2025 Tenstorrent AI ULC

"""Hugging Face access checks for the gated models TT Studio relies on.

Ports the CLI check from run.py into the backend so the UI can render
per-model status in the Welcome flow and Settings dialog.
"""

import logging
import os

import requests
from typing import List, Dict, Optional
from urllib.parse import urljoin, urlsplit


def _hf_endpoint() -> str:
    """Hugging Face base URL, honoring ``HF_ENDPOINT`` as huggingface_hub does.

    Only https endpoints are accepted, since the saved token is sent to it.
    """
    value = (os.environ.get("HF_ENDPOINT") or "").strip().rstrip("/")
    if value.startswith("https://"):
        return value
    if value:
        logging.getLogger(__name__).warning(
            "Ignoring HF_ENDPOINT: it must be an https URL. Using https://huggingface.co."
        )
    return "https://huggingface.co"


# Resolved once at import, so a rejected value is reported once.
HF_ENDPOINT = _hf_endpoint()


# Only repos that are actually gated on Hugging Face belong here (Qwen and Wan
# are public). Diffusers repos (FLUX) have no root config.json, so check
# model_index.json instead.
HF_GATED_MODELS = [
    ("meta-llama/Llama-3.1-8B-Instruct", "Llama 3.1", "config.json"),
    ("meta-llama/Llama-3.3-70B-Instruct", "Llama 3.3", "config.json"),
    ("black-forest-labs/FLUX.1-dev", "FLUX.1-dev", "model_index.json"),
]


MAX_REDIRECTS = 3


def _check_repo(token: str, repo_id: str, filename: str = "config.json") -> Optional[int]:
    """HTTP status for reading ``filename`` from ``repo_id`` with ``token``.

    Redirects are followed only within the endpoint's own scheme and host, so the
    token never leaves it. The Hub only hands out a redirect to its file storage
    (another host) once it has authorized the read, so that counts as 200 without
    being followed.
    """
    url = f"{HF_ENDPOINT}/{repo_id}/resolve/main/{filename}"
    headers = {"User-Agent": "tt-studio"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    origin = urlsplit(url)[:2]
    try:
        for _ in range(MAX_REDIRECTS + 1):
            with requests.get(
                url, headers=headers, timeout=10, allow_redirects=False, stream=True
            ) as resp:
                if not resp.is_redirect:
                    return resp.status_code
                nxt = urljoin(url, resp.headers.get("Location", ""))
                if urlsplit(nxt)[:2] != origin:
                    return 200
                url = nxt
        return None  # too many redirects
    except Exception:
        return None


def _probe_repo(token: str, repo_id: str) -> Optional[int]:
    """HTTP status for reading ``repo_id``'s weights, whatever their format.

    diffusers repos have no root config.json and bundle weights (.ttq) have neither
    it nor model_index.json, so a 404 falls through to .gitattributes, which every
    repo has: only then does 404 mean the repo itself is missing.
    """
    code = None
    for filename in ("config.json", "model_index.json", ".gitattributes"):
        code = _check_repo(token, repo_id, filename)
        if code != 404:
            break
    return code


def _status_from_code(code: Optional[int]) -> str:
    if code is None:
        return "error"
    if code == 200:
        return "granted"
    if code == 401:
        return "auth_failed"
    if code == 403:
        return "denied"
    if code == 404:
        return "not_found"
    return "error"


def check_hf_repos(token: str, repos: List[str]) -> List[Dict]:
    """Access status for arbitrary repos, in check_hf_access's shape.

    Mirrors DeployView's gate, including its model_index.json retry: diffusers
    repos have no root config.json, so a gated one would read as "error".

    Works without a token too: public repos answer 200 anonymously, so an
    ungated model reads "granted" even with nothing saved. An anonymous
    401/403 means the repo is gated and no token exists — that's "no_token",
    not a bad credential.
    """
    labels = {repo: label for repo, label, _ in HF_GATED_MODELS}
    results: List[Dict] = []
    for repo in repos:
        code = _probe_repo(token, repo)
        status = _status_from_code(code)
        if not token and status in ("auth_failed", "denied"):
            status = "no_token"
        results.append({
            "label": labels.get(repo, repo.split("/")[-1]),
            "repo": repo,
            "status": status,
            "http_status": code,
            "url": f"https://huggingface.co/{repo}",
        })
    return results


def check_hf_access(token: str) -> List[Dict]:
    """Return one row per gated model with normalized status."""
    results: List[Dict] = []
    for repo, label, filename in HF_GATED_MODELS:
        code = _check_repo(token, repo, filename)
        results.append({
            "label": label,
            "repo": repo,
            "status": _status_from_code(code),
            "http_status": code,
            "url": f"https://huggingface.co/{repo}",
        })
    return results
