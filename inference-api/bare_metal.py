# SPDX-License-Identifier: Apache-2.0
#
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Hosts a v6 bundle's bare-metal server for TT Studio.

The engine is served on loopback (some bundles' run.sh can bind nothing else), so
this relays TT Studio's service port to it and records the server in a state file
that inference-api lists. Like a container's exit, the host's ends the engine too.
Stdlib only: it runs under the tt-model-manager interpreter and inference-api's.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

STATE_DIR = Path(__file__).resolve().parent.parent / ".artifacts" / "tt-model-servers"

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


async def _host(args: argparse.Namespace, command: List[str]) -> int:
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


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="bare_metal", description=__doc__)
    parser.add_argument("--id", required=True)
    parser.add_argument("--repo-id", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--engine-port", type=int, required=True)
    parser.add_argument("--devices", default="")
    parser.add_argument("--state-dir", type=Path, default=STATE_DIR)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("no server command given after --")
    return asyncio.run(_host(args, command))


if __name__ == "__main__":
    sys.exit(main())
