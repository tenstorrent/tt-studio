# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Which models' weights are already in the host Hugging Face cache.

Deploys download weights into the host HF cache (``hub/models--<org>--<repo>``,
see ``_resolve_weights_location`` in api.py), so a model whose cache entry is
complete deploys without a download. The catalog uses this to mark models that
are already on disk.

A repo's weights are:
  - ``complete``: a snapshot holds at least one weights file, no blob is still
    being written (``*.incomplete``), every file in the snapshot resolves, and
    every shard listed in a ``*.index.json`` is present;
  - ``partial``: some of that is missing, e.g. an interrupted download, which a
    deploy resumes;
  - ``missing``: nothing usable (no cache entry, or only small files such as a
    tokenizer or config fetched by something else).

Only reads the filesystem; never downloads or deletes anything.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

# owner/name, as Hugging Face allows them; rejects paths ("..", "/x", "a/b/c")
REPO_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
MAX_REPOS = 300

WEIGHT_SUFFIXES = (".safetensors", ".bin", ".pt", ".pth", ".gguf", ".ckpt", ".onnx")


def valid_repo_id(repo_id: str) -> bool:
    return bool(REPO_ID_RE.match(repo_id or "")) and ".." not in repo_id


def _cache_root(hf_home: Path, repo_id: str) -> Path | None:
    leaf = "models--" + repo_id.replace("/", "--")
    for root in (hf_home / "hub" / leaf, hf_home / leaf):
        if root.is_dir():
            return root
    return None


def _blob_bytes(blobs: Path) -> tuple[int, bool]:
    """Bytes of the repo's blobs (following symlinks into a shared store) and
    whether any blob is still being written."""
    total, incomplete = 0, False
    try:
        with os.scandir(blobs) as entries:
            for entry in entries:
                if entry.name.endswith(".incomplete"):
                    incomplete = True
                try:
                    if entry.is_file():
                        total += entry.stat().st_size
                except OSError:
                    continue
    except OSError:
        pass
    return total, incomplete


def _snapshot_state(snapshot: Path) -> str:
    """complete / partial / missing for one snapshot directory."""
    has_weights = False
    for path in snapshot.rglob("*"):
        if path.is_symlink() and not path.exists():
            return "partial"  # points at a blob that isn't there
        if path.is_file() and path.name.endswith(WEIGHT_SUFFIXES):
            has_weights = True
    if not has_weights:
        return "missing"
    for index in snapshot.rglob("*.index.json"):
        try:
            weight_map = json.loads(index.read_text(encoding="utf-8")).get("weight_map", {})
        except (OSError, ValueError, AttributeError):
            continue
        if not isinstance(weight_map, dict):
            continue
        for shard in set(weight_map.values()):
            if not isinstance(shard, str) or not (index.parent / shard).is_file():
                return "partial"
    return "complete"


def repo_weights_state(hf_home: Path, repo_id: str) -> dict:
    """``{"state": complete|partial|missing, "bytes": int}`` for one repo."""
    root = _cache_root(hf_home, repo_id)
    if root is None:
        return {"state": "missing", "bytes": 0}
    size, incomplete = _blob_bytes(root / "blobs")
    states = []
    snapshots = root / "snapshots"
    if snapshots.is_dir():
        states = [_snapshot_state(s) for s in snapshots.iterdir() if s.is_dir()]
    if "complete" in states and not incomplete:
        state = "complete"
    elif incomplete or "partial" in states:
        state = "partial"
    else:
        state = "missing"
    return {"state": state, "bytes": size}


def weights_status(hf_home: Path, repo_ids: list[str]) -> dict[str, dict]:
    """State of each valid repo id (invalid ones are left out), at most MAX_REPOS."""
    result: dict[str, dict] = {}
    for repo_id in repo_ids:
        if len(result) >= MAX_REPOS:
            break
        if repo_id in result or not valid_repo_id(repo_id):
            continue
        try:
            result[repo_id] = repo_weights_state(hf_home, repo_id)
        except OSError:
            result[repo_id] = {"state": "missing", "bytes": 0}
    return result
