# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Per-plugin settings, stored apart from core secrets.

``backend_volume/plugin_settings.json`` (mode 0600, atomic writes), shaped
``{plugin_id: {key: value}}``. Only keys a plugin's manifest declares can be stored,
and values are checked against the declared type. Secret values are never returned
by the API; callers see only whether they're set.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

from plugins.manifest import Manifest, coerce_setting

_FILENAME = "plugin_settings.json"
_lock = threading.Lock()


def _path() -> Path:
    base = os.environ.get(
        "INTERNAL_PERSISTENT_STORAGE_VOLUME", "/tt_studio_persistent_volume"
    )
    return Path(base) / "backend_volume" / _FILENAME


def _read_all() -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(_path().read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_all(data: dict[str, dict[str, Any]]) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".plugin_settings.")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2, sort_keys=True)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def get_values(manifest: Manifest) -> dict[str, Any]:
    """Effective values (stored, else the declared default) incl. secrets. Server-side only."""
    stored = _read_all().get(manifest.id, {})
    return {s.key: stored.get(s.key, s.default) for s in manifest.settings}


def public_view(manifest: Manifest) -> dict[str, Any]:
    """What the API returns: values without secrets, plus which secrets are set."""
    values = get_values(manifest)
    return {
        "values": {s.key: values[s.key] for s in manifest.settings if not s.secret},
        "secrets_set": sorted(
            s.key for s in manifest.settings if s.secret and values.get(s.key)
        ),
    }


def update(
    manifest: Manifest, updates: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, str]]:
    """Validate and store ``updates``. Returns (public view, errors by key).

    Nothing is written if any value is invalid. ``None`` resets a key to its default
    (or clears a secret).
    """
    errors: dict[str, str] = {}
    clean: dict[str, Any] = {}
    for key, value in updates.items():
        spec = manifest.setting(key)
        if spec is None:
            errors[key] = "not a setting of this plugin"
            continue
        if value is None:
            clean[key] = None
            continue
        try:
            clean[key] = coerce_setting(spec.type, value)
        except ValueError as e:
            errors[key] = str(e)
    if errors:
        return public_view(manifest), errors

    with _lock:
        data = _read_all()
        mine = dict(data.get(manifest.id, {}))
        for key, value in clean.items():
            if value is None:
                mine.pop(key, None)
            else:
                mine[key] = value
        data[manifest.id] = mine
        _write_all(data)
    return public_view(manifest), {}
