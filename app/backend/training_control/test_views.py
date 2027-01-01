# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import importlib
import stat
import sys
from types import ModuleType, SimpleNamespace

import pytest


def _load_views(monkeypatch, tmp_path):
    class _DummyResponse:
        def __init__(self, data=None, status=200, **_kwargs):
            self.data = data
            self.status_code = status

    class _DummyLogger:
        def exception(self, *_args, **_kwargs):
            pass

        def warning(self, *_args, **_kwargs):
            pass

        def info(self, *_args, **_kwargs):
            pass

    django_http = ModuleType("django.http")
    django_http.HttpResponse = _DummyResponse
    django_http.JsonResponse = _DummyResponse
    django_http.StreamingHttpResponse = _DummyResponse
    monkeypatch.setitem(sys.modules, "django.http", django_http)

    django_utils_decorators = ModuleType("django.utils.decorators")
    django_utils_decorators.method_decorator = (
        lambda *_args, **_kwargs: (lambda obj: obj)
    )
    monkeypatch.setitem(
        sys.modules, "django.utils.decorators", django_utils_decorators
    )

    django_views = ModuleType("django.views")
    django_views.View = type(
        "View",
        (),
        {
            "dispatch": lambda self, request, *args, **kwargs: getattr(
                self, request.method.lower()
            )(request, *args, **kwargs)
        },
    )
    monkeypatch.setitem(sys.modules, "django.views", django_views)

    django_views_csrf = ModuleType("django.views.decorators.csrf")
    django_views_csrf.csrf_exempt = lambda func: func
    monkeypatch.setitem(sys.modules, "django.views.decorators.csrf", django_views_csrf)

    model_utils = ModuleType("model_control.model_utils")
    model_utils.get_deploy_cache = lambda: {}
    monkeypatch.setitem(sys.modules, "model_control.model_utils", model_utils)

    backend_config = ModuleType("shared_config.backend_config")
    backend_config.backend_config = SimpleNamespace(
        persistent_storage_volume="/tmp/tt-studio-test"
    )
    monkeypatch.setitem(sys.modules, "shared_config.backend_config", backend_config)

    logger_config = ModuleType("shared_config.logger_config")
    logger_config.get_logger = lambda _name: _DummyLogger()
    monkeypatch.setitem(sys.modules, "shared_config.logger_config", logger_config)

    model_config = ModuleType("shared_config.model_config")
    model_config.model_implmentations = []
    monkeypatch.setitem(sys.modules, "shared_config.model_config", model_config)

    model_type_config = ModuleType("shared_config.model_type_config")
    model_type_config.ModelTypes = SimpleNamespace(TRAINING="TRAINING")
    monkeypatch.setitem(
        sys.modules, "shared_config.model_type_config", model_type_config
    )

    user_config = ModuleType("shared_config.user_config")
    user_config.get_tts_api_key = lambda: None
    monkeypatch.setitem(sys.modules, "shared_config.user_config", user_config)

    # The real deployment store, on a file of its own. Re-imported so it picks up the
    # stubs above; monkeypatch puts back whatever other test modules had loaded.
    for name in ("docker_control.deployment_store", "docker_control.models"):
        monkeypatch.setitem(sys.modules, name, None)
        del sys.modules[name]
    store = importlib.import_module("docker_control.deployment_store")
    monkeypatch.setattr(store, "_STORE_PATH", tmp_path / "deployments.json")

    sys.modules.pop("training_control.views", None)
    package = sys.modules.get("training_control")
    if package is not None and hasattr(package, "views"):
        delattr(package, "views")
    return importlib.import_module("training_control.views")


@pytest.fixture
def views_module(monkeypatch, tmp_path):
    views = _load_views(monkeypatch, tmp_path)
    yield views
    sys.modules.pop("training_control.views", None)
    package = sys.modules.get("training_control")
    if package is not None and hasattr(package, "views"):
        delattr(package, "views")


class TestStageCustomDataset:
    def test_stages_dataset_into_training_volume(
        self, tmp_path, monkeypatch, views_module
    ):
        views = views_module
        datasets_dir = tmp_path / "datasets"
        volume_dir = tmp_path / "volume"
        datasets_dir.mkdir()
        volume_dir.mkdir()
        source = datasets_dir / "data.json"
        source.write_text('{"hello":"world"}', encoding="utf-8")

        monkeypatch.setattr(views, "_custom_datasets_dir", lambda: str(datasets_dir))
        monkeypatch.setattr(
            views, "_resolve_training_volume_dir", lambda impl: str(volume_dir)
        )
        monkeypatch.setattr(views.os, "chown", lambda *_args: None)

        container_path, error = views._stage_custom_dataset(
            SimpleNamespace(model_name="demo"), "data.json"
        )

        assert error is None
        assert container_path == f"{views.CONTAINER_CUSTOM_DATASETS_DIR}/data.json"
        assert (volume_dir / "custom_datasets" / "data.json").read_text(
            encoding="utf-8"
        ) == '{"hello":"world"}'

    def test_stages_eval_dataset_alongside_train(
        self, tmp_path, monkeypatch, views_module
    ):
        views = views_module
        datasets_dir = tmp_path / "datasets"
        volume_dir = tmp_path / "volume"
        datasets_dir.mkdir()
        volume_dir.mkdir()
        (datasets_dir / "train.json").write_text('[{"a":1}]', encoding="utf-8")
        (datasets_dir / "eval.json").write_text('[{"a":2}]', encoding="utf-8")

        monkeypatch.setattr(views, "_custom_datasets_dir", lambda: str(datasets_dir))
        monkeypatch.setattr(
            views, "_resolve_training_volume_dir", lambda impl: str(volume_dir)
        )
        monkeypatch.setattr(views.os, "chown", lambda *_args: None)

        impl = SimpleNamespace(model_name="demo")
        train_path, train_err = views._stage_custom_dataset(impl, "train.json")
        eval_path, eval_err = views._stage_custom_dataset(impl, "eval.json")

        assert train_err is None and eval_err is None
        assert train_path == f"{views.CONTAINER_CUSTOM_DATASETS_DIR}/train.json"
        assert eval_path == f"{views.CONTAINER_CUSTOM_DATASETS_DIR}/eval.json"
        assert (volume_dir / "custom_datasets" / "train.json").read_text(
            encoding="utf-8"
        ) == '[{"a":1}]'
        assert (volume_dir / "custom_datasets" / "eval.json").read_text(
            encoding="utf-8"
        ) == '[{"a":2}]'

    def test_rejects_destination_symlink(self, tmp_path, monkeypatch, views_module):
        views = views_module
        datasets_dir = tmp_path / "datasets"
        volume_dir = tmp_path / "volume"
        dest_dir = volume_dir / "custom_datasets"
        datasets_dir.mkdir()
        dest_dir.mkdir(parents=True)
        source = datasets_dir / "data.json"
        source.write_text('{"hello":"world"}', encoding="utf-8")
        sensitive = tmp_path / "sensitive.txt"
        sensitive.write_text("do not overwrite", encoding="utf-8")
        (dest_dir / "data.json").symlink_to(sensitive)

        monkeypatch.setattr(views, "_custom_datasets_dir", lambda: str(datasets_dir))
        monkeypatch.setattr(
            views, "_resolve_training_volume_dir", lambda impl: str(volume_dir)
        )
        monkeypatch.setattr(views.os, "chown", lambda *_args: None)

        container_path, error = views._stage_custom_dataset(
            SimpleNamespace(model_name="demo"), "data.json"
        )

        assert container_path is None
        assert error.status_code == 500
        assert sensitive.read_text(encoding="utf-8") == "do not overwrite"


class TestNormalizeDatasetRows:
    @pytest.mark.parametrize(
        "text",
        ["{}", "[{}]", '[{"prompt": "", "completion": ""}]', '[{"prompt": null}]'],
    )
    def test_rejects_datasets_without_content(self, text, views_module):
        rows, err = views_module._normalize_dataset_rows(text)
        assert rows is None
        assert "empty" in err

    def test_accepts_rows_with_content(self, views_module):
        rows, err = views_module._normalize_dataset_rows(
            '[{"prompt": "hi", "completion": ""}, {"prompt": "", "completion": ""}]'
        )
        assert err is None
        assert len(rows) == 2


class TestResolveColumnMapping:
    def test_infers_prompt_completion_for_alpaca(self, views_module):
        mapping, err = views_module._resolve_column_mapping(
            "alpaca", None, {"prompt", "completion"}
        )
        assert err is None
        assert mapping == {"instruction": "prompt", "output": "completion"}

    def test_identity_columns_need_no_mapping(self, views_module):
        mapping, err = views_module._resolve_column_mapping(
            "alpaca", None, {"instruction", "input", "output"}
        )
        assert err is None
        assert mapping is None

    def test_keeps_explicit_mapping_and_fills_the_rest(self, views_module):
        mapping, err = views_module._resolve_column_mapping(
            "alpaca", {"instruction": "question"}, {"question", "answer", "context"}
        )
        assert err is None
        assert mapping == {
            "instruction": "question",
            "output": "answer",
            "input": "context",
        }

    def test_rejects_when_required_field_unresolvable(self, views_module):
        mapping, err = views_module._resolve_column_mapping(
            "alpaca", None, {"foo", "bar"}
        )
        assert mapping is None
        assert "['instruction', 'output']" in err
        assert "['bar', 'foo']" in err

    def test_rejects_explicit_mapping_to_missing_column(self, views_module):
        mapping, err = views_module._resolve_column_mapping(
            "alpaca", {"output": "nope"}, {"prompt", "completion"}
        )
        assert mapping is None
        assert "'nope'" in err

    def test_unknown_template_passes_through(self, views_module):
        mapping, err = views_module._resolve_column_mapping(
            "other", {"a": "b"}, {"x"}
        )
        assert err is None
        assert mapping == {"a": "b"}


class TestClampStepFrequencies:
    def test_lowers_frequencies_above_total_steps(self, views_module):
        body = {
            "batch_size": 8,
            "num_epochs": 1,
            "max_steps": 100,
            "steps_freq": 10,
            "val_steps_freq": 25,
            "save_interval": 25,
        }
        total = views_module._clamp_step_frequencies(body, row_count=10)
        assert total == 1
        assert body["steps_freq"] == 1
        assert body["val_steps_freq"] == 1
        assert body["save_interval"] == 1

    def test_leaves_frequencies_within_range_and_disabled_alone(self, views_module):
        body = {
            "batch_size": 8,
            "num_epochs": 2,
            "steps_freq": 10,
            "val_steps_freq": 0,
            "save_interval": 25,
        }
        views_module._clamp_step_frequencies(body, row_count=400)  # 100 steps
        assert body["steps_freq"] == 10
        assert body["val_steps_freq"] == 0
        assert body["save_interval"] == 25

    def test_max_steps_caps_the_estimate(self, views_module):
        body = {"batch_size": 1, "num_epochs": 1, "max_steps": 5, "steps_freq": 10}
        assert views_module._clamp_step_frequencies(body, row_count=1000) == 5
        assert body["steps_freq"] == 5


class TestInspectCustomDataset:
    def test_reads_columns_and_row_count(self, tmp_path, monkeypatch, views_module):
        views = views_module
        (tmp_path / "d.json").write_text(
            '[{"prompt": "a", "completion": "b"}, {"prompt": "c", "extra": 1}]',
            encoding="utf-8",
        )
        monkeypatch.setattr(views, "_custom_datasets_dir", lambda: str(tmp_path))
        columns, count = views._inspect_custom_dataset("d.json")
        assert columns == {"prompt", "completion", "extra"}
        assert count == 2

    def test_missing_dataset_returns_none(self, tmp_path, monkeypatch, views_module):
        monkeypatch.setattr(
            views_module, "_custom_datasets_dir", lambda: str(tmp_path)
        )
        assert views_module._inspect_custom_dataset("nope.json") == (None, None)


class _FakeHttpResponse:
    def __init__(self, status_code, body=None, reason=""):
        self.status_code = status_code
        self.ok = status_code < 400
        self.reason = reason
        self._body = body

    def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body

    def raise_for_status(self):
        pass


MERGED_CHECKPOINTS = {
    "merged_checkpoints": [
        {"merge_id": "m1", "source_job_id": "t1", "path": "/vol/merged_models/a-m1"},
        {"merge_id": "m2", "source_job_id": "t1", "path": "/vol/merged_models/a-m2"},
        {"merge_id": "m3", "source_job_id": "t2", "path": "/vol/merged_models/b-m3"},
    ]
}


@pytest.fixture
def serving_setup(monkeypatch, views_module):
    """Point the guard at one deployment serving merge m2 (a child of job t1)."""
    views = views_module
    docker_utils = ModuleType("docker_control.docker_utils")
    docker_utils.get_training_host_volume = lambda: "/vol"
    monkeypatch.setitem(sys.modules, "docker_control.docker_utils", docker_utils)
    monkeypatch.setattr(views.backend_config, "tt_inference_api_url", "http://api", raising=False)
    monkeypatch.setattr(
        views,
        "get_deploy_cache",
        lambda: {"c1": {"name": "llama-ft", "host_weights_dir": "/vol/merged_models/a-m2/"}},
    )
    monkeypatch.setattr(
        views.requests, "get", lambda *_a, **_k: _FakeHttpResponse(200, MERGED_CHECKPOINTS)
    )
    return views


def _record_deployment(status, host_weights_dir):
    """Save a deployment record the way DeployView does before a container exists."""
    from docker_control.models import ModelDeployment

    ModelDeployment.objects.create(
        container_id="imgpull_1",
        container_name="Llama-3.1-8B-Instruct",
        model_name="Llama-3.1-8B-Instruct",
        status=status,
        host_weights_dir=host_weights_dir,
    )


class TestProxyDelete:
    def test_passes_through_no_content(self, monkeypatch, views_module):
        monkeypatch.setattr(
            views_module.requests, "delete", lambda *_a, **_k: _FakeHttpResponse(204)
        )
        resp = views_module._proxy_delete("http://c/v1/jobs/j1")
        assert resp.status_code == 204
        assert resp.data is None

    def test_relays_fastapi_detail_as_error(self, monkeypatch, views_module):
        conflict = _FakeHttpResponse(409, {"detail": "Only terminal jobs can be deleted"})
        monkeypatch.setattr(views_module.requests, "delete", lambda *_a, **_k: conflict)
        resp = views_module._proxy_delete("http://c/v1/jobs/j1")
        assert resp.status_code == 409
        assert resp.data == {"error": "Only terminal jobs can be deleted"}

    def test_falls_back_to_reason_without_json(self, monkeypatch, views_module):
        missing = _FakeHttpResponse(404, reason="Not Found")
        monkeypatch.setattr(views_module.requests, "delete", lambda *_a, **_k: missing)
        assert views_module._proxy_delete("http://c").data == {"error": "Not Found"}


class TestDeploymentsServingJob:
    def test_matches_merge_job_and_its_training_job(self, serving_setup):
        assert serving_setup._deployments_serving_job("m2") == ["llama-ft"]
        assert serving_setup._deployments_serving_job("t1") == ["llama-ft"]

    def test_ignores_unrelated_jobs(self, serving_setup):
        assert serving_setup._deployments_serving_job("m1") == []
        assert serving_setup._deployments_serving_job("t2") == []

    def test_skips_scan_when_nothing_serves_merged_weights(self, monkeypatch, views_module):
        monkeypatch.setattr(views_module, "get_deploy_cache", lambda: {"c1": {"name": "base"}})
        monkeypatch.setattr(views_module.requests, "get", lambda *_a, **_k: pytest.fail("scanned"))
        assert views_module._deployments_serving_job("t1") == []

    def test_counts_a_deployment_that_is_still_starting(self, monkeypatch, serving_setup):
        monkeypatch.setattr(serving_setup, "get_deploy_cache", lambda: {})
        _record_deployment("starting", "/vol/merged_models/a-m2/")
        assert serving_setup._deployments_serving_job("m2") == ["Llama-3.1-8B-Instruct"]
        assert serving_setup._deployments_serving_job("t1") == ["Llama-3.1-8B-Instruct"]
        assert serving_setup._deployments_serving_job("m1") == []

    @pytest.mark.parametrize("status", ["stopped", "dead", "exited"])
    def test_ignores_a_deployment_that_has_ended(self, monkeypatch, serving_setup, status):
        monkeypatch.setattr(serving_setup, "get_deploy_cache", lambda: {})
        _record_deployment(status, "/vol/merged_models/a-m2")
        assert serving_setup._deployments_serving_job("m2") == []

    def test_lists_a_running_deployment_once(self, serving_setup):
        _record_deployment("running", "/vol/merged_models/a-m2")
        assert serving_setup._deployments_serving_job("m2") == ["llama-ft"]


class TestTrainingJobDelete:
    def test_blocks_delete_while_merged_model_is_starting(self, monkeypatch, serving_setup):
        views = serving_setup
        monkeypatch.setattr(views, "get_deploy_cache", lambda: {})
        monkeypatch.setattr(
            views, "_find_training_container", lambda _id: ({"internal_url": "c:7000"}, None)
        )
        monkeypatch.setattr(views.requests, "delete", lambda *_a, **_k: pytest.fail("deleted"))
        _record_deployment("starting", "/vol/merged_models/a-m2")
        resp = views.TrainingJobDetailView().delete(SimpleNamespace(GET={}), "m2")
        assert resp.status_code == 409
        assert "Llama-3.1-8B-Instruct" in resp.data["error"]

    def test_blocks_delete_while_merged_model_is_deployed(self, monkeypatch, serving_setup):
        views = serving_setup
        monkeypatch.setattr(
            views, "_find_training_container", lambda _id: ({"internal_url": "c:7000"}, None)
        )
        monkeypatch.setattr(views.requests, "delete", lambda *_a, **_k: pytest.fail("deleted"))
        request = SimpleNamespace(GET={})
        resp = views.TrainingJobDetailView().delete(request, "t1")
        assert resp.status_code == 409
        assert "llama-ft" in resp.data["error"]

    def test_quotes_job_id_into_a_single_path_segment(self, monkeypatch, serving_setup):
        views = serving_setup
        monkeypatch.setattr(
            views, "_find_training_container", lambda _id: ({"internal_url": "c:7000"}, None)
        )
        urls = []
        monkeypatch.setattr(
            views.requests,
            "delete",
            lambda url, **_k: urls.append(url) or _FakeHttpResponse(204),
        )
        request = SimpleNamespace(GET={})
        views.TrainingJobDetailView().delete(request, "abc?force=1")
        views.TrainingJobDetailView().delete(request, "a/b")
        assert urls == ["http://c:7000/v1/jobs/abc%3Fforce%3D1", "http://c:7000/v1/jobs/a%2Fb"]

    @pytest.mark.parametrize("job_id", [".", ".."])
    def test_rejects_dot_segment_job_ids(self, monkeypatch, views_module, job_id):
        views = views_module
        monkeypatch.setattr(views.requests, "delete", lambda *_a, **_k: pytest.fail("deleted"))
        request = SimpleNamespace(method="DELETE", GET={})
        resp = views.TrainingJobDetailView().dispatch(request, job_id=job_id)
        assert resp.status_code == 400

    def test_rejects_dot_segment_ckpt_id(self, monkeypatch, views_module):
        views = views_module
        monkeypatch.setattr(views.requests, "post", lambda *_a, **_k: pytest.fail("merged"))
        request = SimpleNamespace(method="POST", GET={}, body=b"")
        resp = views.TrainingCheckpointMergeView().dispatch(request, job_id="t1", ckpt_id="..")
        assert resp.status_code == 400

    def test_delete_cancelling_without_force_relays_409(self, monkeypatch, serving_setup):
        views = serving_setup
        monkeypatch.setattr(
            views, "_find_training_container", lambda _id: ({"internal_url": "c:7000"}, None)
        )
        conflict = _FakeHttpResponse(
            409, {"detail": "Only terminal jobs can be deleted; job 'j1' is cancelling"}
        )
        monkeypatch.setattr(views.requests, "delete", lambda *_a, **_k: conflict)
        request = SimpleNamespace(GET={})
        resp = views.TrainingJobDetailView().delete(request, "j1")
        assert resp.status_code == 409
        assert "Only terminal jobs can be deleted" in resp.data["error"]

    def test_delete_cancelling_with_force_records_tombstone(
        self, monkeypatch, serving_setup, tmp_path
    ):
        views = serving_setup
        monkeypatch.setattr(views.backend_config, "persistent_storage_volume", str(tmp_path))
        monkeypatch.setattr(
            views, "_find_training_container", lambda _id: ({"internal_url": "c:7000"}, None)
        )
        conflict = _FakeHttpResponse(
            409, {"detail": "Only terminal jobs can be deleted; job 'j1' is cancelling"}
        )
        monkeypatch.setattr(views.requests, "delete", lambda *_a, **_k: conflict)
        request = SimpleNamespace(GET={"force": "true"})
        resp = views.TrainingJobDetailView().delete(request, "j1")
        assert resp.status_code == 200
        assert resp.data == {"status": "deleted", "reconciled": True}
        assert views._read_tombstoned_jobs() == {"j1"}

    def test_jobs_list_filters_tombstoned_jobs(
        self, monkeypatch, serving_setup, tmp_path
    ):
        views = serving_setup
        monkeypatch.setattr(views.backend_config, "persistent_storage_volume", str(tmp_path))
        views._tombstone_job("j1")
        monkeypatch.setattr(
            views, "_find_training_container", lambda _id: ({"internal_url": "c:7000"}, None)
        )
        jobs_payload = [
            {"id": "j1", "status": "cancelling"},
            {"id": "j2", "status": "completed"},
        ]
        monkeypatch.setattr(
            views.requests, "get", lambda *_a, **_k: _FakeHttpResponse(200, jobs_payload)
        )
        request = SimpleNamespace(GET={})
        resp = views.TrainingJobsListView().get(request)
        assert resp.status_code == 200
        assert resp.data == [{"id": "j2", "status": "completed"}]

    def test_job_detail_get_returns_404_for_tombstoned_job(
        self, monkeypatch, serving_setup, tmp_path
    ):
        views = serving_setup
        monkeypatch.setattr(views.backend_config, "persistent_storage_volume", str(tmp_path))
        views._tombstone_job("j1")
        request = SimpleNamespace(GET={})
        resp = views.TrainingJobDetailView().get(request, "j1")
        assert resp.status_code == 404
        assert "not found" in resp.data["error"]

    def test_tombstone_prunes_at_cap(self, monkeypatch, serving_setup, tmp_path):
        views = serving_setup
        monkeypatch.setattr(views.backend_config, "persistent_storage_volume", str(tmp_path))
        for i in range(5):
            views._tombstone_job(f"job-{i}", max_entries=3)
        assert views._read_tombstoned_jobs() == {"job-2", "job-3", "job-4"}

    def test_concurrent_tombstones_are_not_lost(self, monkeypatch, serving_setup, tmp_path):
        import threading

        views = serving_setup
        monkeypatch.setattr(views.backend_config, "persistent_storage_volume", str(tmp_path))
        threads = [
            threading.Thread(target=views._tombstone_job, args=(f"job-{i}",))
            for i in range(20)
        ]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        assert views._read_tombstoned_jobs() == {f"job-{i}" for i in range(20)}


class TestCustomDatasetsDir:
    def test_creates_training_volume_with_sticky_world_writable_mode(
        self, tmp_path, monkeypatch, views_module
    ):
        views = views_module
        monkeypatch.setattr(
            views.backend_config, "persistent_storage_volume", str(tmp_path)
        )

        datasets_dir = views._custom_datasets_dir()

        training_root = tmp_path / views.TRAINING_VOLUME_SUBDIR
        assert datasets_dir == str(training_root / "custom_datasets")
        assert stat.S_IMODE(training_root.stat().st_mode) == 0o1777
        assert stat.S_IMODE((training_root / "custom_datasets").stat().st_mode) == 0o700

    def test_repairs_existing_training_volume_mode(
        self, tmp_path, monkeypatch, views_module
    ):
        views = views_module
        monkeypatch.setattr(
            views.backend_config, "persistent_storage_volume", str(tmp_path)
        )
        training_root = tmp_path / views.TRAINING_VOLUME_SUBDIR
        training_root.mkdir(mode=0o755)
        training_root.chmod(0o755)

        views._custom_datasets_dir()

        assert stat.S_IMODE(training_root.stat().st_mode) == 0o1777
