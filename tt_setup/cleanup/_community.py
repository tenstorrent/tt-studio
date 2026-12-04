# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Community bundles (tt-model-manager) as --purge-model targets.

A community bundle is not a catalog model: it is named by its Hugging Face repo id
(`author/bundle`), came from the community catalog, and tt-model-manager owns its
install. A v5.1 container bundle is an image plus containers, a pulled manifest and
host caches; a v6 bundle runs on the host (inference-api/bare_metal.py) from an
install folder. Either way its weights are ordinary Hugging Face cache entries.

This module only discovers what is installed (read-only) and drives the two things
that must go through the owner of that state: stopping a running bundle so its mesh
is closed properly, and `tt-model rm`, which knows the layout of its own cache.
Weights and images are left to the shared --purge-model machinery so they are
reference-counted against catalog models and other bundles.
"""

import json
import os
import subprocess

from tt_setup.constants import INFERENCE_API_DIR
from tt_setup.cleanup._resource_ops import _bare_metal_module, _host_bundle_servers, _path_size

MANIFEST_NAME = "tt_kernel_manifest.json"
# `tt-model serve` records its server's pid here, inside the install folder.
SERVE_PID_FILE = ".serve.pid"
# tt-model's own stop grace (120 s) plus its mesh reset (180 s) and margin, so a
# stop that is working is never cut short; mirrors inference-api's stop timeout.
STOP_TIMEOUT_SECONDS = 120 + 180 + 60
RM_TIMEOUT_SECONDS = 900


def _data_dir():
    """tt-model's data dir, mirroring tt_kernel.localdb: $XDG_CACHE_HOME (or
    ~/.cache) / tt-model, or the pre-rename tt-kernel dir while only that exists."""
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    current, legacy = os.path.join(base, "tt-model"), os.path.join(base, "tt-kernel")
    return legacy if not os.path.exists(current) and os.path.exists(legacy) else current


def _read_json(path):
    try:
        with open(path) as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _installed_index():
    """{repo_id: record} from tt-model's installed.json; {} when absent/corrupt."""
    data = _read_json(os.path.join(_data_dir(), "installed.json")) or {}
    return {repo: rec for repo, rec in data.items() if isinstance(rec, dict)}


def community_catalog_repos():
    """Repo ids in the community catalog (the enriched copy when the host has built
    one, else the committed one). [] when neither can be read."""
    from tt_setup.constants import TT_STUDIO_ROOT
    shared = os.path.join(TT_STUDIO_ROOT, "app", "backend", "shared_config")
    for name in ("community_catalog_enriched.json", "community_catalog_bundled.json"):
        rows = (_read_json(os.path.join(shared, name)) or {}).get("bundles")
        if isinstance(rows, list):
            return [r["repo"] for r in rows if isinstance(r, dict) and r.get("repo")]
    return []


def _manifest_path(repo_id, record):
    """Where the manifest of an installed bundle lives, or None."""
    candidates = []
    if record.get("manifest"):
        candidates.append(record["manifest"])
    install = record.get("install_dir") or record.get("bundle_path")
    if install:
        candidates.append(os.path.join(install, MANIFEST_NAME))
    home_cache = os.path.join(os.path.expanduser("~"), ".cache")
    for root in (os.path.join(home_cache, "tt-model"), os.path.join(home_cache, "tt-kernel")):
        candidates.append(os.path.join(root, "pulled", repo_id.replace("/", "__"), MANIFEST_NAME))
    return next((p for p in candidates if os.path.isfile(p)), None)


def _weight_repos(manifest, record):
    """Hugging Face repos a bundle's runtime loads: its weights, then any auxiliary
    ones (a drafter, an adapter) — all pointers into the shared HF cache."""
    refs = [manifest.get("weights")] + list(manifest.get("auxiliary_weights") or [])
    repos = []
    for ref in refs:
        repo = (ref if isinstance(ref, str)
                else (ref or {}).get("repo_id") or (ref or {}).get("repo"))
        if isinstance(repo, str) and "/" in repo and repo not in repos:
            repos.append(repo)
    if not repos and isinstance(record.get("weights"), str) and "/" in record["weights"]:
        repos.append(record["weights"])
    return repos


def _standalone_server_pid(install):
    """pid of a server started by `tt-model serve` itself (no TT Studio host record)
    from an install folder, when it is still alive; None otherwise."""
    try:
        with open(os.path.join(install, SERVE_PID_FILE)) as handle:
            pid = int(handle.read().strip())
        return pid if any(install in arg for arg in _bare_metal_module()._argv(pid)) else None
    except Exception:
        return None


def installed_community_bundles(hf_home, hf_dirs_for_repo, live_containers,
                                deployments_for, catalog_repo_ids):
    """Entries (same shape as `_installed_models`, plus a "community" block) for
    every bundle tt-model-manager has installed on this host.

    `hf_dirs_for_repo(hf_home, repo)` finds a repo's cache dirs; `live_containers`
    is the running container names (None when docker can't be queried);
    `deployments_for(repo)` the deployment records; `catalog_repo_ids` the HF repos
    catalog models use, so a weights repo shared with one is not offered for removal
    as an auxiliary of this bundle alone.
    """
    index = _installed_index()
    hosts = _host_bundle_servers()
    entries = []
    for repo_id in sorted(index):
        record = index[repo_id]
        manifest = _read_json(_manifest_path(repo_id, record) or "") or {}
        weights = _weight_repos(manifest, record)
        install = record.get("install_dir") or record.get("bundle_path")
        deployments = deployments_for(repo_id)
        prefix = f"tt-model-{manifest.get('name')}-" if manifest.get("name") else None
        containers = [n for n in (live_containers or ()) if prefix and n.startswith(prefix)]
        servers = [s for s in hosts if str(s.get("repo_id")).casefold() == repo_id.casefold()]
        running = [{"container_name": name} for name in containers]
        running += [{"container_name": s.get("name") or s.get("id"), "host": True} for s in servers]
        standalone = None if servers or not install else _standalone_server_pid(install)
        if standalone:
            running.append({"container_name": f"tt-model serve (pid {standalone})", "host": True})
        entries.append({
            "name": repo_id,
            "weight_dirs": [],
            "hf_cache_dirs": [],
            "hf_model_id": weights[0] if weights else None,
            "env_file": None,
            "volumes": [],
            "deployments": deployments,
            "running": running,
            "image": None if install else record.get("image"),
            "orphan": False,
            "community": {
                "kind": "bundle" if install else "container",
                "install_dir": install if install and os.path.isdir(install) else None,
                "weights": weights,
                "containers": containers,
                "servers": servers,
                "standalone_pid": standalone,
            },
        })
    # Weights are pointers into a cache shared with everything else on the host. A
    # bundle's own repo is handled with the usual kept-by-another-model check; an
    # auxiliary repo another bundle or a catalog model also uses is left out here.
    primary = {e["hf_model_id"].casefold() for e in entries if e["hf_model_id"]}
    claimed = {r.casefold() for r in catalog_repo_ids if r}
    for entry in entries:
        aux = [r for r in entry["community"]["weights"][1:]
               if r.casefold() not in claimed and r.casefold() not in primary
               and not any(o is not entry and r in o["community"]["weights"] for o in entries)]
        repos = ([entry["hf_model_id"]] if entry["hf_model_id"] else []) + aux
        entry["hf_cache_dirs"] = [d for r in repos for d in hf_dirs_for_repo(hf_home, r)]
    return entries


def community_install_size(entry):
    """Bytes of the bundle's own install folder (a v6 bundle; a container bundle's
    state lives in image and caches that only tt-model can size)."""
    install = entry["community"]["install_dir"]
    return _path_size(install) if install else 0


def _artifact_python():
    from tt_setup.model_manager import model_manager_python
    python = model_manager_python()
    return python if os.path.exists(python) else None


def tt_model_cli():
    """The `tt-model` executable of the tt-model-manager artifact, or None."""
    python = _artifact_python()
    cli = os.path.join(os.path.dirname(python), "tt-model") if python else None
    return cli if cli and os.path.exists(cli) else None


def stop_via_runner(repo_id):
    """Stop a bundle the way TT Studio itself does (inference-api's tt_model_runner
    `stop`), which closes the mesh cleanly and resets the chips when docker had to
    SIGKILL. True when it reported success; False when it couldn't run or failed."""
    python = _artifact_python()
    if not python:
        return False
    try:
        done = subprocess.run(
            [python, os.path.join(INFERENCE_API_DIR, "tt_model_runner.py"), "stop", repo_id],
            capture_output=True, text=True, timeout=STOP_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    last = None
    for line in done.stdout.splitlines():
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            last = parsed
    return done.returncode == 0 and bool(last) and last.get("event") != "error"


def remove_install(repo_id, hf_home):
    """`tt-model rm <repo_id>`: the bundle's containers, image (kept while another
    pulled package uses it), pulled manifest, host caches and index entry — or a v6
    bundle's install folder. Weights are not touched (the caller reference-counts
    those). Returns (ok, detail)."""
    cli = tt_model_cli()
    if not cli:
        return False, "tt-model-manager is not installed (start TT Studio once to install it)"
    env = dict(os.environ)
    if hf_home:
        env["HF_HOME"] = hf_home
    try:
        done = subprocess.run([cli, "--no-color", "rm", repo_id], capture_output=True,
                              text=True, timeout=RM_TIMEOUT_SECONDS, env=env)
    except (OSError, subprocess.SubprocessError) as e:
        return False, str(e)
    if done.returncode == 0:
        return True, ""
    lines = [ln.strip() for ln in (done.stderr or done.stdout).splitlines() if ln.strip()]
    return False, lines[-1] if lines else f"tt-model rm exited with code {done.returncode}"
