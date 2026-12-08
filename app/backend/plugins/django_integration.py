# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Mount enabled plugins' Django apps.

``plugin_installed_apps()`` runs from ``api/settings.py`` (before ``django.setup()``)
and ``plugin_urlpatterns()`` from ``api/urls.py``. Both are defensive: a plugin
whose backend can't be imported, or whose package name shadows a core module, is
marked as errored and skipped, and TT-Studio starts without it. Changing the set
of plugin apps needs a backend restart, which ``run.py plugin enable/disable`` does.
"""

from __future__ import annotations

import importlib
import importlib.util
import logging
import sys

from plugins.registry import get_plugins

logger = logging.getLogger(__name__)


def plugin_installed_apps() -> list[str]:
    apps: list[str] = []
    for plugin in get_plugins():
        if not plugin.loaded or plugin.manifest.backend is None:
            continue
        app = plugin.manifest.backend.django_app
        backend_dir = str(plugin.path / "backend")

        # A plugin package must not shadow anything importable from core.
        if app in sys.modules or importlib.util.find_spec(app) is not None:
            plugin.fail(
                f"backend.django_app '{app}' clashes with an existing Python module"
            )
            continue

        sys.path.append(backend_dir)
        try:
            importlib.import_module(app)
        except Exception as e:  # noqa: BLE001 - any import failure disables the plugin
            sys.path.remove(backend_dir)
            sys.modules.pop(app, None)
            plugin.fail(f"backend failed to import: {e!r}")
            continue
        apps.append(app)
    return apps


def plugin_urlpatterns() -> list:
    from django.urls import include, path

    patterns = []
    for plugin in get_plugins():
        if not plugin.loaded or plugin.manifest.backend is None:
            continue
        app = plugin.manifest.backend.django_app
        try:
            urls = importlib.import_module(f"{app}.urls")
        except ModuleNotFoundError:
            # A backend with no urls.py is allowed (e.g. only signals/ready hooks).
            continue
        except Exception as e:  # noqa: BLE001
            plugin.fail(f"backend urls failed to import: {e!r}")
            continue
        patterns.append(path(f"plugins/{plugin.id}/api/", include(urls)))
    return patterns
