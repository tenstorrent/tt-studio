# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""The host process that relays TT Studio's port to a v6 bundle's engine."""

import contextlib
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

_INFERENCE_API = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, _INFERENCE_API)

import bare_metal  # noqa: E402


def _host_argv(engine, *host_args):
    """A host's command line, with ``engine`` run in place of ``tt-model serve``.

    The host takes no command from its caller, so a test swaps its engine in from
    inside the host's own interpreter.
    """
    script = (
        f"import sys; sys.path.insert(0, {_INFERENCE_API!r}); import bare_metal; "
        f"bare_metal.engine_command = lambda repo_id, engine_port: {list(engine)!r}; "
        "sys.exit(bare_metal.main(sys.argv[1:]))"
    )
    return [sys.executable, "-c", script, *host_args]


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _echo_engine():
    """A loopback-only server standing in for the engine; returns its port."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()

    def serve():
        while True:
            conn, _ = listener.accept()
            with conn:
                conn.sendall(conn.recv(1024))

    threading.Thread(target=serve, daemon=True).start()
    return listener.getsockname()[1]


def _wait_for(predicate, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def test_running_servers_ignores_a_dead_or_reused_pid(tmp_path):
    (tmp_path / "gone.json").write_text(json.dumps({"id": "gone", "pid": 999999999}))
    # A live pid whose command line is not this server's host.
    (tmp_path / "reused.json").write_text(json.dumps({"id": "reused", "pid": 1}))
    assert bare_metal.running_servers(tmp_path) == []


def test_alive_means_this_servers_host_is_running_on_linux_and_macos(tmp_path):
    """Liveness is the host's command line carrying the server id: procfs on Linux,
    ps where there is none (a macOS dev machine), so records are trusted on both."""
    host = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "abc123"])
    try:
        assert _wait_for(lambda: bare_metal._alive(host.pid, "abc123"))
        assert not bare_metal._alive(host.pid, "someone-else")
        (tmp_path / "abc123.json").write_text(json.dumps({"id": "abc123", "pid": host.pid}))
        assert [s["id"] for s in bare_metal.running_servers(tmp_path)] == ["abc123"]
    finally:
        host.kill()
        host.wait()
    assert not bare_metal._alive(host.pid, "abc123")
    assert not bare_metal._alive(None, "abc123")
    assert not bare_metal._alive("not-a-pid", "abc123")


def test_host_relays_to_the_engine_and_records_itself_until_the_engine_exits(tmp_path):
    port = _free_port()
    host = subprocess.Popen(_host_argv(
        [sys.executable, "-c", "import time; time.sleep(3)"],
        "--id", "abc123", "--repo-id", "ns/m",
        "--name", "tt-model-m-default", "--port", str(port),
        "--engine-port", str(_echo_engine()), "--devices", "0,1",
        "--state-dir", str(tmp_path),
    ))
    try:
        assert _wait_for(lambda: bare_metal.running_servers(tmp_path))
        [server] = bare_metal.running_servers(tmp_path)
        assert (server["id"], server["port"], server["devices"]) == ("abc123", port, [0, 1])

        with socket.create_connection(("127.0.0.1", port)) as client:
            client.sendall(b"ping")
            assert client.recv(1024) == b"ping"

        assert host.wait(timeout=10) == 0
        assert bare_metal.running_servers(tmp_path) == []
        assert not (tmp_path / "abc123.json").exists()
    finally:
        host.kill()


def _start_host(tmp_path, command):
    """A host leading its own session, as the runner starts it."""
    return subprocess.Popen(_host_argv(
        command, "--id", "abc123", "--repo-id", "ns/m",
        "--name", "m", "--port", str(_free_port()), "--engine-port", "1",
        "--state-dir", str(tmp_path),
    ), start_new_session=True)


def _pid_alive(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def test_an_engine_left_behind_by_its_launcher_is_stopped(tmp_path):
    engine = tmp_path / "engine.pid"
    host = _start_host(tmp_path, ["sh", "-c", f"sleep 300 & echo $! > {engine}; exit 0"])
    try:
        assert host.wait(timeout=30) == 0
        assert not _pid_alive(int(engine.read_text()))
        assert not (tmp_path / "abc123.json").exists()
    finally:
        host.kill()


def test_stopping_the_host_stops_the_server(tmp_path):
    host = _start_host(tmp_path, [sys.executable, "-c", "import time; time.sleep(300)"])
    try:
        assert _wait_for(lambda: bare_metal.running_servers(tmp_path))
        host.terminate()
        assert host.wait(timeout=30) != 0  # the server died of the forwarded SIGTERM
        assert bare_metal.running_servers(tmp_path) == []
    finally:
        host.kill()


_KEEPALIVE_ENGINE = """
import socket, sys, threading
listener = socket.socket()
listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
listener.bind(("127.0.0.1", int(sys.argv[1])))
listener.listen()

def answer(conn):
    with conn:
        while data := conn.recv(1024):
            conn.sendall(data)

while True:
    conn, _ = listener.accept()
    threading.Thread(target=answer, args=(conn,), daemon=True).start()
"""


def test_a_kept_alive_client_connection_does_not_hold_up_a_stop(tmp_path):
    """TT Studio's backend keeps a keep-alive connection open to every deployed
    model. Stopping must still end the engine promptly instead of waiting for
    that connection to close, which it never does while the engine answers."""
    engine_py, engine_pid = tmp_path / "engine.py", tmp_path / "engine.pid"
    engine_py.write_text(_KEEPALIVE_ENGINE)
    port, engine_port = _free_port(), _free_port()
    # Like `tt-model serve`: dies on SIGTERM and leaves its engine running.
    launcher = f"{sys.executable} {engine_py} {engine_port} & echo $! > {engine_pid}; wait"
    host = subprocess.Popen(_host_argv(
        ["sh", "-c", launcher], "--id", "abc123", "--repo-id", "ns/m",
        "--name", "m", "--port", str(port), "--engine-port", str(engine_port),
        "--state-dir", str(tmp_path),
    ), start_new_session=True)
    client = None
    try:
        assert _wait_for(lambda: engine_pid.exists() and bare_metal.running_servers(tmp_path))

        def connected():
            nonlocal client
            try:
                client = socket.create_connection(("127.0.0.1", port), timeout=5)
                client.sendall(b"ping")
                return client.recv(1024) == b"ping"
            except OSError:
                return False

        assert _wait_for(connected)
        host.terminate()  # the client stays connected throughout
        host.wait(timeout=20)
        assert _wait_for(lambda: not _pid_alive(int(engine_pid.read_text())))
        assert bare_metal.running_servers(tmp_path) == []
    finally:
        if client is not None:
            client.close()
        host.kill()
        if engine_pid.exists():
            with contextlib.suppress(OSError):
                os.kill(int(engine_pid.read_text()), signal.SIGKILL)


def test_a_taken_port_fails_before_the_engine_starts(tmp_path):
    with socket.socket() as taken:
        taken.bind(("0.0.0.0", 0))
        taken.listen()
        marker = tmp_path / "started"
        host = subprocess.run(_host_argv(
            [sys.executable, "-c", f"open({str(marker)!r}, 'w')"],
            "--id", "ab", "--repo-id", "ns/m",
            "--name", "m", "--port", str(taken.getsockname()[1]), "--engine-port", "1",
            "--state-dir", str(tmp_path),
        ), capture_output=True, timeout=30)
    assert host.returncode != 0
    assert not marker.exists()
    assert list(tmp_path.glob("*.json")) == []


# An engine that proves it ran by writing a marker, then serves until killed.
_MARKING_ENGINE = (
    "import pathlib, sys, time; pathlib.Path(sys.argv[1]).write_text('ran'); time.sleep(300)"
)


def _launcher_host(tmp_path, marker, *extra, server_id="abc123", job_id="job1"):
    """A host started as the runner starts it: in its own session, holding the
    launcher's end of a pipe, and told to start the engine only once committed."""
    return subprocess.Popen(_host_argv(
        [sys.executable, "-c", _MARKING_ENGINE, str(marker)],
        "--id", server_id, "--repo-id", "ns/m",
        "--name", "m", "--port", str(_free_port()), "--engine-port", "1",
        "--job-id", job_id, "--await-commit", *extra, "--state-dir", str(tmp_path),
    ), stdin=subprocess.PIPE, start_new_session=True)


def _end_host(host):
    with contextlib.suppress(OSError):
        host.stdin.close()
    host.kill()
    host.wait()


def test_a_server_is_recorded_with_the_job_that_started_it(tmp_path):
    host = _launcher_host(tmp_path, tmp_path / "ran")
    try:
        assert _wait_for(lambda: bare_metal.running_servers(tmp_path))
        [server] = bare_metal.running_servers(tmp_path)
        assert server["job_id"] == "job1"
        assert [s["id"] for s in bare_metal.servers_for_job("job1", tmp_path)] == ["abc123"]
        assert bare_metal.servers_for_job("other", tmp_path) == []
    finally:
        _end_host(host)


def test_the_engine_starts_only_once_the_launcher_commits(tmp_path):
    marker = tmp_path / "ran"
    host = _launcher_host(tmp_path, marker)
    try:
        assert _wait_for(lambda: bare_metal.running_servers(tmp_path))
        time.sleep(0.5)
        assert not marker.exists()  # registered, and listed, but no engine yet
        host.stdin.write(b"commit\n")
        host.stdin.flush()
        assert _wait_for(marker.exists)
        assert host.poll() is None  # the launcher going away now does not stop it
        host.stdin.close()
        time.sleep(0.5)
        assert host.poll() is None
    finally:
        _end_host(host)


def test_a_launcher_that_dies_before_committing_leaves_no_engine(tmp_path):
    """The deploy was cancelled, or its runner crashed, while the host was starting:
    the engine must not be started for a deploy nobody is waiting on."""
    marker = tmp_path / "ran"
    host = _launcher_host(tmp_path, marker)
    try:
        assert _wait_for(lambda: bare_metal.running_servers(tmp_path))
        host.stdin.close()  # what the launcher's death does to its end of the pipe
        assert host.wait(timeout=20) == 1
        time.sleep(0.3)
        assert not marker.exists()
        assert bare_metal.running_servers(tmp_path) == []
        assert list(tmp_path.glob("*.json")) == []
    finally:
        _end_host(host)


def test_a_stop_before_the_commit_ends_the_host_without_an_engine(tmp_path):
    marker = tmp_path / "ran"
    host = _launcher_host(tmp_path, marker)
    try:
        assert _wait_for(lambda: bare_metal.running_servers(tmp_path))
        host.terminate()
        assert host.wait(timeout=20) == 1  # a clean exit, not the interpreter aborting
        assert not marker.exists()
        assert bare_metal.running_servers(tmp_path) == []
    finally:
        _end_host(host)


def test_a_launcher_that_never_commits_is_given_up_on(tmp_path):
    marker = tmp_path / "ran"
    host = _launcher_host(tmp_path, marker, "--commit-timeout", "1")
    try:
        assert host.wait(timeout=20) == 1  # stdin is still open: only the timeout ends it
        assert not marker.exists()
        assert bare_metal.running_servers(tmp_path) == []
    finally:
        _end_host(host)


def test_stopping_a_job_ends_its_servers_and_leaves_the_others(tmp_path):
    kept_marker, ended_marker = tmp_path / "kept", tmp_path / "ended"
    kept = _launcher_host(tmp_path, kept_marker, server_id="aaa1", job_id="job2")
    ended = _launcher_host(tmp_path, ended_marker, server_id="bbb2", job_id="job1")
    try:
        for host in (kept, ended):
            host.stdin.write(b"commit\n")
            host.stdin.flush()
        assert _wait_for(lambda: kept_marker.exists() and ended_marker.exists())
        assert _wait_for(lambda: len(bare_metal.running_servers(tmp_path)) == 2)

        assert bare_metal.stop_servers(bare_metal.servers_for_job("job1", tmp_path),
                                       state_dir=tmp_path) is True
        assert [s["id"] for s in bare_metal.running_servers(tmp_path)] == ["aaa1"]
        assert ended.wait(timeout=20) != 0
        assert kept.poll() is None
    finally:
        _end_host(kept)
        _end_host(ended)


def test_a_server_that_outlives_its_stop_is_reported(tmp_path, monkeypatch):
    server = {"id": "a", "pid": 42}
    monkeypatch.setattr(bare_metal, "running_servers", lambda state_dir=None: [server])
    monkeypatch.setattr(bare_metal.os, "kill", lambda pid, sig: None)
    assert bare_metal.stop_servers([server], timeout=0.2, state_dir=tmp_path) is False


def test_a_host_runs_tt_model_serve_for_its_bundle_and_nothing_else():
    assert bare_metal.engine_command("ns/m", "4242") == [
        str(Path(sys.executable).with_name("tt-model")), "--verbose", "serve", "ns/m",
        "--local-only", "--no-update-check", "--port", "4242", "--host", "127.0.0.1",
    ]


@pytest.mark.parametrize("repo_id, engine_port", [
    ("-ns/m", "4242"), ("ns/m;id", "4242"), ("'ns/m'", "4242"), ("ns", "4242"),
    ("ns/m", "0"), ("ns/m", "65536"), ("ns/m", "42 "), ("ns/m", "-1"),
])
def test_the_engine_command_takes_nothing_unchecked(repo_id, engine_port):
    with pytest.raises(ValueError):
        bare_metal.engine_command(repo_id, engine_port)


def test_the_host_starts_tt_model_from_its_own_interpreters_folder(tmp_path):
    """Unswapped, the host runs the tt-model beside the interpreter it was started with."""
    bin_dir, seen = tmp_path / "bin", tmp_path / "argv"
    bin_dir.mkdir()
    (bin_dir / "python").symlink_to(sys.executable)
    engine = bin_dir / "tt-model"
    engine.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$@\" > {seen}\n")
    engine.chmod(0o755)
    host = subprocess.run([
        str(bin_dir / "python"), bare_metal.__file__, "--id", "abc123", "--repo-id", "ns/m",
        "--name", "m", "--port", str(_free_port()), "--engine-port", "4242",
        "--state-dir", str(tmp_path / "state"),
    ], capture_output=True, timeout=30)
    assert host.returncode == 0, host.stderr
    assert seen.read_text().split("\n")[:-1] == [
        "--verbose", "serve", "ns/m", "--local-only", "--no-update-check",
        "--port", "4242", "--host", "127.0.0.1",
    ]


_VALID = ["--id", "abc123", "--repo-id", "ns/m", "--name", "m", "--port", "20000",
          "--engine-port", "4242", "--devices", "0,1", "--job-id", "job1"]


def _with(flag, value):
    """The valid arguments, but ``flag`` given ``value`` (as one ``--flag=value``)."""
    argv = list(_VALID)
    at = argv.index(flag)
    argv[at:at + 2] = [f"{flag}={value}"]
    return argv


@pytest.mark.parametrize("argv", [
    _with("--repo-id", "-ns/m"), _with("--repo-id", "ns/m --help"), _with("--repo-id", "ns"),
    _with("--id", "abc123/../x"), _with("--id", "not-hex"),
    _with("--name", "-m"), _with("--name", "m;id"), _with("--job-id", "-j"),
    _with("--port", "0"), _with("--port", "65536"), _with("--port", "http"),
    _with("--engine-port", "-1"), _with("--devices", "0,x"), _with("--devices", "-1"),
    _with("--devices", "0,"),
    [*_VALID, "--", "sh", "-c", "echo ran"],  # no command is taken any more
], ids=lambda argv: next((a for a in argv if "=" in a), "a trailing command"))
def test_a_host_refuses_what_it_was_not_meant_to_be_told(argv, tmp_path, capsys):
    with pytest.raises(SystemExit) as refused:
        bare_metal.main([*argv, "--state-dir", str(tmp_path)])
    assert refused.value.code == 2
    assert "error" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []
