# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Tests for the history/energy endpoints and the background recorder's sampling."""

import os
import tempfile

# backend_config reads these at import; point them at a scratch dir when the
# suite isn't run inside the backend container.
_scratch = tempfile.mkdtemp(prefix="tt-history-test-")
for _var in (
    "TT_STUDIO_ROOT",
    "HOST_PERSISTENT_STORAGE_VOLUME",
    "INTERNAL_PERSISTENT_STORAGE_VOLUME",
):
    os.environ.setdefault(_var, _scratch)
os.environ.setdefault("JWT_SECRET", "fake-test-secret")

import django  # noqa: E402
from django.conf import settings  # noqa: E402

if not settings.configured and not os.environ.get("DJANGO_SETTINGS_MODULE"):
    settings.configure(
        INSTALLED_APPS=["rest_framework", "board_control"],
        DATABASES={
            "default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}
        },
        CACHES={
            "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}
        },
        USE_TZ=True,
        REST_FRAMEWORK={
            "DEFAULT_AUTHENTICATION_CLASSES": [],
            "DEFAULT_PERMISSION_CLASSES": [],
            "UNAUTHENTICATED_USER": None,
        },
    )
    django.setup()

from unittest.mock import patch  # noqa: E402

import pytest  # noqa: E402
from django.core.cache import cache  # noqa: E402
from rest_framework.test import APIRequestFactory  # noqa: E402

from board_control import history_recorder, views  # noqa: E402
from board_control.history import History  # noqa: E402
from board_control.services import SystemResourceService  # noqa: E402

factory = APIRequestFactory()


@pytest.fixture
def history():
    hist = History(interval_s=10)
    with patch.object(history_recorder, "_history", hist):
        yield hist


def _get(view, url):
    return view.as_view()(factory.get(url))


class TestHistoryEndpoint:
    @pytest.mark.parametrize("bad", ["5m", "1d", "all", "1h%20", "%2e%2e%2f"])
    def test_rejects_unknown_range(self, history, bad):
        response = _get(views.HardwareHistoryView, f"/board-api/history/?range={bad}")
        assert response.status_code == 400
        assert response.data == {"error": "range must be 1h or 24h"}

    def test_empty_without_samples(self, history):
        with patch.object(views.time, "time", return_value=1_000_100.5):
            response = _get(views.HardwareHistoryView, "/board-api/history/")
        assert response.status_code == 200
        assert response.data == {
            "range": "1h",
            "now": 1_000_100,
            "step_s": 10,
            "points": [],
        }

    def test_returns_recorded_points(self, history):
        with patch.object(views.time, "time", return_value=1_000_100):
            history.record(
                [{"temp_c": 50.0, "power_w": 40.0, "aiclk_mhz": 1000.0}], 1_000_000
            )
            response = _get(views.HardwareHistoryView, "/board-api/history/?range=24h")
        assert response.status_code == 200
        assert response.data["range"] == "24h"
        assert response.data["now"] == 1_000_100
        assert response.data["step_s"] == 60
        assert response.data["points"] == [
            {
                "t": 1_000_000,
                "chips": [{"temp_c": 50.0, "power_w": 40.0, "aiclk_mhz": 1000.0}],
                "box_power_w": 40.0,
            }
        ]


class TestEnergyEndpoint:
    def test_empty(self, history):
        response = _get(views.EnergyView, "/board-api/energy/")
        assert response.status_code == 200
        assert response.data == {
            "all_time_wh": 0.0,
            "hour_s": 3600,
            "hours": [],
            "days": [],
        }

    def test_returns_hourly_buckets(self, history):
        t0 = 1_800_000_000 - 1_800_000_000 % 3600
        history.record([{"power_w": 360.0}], t0)
        history.record([{"power_w": 360.0}], t0 + 10)
        with patch.object(views.time, "time", return_value=t0 + 10):
            response = _get(views.EnergyView, "/board-api/energy/")
        assert response.data["hours"] == [{"t": t0, "wh": 1.0}]
        assert response.data["all_time_wh"] == 1.0

    def test_failure_is_a_json_error(self, history):
        with patch.object(History, "energy", side_effect=RuntimeError("boom")):
            response = _get(views.EnergyView, "/board-api/energy/")
        assert response.status_code == 500
        assert response.data == {"error": "Could not read energy totals"}


def _fake_hwmon(root, power_w=(58.0, 66.0)):
    for i, watts in enumerate(power_w):
        pci = root / "devices" / f"0000:f{i + 1}:00.0"
        (pci / "tenstorrent" / f"tenstorrent!{i}").mkdir(parents=True)
        hwmon = root / "hwmon" / f"hwmon{i + 2}"
        hwmon.mkdir(parents=True)
        (hwmon / "name").write_text("blackhole\n")
        (hwmon / "power1_input").write_text(f"{int(watts * 1e6)}\n")
        (hwmon / "temp1_input").write_text("55000\n")
        os.symlink(pci, hwmon / "device")
    return str(root / "hwmon")


class TestRecorderSampling:
    """The recorder reads hwmon, else cached tt-smi readings; it never runs tt-smi."""

    def setup_method(self):
        cache.clear()

    def _sample(self, hist, hwmon_root, reset=False):
        with (
            patch.object(
                SystemResourceService, "is_reset_in_progress", return_value=reset
            ),
            patch.object(SystemResourceService, "get_device_state") as get_state,
            patch("board_control.services.subprocess.Popen") as popen,
        ):
            source = history_recorder.sample_once(hist, now=1000, hwmon_root=hwmon_root)
        get_state.assert_not_called()
        popen.assert_not_called()
        return source

    def test_no_hardware_records_nothing(self, tmp_path):
        hist = History()
        assert self._sample(hist, str(tmp_path / "none")) == "no-data"
        assert hist.range("1h", 1000)["points"] == []

    def test_reset_in_progress_records_nothing(self, tmp_path):
        hist = History()
        root = _fake_hwmon(tmp_path)
        assert self._sample(hist, root, reset=True) == "resetting"
        assert hist.range("1h", 1000)["points"] == []

    def test_hwmon_readings_with_cached_aiclk(self, tmp_path):
        hist = History()
        cache.set(
            SystemResourceService.CHIP_READINGS_CACHE_KEY,
            [{"temp_c": 1.0, "power_w": 1.0, "aiclk_mhz": 1350.0}] * 2,
        )
        assert self._sample(hist, _fake_hwmon(tmp_path)) == "hwmon"
        point = hist.range("1h", 1000)["points"][0]
        assert point["box_power_w"] == 124.0
        assert point["chips"][0] == {
            "temp_c": 55.0,
            "power_w": 58.0,
            "aiclk_mhz": 1350.0,
        }

    def test_hwmon_without_matching_cache_leaves_aiclk_empty(self, tmp_path):
        hist = History()
        cache.set(SystemResourceService.CHIP_READINGS_CACHE_KEY, [{"aiclk_mhz": 1.0}])
        self._sample(hist, _fake_hwmon(tmp_path))
        chips = hist.range("1h", 1000)["points"][0]["chips"]
        assert [c["aiclk_mhz"] for c in chips] == [None, None]

    def test_falls_back_to_cached_tt_smi_readings(self, tmp_path):
        hist = History()
        cache.set(
            SystemResourceService.CHIP_READINGS_CACHE_KEY,
            [{"temp_c": 45.0, "power_w": 30.0, "aiclk_mhz": 1000.0}],
        )
        cache.set(SystemResourceService.DEVICE_STATE_CACHE_KEY, {"state": "HEALTHY"})
        assert self._sample(hist, str(tmp_path / "none")) == "tt-smi-cache"
        points = hist.range("1h", 1000)["points"]
        assert len(points) == 1 and points[0]["box_power_w"] == 30.0

    @pytest.mark.parametrize("state", [None, "NOT_PRESENT", "BAD_STATE"])
    def test_cached_readings_ignored_unless_board_healthy(self, tmp_path, state):
        hist = History()
        cache.set(
            SystemResourceService.CHIP_READINGS_CACHE_KEY,
            [{"temp_c": 45.0, "power_w": 30.0, "aiclk_mhz": 1000.0}],
        )
        if state:
            cache.set(SystemResourceService.DEVICE_STATE_CACHE_KEY, {"state": state})
        assert self._sample(hist, str(tmp_path / "none")) == "no-data"
        assert hist.range("1h", 1000)["points"] == []

    def test_recorder_never_starts_under_tests(self):
        with patch.object(history_recorder.threading, "Thread") as thread:
            history_recorder.start_recorder()
        thread.assert_not_called()

    def test_device_state_caches_parsed_readings(self):
        """A healthy tt-smi run (from a browser poll) leaves per-chip readings for the recorder."""
        sample = os.path.join(
            os.path.dirname(__file__), "test_data", "tt_smi_sample.json"
        )
        with open(sample) as f:
            stdout = f.read()

        class FakeProcess:
            pid = 0
            returncode = 0

            def communicate(self, timeout=None):
                return stdout, ""

        with (
            patch("board_control.services.os.path.exists", return_value=True),
            patch(
                "board_control.services.subprocess.Popen", return_value=FakeProcess()
            ),
            patch.object(
                SystemResourceService, "is_reset_in_progress", return_value=False
            ),
        ):
            state = SystemResourceService.get_device_state()
        assert state["state"] == "HEALTHY"
        readings = cache.get(SystemResourceService.CHIP_READINGS_CACHE_KEY)
        assert readings[0] == {"temp_c": 53.2, "power_w": 58.0, "aiclk_mhz": 1350.0}
        assert len(readings) == 4
