# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""``python run.py plugin …``: install, enable, disable and remove plugins.

Plugins live in ``<TT_STUDIO_ROOT>/plugins/<id>/``. That directory is mounted
read-only into the backend and docker-control, so ``plugins.lock.json``, the
record of what the admin enabled and agreed to, is only ever written here, on the
host. See dev-docs/plugin-system-design.md.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from tt_setup.console import confirm, console
from tt_setup.constants import LAUNCH_CMD, TT_STUDIO_ROOT

PLUGINS_DIR = Path(TT_STUDIO_ROOT) / "plugins"
LOCK_PATH = PLUGINS_DIR / "plugins.lock.json"
MANIFEST_NAME = "plugin.toml"
_MANIFEST_MODULE = Path(TT_STUDIO_ROOT) / "app" / "backend" / "plugins" / "manifest.py"


def ensure_plugins_dir() -> None:
    """Create the plugins dir before compose bind-mounts it (else Docker makes it root-owned)."""
    PLUGINS_DIR.mkdir(parents=True, exist_ok=True)


def _manifest_module():
    """The backend's own manifest parser, so host and backend validate identically."""
    spec = importlib.util.spec_from_file_location(
        "_tt_plugin_manifest", _MANIFEST_MODULE
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = (
        module  # dataclasses resolve annotations through sys.modules
    )
    spec.loader.exec_module(module)
    return module


def _valid_id(plugin_id) -> bool:
    """A plugin id as the manifest allows it. Every path, container and volume name is built from it, so check it
    before using it for anything (an id read from an untrusted plugin.toml or typed on the command line)."""
    return isinstance(plugin_id, str) and bool(
        _manifest_module().PLUGIN_ID_RE.match(plugin_id)
    )


def _check_id(plugin_id) -> bool:
    if _valid_id(plugin_id):
        return True
    console.print(
        f"[error]⛔ {plugin_id!r} isn't a plugin id (lowercase letters, digits and dashes).[/error]"
    )
    return False


_COPY_IGNORE = (".git", "node_modules", "__pycache__")


def _symlinks(root: Path) -> list:
    """Symbolic links in a plugin source tree (ignoring what's never copied). A link would be copied as the file it
    points to, so a plugin could ship, say, a host key as one of its assets."""
    found = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if d not in _COPY_IGNORE]
        for name in dirnames + filenames:
            if (Path(dirpath) / name).is_symlink():
                found.append(str((Path(dirpath) / name).relative_to(root)))
    return sorted(found)


def _settings_path() -> Path:
    """The backend's plugin settings file (secrets included) on the host side of the persistent volume."""
    from tt_setup.env_config import get_env_var

    base = get_env_var("HOST_PERSISTENT_STORAGE_VOLUME") or os.path.join(
        TT_STUDIO_ROOT, "tt_studio_persistent_volume"
    )
    return Path(base) / "backend_volume" / "plugin_settings.json"


def _forget_settings(plugin_id: str) -> None:
    """Drop a removed plugin's saved settings, secrets included, so a different plugin installed later under the
    same id doesn't inherit them. The file belongs to the backend (root, 0600), so when the host can't read or
    write it, a throwaway container does, keeping it 0600."""
    path = _settings_path()
    if not path.exists():
        return
    mount = ["docker", "run", "--rm", "-i", "-v", f"{path.parent}:/t", "alpine"]
    try:
        raw = path.read_text()
        direct = True
    except PermissionError:
        direct = False
        raw = subprocess.run(
            mount + ["cat", f"/t/{path.name}"],
            check=False,
            capture_output=True,
            text=True,
        ).stdout
    try:
        data = json.loads(raw or "{}")
    except ValueError:
        return
    if not isinstance(data, dict) or plugin_id not in data:
        return
    del data[plugin_id]
    payload = json.dumps(data, indent=2, sort_keys=True)
    if direct:
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".plugin_settings.")
        with os.fdopen(fd, "w") as f:
            f.write(payload)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    else:
        result = subprocess.run(
            mount
            + [
                "sh",
                "-c",
                f"umask 077 && cat > /t/.plugin_settings.tmp && mv /t/.plugin_settings.tmp /t/{path.name}",
            ],
            input=payload,
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            console.print(
                f"[warning]⚠️  Couldn't clear {plugin_id}'s saved settings in {path}.[/warning]"
            )
            return
    console.print(f"[muted]Cleared {plugin_id}'s saved settings.[/muted]")


def _parse(plugin_dir: Path):
    m = _manifest_module()
    try:
        return m.parse_manifest(plugin_dir)
    except m.ManifestError as e:
        console.print(
            f"[error]⛔ {plugin_dir.name}: invalid {MANIFEST_NAME}: {e}[/error]"
        )
        return None


def _sha256(plugin_dir: Path) -> str:
    return hashlib.sha256((plugin_dir / MANIFEST_NAME).read_bytes()).hexdigest()


def _read_lock() -> dict:
    try:
        data = json.loads(LOCK_PATH.read_text())
    except FileNotFoundError:
        return {"schema_version": 1, "plugins": {}}
    data.setdefault("plugins", {})
    return data


def _write_lock(data: dict) -> None:
    ensure_plugins_dir()
    fd, tmp = tempfile.mkstemp(dir=PLUGINS_DIR, prefix=".plugins.lock.")
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2, sort_keys=True)
        f.write("\n")
    # mkstemp creates 0600. The backend container reads this file through a read-only
    # mount, possibly as a different uid (e.g. Docker with userns-remap), so it must be
    # world-readable. It holds plugin ids, manifest hashes and timestamps, no secrets.
    os.chmod(tmp, 0o644)
    os.replace(tmp, LOCK_PATH)


def _installed() -> list:
    if not PLUGINS_DIR.is_dir():
        return []
    return sorted(p for p in PLUGINS_DIR.iterdir() if (p / MANIFEST_NAME).is_file())


def _backend_containers() -> list:
    try:
        out = subprocess.run(
            [
                "docker",
                "ps",
                "--filter",
                "name=tt_studio_backend_api",
                "--format",
                "{{.Names}}",
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return []
    return [n for n in out.split() if n]


def _restart_backend() -> None:
    """Plugin apps, routes and services are loaded at backend start."""
    names = _backend_containers()
    if not names:
        console.print(
            "[muted]TT-Studio isn't running; the change applies on the next start.[/muted]"
        )
        return
    for name in names:
        console.print(f"[info]🔄 Restarting {name} to apply the change…[/info]")
        subprocess.run(["docker", "restart", name], check=False, capture_output=True)
    console.print(
        "[success]✅ Backend restarted. Reload TT-Studio in your browser.[/success]"
    )


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def _resolve_source(source: str) -> Path | None:
    for candidate in (Path(source), Path(TT_STUDIO_ROOT) / source):
        if (candidate / MANIFEST_NAME).is_file():
            return candidate.resolve()
    return None


def add(source: str, force: bool = False) -> int:
    """Install from a local directory or a git URL (``url[#branch-or-tag]``)."""
    ensure_plugins_dir()
    with tempfile.TemporaryDirectory(prefix="tt-plugin-") as tmp:
        src = _resolve_source(source)
        if src is None and ("://" in source or source.startswith("git@")):
            url, _, ref = source.partition("#")  # url#branch-or-tag
            # "--" so a URL can never be read as a git option (e.g. --upload-pack=...).
            cmd = (
                ["git", "clone", "--depth", "1"]
                + ([f"--branch={ref}"] if ref else [])
                + ["--", url, tmp + "/src"]
            )
            console.print(f"[info]📥 Cloning {source}…[/info]")
            if subprocess.run(cmd, check=False).returncode != 0:
                console.print("[error]⛔ git clone failed.[/error]")
                return 1
            src = Path(tmp) / "src"
            if not (src / MANIFEST_NAME).is_file():
                console.print(
                    f"[error]⛔ No {MANIFEST_NAME} at the root of that repository.[/error]"
                )
                return 1
        if src is None:
            console.print(
                f"[error]⛔ {source}: not a plugin directory (no {MANIFEST_NAME}) or git URL.[/error]"
            )
            return 1

        # Stage under the declared id so the parser's dir-name check applies.
        import tomllib

        try:
            plugin_id = tomllib.loads((src / MANIFEST_NAME).read_text())["plugin"]["id"]
        except Exception as e:  # noqa: BLE001
            console.print(
                f"[error]⛔ Could not read plugin.id from {MANIFEST_NAME}: {e}[/error]"
            )
            return 1
        # Check the id before it becomes a path: an absolute or "../" id from an untrusted plugin.toml would make
        # the copy below write outside the staging directory.
        if not _check_id(plugin_id):
            return 1
        links = _symlinks(src)
        if links:
            console.print(
                f"[error]⛔ Plugins can't contain symbolic links: {', '.join(links[:5])}"
                f"{' …' if len(links) > 5 else ''}[/error]"
            )
            return 1
        staged = Path(tmp) / "staged" / plugin_id
        shutil.copytree(
            src,
            staged,
            symlinks=True,
            ignore=shutil.ignore_patterns(*_COPY_IGNORE),
        )
        manifest = _parse(staged)
        if manifest is None:
            return 1

        dest = PLUGINS_DIR / manifest.id
        if dest.exists():
            if not force:
                console.print(
                    f"[error]⛔ {manifest.id} is already installed. Use --force to replace it.[/error]"
                )
                return 1
            shutil.rmtree(dest)
        shutil.copytree(staged, dest, symlinks=True)

    is_git = "://" in source or source.startswith("git@")
    location = source if is_git else str(_resolve_source(source) or source)
    _remember_in_local_catalog(manifest, {"type": "git" if is_git else "path", "location": location})

    entry = _read_lock()["plugins"].get(manifest.id, {})
    console.print(
        f"[success]✅ Installed {manifest.name} {manifest.version} ({manifest.id}).[/success]"
    )
    if entry.get("enabled") and entry.get("manifest_sha256") == _sha256(dest):
        # Same manifest the admin accepted: still enabled. Page assets are served from disk, so they're live
        # on reload; backend code and services pick up changes on the next backend restart.
        console.print(
            "Still enabled (manifest unchanged). Reload the page; restart the backend for backend or service changes."
        )
    elif entry.get("enabled"):
        console.print(
            f"[warning]Its plugin.toml changed, so it stays off until you review and accept it again: {LAUNCH_CMD} plugin enable {manifest.id}[/warning]"
        )
    else:
        console.print(
            f"Enable it with: [bold]{LAUNCH_CMD} plugin enable {manifest.id}[/bold]"
        )
    return 0


def catalog_entry(manifest, source: dict) -> dict:
    """A marketplace entry for a plugin, from its manifest (same shape as plugins/catalog.json)."""
    return {
        "id": manifest.id,
        "name": manifest.name,
        "publisher": manifest.publisher,
        "version": manifest.version,
        "description": manifest.description,
        "tags": list(manifest.tags),
        "icon": "puzzle",
        "verified": False,
        "source": source,
        "contributes": {
            "pages": len(manifest.pages),
            "services": len(manifest.services),
            "backend": manifest.backend is not None,
            "settings": len(manifest.settings),
            "models": len(manifest.models),
        },
        "permissions": _manifest_module().describe_grants(manifest),
        "models": [
            {
                "id": m.id, "repo": m.repo, "model_type": m.model_type, "required": m.required,
                "description": m.description, "size_hint": m.size_hint, "pull": m.pull,
            }
            for m in manifest.models
        ],
    }


def _remember_in_local_catalog(manifest, source: dict) -> None:
    """Keep a locally added plugin in the marketplace (plugins/catalog.local.json), so it can be reinstalled."""
    path = PLUGINS_DIR / "catalog.local.json"
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        data = {"items": []}
    items = [i for i in data.get("items", []) if i.get("id") != manifest.id]
    items.append(catalog_entry(manifest, source))
    path.write_text(json.dumps({"items": sorted(items, key=lambda i: i["id"])}, indent=2) + "\n")


def list_plugins() -> int:
    installed = _installed()
    lock = _read_lock()["plugins"]
    if not installed and not lock:
        console.print(
            f"No plugins installed. Add one with: [bold]{LAUNCH_CMD} plugin add <path | git URL>[/bold]"
        )
        return 0
    from rich.table import Table

    table = Table(title="TT-Studio plugins")
    for col in ("id", "name", "version", "state", "contributes"):
        table.add_column(col)
    for pdir in installed:
        manifest = _parse(pdir)
        entry = lock.get(pdir.name, {})
        if manifest is None:
            table.add_row(pdir.name, "—", "—", "[error]invalid manifest[/error]", "")
            continue
        if entry.get("enabled"):
            state = (
                "[success]enabled[/success]"
                if entry.get("manifest_sha256") == _sha256(pdir)
                else "[warning]changed since enabled — re-enable[/warning]"
            )
        else:
            state = "disabled"
        parts = []
        if manifest.pages:
            parts.append(f"{len(manifest.pages)} page(s)")
        if manifest.services:
            parts.append(f"{len(manifest.services)} service(s)")
        if manifest.backend:
            parts.append("backend code")
        if manifest.settings:
            parts.append(f"{len(manifest.settings)} setting(s)")
        table.add_row(
            manifest.id, manifest.name, manifest.version, state, ", ".join(parts)
        )
    for pid, entry in lock.items():
        if entry.get("enabled") and not (PLUGINS_DIR / pid / MANIFEST_NAME).is_file():
            table.add_row(pid, "—", "—", "[error]enabled but not installed[/error]", "")
    console.print(table)
    return 0


def _describe_grants(manifest) -> list:
    """The same wording the UI shows (plugins/manifest.py describe_grants), escaped for rich."""
    from rich.markup import escape

    return [escape(line) for line in _manifest_module().describe_grants(manifest)]


# ---------------------------------------------------------------------------
# Model bundles (tt-model-manager)
# ---------------------------------------------------------------------------

_MODEL_MANAGER_VENV = (
    Path(TT_STUDIO_ROOT) / ".artifacts" / "tt-model-manager" / ".venv" / "bin"
)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _model_env() -> dict:
    """tt-model reads HF_TOKEN for gated or private repos: take it from the shell, else TT-Studio's .env."""
    env = dict(os.environ)
    if not env.get("HF_TOKEN"):
        try:
            from tt_setup.env_config import get_env_var

            token = get_env_var("HF_TOKEN")
            if token:
                env["HF_TOKEN"] = token
        except Exception:  # noqa: BLE001 - a missing token only matters for gated repos
            pass
    return env


def _bundle_installed(repo: str) -> str | None:
    """The installed revision of a bundle (tt-model-manager's local index), or None."""
    python = _MODEL_MANAGER_VENV / "python"
    if not python.exists():
        return None
    code = (
        "import json,sys\nfrom tt_kernel import localdb\n"
        "e = localdb.get(sys.argv[1])\nprint(json.dumps((e or {}).get('revision') or ('' if e else None)))"
    )
    result = subprocess.run(
        [str(python), "-c", code, repo], check=False, capture_output=True, text=True
    )
    if result.returncode != 0:
        return None
    try:
        value = json.loads(result.stdout.strip() or "null")
    except ValueError:
        return None
    return None if value is None else (value or "installed")


def _pull_model(model) -> dict:
    """Pull one bundle, streaming tt-model's output. Returns the lock record."""
    revision = _bundle_installed(model.repo)
    if revision:
        return {
            "status": "installed",
            "detail": f"already installed ({revision[:12]})",
            "at": _now(),
        }
    tt_model = _MODEL_MANAGER_VENV / "tt-model"
    if not tt_model.exists():
        return {
            "status": "failed",
            "detail": "tt-model-manager isn't set up yet: start TT-Studio once (python run.py), then retry",
            "at": _now(),
        }
    console.print(
        f"[info]📥 Pulling {model.repo}{f' ({model.size_hint})' if model.size_hint else ''}…[/info]"
    )
    cmd = [str(tt_model), "pull", model.repo] + (
        ["--with-weights"] if model.with_weights else []
    )
    tail: list[str] = []
    process = subprocess.Popen(
        cmd,
        env=_model_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    for line in process.stdout:
        sys.stdout.write(line)
        tail = (tail + [line.rstrip()])[-6:]
    if process.wait() != 0:
        return {
            "status": "failed",
            "detail": " / ".join(t for t in tail if t)[-500:],
            "at": _now(),
        }
    return {
        "status": "installed",
        "detail": f"pulled ({_bundle_installed(model.repo) or 'revision unknown'})",
        "at": _now(),
    }


def _record_models(plugin_id: str, records: dict) -> None:
    lock = _read_lock()
    entry = lock["plugins"].setdefault(plugin_id, {"enabled": False})
    entry.setdefault("models", {}).update(records)
    _write_lock(lock)


def _pull_models(manifest, include_manual: bool) -> dict:
    """Pull the plugin's model bundles (on_enable ones, plus manual ones when asked). Returns {repo: record}."""
    records = {}
    for model in manifest.models:
        if model.pull == "manual" and not include_manual:
            if not _bundle_installed(model.repo):
                records[model.repo] = {
                    "status": "skipped",
                    "detail": f"pulled on request: {LAUNCH_CMD} plugin models {manifest.id} --pull",
                    "at": _now(),
                }
                continue
        records[model.repo] = _pull_model(model)
        record = records[model.repo]
        if record["status"] == "installed":
            console.print(f"[success]✅ {model.repo}: {record['detail']}[/success]")
        else:
            level = "error" if model.required else "warning"
            console.print(
                f"[{level}]{'⛔' if model.required else '⚠️ '} {model.repo}: {record['detail']}[/{level}]"
            )
    return records


def models(plugin_id: str, pull: bool = False) -> int:
    """Show (and with pull=True, pull) the model bundles a plugin needs."""
    if not _check_id(plugin_id):
        return 1
    pdir = PLUGINS_DIR / plugin_id
    if not (pdir / MANIFEST_NAME).is_file():
        console.print(f"[error]⛔ {plugin_id} is not installed.[/error]")
        return 1
    manifest = _parse(pdir)
    if manifest is None:
        return 1
    if not manifest.models:
        console.print(f"{manifest.name} doesn't need any model bundles.")
        return 0
    if pull:
        records = _pull_models(manifest, include_manual=True)
    else:
        records = {}
        for m in manifest.models:
            revision = _bundle_installed(m.repo)
            records[m.repo] = (
                {
                    "status": "installed",
                    "detail": f"installed ({revision[:12]})",
                    "at": _now(),
                }
                if revision
                else {"status": "not_installed", "detail": None, "at": _now()}
            )
    _record_models(plugin_id, records)

    from rich.table import Table

    table = Table(title=f"{manifest.name}: model bundles")
    for col in ("repo", "need", "type", "size", "status"):
        table.add_column(col)
    for m in manifest.models:
        r = records.get(m.repo, {})
        style = {"installed": "success", "failed": "error"}.get(
            r.get("status"), "muted"
        )
        table.add_row(
            m.repo,
            "required" if m.required else "optional",
            m.model_type or "—",
            m.size_hint or "—",
            f"[{style}]{r.get('status', '—')}[/{style}]",
        )
    console.print(table)
    if not pull and any(r.get("status") != "installed" for r in records.values()):
        console.print(
            f"Pull them with: [bold]{LAUNCH_CMD} plugin models {plugin_id} --pull[/bold]"
        )
    failed_required = [
        m.repo
        for m in manifest.models
        if m.required and records.get(m.repo, {}).get("status") == "failed"
    ]
    return 1 if failed_required else 0


def enable(plugin_id: str, yes: bool = False, skip_models: bool = False) -> int:
    if not _check_id(plugin_id):
        return 1
    pdir = PLUGINS_DIR / plugin_id
    if not (pdir / MANIFEST_NAME).is_file():
        console.print(
            f"[error]⛔ {plugin_id} is not installed. Install it with: {LAUNCH_CMD} plugin add <path>[/error]"
        )
        return 1
    manifest = _parse(pdir)
    if manifest is None:
        return 1

    console.print(
        f"\n[bold]Enable {manifest.name} {manifest.version}?[/bold] {manifest.description}"
    )
    console.print("Plugins are trusted code. This plugin:")
    for line in _describe_grants(manifest):
        console.print(f"  • {line}")
    if not yes and not confirm("Enable it?", default=False):
        console.print("Not enabled.")
        return 1

    lock = _read_lock()
    previous = lock["plugins"].get(plugin_id, {})
    lock["plugins"][plugin_id] = {
        "enabled": True,
        "version": manifest.version,
        "manifest_sha256": _sha256(pdir),
        "images": manifest.images,
        "has_backend": manifest.backend is not None,
        "enabled_at": _now(),
        "models": previous.get("models", {}),
    }
    _write_lock(lock)
    console.print(f"[success]✅ Enabled {plugin_id}.[/success]")

    # Install step: the model bundles the plugin works with. A failed pull doesn't undo the enable (the plugin
    # never runs models itself); it's recorded so the Plugins page shows it, and can be retried.
    if manifest.models and not skip_models:
        records = _pull_models(manifest, include_manual=False)
        _record_models(plugin_id, records)
        if any(r["status"] == "failed" for r in records.values()):
            console.print(
                f"[warning]Retry with: {LAUNCH_CMD} plugin models {plugin_id} --pull[/warning]"
            )
    _restart_backend()
    return 0


def disable(plugin_id: str) -> int:
    if not _check_id(plugin_id):
        return 1
    lock = _read_lock()
    entry = lock["plugins"].get(plugin_id)
    if not entry or not entry.get("enabled"):
        console.print(f"{plugin_id} is not enabled.")
        return 0
    entry["enabled"] = False
    _write_lock(lock)
    console.print(
        f"[success]✅ Disabled {plugin_id}. Its services stop when the backend restarts.[/success]"
    )
    _restart_backend()
    return 0


def remove(plugin_id: str, purge: bool = False, yes: bool = False) -> int:
    if not _check_id(plugin_id):
        return 1
    pdir = PLUGINS_DIR / plugin_id
    lock = _read_lock()
    if not pdir.exists() and plugin_id not in lock["plugins"]:
        console.print(f"[error]⛔ {plugin_id} is not installed.[/error]")
        return 1
    what = "its files" + (
        ", containers and data volumes"
        if purge
        else " (data volumes are kept; add --purge to delete them)"
    )
    if not yes and not confirm(f"Remove {plugin_id} and {what}?", default=False):
        return 1

    was_enabled = lock["plugins"].pop(plugin_id, {}).get("enabled")
    _write_lock(lock)
    if pdir.exists():
        shutil.rmtree(pdir)
    _forget_settings(plugin_id)

    prefix = f"tt_plugin_{plugin_id}_"
    containers = subprocess.run(
        ["docker", "ps", "-aq", "--filter", f"name=^{prefix}"],
        check=False,
        capture_output=True,
        text=True,
    ).stdout.split()
    if containers:
        subprocess.run(
            ["docker", "rm", "-f", *containers], check=False, capture_output=True
        )
    if purge:
        volumes = subprocess.run(
            ["docker", "volume", "ls", "-q", "--filter", f"name=^{prefix}"],
            check=False,
            capture_output=True,
            text=True,
        ).stdout.split()
        if volumes:
            subprocess.run(
                ["docker", "volume", "rm", *volumes], check=False, capture_output=True
            )
            console.print(f"[muted]Deleted volumes: {', '.join(volumes)}[/muted]")
    console.print(f"[success]✅ Removed {plugin_id}.[/success]")
    if was_enabled:
        _restart_backend()
    return 0
