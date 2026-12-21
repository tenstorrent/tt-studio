# SPDX-License-Identifier: Apache-2.0
#
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Hosts a v6 bundle's bare-metal server for TT Studio.

The engine is served on loopback (some bundles' run.sh can bind nothing else), so
this relays TT Studio's service port to it and records the server in a state file
that inference-api lists. Like a container's exit, the host's ends the engine too.
Started with --await-commit, it holds the engine back until its launcher writes
"commit" to its stdin, so a launcher that dies first (a cancelled deploy) leaves
neither an engine nor a host behind. The only engine it runs is ``tt-model serve``
for the bundle it is given, and it checks everything it is told before using it.
Stdlib only: it runs under the tt-model-manager interpreter and inference-api's.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

STATE_DIR = Path(__file__).resolve().parent.parent / ".artifacts" / "tt-model-servers"

# tt-model-manager's CLI. The runner starts the host with tt-model-manager's own
# interpreter, so this is the tt-model the runner itself uses.
ENGINE = str(Path(sys.executable).with_name("tt-model"))

# What a host may be told, as the runner checks it. A name never begins with "-", which
# a command would read as an option, and none holds a character shlex would quote.
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_REPO_ID = re.compile(rf"{_NAME.pattern}/{_NAME.pattern}")
_SERVER_ID = re.compile(r"[0-9a-f]+")
_DEVICES = re.compile(r"[0-9]+(?:,[0-9]+)*")
_PORT = re.compile(r"[0-9]{1,5}")

_CHUNK = 64 * 1024
_POLL_SECONDS = 1.0
# tt-model's own stop grace: time for an engine to close its mesh before a SIGKILL.
STOP_GRACE_SECONDS = 120
# What a launcher writes to a host's stdin to start its engine, and how long the
# host waits for it. The launcher commits within a poll or two of the host listing
# itself, so this only ever expires for a launcher that is stuck.
COMMIT = b"commit\n"
COMMIT_TIMEOUT_SECONDS = 120


def running_servers(state_dir: Path = STATE_DIR) -> List[Dict[str, Any]]:
    """The recorded servers whose host process is still alive."""
    servers = []
    for path in sorted(state_dir.glob("*.json")):
        try:
            server = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if _alive(server.get("pid"), server.get("id")):
            servers.append(server)
    return servers


def _argv(pid: Any) -> List[str]:
    """The command line of ``pid``; empty when no such process is visible."""
    try:
        pid = int(pid)
        return Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace").split("\0")
    except (TypeError, ValueError):
        return []
    except OSError:
        pass
    if Path("/proc/self").exists():  # procfs is mounted and has no such process
        return []
    try:  # no procfs (a macOS dev machine): ask ps instead
        done = subprocess.run(
            ["ps", "-ww", "-o", "command=", "-p", str(pid)],
            capture_output=True, text=True, timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    return done.stdout.split()


def servers_for_job(job_id: str, state_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    """The live servers the deploy job ``job_id`` started."""
    return [s for s in running_servers(state_dir or STATE_DIR) if s.get("job_id") == job_id]


def stop_servers(servers: List[Dict[str, Any]], timeout: float = STOP_GRACE_SECONDS + 30,
                 state_dir: Optional[Path] = None) -> bool:
    """SIGTERM each server's host, which ends its engine, and wait for them to exit.

    False when some are still alive after ``timeout``: they then still hold their
    chips and port.
    """
    state_dir = state_dir or STATE_DIR
    for server in servers:
        with contextlib.suppress(OSError):
            os.kill(server["pid"], signal.SIGTERM)
    pending = {s["id"] for s in servers}
    deadline = time.monotonic() + timeout
    while pending:
        pending &= {s["id"] for s in running_servers(state_dir)}
        if not pending or time.monotonic() >= deadline:
            break
        time.sleep(0.5)
    return not pending


def _alive(pid: Any, server_id: Any) -> bool:
    """Whether ``pid`` is still this server's host, not a reused pid."""
    return str(server_id) in _argv(pid)


def _group_members() -> List[int]:
    """The other processes in this host's process group."""
    pgrp, members = os.getpgrp(), []
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = stat.read_text().rsplit(")", 1)[1].split()
        except (OSError, IndexError):
            continue
        pid = int(stat.parent.name)
        # fields[0] is the state (a zombie is gone), fields[2] the process group.
        if pid != os.getpid() and fields[0] != "Z" and int(fields[2]) == pgrp:
            members.append(pid)
    return members


def _end_group(grace: float = STOP_GRACE_SECONDS) -> None:
    """Stop what the server left behind, as a container's exit would.

    An engine outlives a ``tt-model serve`` that is signalled directly, and would hold
    the chips with nothing listing it. Only as group leader: otherwise the group is
    someone else's.
    """
    if os.getpgrp() != os.getpid() or not _group_members():
        return
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    os.killpg(0, signal.SIGTERM)
    deadline = time.monotonic() + grace
    while _group_members() and time.monotonic() < deadline:
        time.sleep(0.5)
    for pid in _group_members():
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGKILL)


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while True:
            data = await reader.read(_CHUNK)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except OSError:
        pass
    finally:
        writer.close()


async def _committed(stopping: List[bool], timeout: float) -> bool:
    """Whether the launcher committed this server, rather than going away, running
    out of time or having the host stopped first.

    The launcher's end of the pipe closing without a commit is how its death
    (a cancelled deploy killing its runner) reaches the host.
    """
    loop = asyncio.get_running_loop()
    answer: asyncio.Future = loop.create_future()

    def settle(committed: bool) -> None:
        if not answer.done():
            answer.set_result(committed)

    def read() -> None:
        # The raw descriptor, not sys.stdin: a thread still blocked in the buffered
        # reader when the host exits aborts the interpreter as it finalizes.
        line = b""
        try:
            while not line.endswith(b"\n"):
                chunk = os.read(sys.stdin.fileno(), 64)
                if not chunk:  # the launcher's end closed
                    break
                line += chunk
        except (OSError, ValueError):
            line = b""
        with contextlib.suppress(RuntimeError):  # the host was already on its way out
            loop.call_soon_threadsafe(settle, line == COMMIT)

    threading.Thread(target=read, daemon=True).start()
    deadline = time.monotonic() + timeout
    while not answer.done() and not stopping and time.monotonic() < deadline:
        await asyncio.wait({answer}, timeout=0.1)
    return answer.done() and answer.result()


def _is_port(value: str) -> bool:
    return bool(_PORT.fullmatch(value)) and 1 <= int(value) <= 65535


def engine_command(repo_id: str, engine_port: str) -> List[str]:
    """``tt-model serve`` for the bundle ``repo_id`` on loopback ``engine_port``: the
    only command a host runs. Both are command-line tokens, checked again here."""
    if not _REPO_ID.fullmatch(repo_id) or not _is_port(engine_port):
        raise ValueError(f"invalid engine arguments: {repo_id!r} {engine_port!r}")
    return [
        ENGINE, "--verbose", "serve", repo_id, "--local-only", "--no-update-check",
        "--port", engine_port,
        "--host", "127.0.0.1",  # passed through to run.sh: only the relay is exposed
    ]


async def _host(args: argparse.Namespace) -> int:
    async def relay(client_reader, client_writer):
        try:
            engine_reader, engine_writer = await asyncio.open_connection(
                "127.0.0.1", args.engine_port
            )
        except OSError:
            client_writer.close()
            return
        await asyncio.gather(
            _pipe(client_reader, engine_writer), _pipe(engine_reader, client_writer)
        )

    # Bound before the engine starts, so a taken port fails the deploy rather than the chat.
    server = await asyncio.start_server(relay, "0.0.0.0", args.port)
    # Listed and stoppable before the server starts, so a stop never misses it.
    loop, stopping = asyncio.get_running_loop(), []
    loop.add_signal_handler(signal.SIGTERM, stopping.append, True)
    args.state_dir.mkdir(parents=True, exist_ok=True)
    state = args.state_dir / f"{args.id}.json"
    state.write_text(json.dumps({
        "id": args.id,
        "repo_id": args.repo_id,
        "name": args.name,
        "job_id": args.job_id or None,
        "pid": os.getpid(),
        "port": args.port,
        "engine_port": args.engine_port,
        "devices": [int(d) for d in args.devices.split(",") if d.strip()],
        "started_at": time.time(),
    }))
    try:
        if args.await_commit and not await _committed(stopping, args.commit_timeout):
            server.close()
            return 1  # no engine was started; the state file goes below
        # main() checked both to characters shlex leaves as they are, so quoting them
        # changes nothing; no value reaches the engine's command line unquoted.
        command = engine_command(shlex.quote(args.repo_id), shlex.quote(str(args.engine_port)))
        child = subprocess.Popen(command, stdin=subprocess.DEVNULL)
        loop.add_signal_handler(signal.SIGTERM, child.terminate)
        if stopping:
            child.terminate()
        try:
            while child.poll() is None:
                await asyncio.sleep(_POLL_SECONDS)
        finally:
            # Stop accepting, but don't wait for relayed connections first: a
            # client's keep-alive connection (TT Studio's own health checks) stays
            # open while the engine answers, so it would hold the engine, and the
            # chips, until the stop times out. Ending the engine closes them.
            server.close()
        _end_group()
    finally:
        state.unlink(missing_ok=True)
    return child.returncode


def _matching(pattern: re.Pattern, what: str, *, optional: bool = False) -> Callable[[str], str]:
    """An argparse type accepting only values that fully match ``pattern`` (or are
    empty, when ``optional``)."""
    def check(value: str) -> str:
        if not (optional and value == "") and not pattern.fullmatch(value):
            raise argparse.ArgumentTypeError(f"invalid {what}: {value!r}")
        return value
    return check


def _port(value: str) -> int:
    """An argparse type accepting a TCP port number, 1 to 65535."""
    if not _is_port(value):
        raise argparse.ArgumentTypeError(f"invalid port: {value!r}")
    return int(value)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="bare_metal", description=__doc__)
    parser.add_argument("--id", required=True, type=_matching(_SERVER_ID, "server id"))
    parser.add_argument("--repo-id", required=True, type=_matching(_REPO_ID, "repo id"))
    parser.add_argument("--name", required=True, type=_matching(_NAME, "name"))
    parser.add_argument("--port", type=_port, required=True)
    parser.add_argument("--engine-port", type=_port, required=True)
    parser.add_argument("--devices", default="",
                        type=_matching(_DEVICES, "device list", optional=True))
    parser.add_argument("--job-id", default="", type=_matching(_NAME, "job id", optional=True),
                        help="the deploy job that started this server, so cancelling it can find it")
    parser.add_argument("--await-commit", action="store_true",
                        help="start the engine only once the launcher writes 'commit' to stdin")
    parser.add_argument("--commit-timeout", type=float, default=COMMIT_TIMEOUT_SECONDS)
    parser.add_argument("--state-dir", type=Path, default=STATE_DIR)
    args = parser.parse_args(argv)
    return asyncio.run(_host(args))


if __name__ == "__main__":
    sys.exit(main())
