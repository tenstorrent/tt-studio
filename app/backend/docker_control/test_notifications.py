# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""The notifications feed: the event ring, chip-heat hysteresis, the readiness
watcher's bookkeeping, the hooks that emit events, and the events endpoint."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from django.test import SimpleTestCase
from rest_framework.test import APIRequestFactory

from board_control.services import SystemResourceService
from docker_control import health_monitor, notifications, views
from docker_control.deployment_sync import _do_sync
from docker_control.docker_control_client import ContainerNotFound
from docker_control.models import ModelDeployment
from docker_control.notifications import ChipHeat, EventLog, ReadinessTracker
from docker_control.test_deploy_reservation import IsolatedStoreTestCase


class EventLogTests(IsolatedStoreTestCase):
    def _log(self, cap=200):
        return EventLog(Path(self._tmp.name) / "events.json", cap=cap)

    def test_seq_is_monotonic_and_the_ring_is_capped(self):
        log = self._log(cap=5)
        for i in range(12):
            log.emit("model_ready", f"m{i} is ready")
        events = log.since(0)
        self.assertEqual([e["seq"] for e in events], [8, 9, 10, 11, 12])
        self.assertEqual(log.latest(), 12)

    def test_events_survive_a_restart_and_seq_keeps_counting(self):
        log = self._log(cap=3)
        for i in range(5):
            log.emit("chips_hot", f"hot {i}")
        reloaded = self._log(cap=3)
        self.assertEqual(
            [e["title"] for e in reloaded.since(0)], ["hot 2", "hot 3", "hot 4"]
        )
        self.assertEqual(reloaded.emit("chips_hot", "again")["seq"], 6)

    def test_since_returns_only_newer_events_without_internal_fields(self):
        log = self._log()
        log.emit("model_ready", "a", key="k1")
        log.emit("model_failed", "b", link="/deployment-history")
        newer = log.since(1)
        self.assertEqual([e["title"] for e in newer], ["b"])
        self.assertEqual(set(newer[0]), {"seq", "at", "kind", "title", "body", "link"})
        self.assertEqual(log.since(2), [])
        self.assertNotIn("key", log.since(0)[0])

    def test_a_repeated_key_is_dropped(self):
        log = self._log()
        self.assertIsNotNone(log.emit("model_failed", "x", key="failed:1"))
        self.assertIsNone(log.emit("model_failed", "x", key="failed:1"))
        self.assertEqual(log.latest(), 1)
        # Long after, the same key is a new event (e.g. deployment ids restarted).
        later = notifications.time.time() + notifications._DEDUPE_SECONDS + 1
        with patch.object(notifications.time, "time", return_value=later):
            self.assertIsNotNone(log.emit("model_failed", "x", key="failed:1"))

    def test_unknown_kinds_and_external_links_are_rejected(self):
        log = self._log()
        self.assertIsNone(log.emit("pwned", "x"))
        self.assertIsNone(
            log.emit("model_ready", "x", link="https://example.invalid/")["link"]
        )
        self.assertIsNone(
            log.emit("model_ready", "y", link="//example.invalid")["link"]
        )
        self.assertEqual(
            log.emit("model_ready", "z", link="/models-deployed")["link"],
            "/models-deployed",
        )

    def test_text_is_bounded_to_one_line(self):
        event = self._log().emit(
            "model_failed", "t" * 500, "\n\nfirst line\nsecond line"
        )
        self.assertLessEqual(len(event["title"]), 120)
        self.assertEqual(event["body"], "first line")

    def test_the_feed_id_persists_and_changes_with_a_new_feed(self):
        log = self._log()
        log.emit("model_ready", "x")
        self.assertRegex(log.feed_id(), r"^[0-9a-f]{32}$")
        self.assertEqual(self._log().feed_id(), log.feed_id())
        (Path(self._tmp.name) / "events.json").unlink()
        self.assertNotEqual(self._log().feed_id(), log.feed_id())

    def test_a_corrupt_file_starts_fresh(self):
        path = Path(self._tmp.name) / "events.json"
        path.write_text("{not json")
        log = EventLog(path)
        self.assertEqual(log.since(0), [])
        self.assertEqual(log.emit("model_ready", "x")["seq"], 1)
        self.assertEqual(json.loads(path.read_text())["seq"], 1)


class ChipHeatTests(SimpleTestCase):
    def test_alerts_once_and_rearms_only_after_cooling(self):
        heat = ChipHeat(hot=90, rearm=80)
        self.assertEqual(heat.observe({0: 91.0}), [(0, 91.0)])
        self.assertEqual(heat.observe({0: 95.0}), [])
        self.assertEqual(heat.observe({0: 85.0}), [])  # cooler, but not cool enough
        self.assertEqual(heat.observe({0: 92.0}), [])
        self.assertEqual(heat.observe({0: 79.0}), [])  # re-armed
        self.assertEqual(heat.observe({0: 90.0}), [(0, 90.0)])

    def test_chips_are_tracked_independently(self):
        heat = ChipHeat(hot=90, rearm=80)
        self.assertEqual(heat.observe({0: 91.0, 1: 60.0}), [(0, 91.0)])
        self.assertEqual(heat.observe({0: 91.0, 1: 93.0}), [(1, 93.0)])


def _dep(dep_id, status, deployed_ago=3600, **extra):
    deployed_at = datetime.now(timezone.utc) - timedelta(seconds=deployed_ago)
    return SimpleNamespace(
        id=dep_id, status=status, deployed_at=deployed_at, model_name="ns/M", **extra
    )


class ReadinessTrackerTests(SimpleTestCase):
    def test_a_model_seen_starting_is_announced_once_when_healthy(self):
        tracker = ReadinessTracker()
        self.assertEqual(tracker.tick([_dep(1, "starting")], lambda d: True), [])
        self.assertEqual(tracker.tick([_dep(1, "running")], lambda d: None), [])
        ready = tracker.tick([_dep(1, "running")], lambda d: True)
        self.assertEqual([d.id for d in ready], [1])
        probe = MagicMock(return_value=True)
        self.assertEqual(tracker.tick([_dep(1, "running")], probe), [])
        probe.assert_not_called()  # settled: no more probing

    def test_an_already_ready_model_is_not_news(self):
        tracker = ReadinessTracker()
        self.assertEqual(tracker.tick([_dep(1, "running")], lambda d: True), [])

    def test_a_fresh_model_first_seen_ready_is_announced(self):
        tracker = ReadinessTracker()
        ready = tracker.tick([_dep(1, "running", deployed_ago=20)], lambda d: True)
        self.assertEqual([d.id for d in ready], [1])

    def test_unprobeable_and_unknown_models_are_handled(self):
        tracker = ReadinessTracker()
        tracker.tick([_dep(1, "starting"), _dep(2, "starting")], lambda d: None)
        self.assertEqual(
            tracker.tick(
                [_dep(1, "running"), _dep(2, "running")],
                lambda d: "skip" if d.id == 1 else "ignore",
            ),
            [],
        )
        ready = tracker.tick([_dep(1, "running"), _dep(2, "running")], lambda d: True)
        self.assertEqual([d.id for d in ready], [1])

    def test_a_slow_probe_after_a_restart_is_not_a_new_ready(self):
        # First seen running (backend restarted under a long-running model): a
        # failed or timed-out probe doesn't make it warming, so recovery is silent.
        tracker = ReadinessTracker()
        self.assertEqual(tracker.tick([_dep(1, "running")], lambda d: False), [])
        self.assertFalse(tracker.is_warming(1))
        self.assertEqual(tracker.tick([_dep(1, "running")], lambda d: True), [])
        # Answering "starting" does make it warming.
        tracker.tick([_dep(2, "running")], lambda d: None)
        self.assertTrue(tracker.is_warming(2))
        self.assertEqual(
            [d.id for d in tracker.tick([_dep(2, "running")], lambda d: True)], [2]
        )

    def test_undecided_models_stop_being_probed(self):
        tracker = ReadinessTracker()
        probe = MagicMock(return_value="skip")
        tracker.tick([_dep(1, "running")], probe, now=0)
        tracker.tick(
            [_dep(1, "running")], probe, now=notifications._UNDECIDED_SECONDS + 1
        )
        tracker.tick(
            [_dep(1, "running")], probe, now=notifications._UNDECIDED_SECONDS + 20
        )
        self.assertEqual(probe.call_count, 1)

    def test_probes_per_tick_are_bounded(self):
        tracker = ReadinessTracker()
        probe = MagicMock(return_value=None)
        tracker.tick([_dep(i, "running") for i in range(50)], probe)
        self.assertEqual(probe.call_count, notifications._MAX_PROBES_PER_TICK)

    def test_long_warming_models_are_given_up_and_gone_ones_forgotten(self):
        tracker = ReadinessTracker()
        tracker.tick([_dep(1, "starting")], lambda d: None, now=0)
        probe = MagicMock(return_value=True)
        later = notifications._GIVE_UP_SECONDS + 1
        self.assertEqual(tracker.tick([_dep(1, "running")], probe, now=later), [])
        probe.assert_not_called()
        tracker.tick([], probe, now=later)
        self.assertEqual(
            (tracker._first_seen, tracker._warming, tracker._settled),
            ({}, set(), set()),
        )

    def test_watch_tick_emits_model_ready(self):
        events = []
        records = [_dep(7, "running", container_id="c" * 64)]
        tracker = ReadinessTracker()
        tracker._warming.add(7)
        with patch.object(notifications, "_tracker", tracker), patch.object(
            ModelDeployment.objects, "filter", return_value=records
        ), patch.object(
            notifications, "_make_probe", return_value=lambda d: True
        ), patch.object(
            notifications, "_emit", side_effect=lambda *a, **k: events.append((a, k))
        ):
            notifications.watch_tick()
        self.assertEqual(events[0][0][:2], ("model_ready", "M is ready"))

    def test_watch_tick_reads_the_cache_without_refreshing_it_and_probes_quietly(self):
        cid = "c" * 64
        records = [_dep(7, "running", container_id=cid)]
        entry = {"health_url": "model-host:7000/health", "model_impl": None}
        with patch.object(notifications, "_tracker", ReadinessTracker()), patch.object(
            ModelDeployment.objects, "filter", return_value=records
        ), patch(
            "model_control.model_utils.read_deploy_cache",
            return_value={cid[:12]: entry},
        ) as read, patch(
            "model_control.model_utils.get_deploy_cache"
        ) as refresh, patch(
            "model_control.model_utils.health_check", return_value=(None, "")
        ) as check:
            notifications.watch_tick()
        read.assert_called_once()
        refresh.assert_not_called()
        self.assertTrue(check.call_args.kwargs["quiet"])


CONTAINER_ID = "a" * 64


class HookTests(IsolatedStoreTestCase):
    def _kinds(self):
        return [e["kind"] for e in notifications.event_log.since(0)]

    def _starting(self, **fields):
        return ModelDeployment.objects.create(
            container_id="job-1",
            container_name="m",
            model_name="org/Model-8B",
            device="p150",
            status="starting",
            **fields,
        )

    def test_a_failed_deploy_job_emits_model_failed_once(self):
        self._starting()
        _do_sync("job-1", {"status": "error", "message": "RuntimeError: boom"})
        _do_sync("job-1", {"status": "error", "message": "RuntimeError: boom"})
        events = notifications.event_log.since(0)
        self.assertEqual([e["kind"] for e in events], ["model_failed"])
        self.assertEqual(events[0]["title"], "Model-8B couldn't start")
        self.assertEqual(events[0]["link"], "/deployment-history")

    def test_cancelled_or_user_stopped_deploys_are_quiet(self):
        self._starting()
        _do_sync("job-1", {"status": "cancelled"})
        dep = self._starting(stopped_by_user=True)
        dep.container_id = "job-2"
        dep.save()
        _do_sync("job-2", {"status": "failed"})
        self.assertEqual(self._kinds(), [])

    def test_an_unexpected_death_emits_once(self):
        ModelDeployment.objects.create(
            container_id=CONTAINER_ID,
            container_name="c",
            model_name="ns/x",
            device="p150",
            status="running",
            port=7000,
        )
        docker = MagicMock()
        docker.get_container.side_effect = ContainerNotFound(CONTAINER_ID)
        with patch.object(
            health_monitor, "get_docker_client", return_value=docker
        ), patch.object(health_monitor, "_service_unreachable", False), patch.object(
            health_monitor, "_remove_dead_container_in_background"
        ):
            health_monitor.check_container_health()
            health_monitor.check_container_health()  # already dead: not re-checked
        events = notifications.event_log.since(0)
        self.assertEqual([e["kind"] for e in events], ["model_stopped_unexpectedly"])
        self.assertEqual(events[0]["title"], "x stopped unexpectedly")

    def _die(self, side_effect=None):
        docker = MagicMock()
        docker.get_container.side_effect = side_effect or ContainerNotFound(
            CONTAINER_ID
        )
        with patch.object(
            health_monitor, "get_docker_client", return_value=docker
        ), patch.object(health_monitor, "_service_unreachable", False), patch.object(
            health_monitor, "_remove_dead_container_in_background"
        ):
            health_monitor.check_container_health()

    def _running(self):
        return ModelDeployment.objects.create(
            container_id=CONTAINER_ID,
            container_name="c",
            model_name="ns/x",
            device="p150",
            status="running",
            port=7000,
        )

    def test_a_death_during_warm_up_is_a_failed_start(self):
        dep = self._running()
        tracker = ReadinessTracker()
        tracker.tick([dep], lambda d: None)  # answered "starting", never ready
        with patch.object(notifications, "_tracker", tracker):
            self._die()
        events = notifications.event_log.since(0)
        self.assertEqual([e["kind"] for e in events], ["model_failed"])
        self.assertEqual(events[0]["title"], "x couldn't start")

    def test_a_stop_racing_the_poll_is_not_a_crash(self):
        dep = self._running()

        def user_stops(_cid):
            dep.stopped_by_user = True
            dep.save()
            raise ContainerNotFound(CONTAINER_ID)

        self._die(user_stops)
        self.assertEqual(self._kinds(), [])
        # The monitor's stale copy must not overwrite the user's stop.
        self.assertTrue(ModelDeployment.objects.get(id=dep.id).stopped_by_user)

    def test_a_stale_starting_record_emits_model_failed(self):
        dep = self._starting()
        dep.deployed_at = datetime.now(timezone.utc) - timedelta(hours=1)
        dep.save()
        with patch("docker_control.docker_utils.stop_container"):
            health_monitor._cleanup_stale_starting_records()
        self.assertEqual(self._kinds(), ["model_failed"])

    def test_a_failed_chip_reset_emits_board_reset_failed(self):
        async def run():
            async for _ in views._astream_tt_smi_reset([0, 1], force_refresh=False):
                pass

        with patch.object(
            views.asyncio, "create_subprocess_exec", side_effect=OSError("no tt-smi")
        ), patch.object(SystemResourceService, "set_resetting_state"), patch.object(
            SystemResourceService, "clear_device_state_cache"
        ):
            asyncio.run(run())
        events = notifications.event_log.since(0)
        self.assertEqual([e["kind"] for e in events], ["board_reset_failed"])
        self.assertEqual(events[0]["title"], "Chips 0, 1 couldn't be reset")

    def _run_reset(self, agen_factory, returncode):
        proc = MagicMock(returncode=returncode)
        proc.stdout.readline = AsyncMock(return_value=b"")
        proc.wait = AsyncMock(return_value=returncode)

        async def run():
            async for _ in agen_factory():
                pass

        with patch.object(
            views.asyncio, "create_subprocess_exec", AsyncMock(return_value=proc)
        ), patch.object(SystemResourceService, "set_resetting_state"), patch.object(
            SystemResourceService, "clear_device_state_cache"
        ), patch.object(SystemResourceService, "force_refresh_tt_smi_cache"):
            asyncio.run(run())
        return self._kinds()

    def test_a_user_reset_announces_success_but_a_stop_and_reset_does_not(self):
        stop_phase = lambda: views._astream_reset_phase(  # noqa: E731
            [0], force_refresh=False, success_msg="ok", partial_msg="no"
        )
        self.assertEqual(self._run_reset(stop_phase, 0), [])
        user_reset = lambda: views._astream_reset_phase(  # noqa: E731
            [0],
            force_refresh=False,
            success_msg="ok",
            partial_msg="no",
            announce_success=True,
        )
        self.assertEqual(self._run_reset(user_reset, 0), ["board_reset_done"])

    def test_reset_all_reports_once(self):
        async def stop_nothing(cid, label):
            yield f"{label} is still running"

        def reset_all(remaining):
            async def go():
                with patch.object(
                    views,
                    "get_container_status",
                    side_effect=[{}, remaining, remaining, remaining, remaining],
                ), patch.object(views, "_reset_all_write_state"), patch.object(
                    views, "_astream_stop_remove_container", stop_nothing
                ):
                    await views._run_reset_all_job()
                    return
                yield  # pragma: no cover

            return go()

        # Models that won't stop: one failure, no reset.
        self.assertEqual(
            self._run_reset(lambda: reset_all({"cid": {"name": "m"}}), 0),
            ["board_reset_failed"],
        )
        self.assertEqual(
            notifications.event_log.since(0)[-1]["body"],
            "Some models could not be stopped: m",
        )
        # Reset ran and succeeded: one success.
        self.assertEqual(
            self._run_reset(lambda: reset_all({}), 0),
            ["board_reset_failed", "board_reset_done"],
        )

    def test_reset_all_failing_after_the_reset_does_not_report_twice(self):
        writes = []

        def write(state):
            # The final "done" write fails once, after tt-smi has already reported.
            writes.append(state.get("step"))
            if state.get("step") == "done" and writes.count("done") == 1:
                raise OSError("disk full")

        async def go():
            with patch.object(
                views, "get_container_status", return_value={}
            ), patch.object(views, "_reset_all_write_state", side_effect=write):
                await views._run_reset_all_job()
            return
            yield  # pragma: no cover

        self.assertEqual(self._run_reset(go, 1), ["board_reset_failed"])
        self.assertEqual(writes.count("done"), 2)  # the except path ran too

    def test_board_api_reset_reports_its_outcome(self):
        from board_control.views import DeviceResetView

        request = APIRequestFactory().post("/board/device-reset/")
        with patch(
            "docker_control.docker_utils.perform_reset",
            return_value={"status": "success"},
        ):
            DeviceResetView.as_view()(request)
        with patch(
            "docker_control.docker_utils.perform_reset", side_effect=RuntimeError("x")
        ):
            DeviceResetView.as_view()(APIRequestFactory().post("/board/device-reset/"))
        self.assertEqual(self._kinds(), ["board_reset_done", "board_reset_failed"])

    def test_fresh_tt_smi_telemetry_feeds_the_heat_alert(self):
        reading = {
            "device_info": [
                {
                    "board_info": {"board_type": "p150a"},
                    "telemetry": {"asic_temperature": "95.5"},
                },
                {
                    "board_info": {"board_type": "p150a"},
                    "telemetry": {"asic_temperature": "40.0"},
                },
            ]
        }
        process = MagicMock(returncode=0)
        process.communicate.return_value = (json.dumps(reading), "")
        with patch.object(notifications, "chip_heat", ChipHeat()), patch(
            "board_control.services.cache"
        ) as cache, patch(
            "board_control.services.os.path.exists", return_value=True
        ), patch(
            "board_control.services.subprocess.Popen", return_value=process
        ), patch.object(
            SystemResourceService, "is_reset_in_progress", return_value=False
        ):
            cache.get.return_value = None
            SystemResourceService.get_device_state()
            SystemResourceService.get_device_state()  # still hot: no second alert
        events = notifications.event_log.since(0)
        self.assertEqual([e["title"] for e in events], ["Chip 0 is hot: 96 °C"])


class EventsEndpointTests(IsolatedStoreTestCase):
    def _get(self, query=""):
        request = APIRequestFactory().get(f"/docker/events/{query}")
        return views.NotificationEventsView.as_view()(request)

    def test_returns_events_after_since_and_the_latest_seq(self):
        for i in range(3):
            notifications.event_log.emit("model_ready", f"m{i}")
        response = self._get("?since=1")
        self.assertEqual(response.status_code, 200)
        self.assertEqual([e["seq"] for e in response.data["events"]], [2, 3])
        self.assertEqual(response.data["latest"], 3)
        self.assertEqual(response.data["feed_id"], notifications.event_log.feed_id())
        self.assertEqual(len(self._get().data["events"]), 3)

    def test_since_must_be_a_non_negative_integer(self):
        for bad in ("-1", "abc", "1.5", "", "1e3", "9" * 19, "%D9%A3", "1%0A"):
            response = self._get(f"?since={bad}")
            self.assertEqual(response.status_code, 400, bad)
            self.assertIn("error", response.data)

    def test_the_route_is_wired(self):
        from django.urls import resolve

        self.assertIs(
            resolve("/docker/events/").func.view_class, views.NotificationEventsView
        )
