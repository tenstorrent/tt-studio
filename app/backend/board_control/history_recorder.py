# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Background recorder feeding :mod:`board_control.history`.

One daemon thread per server process samples the board every
``HARDWARE_HISTORY_INTERVAL_S`` seconds (default 10, bounded 5-300).

It never runs ``tt-smi`` itself. Temperature and power come from the
Tenstorrent KMD's hwmon sysfs (``/sys/class/hwmon/*`` named ``blackhole`` or
``wormhole``), which is a plain file read, visible inside an unprivileged
container, and doesn't contend with resets or running models. AI clock, and
everything when hwmon is unavailable (older KMD), comes only from the per-chip
readings ``SystemResourceService.get_device_state()`` caches when the browser
polls device state; with no fresh cached reading, or once the cached device
state is no longer HEALTHY, the sample is skipped.

Started from ``api/asgi.py`` only, so management commands (``migrate``) and
tests never start it. With no board it records nothing and the endpoints return
empty data. The history is saved to the backend volume every couple of minutes
and at clean shutdown.
"""

import atexit
import os
import sys
import threading
import time
from pathlib import Path
from typing import Optional

from shared_config.logger_config import get_logger

from .history import DEFAULT_INTERVAL_S, History, clamp_interval, read_hwmon_chips

logger = get_logger(__name__)

HISTORY_FILENAME = "hardware_history.json"
SAVE_EVERY_S = 120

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


def read_chips(hwmon_root: Optional[str] = None):
    """This moment's per-chip readings and where they came from, or ``(None, reason)``."""
    from django.core.cache import cache

    from .services import SystemResourceService

    if SystemResourceService.is_reset_in_progress():
        return None, "resetting"
    cached = cache.get(SystemResourceService.CHIP_READINGS_CACHE_KEY) or []
    chips = read_hwmon_chips() if hwmon_root is None else read_hwmon_chips(hwmon_root)
    if chips:
        if len(cached) == len(chips):
            for chip, reading in zip(chips, cached):
                chip["aiclk_mhz"] = reading.get("aiclk_mhz")
        return chips, "hwmon"
    # The cached readings outlive the device state that produced them, so only
    # trust them while that state still says the board is healthy.
    state = cache.get(SystemResourceService.DEVICE_STATE_CACHE_KEY) or {}
    if cached and state.get("state") == "HEALTHY":
        return [dict(c) for c in cached], "tt-smi-cache"
    return None, "no-data"


def sample_once(
    history: History, now: Optional[float] = None, hwmon_root: Optional[str] = None
) -> str:
    """Take one sample into ``history``; return where the readings came from."""
    chips, source = read_chips(hwmon_root)
    if chips:
        history.record(chips, time.time() if now is None else now)
    return source


def _run() -> None:
    history = get_history()
    interval = history.interval_s
    next_save = time.monotonic() + SAVE_EVERY_S
    logger.info(f"Hardware history recorder started (every {interval}s)")
    while not _stop.wait(interval):
        try:
            sample_once(history)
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
