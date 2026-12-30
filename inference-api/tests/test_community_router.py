# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Tests for how the community router reads the bridge's output.

The bridge's stdout is the only channel between tt-model-manager and TT Studio, so
these cover the two ways that channel can go wrong: extra output around the JSON, and
an error event whose message has to reach the user intact.
"""

import asyncio
import json
import re
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bare_metal  # noqa: E402
import community  # noqa: E402

_is_verified_bundle = community.is_verified_bundle


@pytest.fixture(autouse=True)
def _every_stub_bundle_is_verified(monkeypatch):
    monkeypatch.setattr(community, "is_verified_bundle", lambda repo_id: True)


@pytest.fixture(autouse=True)
def followed(monkeypatch):
    """Record container-log follows instead of running `docker logs`."""
    calls = []
    monkeypatch.setattr(
        community, "follow_container_log", lambda name, path: calls.append((name, path))
    )
    return calls


def _run_route(router):
    return next(r for r in router.routes if r.path == "/community/run")


class TestLastJsonLine:
    def test_returns_the_final_object(self):
        text = "\n".join([
            "some tool wrote here",
            json.dumps({"event": "stage", "progress": 10}),
            json.dumps({"event": "result", "status": "success"}),
        ])
        assert community._last_json_line(text)["event"] == "result"

    def test_none_when_there_is_no_json(self):
        assert community._last_json_line("") is None
        assert community._last_json_line("garbage\n") is None

    def test_ignores_non_object_json(self):
        # A bare list or scalar is not a result document.
        assert community._last_json_line("[1, 2]\n3\n") is None


class TestErrorDetail:
    def test_flattens_message_detail_and_first_action(self):
        message = community._error_detail({
            "message": "you do not have access",
            "detail": "the repo is gated",
            "actions": ["accept the terms", "log in"],
        })
        assert "you do not have access" in message
        assert "the repo is gated" in message
        assert "accept the terms" in message
        # Only the first action: the rest would bury the actionable one in a toast.
        assert "log in" not in message

    def test_survives_a_bare_event(self):
        assert community._error_detail({}) == "community model operation failed"


class TestRouter:
    def test_exposes_the_expected_surface(self):
        router = community.create_community_router(
            progress_store={}, log_store={}, progress_lock=threading.Lock(),
            max_log_messages=10,
        )
        paths = {route.path for route in router.routes}
        assert paths == {
            "/community/status",
            "/community/models",
            "/community/models/{repo_id:path}",
            "/community/run",
            "/community/servers",
            "/community/stop",
        }

    def test_run_request_does_not_wait_for_ready_by_default(self):
        request = community.CommunityRunRequest(repo_id="ns/name")
        assert request.wait_ready is False

    def test_inspect_route_passes_catalog_and_bundled_fallbacks(self, monkeypatch, tmp_path):
        enriched = tmp_path / "community_catalog_enriched.json"
        bundled = tmp_path / "community_catalog_bundled.json"
        enriched.write_text("{}")
        bundled.write_text("{}")
        monkeypatch.setattr(community, "_CATALOG_LOCAL", enriched)
        monkeypatch.setattr(community, "_CATALOG_BUNDLED", bundled)
        recorded = []
        monkeypatch.setattr(
            community, "_run_query",
            lambda args: recorded.append(args) or {"event": "bundle", "task": "text-to-image"},
        )
        router = community.create_community_router(
            progress_store={}, log_store={}, progress_lock=threading.Lock(),
            max_log_messages=10,
        )
        route = next(r for r in router.routes if r.path == "/community/models/{repo_id:path}")
        result = asyncio.run(route.endpoint("changh95/qwen-image-2.1-p150"))
        assert result["task"] == "text-to-image"
        assert recorded == [[
            "inspect", "changh95/qwen-image-2.1-p150",
            "--catalog", str(enriched),
            "--previous", str(bundled),
        ]]


class TestDriveServe:
    """The NDJSON stream is mapped into the shared job stores by a background thread.

    Driven with a stub runner rather than tt-model-manager: what is under test is the
    translation, and the real thing would need a board and ten minutes.
    """

    STUB = """
import json, sys
for event in [
    {"event": "stage", "stage": "model_preparation", "progress": 10, "message": "Installing…"},
    {"event": "log", "level": "INFO", "message": "loading image"},
    {"event": "warning", "message": "could not connect to tt_studio_network"},
    {"event": "started", "container_name": "tt-model-x-default", "container_id": "abc123", "port": 7001},
    {"event": "result", "status": "success", "container_name": "tt-model-x-default", "container_id": "abc123", "port": 7001},
]:
    print(json.dumps(event), flush=True)
"""

    FAILING_STUB = """
import json, sys
print(json.dumps({"event": "stage", "stage": "initialization", "progress": 2, "message": "Resolving…"}), flush=True)
print(json.dumps({"event": "error", "message": "you do not have access", "detail": "gated"}), flush=True)
sys.exit(1)
"""

    # Records the argv it was handed beside itself, so a test can assert what the
    # router actually asked tt-model-manager to do.
    ARGV_STUB = """
import json, sys
open(sys.argv[0] + ".argv.json", "w").write(json.dumps(sys.argv[1:]))
print(json.dumps({"event": "result", "status": "success"}), flush=True)
"""

    def _drive(self, tmp_path, monkeypatch, script, request=None, log_dir=None):
        """Run one deploy against a stub runner; return its progress record and logs."""
        runner = tmp_path / "stub_runner.py"
        runner.write_text(script)
        monkeypatch.setattr(community, "RUNNER", str(runner))
        monkeypatch.setattr(community, "runner_python", lambda: sys.executable)

        progress_store: dict = {}
        log_store: dict = {}
        router = community.create_community_router(
            progress_store=progress_store, log_store=log_store,
            progress_lock=threading.Lock(), max_log_messages=50,
            deployment_log_dir=log_dir,
        )
        # Reached through the route it backs, so the test drives the same closure the
        # app does rather than a copy of it.
        run_route = next(r for r in router.routes if r.path == "/community/run")
        response = asyncio.run(
            run_route.endpoint(request or community.CommunityRunRequest(repo_id="ns/name"))
        )
        job_id = response["job_id"]

        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if progress_store[job_id].get("status") in ("completed", "error"):
                break
            time.sleep(0.02)
        return progress_store[job_id], list(log_store[job_id])

    def test_success_reaches_completed_with_the_container(self, tmp_path, monkeypatch):
        progress, logs = self._drive(tmp_path, monkeypatch, self.STUB)
        assert progress["status"] == "completed"
        assert progress["stage"] == "complete"
        assert progress["progress"] == 100
        # The backend swaps the job id for this container id when the job completes.
        assert progress["container_id"] == "abc123"
        assert progress["container_name"] == "tt-model-x-default"
        messages = [entry["message"] for entry in logs]
        assert "loading image" in messages
        assert any(entry["level"] == "WARNING" for entry in logs)

    def _serve_argv(self, tmp_path, monkeypatch, request):
        self._drive(tmp_path, monkeypatch, self.ARGV_STUB, request)
        return json.loads((tmp_path / "stub_runner.py.argv.json").read_text())

    def test_device_ids_are_passed_to_the_runner(self, tmp_path, monkeypatch):
        argv = self._serve_argv(
            tmp_path, monkeypatch,
            community.CommunityRunRequest(
                repo_id="ns/name", profile="default", service_port=7002, device_ids=[2, 3]
            ),
        )
        assert argv[:2] == ["serve", "ns/name"]
        # tt-model's own spelling: one comma-separated --device-id.
        assert argv[argv.index("--device-id") + 1] == "2,3"

    def test_the_runner_is_told_which_job_it_serves(self, tmp_path, monkeypatch):
        argv = self._serve_argv(
            tmp_path, monkeypatch, community.CommunityRunRequest(repo_id="ns/name")
        )
        # So a v6 bundle's host can record it, and a cancel of the job can find the host.
        assert re.fullmatch(r"[0-9a-f]{8}", argv[argv.index("--job-id") + 1])

    def test_no_wait_ready_means_no_boot_watch(self, tmp_path, monkeypatch):
        argv = self._serve_argv(
            tmp_path, monkeypatch, community.CommunityRunRequest(repo_id="ns/name")
        )
        assert "--wait-ready" not in argv

    def test_no_device_ids_leaves_the_pick_to_tt_model_manager(self, tmp_path, monkeypatch):
        argv = self._serve_argv(
            tmp_path, monkeypatch, community.CommunityRunRequest(repo_id="ns/name")
        )
        assert "--device-id" not in argv

    def test_error_event_becomes_a_terminal_error(self, tmp_path, monkeypatch):
        progress, logs = self._drive(tmp_path, monkeypatch, self.FAILING_STUB)
        assert progress["status"] == "error"
        assert progress["stage"] == "error"
        assert "you do not have access" in progress["message"]
        assert "gated" in progress["message"]
        assert any(entry["level"] == "ERROR" for entry in logs)


class TestCancelServe:
    """A cancel ends a serve still installing, so it cannot start a container later."""

    STUB = """
import json, sys, time
if sys.argv[1] == "stop":
    open(sys.argv[0] + ".stop", "w").write(" ".join(sys.argv[2:]))
    print(json.dumps({"event": "result", "status": "success"}), flush=True)
    sys.exit(0)
print(json.dumps({"event": "stage", "stage": "model_preparation", "progress": 10, "message": "Installing…"}), flush=True)
time.sleep(60)
"""

    def test_cancel_ends_the_serve_and_stops_the_bundle(self, tmp_path, monkeypatch):
        runner = tmp_path / "stub_runner.py"
        runner.write_text(self.STUB)
        monkeypatch.setattr(community, "RUNNER", str(runner))
        monkeypatch.setattr(community, "runner_python", lambda: sys.executable)
        progress_store: dict = {}
        router = community.create_community_router(
            progress_store=progress_store, log_store={},
            progress_lock=threading.Lock(), max_log_messages=50,
        )
        run_route = next(r for r in router.routes if r.path == "/community/run")
        job_id = asyncio.run(run_route.endpoint(
            community.CommunityRunRequest(repo_id="ns/name", profile="p150")
        ))["job_id"]

        deadline = time.monotonic() + 10
        while progress_store[job_id].get("progress") != 10 and time.monotonic() < deadline:
            time.sleep(0.02)
        process = community._serves[job_id]["process"]

        assert community.cancel_serve(job_id) is True
        assert process.poll() is not None
        assert (tmp_path / "stub_runner.py.stop").read_text() == "ns/name --profile p150"
        deadline = time.monotonic() + 5
        while job_id in community._serves and time.monotonic() < deadline:
            time.sleep(0.02)
        assert progress_store[job_id].get("status") not in ("completed", "error")

    def test_unknown_job_is_not_a_community_serve(self):
        assert community.cancel_serve("nope") is False

    def test_a_cancel_before_the_runner_starts_keeps_it_from_starting(self, tmp_path, monkeypatch):
        runner = tmp_path / "stub_runner.py"
        runner.write_text(TestDriveServe.ARGV_STUB)
        monkeypatch.setattr(community, "RUNNER", str(runner))
        monkeypatch.setattr(community, "runner_python", lambda: sys.executable)
        # Hold the worker thread so the cancel lands between the response and the runner.
        held = []
        monkeypatch.setattr(
            community.threading, "Thread", lambda **kw: held.append(kw) or _NoStart()
        )
        progress_store: dict = {}
        router = community.create_community_router(
            progress_store=progress_store, log_store={},
            progress_lock=threading.Lock(), max_log_messages=50,
        )
        job_id = asyncio.run(_run_route(router).endpoint(
            community.CommunityRunRequest(repo_id="ns/name")
        ))["job_id"]

        assert community.cancel_serve(job_id) is True
        held[0]["target"](*held[0]["args"])
        assert not (tmp_path / "stub_runner.py.argv.json").exists()
        assert job_id not in community._serves
        assert progress_store[job_id]["status"] == "starting"

    SIGKILL_STUB = """
import json, os, signal, sys, time
from pathlib import Path
if sys.argv[1] == "stop":
    print(json.dumps({"event": "result", "status": "success"}), flush=True)
    sys.exit(0)
signal.signal(signal.SIGTERM, signal.SIG_IGN)
staging = Path(os.environ["STUB_STAGING"])
staging.mkdir(parents=True, exist_ok=True)
(staging / "partial.bin").write_bytes(b"data")
print(json.dumps({"event": "staging", "path": str(staging)}), flush=True)
print(json.dumps({"event": "stage", "stage": "model_preparation", "progress": 10, "message": "Installing…"}), flush=True)
time.sleep(60)
"""

    CRASH_STUB = """
import json, os, sys
from pathlib import Path
staging = Path(os.environ["STUB_STAGING"])
staging.mkdir(parents=True, exist_ok=True)
(staging / "partial.bin").write_bytes(b"data")
print(json.dumps({"event": "staging", "path": str(staging)}), flush=True)
sys.exit(1)
"""

    def test_cancel_cleans_staging_even_if_runner_needs_sigkill(self, tmp_path, monkeypatch):
        staging = tmp_path / "tt-studio-bundle-stuck"
        monkeypatch.setenv("STUB_STAGING", str(staging))
        monkeypatch.setattr(community, "_CANCEL_GRACE_SECONDS", 0.1)
        runner = tmp_path / "stub_runner.py"
        runner.write_text(self.SIGKILL_STUB)
        monkeypatch.setattr(community, "RUNNER", str(runner))
        monkeypatch.setattr(community, "runner_python", lambda: sys.executable)

        progress_store: dict = {}
        router = community.create_community_router(
            progress_store=progress_store, log_store={},
            progress_lock=threading.Lock(), max_log_messages=50,
        )
        job_id = asyncio.run(_run_route(router).endpoint(
            community.CommunityRunRequest(repo_id="ns/name")
        ))["job_id"]

        deadline = time.monotonic() + 10
        while progress_store[job_id].get("progress") != 10 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert staging.exists()

        assert community.cancel_serve(job_id) is True
        assert not staging.exists()

    def test_drive_serve_cleans_staging_after_uncancelled_crash(self, tmp_path, monkeypatch):
        staging = tmp_path / "tt-studio-bundle-crash"
        monkeypatch.setenv("STUB_STAGING", str(staging))
        runner = tmp_path / "stub_runner.py"
        runner.write_text(self.CRASH_STUB)
        monkeypatch.setattr(community, "RUNNER", str(runner))
        monkeypatch.setattr(community, "runner_python", lambda: sys.executable)

        progress_store: dict = {}
        router = community.create_community_router(
            progress_store=progress_store, log_store={},
            progress_lock=threading.Lock(), max_log_messages=50,
        )
        job_id = asyncio.run(_run_route(router).endpoint(
            community.CommunityRunRequest(repo_id="ns/name")
        ))["job_id"]

        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if progress_store[job_id].get("status") == "error" and job_id not in community._serves:
                break
            time.sleep(0.02)
        assert progress_store[job_id].get("status") == "error"
        assert not staging.exists()


class TestCancelHostedServer:
    """A v6 bundle's server runs on the host, in a session of its own that a cancel of
    the runner does not reach. Cancelling the deploy has to end it wherever the deploy
    had got to, including once it had finished."""

    # Stands in for tt_model_runner's _serve_thin: starts a real host with a long-lived
    # fake engine, waits for it to be listed, then commits it (or, for HANG, never does).
    RUNNER = """
import json, pathlib, subprocess, sys, time
sys.path.insert(0, {api_dir!r})
import bare_metal

state_dir = pathlib.Path({state_dir!r})

argv = sys.argv[1:]
if argv[0] == "stop":
    print(json.dumps({{"event": "result", "status": "success"}}), flush=True)
    sys.exit(0)
job_id = argv[argv.index("--job-id") + 1]
engine = [
    sys.executable, "-c",
    "import pathlib, sys, time; pathlib.Path(sys.argv[1]).write_text('ran'); time.sleep(300)",
    {marker!r},
]
# The host, with this engine swapped in for tt-model serve.
host_script = (
    "import sys; sys.path.insert(0, %r); import bare_metal; "
    "bare_metal.engine_command = lambda repo_id, engine_port: %r; "
    "sys.exit(bare_metal.main(sys.argv[1:]))" % ({api_dir!r}, engine)
)
host = subprocess.Popen([
    sys.executable, "-c", host_script, "--id", "5e" + job_id, "--repo-id", "ns/m",
    "--name", "m", "--port", {port!r}, "--engine-port", "1", "--job-id", job_id,
    "--await-commit", "--state-dir", str(state_dir),
], stdin=subprocess.PIPE, stdout=sys.stderr, stderr=subprocess.STDOUT, start_new_session=True)
while not bare_metal.servers_for_job(job_id, state_dir):
    time.sleep(0.05)
print(json.dumps({{"event": "stage", "stage": "container_setup", "progress": 60, "message": "listed"}}), flush=True)
if {hang!r}:
    time.sleep(60)
host.stdin.write(bare_metal.COMMIT)
host.stdin.close()
ev = {{"container_name": "m", "container_id": "5e" + job_id, "port": 1}}
print(json.dumps({{"event": "started", "bare_metal": True, **ev}}), flush=True)
print(json.dumps({{"event": "result", "status": "success", **ev}}), flush=True)
"""

    @pytest.fixture
    def deploy(self, tmp_path, monkeypatch):
        state_dir = tmp_path / "servers"
        marker = tmp_path / "engine-ran"
        monkeypatch.setattr(bare_metal, "STATE_DIR", state_dir)
        monkeypatch.setattr(community, "runner_python", lambda: sys.executable)
        progress_store: dict = {}
        router = community.create_community_router(
            progress_store=progress_store, log_store={}, progress_lock=threading.Lock(),
            max_log_messages=50,
        )
        started = []

        def go(hang=False):
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = str(sock.getsockname()[1])
            runner = tmp_path / "stub_runner.py"
            runner.write_text(self.RUNNER.format(
                api_dir=str(Path(__file__).resolve().parent.parent), port=port,
                state_dir=str(state_dir), marker=str(marker), hang=hang,
            ))
            monkeypatch.setattr(community, "RUNNER", str(runner))
            job_id = asyncio.run(_run_route(router).endpoint(
                community.CommunityRunRequest(repo_id="ns/m")
            ))["job_id"]
            started.append(job_id)
            return job_id, progress_store

        yield go, state_dir, marker
        for job_id in started:  # whatever a failing test left running
            for server in bare_metal.servers_for_job(job_id, state_dir):
                bare_metal.stop_servers([server], timeout=10, state_dir=state_dir)

    @staticmethod
    def _wait(predicate, timeout=15):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.05)
        return False

    def test_a_cancel_once_the_deploy_finished_stops_the_server_it_started(self, deploy):
        go, state_dir, marker = deploy
        job_id, progress = go()
        assert self._wait(lambda: progress[job_id].get("status") == "completed")
        assert self._wait(marker.exists)  # the engine is up, and the job long since popped
        assert job_id not in community._serves

        assert community.cancel_serve(job_id) is True

        assert bare_metal.running_servers(state_dir) == []
        assert list(state_dir.glob("*.json")) == []

    def test_a_cancel_before_the_engine_is_committed_leaves_no_engine(self, deploy):
        go, state_dir, marker = deploy
        job_id, progress = go(hang=True)
        assert self._wait(lambda: progress[job_id].get("progress") == 60)  # host listed

        assert community.cancel_serve(job_id) is True

        assert self._wait(lambda: bare_metal.running_servers(state_dir) == [])
        time.sleep(0.5)
        assert not marker.exists()

    def test_a_server_that_will_not_stop_fails_the_cancel(self, monkeypatch):
        server = {"id": "a", "pid": 42, "job_id": "job9"}
        monkeypatch.setattr(bare_metal, "servers_for_job", lambda job_id, state_dir=None: [server])
        monkeypatch.setattr(bare_metal, "stop_servers", lambda servers, **kw: False)
        with pytest.raises(HTTPException) as failed:
            community.cancel_serve("job9")
        # Still running, so still holding its chips: the caller must not report it gone.
        assert failed.value.status_code == 500

    def test_a_finished_job_with_nothing_running_is_not_a_community_serve(self, monkeypatch):
        monkeypatch.setattr(bare_metal, "servers_for_job", lambda job_id, state_dir=None: [])
        assert community.cancel_serve("job9") is False


class _NoStart:
    def start(self):
        pass


class TestVerifiedCatalog:
    """inference-api runs the container, so it refuses unverified bundles itself."""

    def _catalog(self, tmp_path, monkeypatch, repos):
        path = tmp_path / "catalog.json"
        path.write_text(json.dumps({"bundles": [{"repo": r, "manifest": {}} for r in repos]}))
        monkeypatch.setattr(community, "_CATALOG_LOCAL", path)
        monkeypatch.setattr(community, "is_verified_bundle", _is_verified_bundle)
        monkeypatch.setattr(community, "runner_python", lambda: sys.executable)

    def test_reads_the_catalog_rows_repo_field(self, tmp_path, monkeypatch):
        self._catalog(tmp_path, monkeypatch, ["ns/listed"])
        assert community.is_verified_bundle("ns/listed") is True
        assert community.is_verified_bundle("ns/other") is False

    def test_run_refuses_an_unverified_bundle(self, tmp_path, monkeypatch):
        self._catalog(tmp_path, monkeypatch, ["ns/listed"])
        router = community.create_community_router(
            progress_store={}, log_store={}, progress_lock=threading.Lock(),
            max_log_messages=10,
        )
        with pytest.raises(HTTPException) as refused:
            asyncio.run(_run_route(router).endpoint(
                community.CommunityRunRequest(repo_id="ns/other")
            ))
        assert refused.value.status_code == 403
        assert not community._serves

    def test_run_accepts_an_unverified_bundle_on_opt_in(self, tmp_path, monkeypatch):
        self._catalog(tmp_path, monkeypatch, [])
        monkeypatch.setattr(community.threading, "Thread", lambda **kw: _NoStart())
        router = community.create_community_router(
            progress_store={}, log_store={}, progress_lock=threading.Lock(),
            max_log_messages=10,
        )
        response = asyncio.run(_run_route(router).endpoint(
            community.CommunityRunRequest(repo_id="ns/other", allow_unverified=True)
        ))
        community._serves.pop(response["job_id"])
        assert response["status"] == "success"


class TestStop:
    """A stop can take minutes, and must neither stall the server nor be cut short."""

    SLOW_STOP = """
import json, sys, time
time.sleep(1)
print(json.dumps({"event": "result", "status": "success", "argv": sys.argv[1:]}), flush=True)
"""

    def _stop_route(self, tmp_path, monkeypatch):
        runner = tmp_path / "stub_runner.py"
        runner.write_text(self.SLOW_STOP)
        monkeypatch.setattr(community, "RUNNER", str(runner))
        monkeypatch.setattr(community, "runner_python", lambda: sys.executable)
        router = community.create_community_router(
            progress_store={}, log_store={}, progress_lock=threading.Lock(),
            max_log_messages=10,
        )
        return next(r for r in router.routes if r.path == "/community/stop")

    def test_the_event_loop_keeps_serving_while_a_stop_runs(self, tmp_path, monkeypatch):
        route = self._stop_route(tmp_path, monkeypatch)

        async def scenario():
            ticks = 0

            async def health_checks():
                nonlocal ticks
                while True:
                    await asyncio.sleep(0.05)
                    ticks += 1

            ticker = asyncio.create_task(health_checks())
            result = await route.endpoint(
                community.CommunityStopRequest(repo_id="ns/name", profile="p150")
            )
            ticker.cancel()
            return result, ticks

        result, ticks = asyncio.run(scenario())
        assert result["argv"] == ["stop", "ns/name", "--profile", "p150"]
        # Blocked, the ticker would not run once during the runner's one-second stop.
        assert ticks >= 5

    def test_stop_outlasts_tt_model_managers_own_stop_and_reset(self, monkeypatch):
        seen = {}

        def fake_run(argv, **kwargs):
            seen["timeout"] = kwargs["timeout"]
            return subprocess.CompletedProcess(argv, 0, stdout='{"event": "result"}\n', stderr="")

        monkeypatch.setattr(community, "runner_python", lambda: sys.executable)
        monkeypatch.setattr(community.subprocess, "run", fake_run)
        community.stop_bundle("ns/name")
        # docker stop --timeout 120, then up to 180 s of mesh reset.
        assert seen["timeout"] > 120 + 180


class TestDownloadProgress:
    """``download`` events land on the progress record in inference-api's own shape."""

    # Stops mid-download, so the record is read while the counters are live.
    DOWNLOADING = """
import json, sys
print(json.dumps({"event": "download", "weights_repo": "org/w", "weights_cached": True}), flush=True)
print(json.dumps({"event": "download", "stage": "pulling_image", "message": "Pulling Docker Image...", "weights_repo": "tt-model/x:1", "downloaded_bytes": 5, "total_bytes": 10, "speed_bps": 1.0, "eta_seconds": 5.0, "expects_weights": True}), flush=True)
print(json.dumps({"event": "error", "message": "stop here"}), flush=True)
sys.exit(1)
"""

    FINISHED = """
import json
print(json.dumps({"event": "download", "stage": "model_preparation", "message": "Downloading weights", "weights_repo": "org/w", "downloaded_bytes": 10, "total_bytes": 10}), flush=True)
print(json.dumps({"event": "stage", "stage": "container_setup", "progress": 60, "message": "Starting…"}), flush=True)
print(json.dumps({"event": "result", "status": "success", "container_name": "c", "container_id": "i"}), flush=True)
"""

    def test_byte_counters_are_copied(self, tmp_path, monkeypatch):
        progress, logs = TestDriveServe()._drive(tmp_path, monkeypatch, self.DOWNLOADING)
        assert progress["downloaded_bytes"] == 5
        assert progress["total_bytes"] == 10
        assert progress["weights_repo"] == "tt-model/x:1"
        # The stage-less cached event sets its flag without touching the stage.
        assert progress["weights_cached"] is True
        assert not any("Pulling" in entry["message"] for entry in logs)

    def test_the_next_stage_clears_the_counters(self, tmp_path, monkeypatch):
        progress, _ = TestDriveServe()._drive(tmp_path, monkeypatch, self.FINISHED)
        assert progress["status"] == "completed"
        assert "downloaded_bytes" not in progress
        assert progress["weights_repo"] == "org/w"


class TestDeploymentLog:
    """A deploy's log outlives the deploy, in the directory the logs browser lists."""

    STUB = """
import json, sys
print(json.dumps({"event": "stage", "stage": "container_setup", "progress": 60, "message": "Starting…"}), flush=True)
print(json.dumps({"event": "log", "level": "INFO", "message": "engine line one"}), flush=True)
print("this went to stderr, as tt-model-manager's own output does", file=sys.stderr, flush=True)
print(json.dumps({"event": "result", "status": "success", "container_name": "tt-model-x", "container_id": "abc", "port": 7000}), flush=True)
"""

    # Exits non-zero having said nothing on stdout: the reason exists only in what it
    # printed, which is the case the log tail has to answer for.
    SILENT_FAILURE_STUB = """
import sys
print("FileNotFoundError: weights snapshot is not a local snapshot", file=sys.stderr, flush=True)
sys.exit(1)
"""

    def _drive(self, tmp_path, monkeypatch, script, log_dir):
        return TestDriveServe()._drive(tmp_path, monkeypatch, script, log_dir=log_dir)

    def _only_log(self, log_dir):
        files = list(log_dir.glob("*.log"))
        assert len(files) == 1, files
        return files[0]

    def test_the_log_is_written_where_every_consumer_looks(self, tmp_path, monkeypatch):
        log_dir = tmp_path / "model_run_logs"
        progress, _ = self._drive(tmp_path, monkeypatch, self.STUB, log_dir)
        log = self._only_log(log_dir)
        # Discovered by listing the directory for *.log, so the suffix matters.
        assert log.name.startswith("model_run_")
        assert log.name.endswith(".log")
        assert progress["log_file"] == str(log)

    def test_the_containers_output_follows_into_the_log(self, tmp_path, monkeypatch, followed):
        # The counterpart of tt-inference-server's docker log file: the backend records
        # it as the deployment's workflow log, which outlives the container.
        log_dir = tmp_path / "model_run_logs"
        progress, _ = self._drive(tmp_path, monkeypatch, TestDriveServe.STUB, log_dir)
        log = self._only_log(log_dir)
        assert followed == [("tt-model-x-default", log)]
        assert progress["docker_log_file_path"] == str(log)

    def test_the_log_holds_the_events_and_the_runners_own_output(self, tmp_path, monkeypatch):
        log_dir = tmp_path / "model_run_logs"
        self._drive(tmp_path, monkeypatch, self.STUB, log_dir)
        body = self._only_log(log_dir).read_text()
        assert "deploying ns/name" in body
        assert "engine line one" in body
        assert "Starting" in body
        # stderr is redirected into the same file: a pipe nobody drains until exit
        # would deadlock a long weights download.
        assert "this went to stderr" in body

    def test_a_silent_failure_is_explained_from_the_log(self, tmp_path, monkeypatch):
        log_dir = tmp_path / "model_run_logs"
        progress, logs = self._drive(tmp_path, monkeypatch, self.SILENT_FAILURE_STUB, log_dir)
        assert progress["status"] == "error"
        assert "FileNotFoundError" in progress["message"]
        assert any(entry["level"] == "ERROR" for entry in logs)

    def test_no_log_dir_configured_still_deploys(self, tmp_path, monkeypatch):
        # Persistence is an addition, not a dependency.
        progress, _ = self._drive(tmp_path, monkeypatch, self.STUB, None)
        assert progress["status"] == "completed"
        assert "log_file" not in progress


class TestDeploymentLogPath:
    def test_a_hub_id_becomes_a_usable_filename(self, tmp_path):
        path = community.deployment_log_path(tmp_path, "ns/some-model", "p300x2")
        assert "/" not in path.name.replace(".log", "")
        assert "ns-some-model" in path.name
        assert "p300x2" in path.name

    def test_no_profile_is_named_default(self, tmp_path):
        path = community.deployment_log_path(tmp_path, "ns/model", None)
        assert "default" in path.name

    def test_the_directory_is_created(self, tmp_path):
        target = tmp_path / "nested" / "model_run_logs"
        community.deployment_log_path(target, "ns/model", "p150")
        assert target.is_dir()


class TestFollowContainerLog:
    def test_appends_the_containers_output_and_outlives_the_caller(self, tmp_path, monkeypatch):
        log = tmp_path / "deploy.log"
        log.write_text("deploy event\n")
        launched = {}

        def popen(argv, **kwargs):
            launched.update(argv=argv, **kwargs)
            kwargs["stdout"].write("container line\n")

        monkeypatch.setattr(community.subprocess, "Popen", popen)
        # The real function, not the autouse stub.
        follow = TestFollowContainerLog.__dict__["_real"]
        follow("tt-model-x", log)
        assert launched["argv"] == ["docker", "logs", "--follow", "tt-model-x"]
        assert launched["start_new_session"] is True
        assert log.read_text() == "deploy event\ncontainer line\n"

    _real = staticmethod(community.follow_container_log)
