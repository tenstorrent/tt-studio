# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""The plugin marketplace listing.

v1 has no hosted plugin index. The listing merges:

* ``catalog.json`` next to this module: plugins that ship with TT-Studio (the examples) and "coming soon" placeholders;
* ``<plugins dir>/catalog.local.json``, written on the host, for private or local plugins (e.g. one in ~/my-plugin);
* every installed plugin, described from its own manifest.

Entries carry their own metadata, because the backend can't read plugin sources outside the plugins directory.
Installing is done on the host (``run.py plugin add`` / ``enable``); the UI shows the commands.
"""

from __future__ import annotations

import json
from pathlib import Path

from plugins.manifest import Manifest, describe_grants
from plugins.registry import list_installed, plugins_dir

BUNDLED = Path(__file__).with_name("catalog.json")
LOCAL_NAME = "catalog.local.json"
LAUNCH = "python run.py"


def contributes(manifest: Manifest) -> dict:
    return {
        "pages": len(manifest.pages),
        "services": len(manifest.services),
        "backend": manifest.backend is not None,
        "settings": len(manifest.settings),
        "models": len(manifest.models),
    }


def model_summary(manifest: Manifest) -> list:
    return [
        {
            "id": m.id,
            "repo": m.repo,
            "model_type": m.model_type,
            "required": m.required,
            "description": m.description,
            "size_hint": m.size_hint,
            "pull": m.pull,
        }
        for m in manifest.models
    ]


def _read(path: Path) -> list:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return []
    items = data.get("items") if isinstance(data, dict) else None
    return [i for i in (items or []) if isinstance(i, dict) and i.get("id")]


def _install_commands(entry_id: str, source: dict | None) -> list:
    if not source or not source.get("location"):
        return []
    return [
        f"{LAUNCH} plugin add {source['location']}",
        f"{LAUNCH} plugin enable {entry_id}",
    ]


def listing() -> list:
    installed = {p.id: p for p in list_installed()}
    entries: dict[str, dict] = {}
    for raw in _read(BUNDLED) + _read(
        plugins_dir() / LOCAL_NAME
    ):  # local entries override bundled ones
        entries[raw["id"]] = dict(raw)

    for pid, plugin in installed.items():
        entry = entries.setdefault(
            pid, {"id": pid, "source": {"type": "path", "location": f"plugins/{pid}"}}
        )
        m = plugin.manifest
        if m is not None:  # what's installed is the truth for installed plugins
            entry.update(
                {
                    "name": m.name,
                    "version": m.version,
                    "description": m.description,
                    "publisher": m.publisher,
                    "tags": list(m.tags),
                    "contributes": contributes(m),
                    "permissions": describe_grants(m),
                    "models": model_summary(m),
                    "icon_url": f"/plugins-api/{pid}/icon"
                    if m.icon
                    else entry.get("icon_url"),
                }
            )

    result = []
    for entry_id, e in entries.items():
        plugin = installed.get(entry_id)
        source = e.get("source") or None
        available = bool(e.get("available", True)) and (
            plugin is not None or bool(source)
        )
        commands = _install_commands(entry_id, source) if available else []
        if plugin is not None:
            commands = [] if plugin.enabled else [f"{LAUNCH} plugin enable {entry_id}"]
        result.append(
            {
                "id": entry_id,
                "name": e.get("name", entry_id),
                "publisher": e.get("publisher"),
                "version": e.get("version"),
                "description": e.get("description", ""),
                "tags": list(e.get("tags", [])),
                "icon": e.get("icon", "puzzle"),
                "icon_url": e.get("icon_url"),
                "verified": bool(e.get("verified", False)),
                "available": available,
                "installed": plugin is not None,
                "enabled": bool(plugin and plugin.enabled),
                "source": source,
                "contributes": e.get("contributes")
                or {
                    "pages": 0,
                    "services": 0,
                    "backend": False,
                    "settings": 0,
                    "models": 0,
                },
                "permissions": list(e.get("permissions", [])),
                "models": list(e.get("models", [])),
                "install_commands": commands,
            }
        )
    # Installed first, then available, then coming soon; alphabetical within each.
    return sorted(
        result,
        key=lambda i: (not i["installed"], not i["available"], i["name"].lower()),
    )
