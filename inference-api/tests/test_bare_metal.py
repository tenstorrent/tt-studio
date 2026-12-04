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
          "--engine-port", "4242", "--devices", "0,1"]


def _with(flag, value):
    """The valid arguments, but ``flag`` given ``value`` (as one ``--flag=value``)."""
    argv = list(_VALID)
    at = argv.index(flag)
    argv[at:at + 2] = [f"{flag}={value}"]
    return argv


@pytest.mark.parametrize("argv", [
    _with("--repo-id", "-ns/m"), _with("--repo-id", "ns/m --help"), _with("--repo-id", "ns"),
    _with("--id", "abc123/../x"), _with("--id", "not-hex"),
    _with("--name", "-m"), _with("--name", "m;id"),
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
