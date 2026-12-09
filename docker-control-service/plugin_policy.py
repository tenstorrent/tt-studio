# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Container policy for TT-Studio plugin services.

Enforced here, independently of the backend, for every container whose name
starts with ``tt_plugin_``:

* the image must be one an admin consented to: the exact image references
  recorded in ``plugins.lock.json`` for an enabled plugin (written on the host by
  ``run.py plugin enable``; mounted read-only here and in the backend, so the
  backend cannot widen it);
* no devices (``/dev/tenstorrent`` belongs to models and the chip allocator),
  no added capabilities, no privileged mode, no host ports;
* volumes are named volumes prefixed ``tt_plugin_<plugin id>_`` (no bind mounts).

Plugin images are *only* allowed for ``tt_plugin_*`` containers; they never
widen what the rest of TT-Studio may run.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

PLUGIN_CONTAINER_PREFIX = "tt_plugin_"
LOCK_NAME = "plugins.lock.json"


def plugins_dir() -> Path:
    return Path(os.getenv("TT_STUDIO_PLUGINS_DIR", "/plugins"))


def enabled_plugin_images() -> dict:
    """``{plugin_id: [image, …]}`` for enabled plugins, read fresh on every call."""
    try:
        data = json.loads((plugins_dir() / LOCK_NAME).read_text())
    except (OSError, ValueError):
        return {}
    result = {}
    for pid, entry in (data.get("plugins") or {}).items():
        if isinstance(entry, dict) and entry.get("enabled"):
            result[pid] = [i for i in entry.get("images", []) if isinstance(i, str)]
    return result


def _owner(container_name: str, plugin_ids) -> str | None:
    """The enabled plugin a ``tt_plugin_<id>_<service>`` name belongs to."""
    rest = container_name[len(PLUGIN_CONTAINER_PREFIX) :]
    # Longest id first, so "a-b" wins over "a" for tt_plugin_a-b_svc.
    for pid in sorted(plugin_ids, key=len, reverse=True):
        if rest.startswith(pid + "_") and len(rest) > len(pid) + 1:
            return pid
    return None


def is_plugin_container(name: str | None) -> bool:
    return bool(name) and name.startswith(PLUGIN_CONTAINER_PREFIX)


def validate_plugin_container(request) -> None:
    """Raise ValueError if a ``tt_plugin_*`` run request breaks plugin policy."""
    images = enabled_plugin_images()
    owner = _owner(request.name, images.keys())
    if owner is None:
        raise ValueError(
            f"Container {request.name} does not belong to an enabled plugin"
        )
    if request.image not in images[owner]:
        raise ValueError(
            f"Image {request.image} is not an approved image of plugin '{owner}' "
            f"(approved: {', '.join(images[owner]) or 'none'})"
        )
    problems: list[str] = []
    if request.privileged:
        problems.append("privileged mode")
    if request.devices:
        problems.append("devices")
    if request.cap_add:
        problems.append("added capabilities")
    if request.ports:
        problems.append("host ports")
    prefix = f"{PLUGIN_CONTAINER_PREFIX}{owner}_"
    for source in request.volumes:
        if not source.startswith(prefix) or "/" in source:
            problems.append(
                f"volume '{source}' (only named volumes starting with '{prefix}')"
            )
    if problems:
        raise ValueError(f"Plugin containers may not use: {', '.join(problems)}")


def image_allowed_for(
    name: str | None, image: str, default_prefixes: list[str]
) -> tuple[bool, str]:
    """Registry check used for every run request.

    Plugin containers are checked against their plugin's approved images (in
    ``validate_plugin_container``); everything else against the static prefixes.
    """
    if is_plugin_container(name):
        return True, ""
    if any(image.startswith(prefix) for prefix in default_prefixes):
        return True, ""
    return False, (
        f"Image {image} not from allowed registry. "
        f"Allowed prefixes: {', '.join(default_prefixes)}"
    )
