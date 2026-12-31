# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Unit and view tests for video generation base URL resolution and proxy views.

No hardware and no running tt-media-server container: ``get_deploy_cache`` and
outbound ``requests`` calls are mocked so the full submit -> status -> download
URL contract can be verified locally without a Tenstorrent accelerator.
"""

import os
from unittest.mock import Mock

import django  # noqa: E402
import pytest
import requests
from django.conf import settings as django_settings  # noqa: E402
from django.test import override_settings  # noqa: E402


def _bootstrap_django():
    """Configure Django for standalone runs while staying compatible with
    ``DJANGO_SETTINGS_MODULE=api.settings`` inside the backend container."""
    if os.environ.get("DJANGO_SETTINGS_MODULE"):
        django.setup()
        return os.environ["DJANGO_SETTINGS_MODULE"]

    if not django_settings.configured:
        django_settings.configure(
            DEBUG=True,
            SECRET_KEY="test",
            ALLOWED_HOSTS=["*"],
            INSTALLED_APPS=[
                "django.contrib.contenttypes",
                "django.contrib.auth",
                "rest_framework",
                "board_control",
                "docker_control",
                "model_control",
            ],
            DATABASES={
                "default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}
            },
            ROOT_URLCONF="model_control.test_video_generation",
        )
        django.setup()
    return "minimal"


DJANGO_MODE = _bootstrap_django()

from django.urls import path  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from model_control import serializers, views  # noqa: E402

urlpatterns = [
    path(
        "models/video-generation/",
        views.VideoGenerationInferenceView.as_view(),
    ),
    path(
        "models/video-generation/status/<str:job_id>/",
        views.VideoGenerationStatusView.as_view(),
    ),
    path(
        "models/video-generation/download/<str:job_id>/",
        views.VideoGenerationDownloadView.as_view(),
    ),
]

SUBMIT_URL = "/models/video-generation/"
STATUS_URL = "/models/video-generation/status/{job_id}/"
DOWNLOAD_URL = "/models/video-generation/download/{job_id}/"
DEPLOY_ID = "video-deploy-1"
JOB_ID = "job-123"


def _mock_response(
    status_code=200, json_body=None, content=b"", headers=None, raise_http_error=False
):
    resp = Mock(status_code=status_code, content=content, headers=headers or {})
    resp.json.return_value = json_body or {}
    if raise_http_error:
        resp.raise_for_status.side_effect = requests.exceptions.HTTPError(
            f"HTTP {status_code}", response=resp
        )
    else:
        resp.raise_for_status.return_value = None
    return resp


@pytest.fixture(autouse=True)
def _video_urlconf():
    """Keep minimal runs isolated even if another test configured ROOT_URLCONF."""
    if DJANGO_MODE == "minimal":
        with override_settings(ROOT_URLCONF="model_control.test_video_generation"):
            yield
    else:
        yield


@pytest.fixture
def client():
    return APIClient()


@pytest.fixture
def mock_video_deploy(monkeypatch):
    """Return a helper that stubs one deployed video entry and TTS API key."""

    def _register(internal_url: str):
        cache = {DEPLOY_ID: {"internal_url": internal_url}}
        monkeypatch.setattr(views, "get_deploy_cache", lambda: cache)
        monkeypatch.setattr(serializers, "get_deploy_cache", lambda: cache)
        monkeypatch.setattr(views, "get_tts_api_key", lambda: "test-tts-key")
        return DEPLOY_ID

    return _register


@pytest.mark.parametrize(
    ("internal_url", "expected_base"),
    [
        ("wan2-t2v:20000/v1/videos/generations", "http://wan2-t2v:20000"),
        ("wan2-i2v:20000/v1/videos/generations/i2v", "http://wan2-i2v:20000"),
        ("wan2-i2v:20000/v1/videos/generations/i2v/", "http://wan2-i2v:20000"),
        ("minimax:20000/v1/videos/generations/ref2va", "http://minimax:20000"),
        (
            "proxy.local:8000/team-a/v1/videos/generations/i2v",
            "http://proxy.local:8000/team-a",
        ),
        ("wan2:20000", "http://wan2:20000"),
        ("custom:20000/generate", "http://custom:20000/generate"),
        ("proxy.local:8000/team-a/", "http://proxy.local:8000/team-a"),
        (
            "wan2:20000/v1/videos/generations/i2v?next=/v1/videos/generations",
            "http://wan2:20000",
        ),
        ("custom:20000/generate#section", "http://custom:20000/generate"),
    ],
)
def test_video_base_url_strips_route_suffix(
    mock_video_deploy, internal_url, expected_base
):
    deploy_id = mock_video_deploy(internal_url)
    assert views._video_base_url(deploy_id) == expected_base


@pytest.mark.parametrize(
    ("internal_url", "expected_submit_url", "expected_base"),
    [
        (
            "wan2-t2v:20000/v1/videos/generations",
            "http://wan2-t2v:20000/v1/videos/generations",
            "http://wan2-t2v:20000",
        ),
        (
            "wan2-i2v:20000/v1/videos/generations/i2v",
            "http://wan2-i2v:20000/v1/videos/generations/i2v",
            "http://wan2-i2v:20000",
        ),
    ],
)
def test_video_submit_status_and_download_urls(
    client, monkeypatch, mock_video_deploy, internal_url, expected_submit_url, expected_base
):
    """Submit uses the full model route (including /i2v), while status and download
    resolve from the server root without leaving /i2v in the URL."""
    deploy_id = mock_video_deploy(internal_url)
    seen_posts = []
    seen_gets = []

    def fake_post(url, json=None, headers=None, timeout=None):
        seen_posts.append((url, json, headers))
        return _mock_response(status_code=202, json_body={"id": JOB_ID})

    def fake_get(url, headers=None, timeout=None):
        seen_gets.append((url, headers))
        if url.endswith("/download"):
            return _mock_response(
                status_code=200,
                content=b"fake-mp4-bytes",
                headers={"Content-Type": "video/mp4"},
            )
        return _mock_response(status_code=200, json_body={"status": "completed"})

    monkeypatch.setattr(views.requests, "post", fake_post)
    monkeypatch.setattr(views.requests, "get", fake_get)

    submit_resp = client.post(
        SUBMIT_URL, {"deploy_id": deploy_id, "prompt": "a sunrise"}, format="json"
    )
    assert submit_resp.status_code == 202
    assert submit_resp.json() == {"job_id": JOB_ID}
    assert seen_posts[0][0] == expected_submit_url

    status_resp = client.get(
        STATUS_URL.format(job_id=JOB_ID), {"deploy_id": deploy_id}
    )
    assert status_resp.status_code == 200
    assert status_resp.json() == {"phase": "completed"}
    assert seen_gets[0][0] == f"{expected_base}/v1/videos/generations/{JOB_ID}"

    dl_resp = client.get(
        DOWNLOAD_URL.format(job_id=JOB_ID), {"deploy_id": deploy_id}
    )
    assert dl_resp.status_code == 200
    assert dl_resp.content == b"fake-mp4-bytes"
    assert dl_resp["Content-Disposition"] == "attachment; filename=video.mp4"
    assert seen_gets[1][0] == f"{expected_base}/v1/videos/generations/{JOB_ID}/download"


def test_status_and_download_require_deploy_id(client):
    assert client.get(STATUS_URL.format(job_id=JOB_ID)).status_code == 400
    assert client.get(DOWNLOAD_URL.format(job_id=JOB_ID)).status_code == 400


def test_status_and_download_propagate_upstream_404(
    client, monkeypatch, mock_video_deploy
):
    deploy_id = mock_video_deploy("wan2-i2v:20000/v1/videos/generations/i2v")
    monkeypatch.setattr(
        views.requests,
        "get",
        lambda *_args, **_kwargs: _mock_response(status_code=404, raise_http_error=True),
    )

    assert (
        client.get(STATUS_URL.format(job_id=JOB_ID), {"deploy_id": deploy_id}).status_code
        == 404
    )
    assert (
        client.get(
            DOWNLOAD_URL.format(job_id=JOB_ID), {"deploy_id": deploy_id}
        ).status_code
        == 404
    )
