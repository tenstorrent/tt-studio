# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Which plugins are enabled, and their parsed manifests.

The plugins directory is bind-mounted read-only at ``/plugins`` (override with
``TT_STUDIO_PLUGINS_DIR``). ``plugins.lock.json`` in it is written only by
``run.py plugin enable/disable`` on the host, never by the backend: it records the
admin's consent, including the sha256 of the ``plugin.toml`` they agreed to. A
plugin whose manifest changed after it was enabled is not loaded until it is
enabled again.

Pure Python (stdlib only): ``api/settings.py`` uses this before Django is set up.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from dataclasses import dataclass
from pathlib import Path

from plugins.manifest import MANIFEST_NAME, Manifest, ManifestError, parse_manifest

logger = logging.getLogger(__name__)

LOCK_NAME = "plugins.lock.json"
HOST_API_VERSION = "1.0.0"


def plugins_dir() -> Path:
    return Path(os.environ.get("TT_STUDIO_PLUGINS_DIR", "/plugins"))


def manifest_sha256(plugin_dir: Path) -> str:
    return hashlib.sha256((plugin_dir / MANIFEST_NAME).read_bytes()).hexdigest()


@dataclass
class Plugin:
    id: str
    path: Path
    manifest: Manifest | None
    error: str | None = None
    enabled: bool = True
    # "changed" when plugin.toml no longer matches what the admin accepted
    changed: bool = False
    lock: dict | None = None

    @property
    def state(self) -> str:
        """loaded | error | changed | disabled"""
        if not self.enabled:
            return "disabled" if self.error is None else "error"
        if self.changed:
            return "changed"
        return "loaded" if self.loaded else "error"

    @property
    def loaded(self) -> bool:
        return self.manifest is not None and self.error is None

    def fail(self, message: str) -> None:
        logger.error(f"plugin {self.id}: {message}")
        self.error = message


def read_lock(base: Path | None = None) -> dict[str, dict]:
    """Enabled entries from the lock file: ``{id: {"manifest_sha256": …, …}}``."""
    return {pid: e for pid, e in read_lock_all(base).items() if e.get("enabled")}


def read_lock_all(base: Path | None = None) -> dict[str, dict]:
    """Every entry in the lock file, enabled or not (disabled ones keep their model pull records)."""
    path = (base or plugins_dir()) / LOCK_NAME
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        logger.error(f"plugins: could not read {path}: {e}")
        return {}
    entries = data.get("plugins", {}) if isinstance(data, dict) else {}
    return {pid: entry for pid, entry in entries.items() if isinstance(entry, dict)}


def _host_api_satisfied(range_: str) -> bool:
    want = [int(x) for x in range_.lstrip("^").split(".")]
    have = [int(x) for x in HOST_API_VERSION.split(".")]
    want += [0] * (3 - len(want))
    return have[0] == want[0] and have >= want


def discover(base: Path | None = None) -> list[Plugin]:
    """Load every enabled plugin. Never raises: a bad plugin is returned with an error."""
    base = base or plugins_dir()
    result: list[Plugin] = []
    for pid, entry in sorted(read_lock(base).items()):
        pdir = base / pid
        plugin = Plugin(id=pid, path=pdir, manifest=None, lock=entry)
        result.append(plugin)
        if not (pdir / MANIFEST_NAME).is_file():
            plugin.fail(f"enabled but not installed ({pdir} has no {MANIFEST_NAME})")
            continue
        if manifest_sha256(pdir) != entry.get("manifest_sha256"):
            plugin.changed = True
            try:  # parsed for display only; never loaded
                plugin.manifest = parse_manifest(pdir)
            except ManifestError:
                pass
            plugin.fail(
                f"{MANIFEST_NAME} changed since it was enabled; "
                f"re-run `python run.py plugin enable {pid}` to review and accept it"
            )
            continue
        try:
            plugin.manifest = parse_manifest(pdir)
        except ManifestError as e:
            plugin.fail(f"invalid manifest: {e}")
            continue
        if not _host_api_satisfied(plugin.manifest.host_api):
            plugin.fail(
                f"needs plugin host API {plugin.manifest.host_api}; "
                f"this TT-Studio provides {HOST_API_VERSION}"
            )
    return result


_lock = threading.Lock()
_plugins: list[Plugin] | None = None


def get_plugins() -> list[Plugin]:
    """Plugins discovered at startup (cached for the life of the process)."""
    global _plugins
    with _lock:
        if _plugins is None:
            _plugins = discover()
            for p in _plugins:
                if p.loaded:
                    logger.info(f"plugin {p.id} {p.manifest.version} loaded")
        return _plugins


def get_plugin(plugin_id: str) -> Plugin | None:
    return next((p for p in get_plugins() if p.id == plugin_id), None)


def get_loaded_plugin(plugin_id: str) -> Plugin | None:
    plugin = get_plugin(plugin_id)
    return plugin if plugin and plugin.loaded else None


def reset_for_tests() -> None:
    global _plugins
    with _lock:
        _plugins = None


def list_installed(base: Path | None = None) -> list[Plugin]:
    """Every plugin the UI should show: enabled ones as loaded at startup, plus installed-but-disabled ones
    (read fresh from disk, so a newly added plugin appears without a restart). Disabled plugins are never loaded."""
    base = base or plugins_dir()
    enabled = {p.id: p for p in get_plugins()}
    lock = read_lock_all(base)
    result = list(enabled.values())
    if base.is_dir():
        for pdir in sorted(base.iterdir()):
            if pdir.name in enabled or not (pdir / MANIFEST_NAME).is_file():
                continue
            plugin = Plugin(
                id=pdir.name,
                path=pdir,
                manifest=None,
                enabled=False,
                lock=lock.get(pdir.name),
            )
            try:
                plugin.manifest = parse_manifest(pdir)
            except ManifestError as e:
                plugin.error = f"invalid manifest: {e}"
            result.append(plugin)
    return sorted(
        result, key=lambda p: (p.manifest.name if p.manifest else p.id).lower()
    )
