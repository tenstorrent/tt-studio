# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Tests for the hardware history: tt-smi parsing, rings, energy and persistence."""

import json
from pathlib import Path

import pytest

from board_control import history as h

SAMPLE = Path(__file__).parent / "test_data" / "tt_smi_sample.json"

# A fixed epoch-aligned base (multiple of 60) so minute boundaries are predictable.
T0 = 1_800_000_000 - (1_800_000_000 % 60)


def fake_day(t):
    """Deterministic "local day" for tests: day N starts every 86400s from T0."""
    return f"2026-01-{1 + int((t - T0) // 86400):02d}"


def chips(*watts, temp=50.0):
    return [{"temp_c": temp, "power_w": w, "aiclk_mhz": 1000.0} for w in watts]


# -- tt-smi parsing ------------------------------------------------------------


class TestParsing:
    def test_sample_snapshot(self):
        data = json.loads(SAMPLE.read_text())
        parsed = h.chips_from_tt_smi(data)
        assert parsed[0] == {"temp_c": 52.3, "power_w": 48.5, "aiclk_mhz": 1350.0}
        # hex string, raw number and padded decimal string
        assert parsed[1] == {"temp_c": 47.0, "power_w": 42.0, "aiclk_mhz": 800.0}
        # "N/A", "" and "NaN" are missing, not zero
        assert parsed[2] == {"temp_c": None, "power_w": None, "aiclk_mhz": None}
        assert h.box_power(parsed) == pytest.approx(90.5)

    @pytest.mark.parametrize(
        "value,expected",
        [
            ("12.5", 12.5),
            ("0x10", 16.0),
            ("0X1f", 31.0),
            (7, 7.0),
            (None, None),
            (True, None),
            ("", None),
            ("abc", None),
            ("inf", None),
            (float("nan"), None),
            ([1], None),
        ],
    )
    def test_to_number(self, value, expected):
        assert h.to_number(value) == expected

    @pytest.mark.parametrize(
        "data", [None, [], "x", {}, {"device_info": "x"}, {"device_info": None}]
    )
    def test_malformed_snapshot_is_empty(self, data):
        assert h.chips_from_tt_smi(data) == []

    def test_malformed_device_keeps_its_slot(self):
        parsed = h.chips_from_tt_smi({"device_info": ["junk", {"telemetry": "junk"}]})
        assert parsed == [{"temp_c": None, "power_w": None, "aiclk_mhz": None}] * 2

    def test_out_of_range_readings_are_dropped(self):
        parsed = h.chips_from_tt_smi(
            {
                "device_info": [
                    {"telemetry": {"asic_temperature": "9999", "power": "-5"}}
                ]
            }
        )
        assert parsed[0]["temp_c"] is None and parsed[0]["power_w"] is None

    def test_box_power_none_without_readings(self):
        assert h.box_power([{"power_w": None}]) is None
        assert h.box_power([]) is None


# -- validation ----------------------------------------------------------------


class TestValidation:
    def test_parse_range(self):
        assert h.parse_range(None) == "1h"
        assert h.parse_range("") == "1h"
        assert h.parse_range("1h") == "1h"
        assert h.parse_range("24h") == "24h"
        for bad in ["5m", "1d", "1H", "24h ", "../x", "1h;drop"]:
            with pytest.raises(ValueError):
                h.parse_range(bad)

    @pytest.mark.parametrize(
        "value,expected",
        [(10, 10), ("30", 30), (1, 5), (99999, 300), ("x", 10), (None, 10)],
    )
    def test_clamp_interval(self, value, expected):
        assert h.clamp_interval(value) == expected


# -- rings and downsampling ----------------------------------------------------


class TestRings:
    def test_fine_ring_is_bounded_to_an_hour(self):
        hist = h.History(interval_s=10, day_of=fake_day)
        for i in range(1000):
            hist.record(chips(10), T0 + i * 10)
        assert len(hist.to_dict()["fine"]) == 3600 // 10 + 2
        now = T0 + 999 * 10
        body = hist.range("1h", now)
        assert all(p["t"] >= now - 3600 for p in body["points"])
        assert len(body["points"]) <= h.MAX_POINTS

    def test_hour_is_downsampled_with_wider_step(self):
        hist = h.History(interval_s=5, day_of=fake_day)
        for i in range(720):
            hist.record(chips(float(i)), T0 + i * 5)
        body = hist.range("1h", T0 + 719 * 5)
        assert len(body["points"]) <= h.MAX_POINTS
        assert body["step_s"] == 5 * 4  # 720 points / 180 -> 4 per bucket
        first = body["points"][0]
        assert first["box_power_w"] == pytest.approx((0 + 1 + 2 + 3) / 4)

    def test_coarse_ring_averages_minutes(self):
        hist = h.History(interval_s=10, day_of=fake_day)
        for i in range(12):  # two full minutes
            hist.record(chips(10.0 if i < 6 else 20.0), T0 + i * 10)
        hist.record(chips(30.0), T0 + 120)  # rolls the second minute
        coarse = hist.to_dict()["coarse"]
        assert [p["t"] for p in coarse] == [T0, T0 + 60]
        assert [p["box_power_w"] for p in coarse] == [10.0, 20.0]
        body = hist.range("24h", T0 + 120)
        assert body["step_s"] == 60
        # the minute in progress is included
        assert [p["box_power_w"] for p in body["points"]] == [10.0, 20.0, 30.0]

    def test_coarse_ring_is_bounded_to_a_day(self):
        hist = h.History(interval_s=60, day_of=fake_day)
        for i in range(h.COARSE_LEN + 100):
            hist.record(chips(1), T0 + i * 60)
        assert len(hist.to_dict()["coarse"]) == h.COARSE_LEN
        body = hist.range("24h", T0 + (h.COARSE_LEN + 99) * 60)
        assert len(body["points"]) <= h.MAX_POINTS

    def test_average_handles_chip_count_changes_and_missing_values(self):
        hist = h.History(interval_s=10, day_of=fake_day)
        hist.record([{"temp_c": 40.0, "power_w": None, "aiclk_mhz": None}], T0)
        hist.record(
            [
                {"temp_c": 60.0, "power_w": 10.0, "aiclk_mhz": None},
                {"temp_c": 70.0, "power_w": 5.0, "aiclk_mhz": 900.0},
            ],
            T0 + 10,
        )
        point = hist.range("24h", T0 + 10)["points"][0]
        assert point["chips"][0] == {"temp_c": 50.0, "power_w": 10.0, "aiclk_mhz": None}
        assert point["chips"][1] == {"temp_c": 70.0, "power_w": 5.0, "aiclk_mhz": 900.0}

    def test_out_of_order_samples_are_ignored(self):
        hist = h.History(interval_s=10, day_of=fake_day)
        hist.record(chips(10), T0 + 10)
        hist.record(chips(10), T0)
        hist.record(chips(10), T0 + 10)
        assert len(hist.to_dict()["fine"]) == 1

    def test_empty_history(self):
        hist = h.History(day_of=fake_day)
        assert hist.range("1h", T0) == {"step_s": 10, "points": []}
        assert hist.energy(T0) == {
            "today_wh": 0.0,
            "month_wh": 0.0,
            "all_time_wh": 0.0,
            "days": [],
        }


# -- energy ----------------------------------------------------------------------


class TestEnergy:
    def test_integrates_watts_over_time(self):
        hist = h.History(interval_s=10, day_of=fake_day)
        for i in range(361):  # one hour of 100 W across two chips
            hist.record(chips(60.0, 40.0), T0 + i * 10)
        energy = hist.energy(T0 + 3600)
        assert energy["today_wh"] == pytest.approx(100.0)
        assert energy["all_time_wh"] == pytest.approx(100.0)
        assert energy["month_wh"] == pytest.approx(100.0)

    def test_gaps_are_skipped(self):
        hist = h.History(interval_s=10, day_of=fake_day)
        hist.record(chips(360.0), T0)
        hist.record(chips(360.0), T0 + 10)  # +1 Wh
        hist.record(chips(360.0), T0 + 10 + 31)  # gap > 3 x interval: skipped
        hist.record(chips(360.0), T0 + 10 + 31 + 30)  # exactly 3 x interval: +3 Wh
        assert hist.energy(T0)["all_time_wh"] == pytest.approx(4.0)

    def test_samples_without_power_add_nothing(self):
        hist = h.History(interval_s=10, day_of=fake_day)
        hist.record(chips(360.0), T0)
        hist.record([{"temp_c": 50.0, "power_w": None, "aiclk_mhz": None}], T0 + 10)
        hist.record(chips(360.0), T0 + 20)
        assert hist.energy(T0)["all_time_wh"] == pytest.approx(1.0)

    def test_day_rollover(self):
        hist = h.History(interval_s=10, day_of=fake_day)
        hist.record(chips(360.0), T0 + 86400 - 10)
        hist.record(chips(360.0), T0 + 86400 - 0.001)  # day 1: ~1 Wh
        hist.record(chips(360.0), T0 + 86400 + 10)  # day 2
        hist.record(chips(360.0), T0 + 86400 + 20)
        energy = hist.energy(T0 + 86400 + 20)
        days = {d["date"]: d["wh"] for d in energy["days"]}
        assert days["2026-01-01"] == pytest.approx(1.0, abs=0.01)
        assert days["2026-01-02"] == pytest.approx(2.0, abs=0.01)
        assert energy["today_wh"] == pytest.approx(2.0, abs=0.01)
        assert energy["month_wh"] == pytest.approx(3.0, abs=0.01)
        assert energy["all_time_wh"] == pytest.approx(3.0, abs=0.01)
        assert [d["date"] for d in energy["days"]] == ["2026-01-01", "2026-01-02"]

    def test_days_are_capped_but_all_time_keeps_counting(self):
        hist = h.History(interval_s=10, day_of=lambda t: f"day{int(t - T0) // 10:07d}")
        for i in range(h.DAYS_KEPT + 20):
            hist.record(chips(360.0), T0 + i * 10)
        energy = hist.energy(T0)
        assert len(energy["days"]) == h.DAYS_KEPT
        assert energy["all_time_wh"] == pytest.approx(h.DAYS_KEPT + 19)

    def test_month_total_only_counts_this_month(self):
        hist = h.History(interval_s=10, day_of=lambda t: "2026-01-02")
        hist.load_dict(
            {
                "version": 1,
                "days": {"2025-12-31": 5.0, "2026-01-01": 2.0, "2026-01-02": 3.0},
                "all_time_wh": 10,
            }
        )
        energy = hist.energy(0)
        assert energy["today_wh"] == 3.0
        assert energy["month_wh"] == 5.0
        assert energy["all_time_wh"] == 10.0


# -- persistence -----------------------------------------------------------------


class TestPersistence:
    def test_round_trip(self, tmp_path):
        hist = h.History(interval_s=10, day_of=fake_day)
        for i in range(200):
            hist.record(chips(50.0, 25.0, temp=40.0 + i % 7), T0 + i * 10)
        path = tmp_path / "nested" / "hardware_history.json"
        hist.save(path)
        assert not list(path.parent.glob("*.tmp"))

        restored = h.History(interval_s=10, day_of=fake_day)
        restored.load(path)
        now = T0 + 199 * 10
        assert restored.range("1h", now) == hist.range("1h", now)
        assert restored.range("24h", now) == hist.range("24h", now)
        assert restored.energy(now) == hist.energy(now)

        # integration continues from where it left off
        restored.record(chips(50.0, 25.0), now + 10)
        hist.record(chips(50.0, 25.0), now + 10)
        assert restored.energy(now + 10) == hist.energy(now + 10)

    @pytest.mark.parametrize(
        "content",
        [
            "",
            "not json",
            "[]",
            '{"version": 99, "fine": []}',
            '{"version": 1, "fine": "x", "days": [1]}',
        ],
    )
    def test_bad_file_loads_empty(self, tmp_path, content):
        path = tmp_path / "h.json"
        path.write_text(content)
        hist = h.History(day_of=fake_day)
        hist.load(path)
        assert hist.range("24h", T0) == {"step_s": 60, "points": []}
        assert hist.energy(T0)["all_time_wh"] == 0.0

    def test_missing_file_loads_empty(self, tmp_path):
        hist = h.History(day_of=fake_day)
        hist.load(tmp_path / "absent.json")
        assert hist.energy(T0)["days"] == []

    def test_malformed_points_and_days_are_dropped(self, tmp_path):
        hist = h.History(interval_s=10, day_of=fake_day)
        hist.load_dict(
            {
                "version": 1,
                "fine": [
                    {"t": T0, "chips": [{"temp_c": 50, "power_w": "x"}]},
                    {"t": "bad", "chips": []},
                    "junk",
                    {"t": T0 + 10, "chips": "junk"},
                ],
                "days": {
                    "2026-01-01": 2.0,
                    "../../etc/x": 1.0,
                    "2026-1-001": 1.0,
                    "2026-01-02": -4,
                    "2026-01-03": "NaN",
                },
                "all_time_wh": "nope",
            }
        )
        points = hist.range("1h", T0 + 10)["points"]
        assert points == [
            {
                "t": T0,
                "chips": [{"temp_c": 50.0, "power_w": None, "aiclk_mhz": None}],
                "box_power_w": None,
            }
        ]
        energy = hist.energy(T0)
        assert energy["days"] == [{"date": "2026-01-01", "wh": 2.0}]
        assert energy["all_time_wh"] == 2.0
