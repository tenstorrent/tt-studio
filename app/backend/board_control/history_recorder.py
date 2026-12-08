# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Background recorder feeding :mod:`board_control.history`.

One daemon thread per server process samples the board every
``HARDWARE_HISTORY_INTERVAL_S`` seconds (default 10, bounded 5-300). It reads
chips through ``SystemResourceService.get_device_state()``, so it shares that
method's cache: tt-smi runs at most once per cache window (~30s) no matter how
often the recorder or the Hardware page asks, and never while a reset runs.
Samples between tt-smi runs carry the last reading.

Started from ``api/asgi.py`` only, so management commands (``migrate``) and
tests never start it. With no board or no tt-smi it records nothing and the
endpoints return empty data. The history is saved to the backend volume every
couple of minutes and at clean shutdown.
"""

import atexit
import os
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Optional

from shared_config.logger_config import get_logger

from .history import DEFAULT_INTERVAL_S, History, clamp_interval

logger = get_logger(__name__)

HISTORY_FILENAME = "hardware_history.json"
SAVE_EVERY_S = 120
# How long to wait before sampling again after the board reports a bad state,
# so the recorder doesn't keep re-running a tt-smi that is timing out.
BAD_STATE_BACKOFF_S = 60

_history: Optional[History] = None
_history_lock = threading.Lock()
_thread: Optional[threading.Thread] = None
_stop = threading.Event()


def _interval_s() -> int:
    return clamp_interval(os.getenv("HARDWARE_HISTORY_INTERVAL_S", DEFAULT_INTERVAL_S))


def _history_path() -> Path:
    from shared_config.backend_config import backend_config

    return Path(backend_config.backend_cache_root) / HISTORY_FILENAME


def get_history() -> History:
    """The process-wide history, loaded from disk on first use."""
    global _history
    with _history_lock:
        if _history is None:
            history = History(interval_s=_interval_s())
            try:
                history.load(_history_path())
            except Exception as e:  # never let a bad file break the endpoints
                logger.warning(f"Could not load hardware history: {e}")
            _history = history
        return _history


def save_history() -> None:
    if _history is None:
        return
    try:
        _history.save(_history_path())
    except Exception as e:
        logger.warning(f"Could not save hardware history: {e}")


def _hardware_available() -> bool:
    return os.path.exists("/dev/tenstorrent") and shutil.which("tt-smi") is not None


def sample_once(history: History, now: Optional[float] = None) -> str:
    """Take one sample into ``history``; return the board state seen."""
    from django.core.cache import cache

    from .services import SystemResourceService

    if not _hardware_available():
        return "NOT_PRESENT"
    state = SystemResourceService.get_device_state().get("state", "UNKNOWN")
    if state != "HEALTHY":
        return state
    chips = cache.get(SystemResourceService.CHIP_READINGS_CACHE_KEY)
    if chips:
        history.record(chips, time.time() if now is None else now)
    return state


def _run() -> None:
    history = get_history()
    interval = history.interval_s
    next_save = time.monotonic() + SAVE_EVERY_S
    wait = interval
    logger.info(f"Hardware history recorder started (every {interval}s)")
    while not _stop.wait(wait):
        wait = interval
        try:
            if sample_once(history) == "BAD_STATE":
                wait = max(interval, BAD_STATE_BACKOFF_S)
        except Exception as e:
            logger.warning(f"Hardware history sample failed: {e}")
        if time.monotonic() >= next_save:
            next_save = time.monotonic() + SAVE_EVERY_S
            save_history()


def _on_exit() -> None:
    _stop.set()
    save_history()


def start_recorder() -> None:
    """Start the recorder thread once per process. Never raises."""
    global _thread
    try:
        if "pytest" in sys.modules:
            return
        with _history_lock:
            if _thread is not None and _thread.is_alive():
                return
            _stop.clear()
            _thread = threading.Thread(
                target=_run, name="hardware-history", daemon=True
            )
            _thread.start()
        atexit.register(_on_exit)
    except Exception as e:
        logger.error(f"Failed to start hardware history recorder: {e}")
