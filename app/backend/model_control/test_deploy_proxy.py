# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Tests for the generic deployment proxy (model_control/deploy_proxy.py)."""

import asyncio
import json
import os

import django
import httpx
import pytest

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "api.settings")
django.setup()

from django.test import RequestFactory  # noqa: E402

from model_control import deploy_proxy  # noqa: E402


def _streamed(status: int, content_type: str, body: bytes) -> httpx.Response:
    # A stream (not content=…) so the proxy can iterate it, like a real upstream.
    return httpx.Response(
        status, headers={"content-type": content_type}, stream=httpx.ByteStream(body)
    )


@pytest.fixture
def upstream(monkeypatch):
    """Replace the proxy's HTTP client with one answering from a handler."""
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["request"] = request
        if request.url.path == "/stream":
            return _streamed(200, "text/event-stream", b"data: 1\n\ndata: 2\n\n")
        if request.url.path == "/mesh.glb":
            return _streamed(200, "model/gltf-binary", bytes(range(256)))
        body = json.dumps(
            {"path": request.url.path, "query": request.url.query.decode()}
        ).encode()
        return _streamed(201, "application/json", body)

    monkeypatch.setattr(
        deploy_proxy,
        "_client",
        httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    return seen


async def _collect(response) -> bytes:
    chunks = []
    async for chunk in response.streaming_content:
        chunks.append(chunk)
    return b"".join(chunks)


def run(coro):
    return asyncio.run(coro)


def test_base_url_from_internal_url():
    assert (
        deploy_proxy.base_url_from_internal_url("model_abc:7000/v1/chat/completions")
        == "http://model_abc:7000"
    )
    assert deploy_proxy.base_url_from_internal_url("host:8000") == "http://host:8000"


def test_forwards_method_path_query_body_and_swaps_credentials(upstream):
    request = RequestFactory().post(
        "/models/proxy/x/v1/jobs?wait=1",
        data=json.dumps({"prompt": "teapot"}),
        content_type="application/json",
        HTTP_AUTHORIZATION="Bearer browser-token",
        HTTP_COOKIE="sessionid=abc",
        HTTP_X_CUSTOM="kept",
    )

    async def go():
        response = await deploy_proxy.forward(
            request,
            "http://model:7000",
            "v1/jobs",
            extra_headers={"Authorization": "Bearer model-token"},
        )
        return response, await _collect(response)

    response, body = run(go())
    sent = upstream["request"]
    assert response.status_code == 201
    assert json.loads(body) == {"path": "/v1/jobs", "query": "wait=1"}
    assert sent.method == "POST"
    assert json.loads(sent.content) == {"prompt": "teapot"}
    assert sent.headers["authorization"] == "Bearer model-token"
    assert "cookie" not in sent.headers
    assert sent.headers["x-custom"] == "kept"
    assert response["X-Accel-Buffering"] == "no"


def test_streams_sse_and_binary_unchanged(upstream):
    async def go(path):
        response = await deploy_proxy.forward(
            RequestFactory().get("/"), "http://m:1", path
        )
        return response, await _collect(response)

    response, body = run(go("stream"))
    assert response["Content-Type"] == "text/event-stream"
    assert body == b"data: 1\n\ndata: 2\n\n"

    response, body = run(go("mesh.glb"))
    assert body == bytes(range(256))


def test_refuses_path_traversal(upstream):
    response = run(
        deploy_proxy.forward(RequestFactory().get("/"), "http://m:1", "a/../../etc")
    )
    assert response.status_code == 400
    assert "request" not in upstream


def test_upstream_down_is_502(monkeypatch):
    def boom(request):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(
        deploy_proxy, "_client", httpx.AsyncClient(transport=httpx.MockTransport(boom))
    )
    response = run(deploy_proxy.forward(RequestFactory().get("/"), "http://m:1", "x"))
    assert response.status_code == 502


def test_view_404_for_unknown_deployment(monkeypatch):
    monkeypatch.setattr(deploy_proxy, "_lookup_deploy", lambda deploy_id: None)
    response = run(
        deploy_proxy.deployment_proxy_view(RequestFactory().get("/"), "nope", "x")
    )
    assert response.status_code == 404


def test_view_uses_deployment_address_and_auth(upstream, monkeypatch):
    monkeypatch.setattr(
        deploy_proxy,
        "_lookup_deploy",
        lambda deploy_id: {
            "internal_url": "model_1:7000/v1/chat/completions",
            "jwt_secret": None,
        },
    )
    response = run(
        deploy_proxy.deployment_proxy_view(RequestFactory().get("/"), "c1", "health")
    )
    assert response.status_code == 201
    assert str(upstream["request"].url) == "http://model_1:7000/health"
    assert upstream["request"].headers["authorization"].startswith("Bearer ")
