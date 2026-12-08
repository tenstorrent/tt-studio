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
        response = _get(views.HardwareHistoryView, "/board-api/history/")
        assert response.status_code == 200
        assert response.data == {"range": "1h", "step_s": 10, "points": []}

    def test_returns_recorded_points(self, history):
        with patch.object(views.time, "time", return_value=1_000_100):
            history.record(
                [{"temp_c": 50.0, "power_w": 40.0, "aiclk_mhz": 1000.0}], 1_000_000
            )
            response = _get(views.HardwareHistoryView, "/board-api/history/?range=24h")
        assert response.status_code == 200
        assert response.data["range"] == "24h"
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
            "today_wh": 0.0,
            "month_wh": 0.0,
            "all_time_wh": 0.0,
            "days": [],
        }

    def test_failure_is_a_json_error(self, history):
        with patch.object(History, "energy", side_effect=RuntimeError("boom")):
            response = _get(views.EnergyView, "/board-api/energy/")
        assert response.status_code == 500
        assert response.data == {"error": "Could not read energy totals"}


class TestRecorderSampling:
    def setup_method(self):
        cache.clear()

    def test_no_hardware_records_nothing(self):
        hist = History()
        with (
            patch.object(history_recorder, "_hardware_available", return_value=False),
            patch.object(SystemResourceService, "get_device_state") as get_state,
        ):
            assert history_recorder.sample_once(hist, now=1000) == "NOT_PRESENT"
        get_state.assert_not_called()
        assert hist.range("1h", 1000)["points"] == []

    def test_unhealthy_board_records_nothing(self):
        hist = History()
        cache.set(
            SystemResourceService.CHIP_READINGS_CACHE_KEY,
            [{"temp_c": 1.0, "power_w": 1.0}],
        )
        with (
            patch.object(history_recorder, "_hardware_available", return_value=True),
            patch.object(
                SystemResourceService,
                "get_device_state",
                return_value={"state": "RESETTING"},
            ),
        ):
            assert history_recorder.sample_once(hist, now=1000) == "RESETTING"
        assert hist.range("1h", 1000)["points"] == []

    def test_healthy_board_records_cached_readings(self):
        hist = History()
        cache.set(
            SystemResourceService.CHIP_READINGS_CACHE_KEY,
            [{"temp_c": 45.0, "power_w": 30.0, "aiclk_mhz": 1000.0}],
        )
        with (
            patch.object(history_recorder, "_hardware_available", return_value=True),
            patch.object(
                SystemResourceService,
                "get_device_state",
                return_value={"state": "HEALTHY"},
            ),
        ):
            assert history_recorder.sample_once(hist, now=1000) == "HEALTHY"
        points = hist.range("1h", 1000)["points"]
        assert len(points) == 1 and points[0]["box_power_w"] == 30.0

    def test_recorder_never_starts_under_tests(self):
        with patch.object(history_recorder.threading, "Thread") as thread:
            history_recorder.start_recorder()
        thread.assert_not_called()

    def test_device_state_caches_parsed_readings(self):
        """A healthy tt-smi run leaves per-chip readings for the recorder."""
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
        assert readings[0] == {"temp_c": 52.3, "power_w": 48.5, "aiclk_mhz": 1350.0}
        assert len(readings) == 3
