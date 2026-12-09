# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Generic HTTP proxy to a deployed model (and, reused by the plugins app, to
plugin services).

The per-modality views in model_control/views.py each know one model API. This
module knows none: it forwards any method, path, query and body to the target and
streams the response back unchanged (SSE, chunked and binary bodies alike), so a
page that talks to a model in a new way needs no new backend view.

    /models/proxy/<deploy_id>/<path>  ->  http://<deployment host:port>/<path>

The deployment's own auth header is added the same way the dedicated views do it;
the browser's Authorization and Cookie headers are never forwarded to a model.
"""

from __future__ import annotations

from collections.abc import Iterable
from urllib.parse import urlsplit

import httpx
from asgiref.sync import sync_to_async
from django.http import HttpRequest, HttpResponse, JsonResponse, StreamingHttpResponse
from django.views.decorators.csrf import csrf_exempt
from shared_config.logger_config import get_logger

logger = get_logger(__name__)

# RFC 9110 §7.6.1 connection-specific headers, plus ones the proxy must own.
HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
        "host",
        "content-length",
    }
)

# Never let a browser credential reach an upstream it wasn't issued for.
CLIENT_CREDENTIAL_HEADERS = frozenset({"authorization", "cookie"})

# No read timeout: generations (3D, video) can take minutes and stream nothing
# until done. Connect and pool limits still fail fast on a dead upstream.
_client = httpx.AsyncClient(
    timeout=httpx.Timeout(connect=10.0, read=None, write=120.0, pool=10.0),
    follow_redirects=False,
)


def base_url_from_internal_url(internal_url: str) -> str:
    """``host:port/service/route`` (deploy-cache form) -> ``http://host:port``."""
    parts = urlsplit("http://" + internal_url.removeprefix("http://"))
    return f"http://{parts.netloc}"


def _safe_path(path: str) -> str | None:
    """The upstream path, or None if it tries to climb out with ``..``."""
    segments = path.split("/")
    if any(seg == ".." for seg in segments):
        return None
    return path.lstrip("/")


def _request_headers(request: HttpRequest, drop: Iterable[str]) -> dict[str, str]:
    dropped = HOP_BY_HOP | frozenset(h.lower() for h in drop)
    return {k: v for k, v in request.headers.items() if k.lower() not in dropped}


async def forward(
    request: HttpRequest,
    base_url: str,
    path: str,
    *,
    extra_headers: dict[str, str] | None = None,
    drop_headers: Iterable[str] = CLIENT_CREDENTIAL_HEADERS,
) -> HttpResponse:
    """Forward ``request`` to ``base_url/path`` and stream the answer back.

    ``drop_headers`` are request headers never forwarded (default: the browser's
    Authorization and Cookie). ``extra_headers`` are added after dropping.
    """
    safe = _safe_path(path)
    if safe is None:
        return JsonResponse({"error": "Invalid path."}, status=400)

    url = f"{base_url.rstrip('/')}/{safe}"
    query = request.META.get("QUERY_STRING")
    if query:
        url = f"{url}?{query}"

    headers = _request_headers(request, drop_headers)
    headers.update(extra_headers or {})

    upstream_request = _client.build_request(
        request.method, url, headers=headers, content=request.body or None
    )
    try:
        upstream = await _client.send(upstream_request, stream=True)
    except httpx.RequestError as e:
        logger.warning(f"proxy: {request.method} {url} failed: {e}")
        return JsonResponse({"error": f"Upstream unreachable: {e}"}, status=502)

    async def body():
        try:
            # aiter_raw keeps the upstream's Content-Encoding intact, which is why
            # that header is passed through below.
            async for chunk in upstream.aiter_raw():
                yield chunk
        finally:
            await upstream.aclose()

    response = StreamingHttpResponse(body(), status=upstream.status_code)
    for key, value in upstream.headers.multi_items():
        if key.lower() not in HOP_BY_HOP:
            response[key] = value
    # Tell nginx not to buffer: SSE and progress streams must arrive as sent.
    response["X-Accel-Buffering"] = "no"
    return response


def _lookup_deploy(deploy_id: str) -> dict | None:
    from model_control.model_utils import get_deploy_cache

    return get_deploy_cache().get(deploy_id)


@csrf_exempt
async def deployment_proxy_view(
    request: HttpRequest, deploy_id: str, path: str = ""
) -> HttpResponse:
    """``/models/proxy/<deploy_id>/<path>``: any method, to a running deployment."""
    from model_control.model_utils import auth_headers

    deploy = await sync_to_async(_lookup_deploy, thread_sensitive=False)(deploy_id)
    if deploy is None:
        return JsonResponse(
            {"error": f"No running deployment '{deploy_id}'."}, status=404
        )
    internal_url = deploy.get("internal_url")
    if not internal_url:
        return JsonResponse(
            {"error": f"Deployment '{deploy_id}' has no reachable address yet."},
            status=409,
        )
    return await forward(
        request,
        base_url_from_internal_url(internal_url),
        path,
        extra_headers=auth_headers(deploy),
    )
