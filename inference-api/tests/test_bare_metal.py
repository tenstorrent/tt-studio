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

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bare_metal  # noqa: E402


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
    host = subprocess.Popen([
        sys.executable, bare_metal.__file__, "--id", "abc123", "--repo-id", "ns/m",
        "--name", "tt-model-m-default", "--port", str(port),
        "--engine-port", str(_echo_engine()), "--devices", "0,1",
        "--state-dir", str(tmp_path),
        "--", sys.executable, "-c", "import time; time.sleep(3)",
    ])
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
    return subprocess.Popen([
        sys.executable, bare_metal.__file__, "--id", "abc123", "--repo-id", "ns/m",
        "--name", "m", "--port", str(_free_port()), "--engine-port", "1",
        "--state-dir", str(tmp_path), "--", *command,
    ], start_new_session=True)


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
    host = subprocess.Popen([
        sys.executable, bare_metal.__file__, "--id", "abc123", "--repo-id", "ns/m",
        "--name", "m", "--port", str(port), "--engine-port", str(engine_port),
        "--state-dir", str(tmp_path), "--", "sh", "-c", launcher,
    ], start_new_session=True)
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
        host = subprocess.run([
            sys.executable, bare_metal.__file__, "--id", "x", "--repo-id", "ns/m",
            "--name", "m", "--port", str(taken.getsockname()[1]), "--engine-port", "1",
            "--state-dir", str(tmp_path),
            "--", sys.executable, "-c", f"open({str(marker)!r}, 'w')",
        ], capture_output=True, timeout=30)
    assert host.returncode != 0
    assert not marker.exists()
    assert list(tmp_path.glob("*.json")) == []
