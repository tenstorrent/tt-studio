# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Wiring of the Hugging Face lookup endpoint and the catalog listing it shares.

Django is set up here with every app's ``ready()`` hook stubbed out, so these
run without the Chroma server, Docker or the board those hooks reach for. When
the backend's environment (``TT_STUDIO_ROOT`` and friends) isn't set, the module
is skipped.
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

from docker_control import hf_lookup  # noqa: E402
from docker_control.views import ContainersView, HfLookupView  # noqa: E402

FAKE_TOKEN = "hf_fake_token_for_tests_only"
ROWS = [
    {"id": "official-8b", "hf_model_id": "Owner/Model", "is_compatible": True},
    {"id": "other", "hf_model_id": "someone/else", "is_compatible": True},
]
FACTS = {"exists": True, "gated": False, "has_access": True, "error": None}


@pytest.fixture(autouse=True)
def _no_other_sources(monkeypatch):
    """No tt-cli and no community bundles unless a test sets them up."""
    monkeypatch.setattr(hf_lookup, "fetch_community_bundles", lambda repo, token: ([], None))
    monkeypatch.setattr(
        hf_lookup, "fetch_tt_cli_matches", lambda repo: {"available": False, "models": []}
    )


def _get(path):
    view = HfLookupView.as_view()
    return asyncio.run(view(RequestFactory().get(path)))


def test_view_returns_matches_and_facts_without_the_token():
    with (
        patch.object(ContainersView, "catalog_rows", staticmethod(lambda: ROWS)),
        patch.object(hf_lookup, "cached_hf_facts", return_value=dict(FACTS)) as facts,
        patch("shared_config.user_config.get_hf_token", return_value=FAKE_TOKEN),
    ):
        resp = _get("/docker/hf-lookup/?repo=https://hf.co/owner/model")
    assert resp.status_code == 200
    body = json.loads(resp.content)
    assert body["repo"] == "owner/model"
    assert [m["id"] for m in body["matches"]] == ["official-8b"]
    assert body["hf"] == FACTS
    facts.assert_called_once_with("owner/model", FAKE_TOKEN)
    assert FAKE_TOKEN not in resp.content.decode()


def test_view_rejects_bad_input():
    with patch.object(ContainersView, "catalog_rows") as rows:
        resp = _get("/docker/hf-lookup/?repo=../../etc")
    assert resp.status_code == 400
    assert json.loads(resp.content)["error"]
    rows.assert_not_called()


def test_view_is_routed():
    from django.urls import resolve

    assert resolve("/docker/hf-lookup/").func.view_class is HfLookupView


def test_containers_view_still_lists_catalog_rows():
    with patch.object(ContainersView, "catalog_rows", staticmethod(lambda: ROWS)):
        resp = ContainersView.as_view()(RequestFactory().get("/docker/get_containers/"))
    assert resp.status_code == 200
    assert resp.data == ROWS


def test_hardware_labels_fit():
    from docker_control.views import _hardware_labels_fit

    assert _hardware_labels_fit(["p300x2"], "P300x2") is True
    assert _hardware_labels_fit(["n150", "p300x2"], "P300x2") is True
    assert _hardware_labels_fit(["n150"], "P300x2") is False
    assert _hardware_labels_fit(["blackhole_galaxy"], "P300x2") is None
    assert _hardware_labels_fit(["p300x2"], "unknown") is None
    assert _hardware_labels_fit([], "P300x2") is None


def test_hardware_labels_fit_grants_the_mesh_swap_to_vllm_only():
    from docker_control.views import _hardware_labels_fit

    # A p150x4 build on a P300x2: vLLM swaps meshes, a tt-dit app doesn't.
    assert _hardware_labels_fit(["p150x4"], "P300x2", vllm=True) is True
    assert _hardware_labels_fit(["p150x4"], "P300x2", vllm=False) is False
    assert _hardware_labels_fit(["p150x4"], "P300x2", vllm=None) is None
