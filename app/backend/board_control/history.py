# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Hardware history: what the chips have been doing over the last hour and day.

A background recorder (``history_recorder``) feeds one sample every few seconds
into :class:`History`, whether or not anyone has the Hardware page open, so the
page shows the last hour instead of a chart that starts filling when it opens.

Two rings are kept: ``fine`` (every sample, the last hour) and ``coarse``
(one-minute averages, the last day). Energy (Wh = W x dt) is integrated as
samples arrive, per local calendar day and all time; a gap longer than a few
sample intervals (server down, board resetting) is not integrated, since we
don't know what happened in it.

This module is plain Python (no Django) so its logic is easy to test.
"""

import json
import math
import os
import re
import threading
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

DEFAULT_INTERVAL_S = 10
MIN_INTERVAL_S = 5
MAX_INTERVAL_S = 300

FINE_SPAN_S = 3600
COARSE_STEP_S = 60
COARSE_LEN = 24 * 60
# Energy per local day kept for the energy card (a bit over a year).
DAYS_KEPT = 400
# A gap longer than this many sample intervals isn't integrated into energy.
GAP_FACTOR = 3
# Charts get at most this many points per range.
MAX_POINTS = 180

RANGES = {"1h": FINE_SPAN_S, "24h": 24 * 3600}

_FORMAT_VERSION = 1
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


def box_power(chips: Iterable[Dict[str, Optional[float]]]) -> Optional[float]:
    """Total power of the chips that reported one, or ``None`` if none did."""
    watts = [c.get("power_w") for c in chips if c.get("power_w") is not None]
    return sum(watts) if watts else None


def local_day(t: float) -> str:
    """The server's local calendar date for unix time ``t``, as YYYY-MM-DD."""
    return datetime.fromtimestamp(t).strftime("%Y-%m-%d")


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


class History:
    """The recorded hardware history. Thread-safe."""

    def __init__(
        self,
        interval_s: int = DEFAULT_INTERVAL_S,
        day_of: Callable[[float], str] = local_day,
    ):
        self.interval_s = clamp_interval(interval_s)
        self._day_of = day_of
        self._lock = threading.Lock()
        fine_len = FINE_SPAN_S // self.interval_s + 2
        self._fine: deque = deque(maxlen=fine_len)
        self._coarse: deque = deque(maxlen=COARSE_LEN)
        self._minute: List[dict] = []
        self._days: Dict[str, float] = {}
        self._all_time_wh = 0.0
        self._last_t: Optional[float] = None

    # -- recording -----------------------------------------------------------

    def record(self, chips: List[Dict[str, Optional[float]]], t: float) -> None:
        """Add one sample of per-chip readings taken at unix time ``t``."""
        point = {
            "t": float(t),
            "chips": [{field: c.get(field) for field in _CHIP_FIELDS} for c in chips],
            "box_power_w": box_power(chips),
        }
        with self._lock:
            if self._last_t is not None and point["t"] <= self._last_t:
                return  # clock went backwards or duplicate sample: ignore
            day = self._day_of(point["t"])
            wh = 0.0
            if self._last_t is not None and point["box_power_w"] is not None:
                dt = point["t"] - self._last_t
                if dt <= GAP_FACTOR * self.interval_s:
                    wh = point["box_power_w"] * dt / 3600.0
            self._last_t = point["t"]
            self._days[day] = self._days.get(day, 0.0) + wh
            self._all_time_wh += wh
            if len(self._days) > DAYS_KEPT:
                for old in sorted(self._days)[: len(self._days) - DAYS_KEPT]:
                    del self._days[old]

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
        """Energy totals in Wh: today, this month, all time, and per day (oldest first)."""
        today = self._day_of(now)
        month = today[:7]
        with self._lock:
            days = sorted(self._days.items())
            all_time = self._all_time_wh
        return {
            "today_wh": round(dict(days).get(today, 0.0), 3),
            "month_wh": round(sum(wh for d, wh in days if d.startswith(month)), 3),
            "all_time_wh": round(all_time, 3),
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
                "days": dict(self._days),
                "all_time_wh": self._all_time_wh,
                "last_t": self._last_t,
            }

    def load_dict(self, data: Any) -> None:
        """Replace this history with saved ``data``; malformed parts are dropped."""
        if not isinstance(data, dict) or data.get("version") != _FORMAT_VERSION:
            return

        def points(key):
            raw = data.get(key)
            if not isinstance(raw, list):
                return []
            cleaned = (_clean_point(p) for p in raw)
            return sorted((p for p in cleaned if p is not None), key=lambda p: p["t"])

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
        days = dict(sorted(days.items())[-DAYS_KEPT:])
        all_time = to_number(data.get("all_time_wh"))

        with self._lock:
            self._fine.clear()
            self._fine.extend(points("fine"))
            self._coarse.clear()
            self._coarse.extend(points("coarse"))
            self._minute = points("minute")
            self._days = days
            self._all_time_wh = (
                all_time
                if all_time is not None and all_time >= 0
                else sum(days.values())
            )
            self._last_t = to_number(data.get("last_t"))

    def save(self, path: Path) -> None:
        """Write the history to ``path`` atomically."""
        payload = json.dumps(self.to_dict(), separators=(",", ":"))
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(payload)
        os.replace(tmp, path)

    def load(self, path: Path) -> None:
        """Load a saved history; a missing or unreadable file leaves it empty."""
        try:
            data = json.loads(Path(path).read_text())
        except (OSError, ValueError):
            return
        self.load_dict(data)
