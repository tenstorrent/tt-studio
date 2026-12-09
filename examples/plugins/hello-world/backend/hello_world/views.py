# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

from django.http import JsonResponse
from django.views.decorators.http import require_GET
from plugins.sdk import get_settings


@require_GET
def hello(request):
    """Reads this plugin's settings server-side (secrets included) and answers."""
    settings = get_settings("hello-world")
    message = settings["greeting"] or "Hello"
    if settings["shout"]:
        message = message.upper() + "!"
    return JsonResponse(
        {
            "plugin": "hello-world",
            "message": message,
            "api_token_set": bool(settings.get("api_token")),
        }
    )
