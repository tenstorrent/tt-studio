# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Hardware history: what the chips have been doing over the last hour and day.

A background recorder (``history_recorder``) feeds one sample every few seconds
into :class:`History`, whether or not anyone has the Hardware page open, so the
page shows the last hour instead of a chart that starts filling when it opens.

Two rings are kept: ``fine`` (every sample, the last hour) and ``coarse``
(one-minute averages, the last day). Energy (Wh = W x dt) is integrated as
samples arrive into hourly buckets keyed by UTC hour, plus UTC-day totals and an
all-time total. Hourly buckets let the browser total "today" and "this month"
in its own timezone. A gap longer than a few sample intervals (server down,
board resetting) is not integrated, since we don't know what happened in it.

Power here is the chips' ASIC power (tt-smi ``telemetry.power`` / hwmon
``power1_input``), not whole-board or wall power: it excludes host, fans and
board regulators.

This module is plain Python (no Django) so its logic is easy to test.
"""

import json
import logging
import math
import os
import re
import shutil
import tempfile
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

DEFAULT_INTERVAL_S = 10
MIN_INTERVAL_S = 5
MAX_INTERVAL_S = 300

FINE_SPAN_S = 3600
COARSE_STEP_S = 60
COARSE_LEN = 24 * 60
HOUR_S = 3600
# Hourly energy buckets kept (enough for "this month" in any timezone, and last month).
HOURS_KEPT = 62 * 24
# Hourly buckets returned by the energy endpoint: covers the current local month.
HOURS_RETURNED = 32 * 24
# Energy per UTC day kept (a bit over a year).
DAYS_KEPT = 400
# A gap longer than this many sample intervals isn't integrated into energy...
GAP_FACTOR = 3
# ...but always allow one interval plus a slow read.
GAP_SLACK_S = 35
# A sample this far before the last one means the clock was set back: start over
# from it instead of ignoring samples until real time catches up.
CLOCK_RESET_S = 300
# Charts get at most this many points per range.
MAX_POINTS = 180

RANGES = {"1h": FINE_SPAN_S, "24h": 24 * 3600}

_FORMAT_VERSION = 2
_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CHIP_FIELDS = ("temp_c", "power_w", "aiclk_mhz")
# tt-smi telemetry keys for each chip field
_TT_SMI_KEYS = {
    "temp_c": ("asic_temperature",),
    "power_w": ("power",),
    "aiclk_mhz": ("aiclk",),
}
# Readings outside these bounds are treated as garbage, not data.
_SANE_BOUNDS = {
    "temp_c": (-50.0, 200.0),
    "power_w": (0.0, 2000.0),
    "aiclk_mhz": (0.0, 10000.0),
}

# hwmon drivers the Tenstorrent KMD registers, one per PCIe-attached chip
HWMON_ROOT = "/sys/class/hwmon"
_TT_HWMON_NAMES = ("blackhole", "wormhole")
_TT_DEVICE_RE = re.compile(r"^tenstorrent!(\d+)$")


def clamp_interval(value: Any) -> int:
    """A sampling interval in seconds, bounded to a sane range."""
    try:
        seconds = int(float(value))
    except (TypeError, ValueError):
        return DEFAULT_INTERVAL_S
    return max(MIN_INTERVAL_S, min(MAX_INTERVAL_S, seconds))


def parse_range(value: Optional[str]) -> str:
    """Validate a ``range`` query value; raise ``ValueError`` if it isn't one we serve."""
    if value is None or value == "":
        return "1h"
    if value not in RANGES:
        raise ValueError("range must be 1h or 24h")
    return value


def to_number(value: Any) -> Optional[float]:
    """A finite float from a tt-smi value: numbers, decimal or ``0x`` hex strings.

    Anything else (missing, empty, ``"N/A"``, NaN, booleans) is ``None``.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            if text.lower().startswith(("0x", "-0x")):
                number = float(int(text, 16))
            else:
                number = float(text)
        except ValueError:
            return None
    else:
        return None
    return number if math.isfinite(number) else None


def _sane(field: str, value: Optional[float]) -> Optional[float]:
    if value is None:
        return None
    low, high = _SANE_BOUNDS[field]
    return value if low <= value <= high else None


def chips_from_tt_smi(data: Any) -> List[Dict[str, Optional[float]]]:
    """Per-chip readings from a parsed ``tt-smi -s`` snapshot.

    One entry per ``device_info`` item, in order, so chip indices line up with
    the device-state endpoint. Missing or malformed fields become ``None``.
    ``telemetry.power`` is the ASIC's power; ``board_power`` is deliberately
    not used.
    """
    if not isinstance(data, dict):
        return []
    devices = data.get("device_info")
    if not isinstance(devices, list):
        return []
    chips = []
    for device in devices:
        telemetry = device.get("telemetry") if isinstance(device, dict) else None
        if not isinstance(telemetry, dict):
            telemetry = {}
        chip = {}
        for field, keys in _TT_SMI_KEYS.items():
            value = None
            for key in keys:
                value = to_number(telemetry.get(key))
                if value is not None:
                    break
            chip[field] = _sane(field, value)
        chips.append(chip)
    return chips


def _read_sysfs_number(path: Path, scale: float) -> Optional[float]:
    try:
        text = path.read_text().strip()
    except OSError:
        return None
    try:
        return int(text) / scale
    except ValueError:
        return None


def read_hwmon_chips(
    root: str = HWMON_ROOT,
) -> Optional[List[Dict[str, Optional[float]]]]:
    """Per-chip temperature and power from the Tenstorrent KMD's hwmon sysfs.

    Reading sysfs never touches the chips the way ``tt-smi`` does, so it is
    safe to do every few seconds, including while models run. Returns ``None``
    when no Tenstorrent hwmon device exists (old KMD, no board).

    Chip order: each hwmon's ``device`` symlink points at the chip's PCI
    device, whose ``tenstorrent/tenstorrent!N`` entry gives the device index N
    (``/dev/tenstorrent/N``, the order tt-smi lists chips in). Chips whose index
    can't be read sort after, by PCI address. Only PCIe-attached chips have a
    hwmon device, so the remote chip of an n300 (or Galaxy chips) is not
    included. AI clock isn't exposed here and is left ``None``.
    """
    try:
        entries = sorted(os.listdir(root))
    except OSError:
        return None
    found = []
    for entry in entries:
        hwmon = Path(root) / entry
        try:
            name = (hwmon / "name").read_text().strip()
        except OSError:
            continue
        if name not in _TT_HWMON_NAMES:
            continue
        index = None
        pci_address = entry
        device = hwmon / "device"
        try:
            pci_address = os.path.basename(os.path.realpath(device))
            for child in os.listdir(device / "tenstorrent"):
                match = _TT_DEVICE_RE.match(child)
                if match:
                    index = int(match.group(1))
                    break
        except OSError:
            pass
        found.append(
            (
                index if index is not None else math.inf,
                pci_address,
                {
                    "temp_c": _sane(
                        "temp_c", _read_sysfs_number(hwmon / "temp1_input", 1000.0)
                    ),
                    "power_w": _sane(
                        "power_w", _read_sysfs_number(hwmon / "power1_input", 1e6)
                    ),
                    "aiclk_mhz": None,
                },
            )
        )
    if not found:
        return None
    found.sort(key=lambda item: (item[0], item[1]))
    return [chip for _, _, chip in found]


def box_power(chips: Iterable[Dict[str, Optional[float]]]) -> Optional[float]:
    """Total ASIC power of the chips that reported one, or ``None`` if none did."""
    watts = [c.get("power_w") for c in chips if c.get("power_w") is not None]
    return sum(watts) if watts else None


def utc_day(t: float) -> str:
    """The UTC calendar date for unix time ``t``, as YYYY-MM-DD."""
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")


def _mean(values: Iterable[Optional[float]]) -> Optional[float]:
    present = [v for v in values if v is not None]
    return sum(present) / len(present) if present else None


def _average(points: List[dict]) -> dict:
    """One point standing for ``points``: the first one's time, each field's mean."""
    width = max((len(p["chips"]) for p in points), default=0)
    chips = []
    for i in range(width):
        chips.append(
            {
                field: _mean(
                    p["chips"][i].get(field) for p in points if i < len(p["chips"])
                )
                for field in _CHIP_FIELDS
            }
        )
    return {
        "t": points[0]["t"] if points else 0,
        "chips": chips,
        "box_power_w": _mean(p.get("box_power_w") for p in points),
    }


def _rounded(point: dict) -> dict:
    def r(v):
        return None if v is None else round(v, 2)

    return {
        "t": int(point["t"]),
        "chips": [
            {field: r(c.get(field)) for field in _CHIP_FIELDS} for c in point["chips"]
        ],
        "box_power_w": r(point.get("box_power_w")),
    }


def _clean_point(raw: Any) -> Optional[dict]:
    """A point loaded from disk, or ``None`` if it's malformed."""
    if not isinstance(raw, dict):
        return None
    t = to_number(raw.get("t"))
    chips_raw = raw.get("chips")
    if t is None or not isinstance(chips_raw, list):
        return None
    chips = []
    for c in chips_raw[:64]:
        c = c if isinstance(c, dict) else {}
        chips.append(
            {field: _sane(field, to_number(c.get(field))) for field in _CHIP_FIELDS}
        )
    return {"t": t, "chips": chips, "box_power_w": box_power(chips)}


def _trim(buckets: Dict[Any, float], keep: int) -> None:
    if len(buckets) > keep:
        for old in sorted(buckets)[: len(buckets) - keep]:
            del buckets[old]


class History:
    """The recorded hardware history. Thread-safe."""

    def __init__(self, interval_s: int = DEFAULT_INTERVAL_S):
        self.interval_s = clamp_interval(interval_s)
        self.max_gap_s = max(
            GAP_FACTOR * self.interval_s, self.interval_s + GAP_SLACK_S
        )
        self._lock = threading.Lock()
        self._save_lock = threading.Lock()
        fine_len = FINE_SPAN_S // self.interval_s + 2
        self._fine: deque = deque(maxlen=fine_len)
        self._coarse: deque = deque(maxlen=COARSE_LEN)
        self._minute: List[dict] = []
        # UTC hour start (unix seconds) -> Wh, and UTC day -> Wh
        self._hours: Dict[int, float] = {}
        self._days: Dict[str, float] = {}
        self._all_time_wh = 0.0
        self._last_t: Optional[float] = None

    # -- recording -----------------------------------------------------------

    def _drop_after(self, t: float) -> None:
        """Forget points newer than ``t`` (after the clock was set back)."""
        kept = [p for p in self._fine if p["t"] < t]
        self._fine.clear()
        self._fine.extend(kept)
        kept = [p for p in self._coarse if p["t"] < t]
        self._coarse.clear()
        self._coarse.extend(kept)
        self._minute = [p for p in self._minute if p["t"] < t]
        self._last_t = None

    def record(self, chips: List[Dict[str, Optional[float]]], t: float) -> None:
        """Add one sample of per-chip readings taken at unix time ``t``."""
        point = {
            "t": float(t),
            "chips": [{field: c.get(field) for field in _CHIP_FIELDS} for c in chips],
            "box_power_w": box_power(chips),
        }
        with self._lock:
            if self._last_t is not None and point["t"] <= self._last_t:
                if point["t"] < self._last_t - CLOCK_RESET_S:
                    self._drop_after(point["t"])
                else:
                    return  # duplicate or slightly out-of-order sample: ignore
            wh = 0.0
            if self._last_t is not None and point["box_power_w"] is not None:
                dt = point["t"] - self._last_t
                if dt <= self.max_gap_s:
                    wh = point["box_power_w"] * dt / 3600.0
            self._last_t = point["t"]
            if wh > 0:
                hour = int(point["t"]) // HOUR_S * HOUR_S
                day = utc_day(point["t"])
                self._hours[hour] = self._hours.get(hour, 0.0) + wh
                self._days[day] = self._days.get(day, 0.0) + wh
                self._all_time_wh += wh
                _trim(self._hours, HOURS_KEPT)
                _trim(self._days, DAYS_KEPT)

            self._fine.append(point)
            if (
                self._minute
                and int(point["t"]) // COARSE_STEP_S
                != int(self._minute[0]["t"]) // COARSE_STEP_S
            ):
                self._coarse.append(_average(self._minute))
                self._minute = []
            self._minute.append(point)

    # -- reading -------------------------------------------------------------

    def range(self, range_key: str, now: float) -> dict:
        """``{step_s, points}`` for ``range_key`` ending at ``now``, at most MAX_POINTS long."""
        span = RANGES[parse_range(range_key)]
        with self._lock:
            if range_key == "1h":
                source, step = list(self._fine), self.interval_s
            else:
                source = list(self._coarse)
                if self._minute:
                    source.append(_average(self._minute))
                step = COARSE_STEP_S
        start = now - span
        window = [p for p in source if start <= p["t"] <= now]
        if len(window) > MAX_POINTS:
            per = math.ceil(len(window) / MAX_POINTS)
            window = [_average(window[i : i + per]) for i in range(0, len(window), per)]
            step *= per
        return {"step_s": step, "points": [_rounded(p) for p in window]}

    def energy(self, now: float) -> dict:
        """Energy in Wh: all time, hourly buckets (UTC hour starts) for the last
        ~32 days, and per UTC day (oldest first)."""
        current_hour = int(now) // HOUR_S * HOUR_S
        oldest_hour = current_hour - HOURS_RETURNED * HOUR_S
        with self._lock:
            hours = sorted(
                (h, wh)
                for h, wh in self._hours.items()
                if oldest_hour < h <= current_hour
            )
            days = sorted(self._days.items())
            all_time = self._all_time_wh
        return {
            "all_time_wh": round(all_time, 3),
            "hour_s": HOUR_S,
            "hours": [{"t": h, "wh": round(wh, 4)} for h, wh in hours],
            "days": [{"date": d, "wh": round(wh, 3)} for d, wh in days],
        }

    # -- persistence ---------------------------------------------------------

    def to_dict(self) -> dict:
        with self._lock:
            return {
                "version": _FORMAT_VERSION,
                "fine": list(self._fine),
                "coarse": list(self._coarse),
                "minute": list(self._minute),
                "hours": {str(h): wh for h, wh in self._hours.items()},
                "days": dict(self._days),
                "all_time_wh": self._all_time_wh,
                "last_t": self._last_t,
            }

    def load_dict(self, data: Any, now: Optional[float] = None) -> bool:
        """Replace this history with saved ``data``; malformed parts are dropped.

        Anything stamped after ``now`` (a clock that was ahead when it was
        saved) is dropped, so new samples aren't ignored until time catches up.
        Returns False, leaving the history untouched, if ``data`` isn't a saved
        history of this format version.
        """
        if not isinstance(data, dict) or data.get("version") != _FORMAT_VERSION:
            return False
        now = time.time() if now is None else now

        def points(key):
            raw = data.get(key)
            if not isinstance(raw, list):
                return []
            cleaned = (_clean_point(p) for p in raw)
            return sorted(
                (p for p in cleaned if p is not None and p["t"] <= now),
                key=lambda p: p["t"],
            )

        hours = {}
        raw_hours = data.get("hours")
        if isinstance(raw_hours, dict):
            for hour, wh in raw_hours.items():
                hour, wh = to_number(hour), to_number(wh)
                if hour is not None and wh is not None and wh >= 0 and hour <= now:
                    hours[int(hour) // HOUR_S * HOUR_S] = wh
        days = {}
        raw_days = data.get("days")
        if isinstance(raw_days, dict):
            for day, wh in raw_days.items():
                wh = to_number(wh)
                if (
                    isinstance(day, str)
                    and _DAY_RE.match(day)
                    and wh is not None
                    and wh >= 0
                ):
                    days[day] = wh
        _trim(hours, HOURS_KEPT)
        _trim(days, DAYS_KEPT)
        all_time = to_number(data.get("all_time_wh"))
        last_t = to_number(data.get("last_t"))

        with self._lock:
            self._fine.clear()
            self._fine.extend(points("fine"))
            self._coarse.clear()
            self._coarse.extend(points("coarse"))
            self._minute = points("minute")
            self._hours = hours
            self._days = days
            self._all_time_wh = (
                all_time
                if all_time is not None and all_time >= 0
                else sum(days.values())
            )
            self._last_t = last_t if last_t is not None and last_t <= now else None
        return True

    def save(self, path: Path) -> None:
        """Write the history to ``path`` atomically, keeping the previous file as ``.bak``."""
        payload = json.dumps(self.to_dict(), separators=(",", ":"))
        path = Path(path)
        with self._save_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(
                dir=path.parent, prefix=path.name + ".", suffix=".tmp"
            )
            try:
                with os.fdopen(fd, "w") as f:
                    f.write(payload)
                if path.exists():
                    shutil.copyfile(path, path.with_name(path.name + ".bak"))
                os.replace(tmp, path)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise

    def load(self, path: Path, now: Optional[float] = None) -> None:
        """Load a saved history, falling back to the ``.bak`` copy if the file is
        corrupt; a missing or unreadable file leaves it empty."""
        path = Path(path)
        for candidate in (path, path.with_name(path.name + ".bak")):
            try:
                data = json.loads(candidate.read_text())
            except FileNotFoundError:
                continue
            except (OSError, ValueError) as e:
                logger.warning(
                    f"Ignoring unreadable hardware history {candidate.name}: {e}"
                )
                continue
            if self.load_dict(data, now=now):
                return
            logger.warning(f"Ignoring unsupported hardware history {candidate.name}")
