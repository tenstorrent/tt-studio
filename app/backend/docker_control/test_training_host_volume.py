# SPDX-License-Identifier: Apache-2.0
#
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import importlib
import stat
import sys
from types import ModuleType, SimpleNamespace

import pytest


def _load_docker_utils(monkeypatch, tmp_path):
    class _DummyLogger:
        def info(self, *_a, **_k):
            pass

        def warning(self, *_a, **_k):
            pass

        def error(self, *_a, **_k):
            pass

    monkeypatch.setitem(sys.modules, "requests", ModuleType("requests"))

    board_services = ModuleType("board_control.services")
    board_services.SystemResourceService = SimpleNamespace()
    monkeypatch.setitem(sys.modules, "board_control.services", board_services)

    django_cache = ModuleType("django.core.cache")
    django_cache.caches = {}
    monkeypatch.setitem(sys.modules, "django.core.cache", django_cache)

    backend_cfg_mod = ModuleType("shared_config.backend_config")
    backend_cfg_mod.backend_config = SimpleNamespace(
        persistent_storage_volume=str(tmp_path),
        host_peristent_storage_volume="/host/storage",
        backend_cache_root=str(tmp_path / "backend_volume"),
        tt_inference_api_url="http://localhost:8001",
    )
    monkeypatch.setitem(sys.modules, "shared_config.backend_config", backend_cfg_mod)

    for mod_name, attrs in (
        ("shared_config.coding_agent_config", {"has_thinking_toggle": None, "is_coding_agent_eligible": None}),
        ("shared_config.device_config", {"DeviceConfigurations": SimpleNamespace()}),
        ("shared_config.community_model_config", {"community_impl_from_deployment": None}),
        ("shared_config.external_model_config", {"build_external_model_impl": None}),
        ("shared_config.logger_config", {"get_logger": lambda _n: _DummyLogger()}),
        (
            "shared_config.model_config",
            {
                "_impl_selector": None,
                "model_implmentations": {},
                "pick_impl_for_container": None,
            },
        ),
        (
            "shared_config.model_overrides",
            {
                "MEDIA_IMAGE_OVERRIDES": {},
                "TRACE_REGION_OVERRIDES": {},
                "VLLM_MESH_SPEC_FALLBACK": {},
            },
        ),
        ("shared_config.model_type_config", {"ModelTypes": SimpleNamespace(TRAINING="TRAINING")}),
        ("docker_control.artifact_resolution", {
            "resolve_artifact_ref": None,
            "resolve_override_docker_image": None,
            "training_image_override": None,
        }),
        ("docker_control.docker_control_client", {
            "get_docker_client": None,
            "is_service_unreachable": None,
        }),
        ("docker_control.models", {"ModelDeployment": SimpleNamespace()}),
    ):
        mod = ModuleType(mod_name)
        for k, v in attrs.items():
            setattr(mod, k, v)
        monkeypatch.setitem(sys.modules, mod_name, mod)

    sys.modules.pop("docker_control.docker_utils", None)
    pkg = sys.modules.get("docker_control")
    if pkg is not None and hasattr(pkg, "docker_utils"):
        delattr(pkg, "docker_utils")
    return importlib.import_module("docker_control.docker_utils")


@pytest.fixture
def docker_utils_module(monkeypatch, tmp_path):
    mod = _load_docker_utils(monkeypatch, tmp_path)
    yield mod
    sys.modules.pop("docker_control.docker_utils", None)
    pkg = sys.modules.get("docker_control")
    if pkg is not None and hasattr(pkg, "docker_utils"):
        delattr(pkg, "docker_utils")


class TestGetTrainingHostVolume:
    def test_creates_training_volume_with_sticky_world_writable_mode(
        self, tmp_path, docker_utils_module
    ):
        host_path = docker_utils_module.get_training_host_volume()

        assert host_path == "/host/storage/training_volume"
        training_dir = tmp_path / "training_volume"
        assert stat.S_IMODE(training_dir.stat().st_mode) == 0o1777

    def test_repairs_existing_training_volume_with_restrictive_mode(
        self, tmp_path, docker_utils_module
    ):
        # Simulates /training opening first and leaving training_volume at 0755.
        training_dir = tmp_path / "training_volume"
        training_dir.mkdir(mode=0o755)
        training_dir.chmod(0o755)

        host_path = docker_utils_module.get_training_host_volume()

        assert host_path == "/host/storage/training_volume"
        assert stat.S_IMODE(training_dir.stat().st_mode) == 0o1777

    def test_skips_chmod_when_training_volume_already_sticky_world_writable(
        self, tmp_path, monkeypatch, docker_utils_module
    ):
        training_dir = tmp_path / "training_volume"
        training_dir.mkdir()
        training_dir.chmod(0o1777)

        import shared_config.training_volume as training_volume_mod

        called = []
        monkeypatch.setattr(
            training_volume_mod.os,
            "chmod",
            lambda *args, **kwargs: called.append((args, kwargs)),
        )

        host_path = docker_utils_module.get_training_host_volume(strict=True)

        assert host_path == "/host/storage/training_volume"
        assert called == []

    def test_strict_raises_actionable_error_when_chmod_fails(
        self, tmp_path, monkeypatch, docker_utils_module
    ):
        training_dir = tmp_path / "training_volume"
        training_dir.mkdir()
        training_dir.chmod(0o755)

        import shared_config.training_volume as training_volume_mod

        def _deny_chmod(*_args, **_kwargs):
            raise PermissionError("Operation not permitted")

        monkeypatch.setattr(training_volume_mod.os, "chmod", _deny_chmod)

        # Non-strict mode warns and still returns the path for read-only callers.
        assert (
            docker_utils_module.get_training_host_volume(strict=False)
            == "/host/storage/training_volume"
        )

        with pytest.raises(RuntimeError, match="sudo chmod 1777 /host/storage/training_volume"):
            docker_utils_module.get_training_host_volume(strict=True)
