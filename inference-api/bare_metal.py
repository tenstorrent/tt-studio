# SPDX-License-Identifier: Apache-2.0
#
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Hosts a v6 bundle's bare-metal server for TT Studio.

The engine is served on loopback (some bundles' run.sh can bind nothing else), so
this relays TT Studio's service port to it and records the server in a state file
that inference-api lists. Like a container's exit, the host's ends the engine too.
The only engine it runs is ``tt-model serve`` for the bundle it is given, and it
checks everything it is told before using it.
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


def _alive(pid: Any, server_id: Any) -> bool:
    """Whether ``pid`` is still this server's host, not a reused pid."""
    try:
        argv = Path(f"/proc/{int(pid)}/cmdline").read_bytes().decode(errors="replace")
    except (OSError, TypeError, ValueError):
        return False
    return str(server_id) in argv.split("\0")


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
        "pid": os.getpid(),
        "port": args.port,
        "engine_port": args.engine_port,
        "devices": [int(d) for d in args.devices.split(",") if d.strip()],
        "started_at": time.time(),
    }))
    try:
        # main() checked both to characters shlex leaves as they are, so quoting them
        # changes nothing; no value reaches the engine's command line unquoted.
        command = engine_command(shlex.quote(args.repo_id), shlex.quote(str(args.engine_port)))
        child = subprocess.Popen(command)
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
    parser.add_argument("--state-dir", type=Path, default=STATE_DIR)
    args = parser.parse_args(argv)
    return asyncio.run(_host(args))


if __name__ == "__main__":
    sys.exit(main())
