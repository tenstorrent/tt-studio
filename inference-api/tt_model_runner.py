# SPDX-License-Identifier: Apache-2.0
#
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Host-side bridge to tt-model-manager (``tt_kernel``), run under its own interpreter.

Why a subprocess instead of an import: inference-api pins ``pydantic<2`` (FastAPI
<0.69 requires it) while tt_kernel requires ``pydantic>=2``, so the two cannot share
a venv. This module therefore imports nothing from inference-api but the stdlib-only
bare_metal module — stdlib plus tt_kernel otherwise — and is executed with the
model-manager artifact's interpreter.

Why not tt_kernel's own CLI: it has no machine-readable output. Its library layer is
pure, so we drive that directly and emit our own NDJSON on stdout. tt_kernel's rich
console writes to stdout, so it is redirected to stderr for the whole run and can
never corrupt the stream.

Commands (all emit JSON objects, one per line, on stdout):
    catalog --catalog F --arch A [--query Q] [--limit N]
                                              verified community bundles for this arch
    enrich  --catalog F --out F [--previous F ...]
                                              write F's rows plus each bundle's manifest
    inspect <repo_id> [--catalog F] [--previous F ...]
                                              deployable metadata for one bundle
    pull    <repo_id> [options]               pull and load one bundle image
    serve   <repo_id> [options]               event stream for one deployment
    stop    <repo_id> [--profile P]           stop one running bundle
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import bare_metal

# vLLM bundles are always chat servers, so they need no Hub task lookup (see _task).
# Which engines can be deployed at all is tt_kernel's own launcher registry; which
# page drives a deployed bundle is TT Studio's call (community_overrides.toml).
VLLM_KINDS = ("vllm-plugin", "vllm-fork", "vllm")

# A v6 bundle has one launch config, which tt-model names "default".
THIN_PROFILE = "default"

# Container log lines quoted in a startup-failure message.
_READY_TAIL_LINES = 20

# tt-cli's community_catalog.json format this reads.
CATALOG_SCHEMA_VERSION = 1

# The backend resolves a deployment's internal URL only for containers on this bridge
# (backend_config.docker_bridge_network_name).
STUDIO_NETWORK = "tt_studio_network"

# Request-supplied names that reach docker and the Hub; a leading "-" would read as a flag.
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_REPO_ID = re.compile(rf"{_NAME.pattern}/{_NAME.pattern}")

# Manifests are read concurrently by `enrich`: ~1.1s for 43 bundles cold, against
# ~0.2s each serially.
_MANIFEST_WORKERS = 8


def _protocol_stream():
    """A private duplicate of stdout, so events survive ``_quiet_tt_kernel``'s fd mute."""
    try:
        return os.fdopen(os.dup(1), "w", buffering=1)
    except OSError:
        return sys.stdout


_OUT = _protocol_stream()
# The download monitor emits from its own thread.
_OUT_LOCK = threading.Lock()


def emit(event: str, **fields: Any) -> None:
    """Write one NDJSON event. Flushed so the reader sees progress live."""
    line = json.dumps({"event": event, **fields}, default=str) + "\n"
    with _OUT_LOCK:
        _OUT.write(line)
        _OUT.flush()


@contextlib.contextmanager
def _quiet_tt_kernel():
    """Keep everything tt_kernel prints away from stdout, which carries the NDJSON.

    Redirected at the fd level: tt_kernel's progress console is bound to
    ``sys.__stdout__``, which ``redirect_stdout`` alone does not reach.
    """
    sys.stdout.flush()
    try:
        saved = os.dup(1)
    except OSError:
        with contextlib.redirect_stdout(sys.stderr):
            yield
        return
    try:
        os.dup2(2, 1)
        with contextlib.redirect_stdout(sys.stderr):
            yield
    finally:
        sys.stdout.flush()
        os.dup2(saved, 1)
        os.close(saved)


# --------------------------------------------------------------------- metadata


def _parse_mesh(mesh_device: str) -> Optional[tuple]:
    """The (rows, cols) a mesh string denotes, via tt_kernel when it is importable.

    The local fallback keeps the pure helpers testable without the artifact installed
    and covers the two shapes bundles actually use: "(4, 1)" and "P150x4".
    """
    try:
        from tt_kernel.container_manifest import parse_mesh_device

        return parse_mesh_device(mesh_device)
    except Exception:
        pass
    grid = re.fullmatch(r"\(\s*(\d+)\s*,\s*(\d+)\s*\)", mesh_device.strip())
    if grid:
        return int(grid.group(1)), int(grid.group(2))
    label = re.fullmatch(r"[a-zA-Z]+\d+x(\d+)", mesh_device.strip())
    return (int(label.group(1)), 1) if label else None


def _chips_for(mesh_device: Optional[str], hardware: Optional[str]) -> int:
    r"""Chip count a profile occupies, agreeing with tt_kernel.

    The ``hardware`` label is asked first, via tt_kernel's own ``hardware_chip_count``:
    it is what ``tt-model serve`` sizes its device pin from, and a count that disagrees
    with it would be rejected outright ("--device-id gave N chip(s) but profile needs M").
    It also knows the per-board chip counts a multiplier cannot express -- "p300" and
    "n300" are two chips each, which the ``x(\d+)`` reading below scores as one.

    The mesh grid and the multiplier remain as fallbacks, so the helper stays correct
    for an unrecognised label and testable without the artifact installed.
    """
    try:
        from tt_kernel.container_manifest import hardware_chip_count

        count = hardware_chip_count(hardware or "")
        if count:
            return count
    except Exception:
        pass
    if mesh_device:
        grid = _parse_mesh(mesh_device)
        if grid and grid[0] and grid[1]:
            return max(1, grid[0] * grid[1])
    match = re.search(r"x(\d+)$", (hardware or "").lower())
    return int(match.group(1)) if match else 1


def _profile_summary(manifest, profile) -> Dict[str, Any]:
    caps = profile.capabilities
    return {
        "name": profile.name,
        "description": profile.description,
        "hardware": profile.hardware,
        "mesh_device": profile.mesh_device,
        "chips_required": _chips_for(profile.mesh_device, profile.hardware),
        "port": profile.port,
        "max_model_len": profile.max_model_len,
        "max_num_seqs": profile.max_num_seqs,
        "tool_parser": getattr(caps, "tool_parser", None) if caps else None,
        "reasoning_parser": getattr(caps, "reasoning_parser", None) if caps else None,
    }


def _thin_profile(manifest) -> Dict[str, Any]:
    """A v6 bundle's one launch config, in ``_profile_summary``'s shape."""
    topology = manifest.mesh.topology if manifest.mesh else None
    resources, caps = manifest.resources, manifest.capabilities
    return {
        "name": THIN_PROFILE,
        "description": None,
        "hardware": topology.lower() if topology else None,
        "mesh_device": None,
        "chips_required": manifest.device_count,  # what run.sh sizes itself by
        "port": None,
        "max_model_len": getattr(resources, "max_model_len", None),
        "max_num_seqs": getattr(resources, "max_num_seqs", None),
        "tool_parser": getattr(caps, "tool_parser", None),
        "reasoning_parser": getattr(caps, "reasoning_parser", None),
    }


def _serving(manifest) -> Tuple[str, List[Dict[str, Any]], str]:
    """``(kind, profiles, default profile)`` of a container package or a v6 bundle."""
    if manifest.is_thin:
        return manifest.deps.kind, [_thin_profile(manifest)], THIN_PROFILE
    spec = manifest.container
    profiles = [
        _profile_summary(manifest, spec.resolve_profile(name))
        for name in spec.profile_names()
    ]
    return spec.kind, profiles, spec.resolved_default()


def _launchable(kind: Optional[str]) -> bool:
    """True for an engine tt-model-manager can serve, in a container or on the host."""
    from tt_kernel.launchers import KINDS
    from tt_kernel.manifest import THIN_KINDS

    return kind in KINDS or kind in THIN_KINDS


def _is_hf_offline() -> bool:
    """True when Hugging Face Hub access is disabled via ``HF_HUB_OFFLINE``."""
    if os.environ.get("HF_HUB_OFFLINE", "").strip().lower() in ("1", "on", "yes", "true"):
        return True
    try:
        import huggingface_hub
    except ImportError:
        return False
    return bool(getattr(getattr(huggingface_hub, "constants", None), "HF_HUB_OFFLINE", False))


def _resolve_task(
    kind: str, repo_id: str, weights_repo: Optional[str]
) -> Tuple[Optional[str], bool]:
    """Return ``(task, lookup_failed)`` for a bundle.

    ``lookup_failed`` distinguishes an offline/unreachable Hub (preserve any stored task)
    from a successful lookup where neither the bundle nor its weights declare a tag.
    """
    if kind in VLLM_KINDS:
        return None, False
    if _is_hf_offline():
        return None, True
    from huggingface_hub import HfApi

    api = HfApi()
    had_error = False
    for repo in (repo_id, weights_repo):
        if not repo:
            continue
        try:
            tag = api.model_info(repo).pipeline_tag
        except Exception:
            had_error = True
            continue
        if tag:
            return tag, False
    return None, had_error


def _task(kind: str, repo_id: str, weights_repo: Optional[str]) -> Optional[str]:
    """The Hub task a non-vLLM bundle serves: its own pipeline_tag, else its weights'.

    A tt-dit-server app has no common API, so the task is what tells an image model
    from a robotics policy. Bundles rarely tag themselves; their weights repos do.
    """
    task, _ = _resolve_task(kind, repo_id, weights_repo)
    return task


def _describe(
    repo_id: str, manifest, *, fallback_paths: Optional[List[str]] = None
) -> Dict[str, Any]:
    """Everything TT Studio needs to build a model_impl and a deploy plan."""
    from tt_kernel import container

    kind, profiles, default_profile = _serving(manifest)
    image = None if manifest.is_thin else container.image_ref(manifest)
    weights_repo = manifest.weights.repo_id if manifest.weights else None
    task, task_failed = _resolve_task(kind, repo_id, weights_repo)
    if task is None and task_failed and fallback_paths:
        task = _stored_tasks(fallback_paths).get(repo_id)
    return {
        "repo_id": repo_id,
        "name": manifest.name,
        "arch": manifest.arch,
        "kind": kind,
        "supported": _launchable(kind),
        "task": task,
        "image": image,
        "image_present": bool(image) and container.image_present(image),
        "weights_repo": weights_repo,
        "default_profile": default_profile,
        "profiles": profiles,
        "tt_metal_version": manifest.tt_metal_version if manifest.is_thin
        else (manifest.container.built or {}).get("tt_metal_version"),
    }


def _load_manifest(repo_id: str, *, allow_fetch: bool):
    """The manifest of an installed bundle, or the Hub's if fetching is allowed."""
    from tt_kernel import container_cli, hub

    manifest = container_cli.load_pulled(repo_id) or _installed_thin(repo_id)
    if manifest is not None:
        return manifest, True
    if not allow_fetch:
        return None, False
    with _quiet_tt_kernel():
        manifest = hub.fetch_manifest(repo_id, None)
    if not (manifest.is_container or manifest.is_thin):
        raise RuntimeError(
            f"{repo_id} is neither a container package nor a v6 bundle; "
            "TT Studio can only deploy those"
        )
    return manifest, False


def _installed_thin(repo_id: str):
    """The manifest of an installed v6 bundle, or None."""
    from tt_kernel import MANIFEST_NAME, localdb
    from tt_kernel.manifest import Manifest

    install = (localdb.get(repo_id) or {}).get("install_dir")
    try:
        manifest = Manifest.from_json((Path(install) / MANIFEST_NAME).read_text())
    except (OSError, TypeError, ValueError):
        return None
    return manifest if manifest.is_thin else None


# ---------------------------------------------------------------------- commands


def _verified_bundles(path: str, arch: Optional[str], query: Optional[str],
                     limit: int) -> List[Dict[str, Any]]:
    """tt-cli's community_catalog.json rows for ``arch``, filtered by repo substring.

    The file lists the bundles verified to deploy; until the Hub has a verification
    process it is the whole community listing, so nothing is discovered by search.
    """
    doc = json.loads(Path(path).read_text())
    if not isinstance(doc, dict) or doc.get("schema_version") != CATALOG_SCHEMA_VERSION:
        raise ValueError(f"{path} has an unsupported schema_version")
    wanted = (query or "").lower()
    rows = [
        row for row in doc.get("bundles") or []
        if row.get("repo")
        and (not arch or row.get("arch") == arch)
        and wanted in row["repo"].lower()
    ]
    return rows[:limit]


def _catalog_entry(repo_id: str) -> Optional[Dict[str, Any]]:
    """A catalog row's deployable detail, read from its manifest alone.

    The manifest is one small JSON file, so a bundle that has never been pulled is
    described here without touching its image or weights. Profiles come back in the
    same shape ``inspect`` returns, so one code path in TT Studio can build a
    model_impl from either — which matters because a bundle may declare several
    profiles with different meshes, and only the manifest lists them all.

    No image probe: that is a docker call per row and the listing does not report it.
    Best-effort — a bundle the Hub will not serve stays on its catalog row rather
    than failing the whole listing.
    """
    from tt_kernel import hub

    try:
        manifest = hub.fetch_manifest(repo_id, None)
        if not (manifest.is_container or manifest.is_thin):
            return None
        kind, profiles, default_profile = _serving(manifest)
    except Exception as e:
        emit("log", level="DEBUG", message=f"could not read manifest for {repo_id}: {e}")
        return None
    default = next((p for p in profiles if p["name"] == default_profile), profiles[0])
    weights_repo = manifest.weights.repo_id if manifest.weights else None
    task, task_failed = _resolve_task(kind, repo_id, weights_repo)
    entry: Dict[str, Any] = {
        "arch": manifest.arch,
        "kind": kind,
        "supported": _launchable(kind),
        "task": task,
        "weights_repo": weights_repo,
        "default_profile": default_profile,
        "profiles": profiles,
        # Kept consistent with `profiles` above rather than left on the catalog row's
        # smallest verified board, which need not be the default profile's.
        "hardware": default["hardware"],
        "chips_required": default["chips_required"],
    }
    if task is None and task_failed:
        entry["_task_unresolved"] = True
    return entry


def _fetch_manifests(repo_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """Each readable bundle's manifest detail, keyed by repo. Unreadable ones are omitted."""
    if not repo_ids:
        return {}
    with ThreadPoolExecutor(max_workers=_MANIFEST_WORKERS) as pool:
        details = pool.map(_catalog_entry, repo_ids)
    return {repo: detail for repo, detail in zip(repo_ids, details) if detail}


def _stored_manifests(path: str) -> Dict[str, Dict[str, Any]]:
    """The manifests an enriched catalog carries, keyed by repo; {} if it is unreadable."""
    try:
        rows = _verified_bundles(path, None, None, sys.maxsize)
    except (OSError, ValueError):
        return {}
    return {row["repo"]: row["manifest"] for row in rows if row.get("manifest")}


def _stored_tasks(paths: List[str]) -> Dict[str, str]:
    """First non-null stored task per repo across ``paths`` in priority order."""
    tasks: Dict[str, str] = {}
    for path in paths:
        for repo, manifest in _stored_manifests(path).items():
            task = manifest.get("task")
            if task and repo not in tasks:
                tasks[repo] = task
    return tasks


def cmd_catalog(args: argparse.Namespace) -> int:
    """The verified community bundles, annotated with what is already installed locally."""
    from tt_kernel import localdb

    try:
        rows = _verified_bundles(args.catalog, args.arch, args.query, args.limit)
    except (OSError, ValueError) as e:
        emit("warning", message=f"could not read the community catalog: {e}")
        rows = []
    installed = {e.get("repo_id"): e for e in localdb.all_entries() if e.get("repo_id")}
    bundles = []
    for row in rows:
        repo_id = row["repo"]
        entry = installed.get(repo_id) or {}
        validated = list(row.get("hardware") or [])
        # Fallback only, for a bundle whose manifest the Hub will not serve: the
        # smallest board it was verified on. None reads as unknown, not one chip.
        hardware = validated[0] if validated else None
        kind = row.get("engine")
        bundles.append(
            {
                "repo_id": repo_id,
                "author": repo_id.split("/")[0],
                "installed": bool(entry),
                "arch": entry.get("arch") or row.get("arch") or args.arch,
                "default_profile": entry.get("profile"),
                "profiles": [],
                "hardware": hardware,
                "validated_hardware": validated,
                "validated_on": row.get("validated_on"),
                "chips_required": _chips_for(None, hardware) if hardware else None,
                "kind": kind,
                "supported": _launchable(kind) if kind else None,
                "weights_repo": None,
                **(row.get("manifest") or {}),
            }
        )
    emit("catalog", arch=args.arch, bundles=bundles)
    return 0


def cmd_enrich(args: argparse.Namespace) -> int:
    """Write the catalog rows to ``--out``, each with its bundle's manifest detail.

    A bundle the Hub cannot serve this time keeps the manifest from ``--out`` or, failing
    that, from a ``--previous`` file.
    """
    rows = _verified_bundles(args.catalog, None, None, sys.maxsize)
    # fetch_manifest writes progress to stdout, which has to stay pure NDJSON, and
    # redirect_stdout is process-wide, so the thread pool must run inside it.
    with _quiet_tt_kernel():
        fetched = _fetch_manifests([row["repo"] for row in rows])
    fallback_paths = [args.out, *(args.previous or [])]
    stored: Dict[str, Dict[str, Any]] = {}
    for path in reversed(fallback_paths):
        stored.update(_stored_manifests(path))
    stored_tasks = _stored_tasks(fallback_paths)
    enriched = []
    for row in rows:
        repo = row["repo"]
        manifest = fetched.get(repo)
        from_stored = manifest is None
        if from_stored:
            manifest = stored.get(repo)
        if manifest:
            manifest = dict(manifest)
            unresolved = manifest.pop("_task_unresolved", False)
            if (unresolved or from_stored) and not manifest.get("task"):
                fallback_task = stored_tasks.get(repo)
                if fallback_task:
                    manifest["task"] = fallback_task
        enriched.append({**row, "manifest": manifest} if manifest else row)
    doc = {"schema_version": CATALOG_SCHEMA_VERSION, "bundles": enriched}
    tmp = f"{args.out}.tmp"
    Path(tmp).write_text(json.dumps(doc, indent=1))
    os.replace(tmp, args.out)
    emit("enriched", total=len(rows), fetched=len(fetched),
         stored=sum(1 for row in enriched if row.get("manifest")))
    return 0


def cmd_inspect(args: argparse.Namespace) -> int:
    manifest, installed = _load_manifest(args.repo_id, allow_fetch=True)
    if manifest is None:
        raise RuntimeError(f"{args.repo_id} is not installed and could not be fetched")
    fallback_paths = [
        p
        for p in (getattr(args, "catalog", None), *(getattr(args, "previous", None) or []))
        if p
    ]
    emit(
        "bundle",
        installed=installed,
        **_describe(args.repo_id, manifest, fallback_paths=fallback_paths),
    )
    return 0


def _resolve_profile(manifest, name: Optional[str], port: Optional[int]):
    """The merged profile, with TT Studio's port applied.

    The port has to be overridden before composition because it moves two things at
    once — docker's ``--publish`` mapping and the engine's own ``--port`` — which is
    what lets a community container use the same 20000+ port block as catalog models.
    """
    profile = manifest.container.resolve_profile(name)
    return profile.model_copy(update={"port": port}) if port is not None else profile


def _resolve_device_ids(raw: Optional[str], chip_count: int, profile_name: str) -> List[int]:
    """Chips to scope the container to: the caller's pin, else the lowest free ones.

    Both paths go through tt_kernel so the host-wide scan that rejects an already-claimed
    chip runs either way, rather than being trusted from TT Studio's own slot bookkeeping.
    """
    from tt_kernel import container, container_cli

    ids = container_cli.parse_device_id(raw, chip_count=chip_count, profile_name=profile_name)
    if ids is None:
        return container.pick_free_devices(chip_count)
    container.ensure_devices_free(ids)
    return ids


def _ensure_installed(repo_id: str, manifest, installed: bool, *, no_weights: bool):
    """Load the image (and weights) if this bundle has never been pulled here."""
    from tt_kernel import container, container_cli, hub

    if installed and container.image_present(container.image_ref(manifest)):
        return manifest
    emit("stage", stage="model_preparation", progress=10,
         message=f"Installing bundle {repo_id}…")
    with _quiet_tt_kernel():
        if installed:
            # The pull downloads the Hub tip, so a record from before a republish would
            # name an image that snapshot no longer carries.
            manifest = hub.fetch_manifest(repo_id, None)
        container_cli.pull_container(repo_id, None, manifest, no_weights=no_weights)
        manifest = container_cli.load_pulled(repo_id) or manifest
    ref = container.image_ref(manifest)
    if not container.image_present(ref):
        raise RuntimeError(f"installing {repo_id} did not load its image {ref}")
    return manifest


class _SubprocessError(RuntimeError):
    """Carries a pre-classified error event from a child runner invocation."""

    def __init__(self, event: Dict[str, Any]):
        super().__init__(event.get("message") or "bundle install failed")
        self.event = event


def _terminate_process(proc: subprocess.Popen, timeout: float = 5.0) -> None:
    """Ensure a child process and its threads are dead before touching its tempdir."""
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def _install_in_subprocess(repo_id: str, manifest, installed: bool, *, no_weights: bool):
    """Run bundle download + docker load in a child process so SIGTERM kills it fast.

    huggingface_hub's ThreadPoolExecutor blocks SystemExit until active transfers
    finish; isolating pull_container in a child lets cancel terminate the OS process
    before _download_progress removes the staging directory.
    """
    from tt_kernel import container, container_cli

    if installed and container.image_present(container.image_ref(manifest)):
        return manifest

    env = os.environ.copy()
    staging = tempfile.gettempdir()
    env["TMPDIR"] = staging
    env["TEMP"] = staging
    env["TMP"] = staging

    argv = [sys.executable, __file__, "pull", repo_id]
    if installed:
        argv.append("--installed")
    if no_weights:
        argv.append("--no-weights")

    manifest_json = manifest.to_json() if not installed and hasattr(manifest, "to_json") else None
    if manifest_json is not None:
        argv.append("--manifest-stdin")

    proc = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE if manifest_json is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=None,
        text=True,
        env=env,
    )
    last_error: Optional[Dict[str, Any]] = None
    try:
        if proc.stdin is not None:
            try:
                proc.stdin.write(manifest_json)
            except BrokenPipeError:
                pass
            finally:
                proc.stdin.close()

        if proc.stdout is not None:
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict) or "event" not in event:
                    continue
                kind = event["event"]
                if kind == "error":
                    last_error = event
                elif kind != "staging":
                    emit(kind, **{k: v for k, v in event.items() if k != "event"})
        rc = proc.wait()
    finally:
        if proc.stdout is not None:
            proc.stdout.close()
        _terminate_process(proc)

    if rc != 0:
        if last_error is not None:
            raise _SubprocessError(last_error)
        raise RuntimeError(f"installing {repo_id} failed with exit code {rc}")

    manifest = container_cli.load_pulled(repo_id) or manifest
    ref = container.image_ref(manifest)
    if not container.image_present(ref):
        raise RuntimeError(f"installing {repo_id} did not load its image {ref}")
    return manifest


def _ensure_weights(repo_id: str, manifest, *, no_weights: bool) -> None:
    """Have tt-model-manager fetch or resume the pinned weights before launch.

    Called for installed bundles too: it resumes a partial cache and is a ~1s no-op
    on a complete one, so the engine never boots on missing shards.
    """
    from tt_kernel import container_cli

    ref = getattr(manifest, "weights", None)
    if ref is None:
        return
    if no_weights:
        emit("log", level="INFO",
             message=f"skipping weights {ref.repo_id}; the container must find them itself")
        return

    emit("stage", stage="model_preparation", progress=20,
         message=f"Fetching weights {ref.repo_id}…")
    with _quiet_tt_kernel():
        container_cli.ensure_weights(manifest, repo_id, no_weights=False)
    emit("log", level="INFO", message=f"weights {ref.repo_id} ready")


# ------------------------------------------------------------ download progress

_POLL_SECONDS = 1.0


def _format_bytes(num: Optional[float]) -> str:
    """Decimal units, matching the sizes the Hub and inference-api report."""
    if not num or num <= 0:
        return "0 B"
    units = ["B", "KB", "MB", "GB", "TB", "PB"]
    idx = 0
    while num >= 1000 and idx < len(units) - 1:
        num /= 1000
        idx += 1
    decimals = 0 if num >= 100 or idx == 0 else 1 if num >= 10 else 2
    return f"{num:.{decimals}f} {units[idx]}"


def _hub_files(repo_id: str, revision: Optional[str], repo_type: str,
               allow_patterns=None, ignore_patterns=None) -> List[tuple]:
    """``(blob name, size)`` for every file ``snapshot_download`` fetches for a pin."""
    from huggingface_hub import HfApi
    from huggingface_hub.utils import filter_repo_objects

    info = HfApi().repo_info(repo_id, revision=revision, repo_type=repo_type,
                             files_metadata=True)
    siblings = filter_repo_objects(
        info.siblings or [], allow_patterns=allow_patterns,
        ignore_patterns=ignore_patterns, key=lambda s: s.rfilename,
    )
    return [(s.lfs.sha256 if s.lfs else s.blob_id, s.size or 0) for s in siblings]


def _cached_bytes(blobs_dir: Path, files: List[tuple]) -> int:
    """Bytes of ``files`` present in an HF cache, counting partial ``.incomplete`` blobs.

    Matched by blob name so other revisions cached for the same repo are not counted.
    """
    total = 0
    for blob, size in files:
        try:
            done = blobs_dir / blob
            if done.is_file():
                total += size
                continue
            total += max((p.stat().st_size for p in blobs_dir.glob(f"{blob}*.incomplete")),
                         default=0)
        except OSError:
            pass
    return total


def _tree_bytes(root: Path) -> int:
    total = 0
    for dirpath, _, names in os.walk(root):
        for name in names:
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                pass
    return total


class _Download:
    """One download's byte counter, with a smoothed speed."""

    def __init__(self, stage: str, repo: str, total: int, measure: Callable[[], int]):
        self.stage = stage
        self.repo = repo
        self.total = total
        self.measure = measure
        self.done = min(measure(), total) if total else measure()
        self.speed: Optional[float] = None
        self._at = time.monotonic()

    def sample(self) -> bool:
        """Re-measure; True when bytes arrived since the last sample."""
        now = time.monotonic()
        done = min(self.measure(), self.total) if self.total else self.measure()
        grew = done > self.done
        if grew:
            rate = (done - self.done) / max(now - self._at, 1e-3)
            self.speed = rate if self.speed is None else 0.2 * rate + 0.8 * self.speed
        self.done = max(self.done, done)
        self._at = now
        return grew

    def fields(self, expects_weights: bool) -> Dict[str, Any]:
        remaining = self.total - self.done
        eta = remaining / self.speed if self.speed and remaining > 0 else None
        speed = f"{_format_bytes(self.speed)}/s" if self.speed else "—"
        if self.stage == "pulling_image":
            message = ("Loading image into Docker…" if self.done >= self.total
                       else "Pulling Docker Image...")
        elif self.done >= self.total:
            message = "Finalizing model weights and cache..."
        else:
            message = (f"Downloading weights: {_format_bytes(self.done)} / "
                       f"{_format_bytes(self.total)} • {speed}")
        return {
            "stage": self.stage,
            "message": message,
            "weights_repo": self.repo,
            "downloaded_bytes": self.done,
            "total_bytes": self.total or None,
            "speed_bps": self.speed,
            "eta_seconds": eta,
            "expects_weights": expects_weights,
        }


class _DownloadMonitor(threading.Thread):
    """Emits ``download`` events for the bundle image and the weights, once a second.

    Measured from bytes on disk, as inference-api does for its own deploys: tt_kernel's
    byte counter only covers the files in flight, so it cannot give an overall total.
    """

    def __init__(self, repo_id: str, manifest, staging: Path):
        super().__init__(name="download-monitor", daemon=True)
        self._repo_id = repo_id
        self._manifest = manifest
        self._staging = staging
        self._done = threading.Event()

    def stop(self) -> None:
        self._done.set()
        self.join(timeout=1)

    def _downloads(self) -> List[_Download]:
        from tt_kernel import container, hub

        # Tracked even when the image is loaded: tt_kernel reloads on a digest mismatch,
        # and a download that never starts is never reported.
        downloads = []
        try:
            if not self._manifest.is_thin:  # a v6 bundle has no image
                files = _hub_files(self._repo_id, None, getattr(hub, "_REPO_TYPE", "model"))
                downloads.append(_Download(
                    "pulling_image", container.image_ref(self._manifest),
                    sum(size for _, size in files), lambda: _tree_bytes(self._staging),
                ))
        except Exception as e:  # noqa: BLE001 - progress is advisory
            emit("log", level="DEBUG", message=f"no image download size: {e}")

        ref = self._manifest.weights
        if ref is not None:
            try:
                files = _hub_files(ref.repo_id, ref.revision,
                                   getattr(ref, "repo_type", None) or "model",
                                   ref.allow_patterns, ref.ignore_patterns)
                blobs = (container.hub_cache()
                         / f"models--{ref.repo_id.replace('/', '--')}" / "blobs")
                downloads.append(_Download(
                    "model_preparation", ref.repo_id, sum(size for _, size in files),
                    lambda: _cached_bytes(blobs, files),
                ))
            except Exception as e:  # noqa: BLE001 - progress is advisory
                emit("log", level="DEBUG", message=f"no weights download size: {e}")
        return downloads

    def run(self) -> None:
        downloads = self._downloads()
        expects_weights = self._manifest.weights is not None
        weights = next((d for d in downloads if d.stage == "model_preparation"), None)
        if weights is not None and weights.total and weights.done >= weights.total:
            # Stage-less: a fact about the deploy, still true if the install already ended.
            emit("download", weights_repo=weights.repo, weights_cached=True)
            downloads.remove(weights)
        active: Optional[_Download] = None
        while not self._done.wait(_POLL_SECONDS):
            for download in downloads:
                if download.sample():
                    active = download
            if active is not None and not self._done.is_set():
                emit("download", **active.fields(expects_weights))


class _Cancelled(BaseException):
    """Raised on SIGTERM/SIGINT so finally blocks unwind and clean up staging."""

    def __init__(self, signum: int):
        super().__init__(f"cancelled by signal {signum}")
        self.signum = signum


class _SignalGuard:
    """Restores prior signal handlers when disarmed or exited."""

    def __init__(self, previous: Dict[int, Any]):
        self._previous = previous
        self._disarmed = False

    def disarm(self) -> None:
        if self._disarmed:
            return
        self._disarmed = True
        for sig, handler in self._previous.items():
            signal.signal(sig, handler)


@contextlib.contextmanager
def _cancel_on_signal():
    """Convert SIGTERM/SIGINT into _Cancelled, ignoring repeat signals during cleanup."""
    cancelling = False
    previous: Dict[int, Any] = {}

    def _handle(signum, _frame):
        nonlocal cancelling
        if cancelling:
            return
        cancelling = True
        raise _Cancelled(signum)

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            previous[sig] = signal.signal(sig, _handle)
        except ValueError:
            # signal.signal only works from the main thread.
            pass
    guard = _SignalGuard(previous)
    try:
        yield guard
    finally:
        guard.disarm()


@contextlib.contextmanager
def _download_progress(repo_id: str, manifest):
    """Report download progress for the block that installs the bundle.

    tt_kernel stages the bundle in an anonymous temp dir; pointing ``tempfile`` at one
    we own for the duration is what lets its size be measured.
    """
    staging = Path(tempfile.mkdtemp(prefix="tt-studio-bundle-"))
    emit("staging", path=str(staging))
    previous = tempfile.tempdir
    tempfile.tempdir = str(staging)
    monitor = _DownloadMonitor(repo_id, manifest, staging)
    monitor.start()

    def release_staging() -> None:
        nonlocal previous
        if tempfile.tempdir == str(staging):
            tempfile.tempdir = previous
        shutil.rmtree(staging, ignore_errors=True)

    try:
        yield release_staging
    finally:
        monitor.stop()
        release_staging()


def _ensure_hf_modules_dir() -> None:
    """Create ``$HF_HOME/modules`` as the host user before the container starts.

    transformers writes remote code there for ``trust_remote_code`` models. The
    container runs as the host uid without its supplementary groups, so under a
    group-writable HF_HOME (e.g. a shared ``root:docker`` cache) it cannot create it.
    """
    from tt_kernel import container

    try:
        (container.hf_home() / "modules").mkdir(parents=True, exist_ok=True)
    except OSError as e:
        emit("warning", message=f"could not create {container.hf_home() / 'modules'}: {e}")


def _on_studio_network(run_argv: list) -> list:
    """``run_argv`` with the container attached to TT Studio's bridge at creation.

    tt_kernel composes no ``--network``, so the container would land on the default
    bridge, where the backend never resolves an internal URL for it.
    """
    return [*run_argv[:2], "--network", STUDIO_NETWORK, *run_argv[2:]]


def cmd_serve(args: argparse.Namespace) -> int:
    from tt_kernel import container, launchers

    emit("stage", stage="initialization", progress=2, message="Resolving bundle…")
    manifest, installed = _load_manifest(args.repo_id, allow_fetch=True)
    if manifest is None:
        raise RuntimeError(f"{args.repo_id} could not be resolved")
    if manifest.is_thin:
        return _serve_thin(args, manifest, installed)

    spec = manifest.container
    _require_launchable(spec.kind)
    _require_ready_host(docker=True)

    profile = _resolve_profile(manifest, args.profile, args.port)
    chip_count = _chips_for(profile.mesh_device, profile.hardware)
    # Ahead of the install, which can pull an image and hundreds of GB of weights: a
    # bad pin or a full board should be reported now rather than after the download.
    _resolve_device_ids(args.device_id, chip_count, profile.name)

    with _cancel_on_signal() as cancel_guard:
        with _download_progress(args.repo_id, manifest) as release_staging:
            manifest = _install_in_subprocess(
                args.repo_id, manifest, installed, no_weights=args.no_weights
            )
            release_staging()
            cancel_guard.disarm()
            _ensure_weights(args.repo_id, manifest, no_weights=args.no_weights)
    profile = _resolve_profile(manifest, args.profile, args.port)
    chip_count = _chips_for(profile.mesh_device, profile.hardware)
    launcher = launchers.launcher_for(spec.kind)
    argv = launcher.serve_argv(manifest, profile)
    env = launcher.serve_env(manifest, profile)
    # Re-resolved rather than reusing the pre-check: nothing is reserved, and the
    # install above can run for hours, so a chip picked back then may now be taken.
    device_ids = _resolve_device_ids(args.device_id, chip_count, profile.name)
    run_argv = _on_studio_network(container.compose_run(
        manifest, profile, argv, env, detach=True, device_ids=device_ids
    ))
    name = container.container_name(manifest, profile)
    port = profile.port or 8000

    if container.is_running(name):
        raise RuntimeError(f"{name} is already running; stop it before redeploying")
    if container.container_exists(name):
        # `docker run` creates the container before binding ports, so a previous
        # failed start can leave one holding the name. Clearing it keeps retry viable.
        container.remove(name, force=True)
    container.ensure_mount_sources(manifest)
    _ensure_hf_modules_dir()

    emit("stage", stage="container_setup", progress=60,
         message=f"Starting {name} on port {port}…")
    try:
        container.run_checked(run_argv)
    except container.ContainerError:
        if container.container_exists(name):
            container.remove(name, force=True)
        raise

    container_id = container.run_or_empty(
        ["docker", "inspect", "--format", "{{.Id}}", name]
    ).strip()
    emit(
        "started",
        container_name=name,
        container_id=container_id,
        port=port,
        image=container.image_ref(manifest),
        profile=profile.name,
        device_ids=device_ids,
    )

    if args.wait_ready:
        emit("stage", stage="container_started", progress=80,
             message="Waiting for the server to report ready…")
        # The container's own log is the only account of a startup failure.
        outcome = container.wait_ready(
            name, launcher.ready_probe(manifest),
            timeout_s=args.ready_timeout,
            on_line=lambda line: emit("log", level="INFO", message=str(line).rstrip()),
        )
        if not outcome.ready:
            reason = (
                f"{name} exited during startup"
                if outcome.exited
                else f"{name} did not report ready within {args.ready_timeout}s"
            )
            tail = "\n".join(str(line).rstrip() for line in outcome.tail[-_READY_TAIL_LINES:])
            raise RuntimeError(f"{reason}. Last output:\n{tail}" if tail else reason)

    emit(
        "result",
        status="success",
        container_name=name,
        container_id=container_id,
        port=port,
        profile=profile.name,
        device_ids=device_ids,
    )
    return 0


def _require_launchable(kind: str) -> None:
    if not _launchable(kind):
        raise RuntimeError(
            f"bundle engine {kind!r} has no launcher in this tt-model-manager build"
        )


def _require_ready_host(*, docker: bool) -> None:
    """Refuse a host missing what the serve needs; a v6 bundle needs no docker."""
    from tt_kernel import container

    reqs = container.preflight(need_devices=True, rootless=None if docker else False)
    failures = [r for r in reqs if not r.ok and (docker or r.name != "docker")]
    if failures:
        raise RuntimeError(
            "host is not ready: "
            + "; ".join(f"{r.name} ({r.detail})" for r in failures)
        )


# ------------------------------------------------------------------ v6 bundles

_TT_MODEL = str(Path(sys.executable).with_name("tt-model"))
_THIN_START_TIMEOUT_SECONDS = 30
# Past the host's own grace for the engine to close its mesh before a SIGKILL.
_THIN_STOP_TIMEOUT_SECONDS = bare_metal.STOP_GRACE_SECONDS + 30


def _thin_name(manifest) -> str:
    """Named like tt-model-manager's containers, so both read the same in TT Studio."""
    return f"tt-model-{manifest.name}-{THIN_PROFILE}"


def _tt_model(*argv: str) -> str:
    """Run tt-model-manager's CLI, streaming its output to the deploy log; returns it."""
    process = subprocess.Popen(
        [_TT_MODEL, *argv], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True,
    )
    lines = []
    for line in process.stdout:
        sys.stderr.write(line)
        lines.append(line)
    if process.wait():
        raise RuntimeError(
            f"tt-model {' '.join(argv)} exited with code {process.returncode}; "
            "its output is in the deployment log"
        )
    return "".join(lines)


def _thin_server_pid(repo_id: str) -> Optional[int]:
    """The server tt-model records for an installed v6 bundle, if it is running."""
    from tt_kernel import localdb
    from tt_kernel.cli import SERVE_PID_FILE

    install = (localdb.get(repo_id) or {}).get("install_dir")
    try:
        pid = int((Path(install) / SERVE_PID_FILE).read_text().strip())
        argv = Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace")
    except (OSError, TypeError, ValueError):
        return None
    return pid if install in argv else None


def _checked_repo_id(repo_id: str) -> str:
    """``repo_id``, once it fully matches _REPO_ID; it then holds no character shlex
    would quote, nor a leading "-" that a command would read as an option."""
    if not _REPO_ID.fullmatch(repo_id):
        raise ValueError(f"invalid repo id: {repo_id!r}")
    return repo_id


def _free_loopback_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _serve_thin(args: argparse.Namespace, manifest, installed: bool) -> int:
    """Install a v6 bundle and start it on the host, behind TT Studio's service port."""
    from tt_kernel import container

    _require_launchable(manifest.deps.kind)
    _require_ready_host(docker=False)
    # run.sh loads weights from $HF_HOME when set, else from its own install; this is
    # the cache they are prefetched into and v5.1 containers share.
    os.environ["HF_HOME"] = str(container.hf_home())
    chip_count = _thin_profile(manifest)["chips_required"]
    _resolve_device_ids(args.device_id, chip_count, THIN_PROFILE)
    if _thin_server_pid(args.repo_id):
        raise RuntimeError(f"{args.repo_id} is already running; stop it before redeploying")

    # Checked again where it reaches a command line; a valid id holds no character
    # shlex would quote, so quoting it changes nothing.
    repo_id = shlex.quote(_checked_repo_id(args.repo_id))
    with _download_progress(args.repo_id, manifest):
        if not installed:
            emit("stage", stage="model_preparation", progress=10,
                 message=f"Installing bundle {args.repo_id}…")
            _tt_model("pull", repo_id)
        _ensure_weights(args.repo_id, manifest, no_weights=args.no_weights)

    device_ids = _resolve_device_ids(args.device_id, chip_count, THIN_PROFILE)
    name = _thin_name(manifest)
    port = args.port or container.pick_free_port(20000)
    engine_port = _free_loopback_port()
    server_id = secrets.token_hex(32)
    emit("stage", stage="container_setup", progress=60,
         message=f"Starting {name} on port {port}…")
    # The host runs tt-model serve for the bundle itself and checks all it is told. None
    # of these values holds a character shlex would quote, so quoting changes nothing.
    host = subprocess.Popen(
        [
            sys.executable, bare_metal.__file__, "--id", server_id,
            "--repo-id", repo_id, "--name", shlex.quote(name),
            "--port", shlex.quote(str(port)), "--engine-port", str(engine_port),
            "--devices", shlex.quote(",".join(str(d) for d in device_ids)),
            "--job-id", shlex.quote(args.job_id) if args.job_id else "", "--await-commit",
        ],
        # The host's engine starts on our word (below), so a deploy cancelled while
        # the host is coming up, which kills this process, leaves neither behind.
        stdin=subprocess.PIPE, stdout=sys.stderr, stderr=subprocess.STDOUT,
        env={**os.environ, "TT_VISIBLE_DEVICES": ",".join(str(d) for d in device_ids)},
        start_new_session=True,  # outlives inference-api, as a container does
    )
    deadline = time.monotonic() + _THIN_START_TIMEOUT_SECONDS
    try:
        while not any(s["id"] == server_id for s in bare_metal.running_servers()):
            if host.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError(f"{name} did not start; its output is in the deployment log")
            time.sleep(0.2)
        try:
            host.stdin.write(bare_metal.COMMIT)
            host.stdin.flush()
        except OSError:  # the host was stopped between listing itself and this
            raise RuntimeError(
                f"{name} stopped before it could start; its output is in the deployment log"
            )
    finally:
        with contextlib.suppress(OSError):
            host.stdin.close()  # uncommitted, this is the host's cue to stand down
    started = dict(container_name=name, container_id=server_id, port=port,
                   profile=THIN_PROFILE, device_ids=device_ids)
    emit("started", image=None, bare_metal=True, **started)
    emit("result", status="success", **started)
    return 0


def _stop_thin(repo_id: str, manifest) -> int:
    """SIGTERM each server's host, which stops its engine as a container's exit would.

    The host gives the engine tt-model's own grace to close its mesh before a SIGKILL,
    so a host gone within it shut down cleanly. A server started outside TT Studio has
    no host and is left to tt-model.
    """
    servers = [s for s in bare_metal.running_servers() if s.get("repo_id") == repo_id]
    was_running = bool(servers) or _thin_server_pid(repo_id) is not None
    if was_running and not servers:
        _tt_model("stop", repo_id)
    for server in servers:
        with contextlib.suppress(OSError):
            os.kill(server["pid"], signal.SIGTERM)
    started, ids = time.monotonic(), {s["id"] for s in servers}
    while ids and time.monotonic() - started < _THIN_STOP_TIMEOUT_SECONDS:
        time.sleep(0.5)
        ids &= {s["id"] for s in bare_metal.running_servers()}
    if ids:
        raise RuntimeError(f"{repo_id} did not stop within {_THIN_STOP_TIMEOUT_SECONDS}s")
    emit(
        "result",
        status="success",
        container_name=_thin_name(manifest),
        was_running=was_running,
        clean_shutdown=time.monotonic() - started < bare_metal.STOP_GRACE_SECONDS,
        mesh_reset=False,
    )
    return 0


def cmd_pull(args: argparse.Namespace) -> int:
    """Pull and load one bundle image in a dedicated subprocess so cancel can kill it."""
    if args.manifest_stdin:
        from tt_kernel.manifest import Manifest

        manifest = Manifest.from_json(sys.stdin.read())
        installed = args.installed
    else:
        manifest, installed = _load_manifest(args.repo_id, allow_fetch=True)
        installed = installed or args.installed
    if manifest is None:
        raise RuntimeError(f"{args.repo_id} could not be resolved")
    _ensure_installed(args.repo_id, manifest, installed, no_weights=args.no_weights)
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    """Stop through tt_kernel so the mesh is closed (and reset) correctly.

    A plain ``docker stop`` that escalates to SIGKILL leaves the eth cores dirty and
    the next boot on those chips fails. tt_kernel's stop detects that and resets the
    mesh from the model's own image, so this must not be replaced by a docker call.
    """
    from tt_kernel import container

    manifest, _ = _load_manifest(args.repo_id, allow_fetch=False)
    if manifest is None:
        raise RuntimeError(f"{args.repo_id} is not installed on this host")
    if manifest.is_thin:
        return _stop_thin(args.repo_id, manifest)
    profile = manifest.container.resolve_profile(args.profile)
    name = container.container_name(manifest, profile)
    was_running = container.is_running(name)
    with _quiet_tt_kernel():
        clean = container.stop(name, image=container.image_ref(manifest))
    emit(
        "result",
        status="success",
        container_name=name,
        was_running=was_running,
        clean_shutdown=clean,
        # stop() resets the mesh itself when docker had to SIGKILL; surfacing it lets
        # the UI explain why the board was reset.
        mesh_reset=not clean,
    )
    return 0


# ------------------------------------------------------------------------- entry


def _matching(pattern: re.Pattern, what: str) -> Callable[[str], str]:
    """An argparse type accepting only values that fully match ``pattern``."""
    def check(value: str) -> str:
        if not pattern.fullmatch(value):
            raise argparse.ArgumentTypeError(f"invalid {what}: {value!r}")
        return value
    return check


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tt_model_runner", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    catalog = sub.add_parser("catalog")
    catalog.add_argument("--catalog", required=True)
    catalog.add_argument("--arch")
    catalog.add_argument("--query")
    catalog.add_argument("--limit", type=int, default=100)
    catalog.set_defaults(func=cmd_catalog)

    enrich = sub.add_parser("enrich")
    enrich.add_argument("--catalog", required=True)
    enrich.add_argument("--out", required=True)
    enrich.add_argument("--previous", action="append")
    enrich.set_defaults(func=cmd_enrich)

    inspect = sub.add_parser("inspect")
    inspect.add_argument("repo_id", type=_matching(_REPO_ID, "repo id"))
    inspect.add_argument("--catalog")
    inspect.add_argument("--previous", action="append")
    inspect.set_defaults(func=cmd_inspect)

    pull = sub.add_parser("pull")
    pull.add_argument("repo_id", type=_matching(_REPO_ID, "repo id"))
    pull.add_argument("--installed", action="store_true")
    pull.add_argument("--no-weights", action="store_true")
    pull.add_argument("--manifest-stdin", action="store_true")
    pull.set_defaults(func=cmd_pull)

    serve = sub.add_parser("serve")
    serve.add_argument("repo_id", type=_matching(_REPO_ID, "repo id"))
    serve.add_argument("--profile", type=_matching(_NAME, "profile name"))
    serve.add_argument("--port", type=int)
    # Comma-separated chip indices, as tt-model's own --device-id takes them. Omitted
    # means "pick the lowest free chips", which is tt_kernel's default behaviour.
    serve.add_argument("--device-id", dest="device_id")
    # The deploy job this serve belongs to: recorded on a v6 bundle's host so that
    # cancelling the job can find the server it started.
    serve.add_argument("--job-id", dest="job_id", type=_matching(_NAME, "job id"))
    serve.add_argument("--no-weights", action="store_true")
    serve.add_argument("--wait-ready", action="store_true")
    serve.add_argument("--ready-timeout", type=int, default=1800)
    serve.set_defaults(func=cmd_serve)

    stop = sub.add_parser("stop")
    stop.add_argument("repo_id", type=_matching(_REPO_ID, "repo id"))
    stop.add_argument("--profile", type=_matching(_NAME, "profile name"))
    stop.set_defaults(func=cmd_stop)
    return parser


_HUB_ERROR_MODULES = ("huggingface_hub", "httpx", "httpcore", "requests", "urllib3")


def _is_hub_error(exc: BaseException) -> bool:
    """Did this failure come from talking to the Hub?

    ``classify_hub_error`` labels anything it is given a Hub failure, which would
    replace a docker or device error's own message with a generic one.
    """
    seen = 0
    while exc is not None and seen < 10:
        if type(exc).__module__.split(".")[0] in _HUB_ERROR_MODULES:
            return True
        exc = exc.__cause__ or exc.__context__
        seen += 1
    return False


def main(raw_args: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(raw_args)
    try:
        return args.func(args)
    except _Cancelled as exc:
        return 128 + exc.signum
    except _SubprocessError as exc:
        event = exc.event
        emit(
            "error",
            message=event.get("message") or str(exc),
            detail=event.get("detail"),
            evidence=event.get("evidence"),
            actions=event.get("actions") or [],
            kind=event.get("kind") or "RuntimeError",
        )
        return 1
    except Exception as exc:  # noqa: BLE001 - the boundary: every failure is one event
        # tt_kernel classifies Hub failures (404/gated/offline) into
        # {cause, detail, evidence, actions} — a message the UI can act on rather
        # than a stack trace. Non-Hub failures keep their own message.
        details: Dict[str, Any] = {}
        repo_id = getattr(args, "repo_id", None)
        if repo_id and _is_hub_error(exc):
            try:
                from tt_kernel import hub

                details = hub.classify_hub_error(exc, repo_id) or {}
            except Exception:
                details = {}
        emit(
            "error",
            message=details.get("cause") or str(exc) or exc.__class__.__name__,
            detail=details.get("detail"),
            evidence=details.get("evidence"),
            actions=details.get("actions") or [],
            kind=exc.__class__.__name__,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
