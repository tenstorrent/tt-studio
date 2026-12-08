# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Tests for the hardware history: tt-smi/hwmon parsing, rings, energy and persistence."""

import json
import os
from pathlib import Path

import pytest

from board_control import history as h

SAMPLE = Path(__file__).parent / "test_data" / "tt_smi_sample.json"

# A UTC midnight, so minute, hour and day boundaries are predictable.
T0 = 1_800_000_000 - (1_800_000_000 % 86400)
DAY0 = h.utc_day(T0)
DAY1 = h.utc_day(T0 + 86400)


def chips(*watts, temp=50.0):
    return [{"temp_c": temp, "power_w": w, "aiclk_mhz": 1000.0} for w in watts]


def energy_hours(hist, now):
    return {e["t"]: e["wh"] for e in hist.energy(now)["hours"]}


# -- tt-smi parsing ------------------------------------------------------------


class TestTtSmiParsing:
    def test_sample_snapshot(self):
        data = json.loads(SAMPLE.read_text())
        parsed = h.chips_from_tt_smi(data)
        # real p300c layout: leading-space values; telemetry.power, not board_power
        assert parsed[0] == {"temp_c": 53.2, "power_w": 58.0, "aiclk_mhz": 1350.0}
        assert parsed[1] == {"temp_c": 57.5, "power_w": 66.0, "aiclk_mhz": 1350.0}
        # hex string, raw number and padded decimal string
        assert parsed[2] == {"temp_c": 47.0, "power_w": 42.0, "aiclk_mhz": 800.0}
        # "N/A", "" and "NaN" are missing, not zero
        assert parsed[3] == {"temp_c": None, "power_w": None, "aiclk_mhz": None}
        assert h.box_power(parsed) == pytest.approx(166.0)

    @pytest.mark.parametrize(
        "value,expected",
        [
            ("12.5", 12.5),
            (" 58.0", 58.0),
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


# -- hwmon ---------------------------------------------------------------------


def make_hwmon(root, entry, name, pci, index=None, power_uw=None, temp_mc=None):
    """A fake /sys/class/hwmon/<entry> whose device symlink points at a PCI dir."""
    pci_dir = root / "devices" / pci
    pci_dir.mkdir(parents=True, exist_ok=True)
    if index is not None:
        (pci_dir / "tenstorrent" / f"tenstorrent!{index}").mkdir(parents=True)
    hwmon = root / "class" / "hwmon" / entry
    hwmon.mkdir(parents=True)
    (hwmon / "name").write_text(name + "\n")
    os.symlink(pci_dir, hwmon / "device")
    if power_uw is not None:
        (hwmon / "power1_input").write_text(f"{power_uw}\n")
    if temp_mc is not None:
        (hwmon / "temp1_input").write_text(f"{temp_mc}\n")
    return hwmon


class TestHwmon:
    def test_reads_tenstorrent_chips_in_device_index_order(self, tmp_path):
        # hwmon numbering doesn't follow device order; the tenstorrent!N entry does
        make_hwmon(
            tmp_path, "hwmon7", "blackhole", "0000:f2:00.0", 1, 66_000_000, 57_519
        )
        make_hwmon(
            tmp_path, "hwmon2", "blackhole", "0000:f1:00.0", 0, 58_000_000, 53_802
        )
        make_hwmon(tmp_path, "hwmon3", "nvme", "0000:e0:00.0", None, None, 33_850)
        chips = h.read_hwmon_chips(str(tmp_path / "class" / "hwmon"))
        assert chips == [
            {"temp_c": 53.802, "power_w": 58.0, "aiclk_mhz": None},
            {"temp_c": 57.519, "power_w": 66.0, "aiclk_mhz": None},
        ]

    def test_falls_back_to_pci_order_and_handles_bad_files(self, tmp_path):
        make_hwmon(
            tmp_path, "hwmon1", "wormhole", "0000:f9:00.0", None, 30_000_000, 40_000
        )
        make_hwmon(tmp_path, "hwmon2", "wormhole", "0000:f5:00.0", None, None, None)
        bad = make_hwmon(tmp_path, "hwmon3", "wormhole", "0000:f7:00.0", None, 1, 1)
        (bad / "power1_input").write_text("garbage\n")
        (bad / "temp1_input").write_text("999999999\n")  # out of range
        chips = h.read_hwmon_chips(str(tmp_path / "class" / "hwmon"))
        assert chips == [
            {"temp_c": None, "power_w": None, "aiclk_mhz": None},  # f5
            {"temp_c": None, "power_w": None, "aiclk_mhz": None},  # f7
            {"temp_c": 40.0, "power_w": 30.0, "aiclk_mhz": None},  # f9
        ]

    def test_indexed_chips_sort_before_unindexed(self, tmp_path):
        make_hwmon(
            tmp_path, "hwmon1", "blackhole", "0000:f1:00.0", None, 1_000_000, 1_000
        )
        make_hwmon(tmp_path, "hwmon2", "blackhole", "0000:f9:00.0", 0, 2_000_000, 2_000)
        chips = h.read_hwmon_chips(str(tmp_path / "class" / "hwmon"))
        assert [c["power_w"] for c in chips] == [2.0, 1.0]

    def test_no_tenstorrent_hwmon(self, tmp_path):
        make_hwmon(tmp_path, "hwmon0", "k10temp", "0000:00:18.3", None, None, 70_000)
        assert h.read_hwmon_chips(str(tmp_path / "class" / "hwmon")) is None
        assert h.read_hwmon_chips(str(tmp_path / "missing")) is None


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
        hist = h.History(interval_s=10)
        for i in range(1000):
            hist.record(chips(10), T0 + i * 10)
        assert len(hist.to_dict()["fine"]) == 3600 // 10 + 2
        now = T0 + 999 * 10
        body = hist.range("1h", now)
        assert all(p["t"] >= now - 3600 for p in body["points"])
        assert len(body["points"]) <= h.MAX_POINTS

    def test_hour_is_downsampled_with_wider_step(self):
        hist = h.History(interval_s=5)
        for i in range(720):
            hist.record(chips(float(i)), T0 + i * 5)
        body = hist.range("1h", T0 + 719 * 5)
        assert len(body["points"]) <= h.MAX_POINTS
        assert body["step_s"] == 5 * 4  # 720 points / 180 -> 4 per bucket
        first = body["points"][0]
        assert first["box_power_w"] == pytest.approx((0 + 1 + 2 + 3) / 4)

    def test_coarse_ring_averages_minutes(self):
        hist = h.History(interval_s=10)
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
        hist = h.History(interval_s=60)
        for i in range(h.COARSE_LEN + 100):
            hist.record(chips(1), T0 + i * 60)
        assert len(hist.to_dict()["coarse"]) == h.COARSE_LEN
        body = hist.range("24h", T0 + (h.COARSE_LEN + 99) * 60)
        assert len(body["points"]) <= h.MAX_POINTS

    def test_average_handles_chip_count_changes_and_missing_values(self):
        hist = h.History(interval_s=10)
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

    def test_slightly_out_of_order_samples_are_ignored(self):
        hist = h.History(interval_s=10)
        hist.record(chips(10), T0 + 10)
        hist.record(chips(10), T0)
        hist.record(chips(10), T0 + 10)
        assert len(hist.to_dict()["fine"]) == 1

    def test_clock_set_back_starts_over_from_the_new_time(self):
        hist = h.History(interval_s=10)
        future = T0 + 86400
        hist.record(chips(10), future)
        hist.record(chips(10), future + 10)
        hist.record(chips(360.0), T0)  # clock corrected by a day
        hist.record(chips(360.0), T0 + 10)  # +1 Wh, not ignored
        assert [p["t"] for p in hist.to_dict()["fine"]] == [T0, T0 + 10]
        assert hist.energy(T0 + 10)["all_time_wh"] == pytest.approx(
            1.0 + 10 * 10 / 3600, abs=1e-3
        )

    def test_empty_history(self):
        hist = h.History()
        assert hist.range("1h", T0) == {"step_s": 10, "points": []}
        assert hist.energy(T0) == {
            "all_time_wh": 0.0,
            "hour_s": 3600,
            "hours": [],
            "days": [],
        }


# -- energy ----------------------------------------------------------------------


class TestEnergy:
    def test_integrates_watts_over_time_into_hours(self):
        hist = h.History(interval_s=10)
        for i in range(361):  # one hour of 100 W across two chips
            hist.record(chips(60.0, 40.0), T0 + i * 10)
        energy = hist.energy(T0 + 3600)
        assert energy["all_time_wh"] == pytest.approx(100.0)
        hours = energy_hours(hist, T0 + 3600)
        # the sample at T0+3600 lands in the next hour
        assert hours[T0] == pytest.approx(100.0 - 100 * 10 / 3600, abs=1e-3)
        assert hours[T0 + 3600] == pytest.approx(100 * 10 / 3600, abs=1e-3)
        assert energy["days"] == [{"date": DAY0, "wh": pytest.approx(100.0)}]

    def test_gaps_are_skipped(self):
        hist = h.History(interval_s=10)
        assert hist.max_gap_s == 45  # max(3 x 10, 10 + 35)
        hist.record(chips(360.0), T0)
        hist.record(chips(360.0), T0 + 10)  # +1 Wh
        hist.record(chips(360.0), T0 + 10 + 46)  # gap > 45 s: skipped
        hist.record(chips(360.0), T0 + 10 + 46 + 45)  # a slow read: +4.5 Wh
        assert hist.energy(T0)["all_time_wh"] == pytest.approx(5.5)

    def test_gap_threshold_scales_with_long_intervals(self):
        assert h.History(interval_s=60).max_gap_s == 180

    def test_samples_without_power_add_nothing(self):
        hist = h.History(interval_s=10)
        hist.record(chips(360.0), T0)
        hist.record([{"temp_c": 50.0, "power_w": None, "aiclk_mhz": None}], T0 + 10)
        hist.record(chips(360.0), T0 + 20)
        assert hist.energy(T0)["all_time_wh"] == pytest.approx(1.0)

    def test_utc_day_rollover(self):
        hist = h.History(interval_s=10)
        hist.record(chips(360.0), T0 + 86400 - 20)
        hist.record(chips(360.0), T0 + 86400 - 10)  # day 0: 1 Wh
        hist.record(chips(360.0), T0 + 86400)  # day 1
        hist.record(chips(360.0), T0 + 86400 + 10)
        energy = hist.energy(T0 + 86400 + 10)
        assert energy["days"] == [{"date": DAY0, "wh": 1.0}, {"date": DAY1, "wh": 2.0}]
        hours = energy_hours(hist, T0 + 86400 + 10)
        assert hours == {T0 + 86400 - 3600: 1.0, T0 + 86400: 2.0}
        assert energy["all_time_wh"] == pytest.approx(3.0)

    def test_buckets_are_capped_but_all_time_keeps_counting(self):
        hist = h.History(interval_s=60)
        # one 60 s sample per hour boundary is a gap, so feed pairs per day
        days = h.DAYS_KEPT + 20
        for d in range(days):
            hist.record(chips(60.0), T0 + d * 86400)
            hist.record(chips(60.0), T0 + d * 86400 + 60)  # +1 Wh
        now = T0 + (days - 1) * 86400 + 60
        saved = hist.to_dict()
        assert len(saved["days"]) == h.DAYS_KEPT
        assert len(saved["hours"]) <= h.HOURS_KEPT
        energy = hist.energy(now)
        assert energy["all_time_wh"] == pytest.approx(days)
        # only the last ~32 days of hours are returned
        assert all(
            e["t"] > now - (h.HOURS_RETURNED + 1) * 3600 for e in energy["hours"]
        )
        assert len(energy["hours"]) == 32

    def test_future_hour_buckets_are_not_returned(self):
        hist = h.History(interval_s=10)
        hist.record(chips(360.0), T0 + 7200)  # clock two hours ahead
        hist.record(chips(360.0), T0 + 7210)
        hist.record(chips(360.0), T0)  # clock corrected back
        hist.record(chips(360.0), T0 + 10)
        assert str(T0 + 7200) in hist.to_dict()["hours"]  # still held in memory
        assert list(energy_hours(hist, T0 + 10)) == [T0]


# -- persistence -----------------------------------------------------------------


class TestPersistence:
    def test_round_trip(self, tmp_path):
        hist = h.History(interval_s=10)
        for i in range(400):
            hist.record(chips(50.0, 25.0, temp=40.0 + i % 7), T0 + i * 10)
        path = tmp_path / "nested" / "hardware_history.json"
        now = T0 + 399 * 10
        hist.save(path)
        hist.save(path)  # second save keeps the first as .bak
        assert not list(path.parent.glob("*.tmp"))
        assert (path.parent / "hardware_history.json.bak").exists()

        restored = h.History(interval_s=10)
        restored.load(path, now=now)
        assert restored.range("1h", now) == hist.range("1h", now)
        assert restored.range("24h", now) == hist.range("24h", now)
        assert restored.energy(now) == hist.energy(now)

        # integration continues from where it left off
        restored.record(chips(50.0, 25.0), now + 10)
        hist.record(chips(50.0, 25.0), now + 10)
        assert restored.energy(now + 10) == hist.energy(now + 10)

    def test_future_last_t_is_clamped_at_load(self, tmp_path):
        hist = h.History(interval_s=10)
        hist.record(chips(360.0), T0 + 86400)  # saved by a clock a day ahead
        path = tmp_path / "h.json"
        hist.save(path)
        restored = h.History(interval_s=10)
        restored.load(path, now=T0)
        assert restored.range("24h", T0 + 86400)["points"] == []
        restored.record(chips(360.0), T0 + 10)
        restored.record(chips(360.0), T0 + 20)  # recorded, not ignored
        assert len(restored.to_dict()["fine"]) == 2

    def test_corrupt_file_falls_back_to_backup(self, tmp_path, caplog):
        hist = h.History(interval_s=10)
        hist.record(chips(360.0), T0)
        hist.record(chips(360.0), T0 + 10)
        path = tmp_path / "h.json"
        hist.save(path)
        hist.save(path)
        path.write_text("{truncated")
        restored = h.History(interval_s=10)
        with caplog.at_level("WARNING"):
            restored.load(path, now=T0 + 10)
        assert "unreadable hardware history" in caplog.text
        assert restored.energy(T0 + 10)["all_time_wh"] == pytest.approx(1.0)

    @pytest.mark.parametrize("content", ['{"version": 99, "fine": []}', "[]"])
    def test_unsupported_file_falls_back_to_backup(self, tmp_path, caplog, content):
        hist = h.History(interval_s=10)
        hist.record(chips(360.0), T0)
        hist.record(chips(360.0), T0 + 10)
        path = tmp_path / "h.json"
        hist.save(path)
        hist.save(path)
        path.write_text(content)
        restored = h.History(interval_s=10)
        with caplog.at_level("WARNING"):
            restored.load(path, now=T0 + 10)
        assert "unsupported hardware history" in caplog.text
        assert restored.energy(T0 + 10)["all_time_wh"] == pytest.approx(1.0)

    def test_concurrent_saves_do_not_collide(self, tmp_path):
        import threading

        hist = h.History(interval_s=10)
        for i in range(100):
            hist.record(chips(50.0), T0 + i * 10)
        path = tmp_path / "h.json"
        errors = []

        def save():
            try:
                for _ in range(20):
                    hist.save(path)
            except Exception as e:  # pragma: no cover - the failure being tested
                errors.append(e)

        threads = [threading.Thread(target=save) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert errors == []
        assert json.loads(path.read_text())["version"] == 2
        assert not list(tmp_path.glob("*.tmp"))

    @pytest.mark.parametrize(
        "content",
        [
            "",
            "not json",
            "[]",
            '{"version": 99, "fine": []}',
            '{"version": 2, "fine": "x", "days": [1], "hours": "x"}',
        ],
    )
    def test_bad_file_loads_empty(self, tmp_path, content):
        path = tmp_path / "h.json"
        path.write_text(content)
        hist = h.History()
        hist.load(path, now=T0)
        assert hist.range("24h", T0) == {"step_s": 60, "points": []}
        assert hist.energy(T0)["all_time_wh"] == 0.0

    def test_missing_file_loads_empty(self, tmp_path):
        hist = h.History()
        hist.load(tmp_path / "absent.json", now=T0)
        assert hist.energy(T0)["days"] == []

    def test_malformed_points_and_buckets_are_dropped(self):
        hist = h.History(interval_s=10)
        hist.load_dict(
            {
                "version": 2,
                "fine": [
                    {"t": T0, "chips": [{"temp_c": 50, "power_w": "x"}]},
                    {"t": "bad", "chips": []},
                    "junk",
                    {"t": T0 + 10, "chips": "junk"},
                ],
                "hours": {
                    str(T0): 2.0,
                    "x": 1.0,
                    str(T0 + 3600): -1,
                    str(T0 + 7200): "NaN",
                },
                "days": {
                    DAY0: 2.0,
                    "../../etc/x": 1.0,
                    "2026-1-001": 1.0,
                    "2026-01-02": -4,
                    "2026-01-03": "NaN",
                },
                "all_time_wh": "nope",
            },
            now=T0 + 10,
        )
        points = hist.range("1h", T0 + 10)["points"]
        assert points == [
            {
                "t": T0,
                "chips": [{"temp_c": 50.0, "power_w": None, "aiclk_mhz": None}],
                "box_power_w": None,
            }
        ]
        energy = hist.energy(T0 + 10)
        assert energy["days"] == [{"date": DAY0, "wh": 2.0}]
        assert energy["hours"] == [{"t": T0, "wh": 2.0}]
        assert energy["all_time_wh"] == 2.0
