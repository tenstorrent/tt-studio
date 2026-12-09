# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Which catalog models already have their weights on disk, as the inference-api
reports it, and the endpoint the catalog reads it from.

Django is set up as in test_hf_lookup_view (every app's ``ready()`` stubbed), and
the module is skipped when the backend's environment isn't set.
"""
import asyncio
import importlib
import inspect
import json
import os
from contextlib import ExitStack
from unittest.mock import patch

import pytest

_REQUIRED_ENV = (
    "TT_STUDIO_ROOT",
    "HOST_PERSISTENT_STORAGE_VOLUME",
    "INTERNAL_PERSISTENT_STORAGE_VOLUME",
    "BACKEND_API_HOSTNAME",
)
if any(not os.environ.get(name) for name in _REQUIRED_ENV):
    pytest.skip("backend environment not set", allow_module_level=True)

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "api.settings")

import django  # noqa: E402
from django.apps import AppConfig, apps  # noqa: E402

_APPS_WITH_HOOKS = (
    "docker_control.apps",
    "model_control.apps",
    "vector_db_control.apps",
    "training_control.apps",
    "wakeword_control.apps",
    "workflow_control.apps",
)

if not apps.ready:
    with ExitStack() as stack:
        for name in _APPS_WITH_HOOKS:
            module = importlib.import_module(name)
            for _, cls in inspect.getmembers(module, inspect.isclass):
                if issubclass(cls, AppConfig) and "ready" in vars(cls):
                    stack.enter_context(patch.object(cls, "ready", lambda self: None))
        django.setup()

from django.test import RequestFactory  # noqa: E402

import requests  # noqa: E402

from docker_control import weights_on_disk  # noqa: E402
from docker_control.views import WeightsOnDiskView  # noqa: E402
from shared_config.model_config import model_implmentations  # noqa: E402
from shared_config.model_type_config import ModelTypes  # noqa: E402


class _Resp:
    def __init__(self, body, status=200):
        self.body, self.status_code = body, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        return self.body


def _a_cached_model():
    return next(
        (impl_id, impl)
        for impl_id, impl in model_implmentations.items()
        if impl.hf_model_id and impl.model_type == ModelTypes.CHAT
    )


def test_catalog_repos_leave_out_models_that_download_in_their_container():
    repos = weights_on_disk.catalog_repos()
    assert repos
    for impl_id in repos:
        assert model_implmentations[impl_id].model_type not in weights_on_disk.NOT_IN_HOST_CACHE
    audio = [
        i for i, impl in model_implmentations.items()
        if impl.model_type in (ModelTypes.SPEECH_RECOGNITION, ModelTypes.TTS)
    ]
    assert audio and not set(audio) & set(repos)


def test_states_are_mapped_back_to_catalog_ids():
    impl_id, impl = _a_cached_model()
    body = {"weights": {impl.hf_model_id: {"state": "complete", "bytes": 123}}}
    with patch.object(weights_on_disk.requests, "get", return_value=_Resp(body)) as get:
        result = weights_on_disk.weights_by_model()
    assert result["error"] is None
    assert result["models"][impl_id] == {"state": "complete", "bytes": 123}
    # every model sharing that repo gets the same answer; nothing else is reported
    assert all(
        model_implmentations[i].hf_model_id == impl.hf_model_id for i in result["models"]
    )
    url = get.call_args.args[0]
    assert url.endswith("/weights-status")
    sent = [value for key, value in get.call_args.kwargs["params"] if key == "repo"]
    assert impl.hf_model_id in sent and len(sent) == len(set(sent))


def test_unexpected_entries_are_ignored():
    impl_id, impl = _a_cached_model()
    body = {"weights": {impl.hf_model_id: {"state": "weird", "bytes": 1}}}
    with patch.object(weights_on_disk.requests, "get", return_value=_Resp(body)):
        assert weights_on_disk.weights_by_model()["models"] == {}
    body = {"weights": {impl.hf_model_id: {"state": "partial", "bytes": "lots"}}}
    with patch.object(weights_on_disk.requests, "get", return_value=_Resp(body)):
        assert weights_on_disk.weights_by_model()["models"][impl_id] == {"state": "partial", "bytes": 0}


def test_inference_api_down_is_not_an_error_for_the_catalog():
    with patch.object(
        weights_on_disk.requests, "get", side_effect=requests.ConnectionError("refused")
    ):
        result = weights_on_disk.weights_by_model()
    assert result["models"] == {} and result["error"]
    with patch.object(weights_on_disk.requests, "get", return_value=_Resp({}, status=404)):
        assert weights_on_disk.weights_by_model()["models"] == {}


def test_view_is_routed_and_returns_the_status():
    from django.urls import resolve

    assert resolve("/docker/weights-status/").func.view_class is WeightsOnDiskView
    body = {"models": {"x": {"state": "complete", "bytes": 1}}, "error": None}
    with patch.object(weights_on_disk, "weights_by_model", return_value=body):
        resp = asyncio.run(WeightsOnDiskView.as_view()(RequestFactory().get("/docker/weights-status/")))
    assert resp.status_code == 200
    assert json.loads(resp.content) == body
