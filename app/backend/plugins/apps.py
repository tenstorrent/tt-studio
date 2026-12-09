# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import sys

from django.apps import AppConfig
from shared_config.logger_config import get_logger

logger = get_logger(__name__)


def _is_serving() -> bool:
    """False under manage.py migrate/shell/etc. and pytest: no containers then."""
    if "pytest" in sys.modules:
        return False
    argv0 = sys.argv[0] if sys.argv else ""
    if argv0.endswith("manage.py"):
        return len(sys.argv) > 1 and sys.argv[1] == "runserver"
    return True


class PluginsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "plugins"

    def ready(self):
        from plugins.registry import get_plugins

        plugins = get_plugins()
        loaded = [p.id for p in plugins if p.loaded]
        failed = {p.id: p.error for p in plugins if not p.loaded}
        logger.info(
            f"plugins: {len(loaded)} loaded {loaded}; {len(failed)} failed {failed}"
        )

        if _is_serving():
            from plugins.services import reconcile

            reconcile()
