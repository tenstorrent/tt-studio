# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Models in the official ``tt`` CLI's released catalog that are built from a repo.

tt-cli (tenstorrent/tt-cli) ships its own copy of the tt-inference-server catalog,
which can be newer than the one TT Studio deploys from. When someone looks up a
Hugging Face model TT Studio can't deploy, this says whether tt-cli can serve it,
so the answer isn't a flat "not supported" for a model one ``tt serve`` away.

tt-cli runs on the host, so this lives in inference-api; the backend's container
has no ``tt``. Absent, broken or someone else's ``tt`` all read as "not available".
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

# Where tt-cli's installer puts it, for a host whose PATH (as inference-api sees it)
# doesn't include the venv.
DEFAULT_TT_CLI = Path.home() / ".tenstorrent-venv" / "bin" / "tt"
TT_CLI_ENV = "TT_CLI_PATH"
LIST_ARGS = ["model", "list", "--all", "--catalog", "--json"]
# Under the backend's 15 s wait, so a stuck `tt` is given up here first.
LIST_TIMEOUT_S = 10
CACHE_TTL_S = 600
# A broken `tt` is retried at most this often, so lookups don't each wait on it.
FAILURE_TTL_S = 60
MAX_OUTPUT_BYTES = 16 * 1024 * 1024
MAX_MATCHES = 20
REPO_ID_RE = re.compile(r"^[\w.-]{1,96}/[\w.-]{1,96}$", re.ASCII)

_lock = threading.Lock()
_cache: Dict[str, Any] = {"at": None, "path": None, "models": None}


def find_tt_cli() -> Optional[str]:
    """The ``tt`` executable to ask: ``$TT_CLI_PATH``, then PATH, then the venv."""
    override = os.environ.get(TT_CLI_ENV)
    if override:
        return override if os.access(override, os.X_OK) else None
    found = shutil.which("tt")
    if found:
        return found
    return str(DEFAULT_TT_CLI) if os.access(DEFAULT_TT_CLI, os.X_OK) else None


def _run_list(tt: str) -> Optional[List[Dict[str, Any]]]:
    """tt-cli's catalog rows, or None when this ``tt`` can't produce them."""
    try:
        proc = subprocess.run(
            [tt, *LIST_ARGS],
            capture_output=True,
            timeout=LIST_TIMEOUT_S,
            stdin=subprocess.DEVNULL,
            env={**os.environ, "NO_COLOR": "1"},
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as e:
        logger.warning(f"tt-cli catalog: could not run {tt}: {e}")
        return None
    if proc.returncode != 0 or len(proc.stdout) > MAX_OUTPUT_BYTES:
        logger.warning(f"tt-cli catalog: {tt} exited {proc.returncode}")
        return None
    try:
        models = json.loads(proc.stdout).get("models")
    except (ValueError, AttributeError):
        # Not tt-cli's JSON: most likely some other program named `tt`.
        logger.warning(f"tt-cli catalog: {tt} did not print tt-cli's JSON")
        return None
    return [m for m in models if isinstance(m, dict)] if isinstance(models, list) else None


def load_catalog(
    find: Callable[[], Optional[str]] = find_tt_cli,
    run: Callable[[str], Optional[List[Dict[str, Any]]]] = _run_list,
    now: Callable[[], float] = time.monotonic,
) -> Optional[List[Dict[str, Any]]]:
    """tt-cli's catalog, cached for a while. None when tt-cli isn't usable here."""
    tt = find()
    if tt is None:
        return None
    # One run at a time: concurrent lookups wait for it rather than each starting `tt`.
    with _lock:
        at = _cache["at"]
        if at is not None and _cache["path"] == tt:
            ttl = CACHE_TTL_S if _cache["models"] is not None else FAILURE_TTL_S
            if now() - at < ttl:
                return _cache["models"]
        models = run(tt)
        _cache.update(at=now(), path=tt, models=models)
        return models


def clear_cache() -> None:
    with _lock:
        _cache.update(at=None, path=None, models=None)


def _boards(model: Dict[str, Any]) -> List[str]:
    """The device configs tt-cli says can serve the model, in its order."""
    devices = model.get("devices")
    if isinstance(devices, dict):
        return [
            str(name)
            for name, info in devices.items()
            if isinstance(info, dict) and info.get("supported") is not False
        ]
    hardware = model.get("hardware")
    return [str(h) for h in hardware] if isinstance(hardware, list) else []


def _status(model: Dict[str, Any]) -> Optional[str]:
    """The best support status across the devices that can serve it."""
    order = ["COMPLETE", "FUNCTIONAL", "EXPERIMENTAL"]
    devices = model.get("devices")
    seen = {
        info.get("status")
        for info in (devices.values() if isinstance(devices, dict) else [])
        if isinstance(info, dict) and info.get("supported") is not False
    }
    return next((s for s in order if s in seen), None)


def catalog_matches(repo: str, models: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """tt-cli catalog rows built from ``repo``, case-insensitively."""
    want = repo.lower()
    out = []
    for model in models:
        if not isinstance(model, dict):
            continue
        hf_repo = model.get("hf_repo")
        name = model.get("name")
        if not (isinstance(hf_repo, str) and isinstance(name, str)):
            continue
        if hf_repo.strip().lower() != want:
            continue
        out.append(
            {
                "name": name,
                "hf_repo": hf_repo,
                "boards": _boards(model),
                "status": _status(model),
                # vLLM models may run on the other four-chip Blackhole mesh too.
                "vllm": any(
                    isinstance(e, str) and e.lower() == "vllm"
                    for e in model.get("engines") or []
                ),
            }
        )
    return out[:MAX_MATCHES]


def lookup(
    repo: str,
    load: Callable[[], Optional[List[Dict[str, Any]]]] = load_catalog,
    find: Callable[[], Optional[str]] = find_tt_cli,
) -> Dict[str, Any]:
    """The ``GET /tt-cli/catalog?repo=`` body. Raises ValueError for a bad repo id.

    ``available`` is True when tt-cli answered, False when it isn't installed, and
    None when it is there but couldn't list its catalog.
    """
    if not REPO_ID_RE.match(repo or "") or ".." in repo:
        raise ValueError("repo must be an owner/name Hugging Face id")
    if find() is None:
        return {"available": False, "models": []}
    models = load()
    if models is None:
        return {"available": None, "models": []}
    return {"available": True, "models": catalog_matches(repo, models)}
