# SPDX-License-Identifier: Apache-2.0
#
# SPDX-FileCopyrightText: © 2024 Tenstorrent AI ULC

"""
ASGI config for api project.

It exposes the ASGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/4.2/howto/deployment/asgi/
"""

import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "api.settings")

django_asgi_app = get_asgi_application()

# Started here rather than in an AppConfig so only a serving process runs it,
# never migrate, other management commands or the test runner.
from docker_control.notifications import start_notification_watcher  # noqa: E402

start_notification_watcher()

from channels.routing import ProtocolTypeRouter, URLRouter

import wakeword_control.routing
from board_control.history_recorder import start_recorder  # noqa: E402

# Sample board power/temperature in the background for the Hardware page's
# history. Started here (not in AppConfig.ready) so only the server process runs
# it, never `manage.py` commands or tests.
start_recorder()

application = ProtocolTypeRouter(
    {
        "http": django_asgi_app,
        "websocket": URLRouter(wakeword_control.routing.websocket_urlpatterns),
    }
)
