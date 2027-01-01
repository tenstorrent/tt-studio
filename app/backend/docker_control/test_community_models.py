# SPDX-License-Identifier: Apache-2.0
#
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Tests for the community-model path (tt-model-manager).

No network and no hardware: what is covered is the translation layer — a bundle
manifest becoming a model_impl, a model_id round-tripping, and the launcher dispatch
that decides which backend owns a deploy. Those are the places where a mistake would
send a community model down the inference-server path or lose its profile.
"""

import unittest
from unittest.mock import patch

from docker_control.test_deploy_reservation import IsolatedStoreTestCase

from shared_config.community_model_config import (
    CommunityModelImpl,
    arch_for_board,
    build_community_model_impl,
    community_model_id,
    community_model_type,
    devices_for_hardware,
    no_page_reason,
    is_community_model_id,
    parse_community_model_id,
    profile_for_chips,
)
from shared_config.device_config import DeviceConfigurations
from shared_config.model_type_config import ModelTypes

# Shaped like a real `tt_model_runner.py inspect` document.
BUNDLE = {
    "repo_id": "tt-hous/qwen3.8-flash-next-p300x2",
    "name": "qwen3.8-flash-next-p300x2",
    "arch": "blackhole",
    "kind": "vllm-plugin",
    "supported": True,
    "image": "tt-model/qwen3.8-flash-next-p300x2:d4eca6fb35da",
    "image_present": True,
    "weights_repo": "Qwen/Qwen3.8-Flash-Next",
    "default_profile": "batch1-latency",
    "profiles": [
        {
            "name": "batch1-latency",
            "hardware": "p300x2",
            "mesh_device": "(4, 1)",
            "chips_required": 4,
            "port": 8000,
            "max_model_len": 4096,
            "tool_parser": None,
            "reasoning_parser": "qwen3",
        },
        {
            "name": "long-context",
            "hardware": "p300x2",
            "mesh_device": "(4, 1)",
            "chips_required": 4,
            "port": 8000,
            "max_model_len": 262144,
            "tool_parser": "hermes",
            "reasoning_parser": "qwen3",
        },
    ],
}


class ModelIdTests(unittest.TestCase):
    def test_round_trip_with_profile(self):
        model_id = community_model_id("ns/name", "fast")
        self.assertEqual(parse_community_model_id(model_id), ("ns/name", "fast"))

    def test_round_trip_without_profile(self):
        model_id = community_model_id("ns/name")
        self.assertEqual(parse_community_model_id(model_id), ("ns/name", None))

    def test_catalog_ids_are_not_community_ids(self):
        # A Hub repo must never be able to shadow a catalog entry.
        self.assertFalse(is_community_model_id("id_mock_vllm_modelv0.0.1"))
        self.assertFalse(is_community_model_id(None))
        self.assertTrue(is_community_model_id(community_model_id("ns/name")))

    def test_parsing_rejects_a_catalog_id(self):
        with self.assertRaises(ValueError):
            parse_community_model_id("id_external-something")


class BuildImplTests(unittest.TestCase):
    def test_uses_the_default_profile(self):
        impl = build_community_model_impl(BUNDLE)
        self.assertEqual(impl.profile, "batch1-latency")
        self.assertEqual(impl.model_name, BUNDLE["repo_id"])
        self.assertEqual(impl.model_type, ModelTypes.CHAT)
        self.assertEqual(impl.service_route, "/v1/chat/completions")
        self.assertEqual(impl.hf_model_id, "Qwen/Qwen3.8-Flash-Next")
        self.assertEqual(impl.author, "tt-hous")
        self.assertTrue(impl.is_community)

    def test_named_profile_overrides_the_default(self):
        impl = build_community_model_impl(BUNDLE, "long-context")
        self.assertEqual(impl.profile, "long-context")
        self.assertEqual(impl.max_model_len, 262144)

    def test_tool_calling_comes_from_the_manifest(self):
        # Declared per profile, so it must not be read off the bundle as a whole.
        self.assertFalse(build_community_model_impl(BUNDLE).tool_calling_enabled)
        self.assertTrue(
            build_community_model_impl(BUNDLE, "long-context").tool_calling_enabled
        )

    def test_chips_and_devices_come_from_the_profile_mesh(self):
        impl = build_community_model_impl(BUNDLE)
        self.assertEqual(impl.chips_required, 4)
        self.assertEqual(impl.device_configurations, frozenset({DeviceConfigurations.P300x2}))

    def test_service_port_is_carried_through(self):
        # TT Studio's allocated host port has to reach the launcher, since it moves
        # both the published mapping and the engine's own port.
        self.assertEqual(build_community_model_impl(BUNDLE, service_port=20001).service_port, 20001)

    def test_unknown_profile_falls_back_rather_than_raising(self):
        impl = build_community_model_impl(BUNDLE, "no-such-profile")
        self.assertIn(impl.profile, {"batch1-latency", "long-context"})

    def test_bundle_without_profiles_still_builds(self):
        impl = build_community_model_impl(
            {"repo_id": "ns/name", "kind": "vllm-plugin", "default_profile": "default"}
        )
        self.assertEqual(impl.profile, "default")
        self.assertEqual(impl.chips_required, 1)

    def test_serializes_for_http(self):
        # The deploy cache renders model_impl with asdict(); enums must not leak.
        data = build_community_model_impl(BUNDLE).asdict()
        self.assertEqual(data["model_type"], "chat")
        self.assertEqual(data["device_configurations"], ["P300x2"])


# Shaped like changh95/qwen-image-2.1-p150's `inspect` document.
DIT_BUNDLE = {
    "repo_id": "changh95/qwen-image-2.1-p150",
    "kind": "tt-dit-server",
    "task": "text-to-image",
    "weights_repo": "Qwen/Qwen-Image-2.1",
    "default_profile": "default",
    "profiles": [{"name": "default", "hardware": "p150", "chips_required": 1}],
}


class ModelTypeTests(unittest.TestCase):
    def test_vllm_bundles_are_chat_whatever_the_task(self):
        self.assertEqual(community_model_type("vllm-plugin", None), ModelTypes.CHAT)
        self.assertEqual(community_model_type("vllm-fork", "robotics"), ModelTypes.CHAT)

    def test_dit_image_tasks_are_image_generation(self):
        for task in ("text-to-image", "image-to-image"):
            self.assertEqual(
                community_model_type("tt-dit-server", task), ModelTypes.IMAGE_GENERATION
            )

    def test_dit_speech_tasks_use_the_openai_audio_routes(self):
        # The TTS and speech-recognition pages speak OpenAI's audio contract, which
        # Fish S2 Pro serves; the route is fixed rather than discovered.
        tts = build_community_model_impl({**DIT_BUNDLE, "task": "text-to-speech"})
        self.assertEqual(tts.model_type, ModelTypes.TTS)
        self.assertEqual(tts.service_route, "/v1/audio/speech")
        stt = build_community_model_impl(
            {**DIT_BUNDLE, "task": "automatic-speech-recognition"}
        )
        self.assertEqual(stt.model_type, ModelTypes.SPEECH_RECOGNITION)
        self.assertEqual(stt.service_route, "/v1/audio/transcriptions")

    def test_dit_tasks_without_a_page_deploy_as_unknown(self):
        for task in ("robotics", "depth-estimation", "never-seen", None):
            self.assertEqual(
                community_model_type("tt-dit-server", task), ModelTypes.UNKNOWN
            )

    def test_unlisted_engines_deploy_as_unknown(self):
        self.assertEqual(
            community_model_type("something-new", "text-to-image"), ModelTypes.UNKNOWN
        )

    def test_no_page_reason_comes_from_the_overrides_file(self):
        self.assertIsNone(no_page_reason("tt-dit-server", "text-to-image"))
        self.assertIsNone(no_page_reason("vllm-plugin", None))
        self.assertIn("Robot policies", no_page_reason("tt-dit-server", "robotics"))

    def test_no_page_reason_covers_what_the_file_does_not_list(self):
        self.assertIn("never-seen", no_page_reason("tt-dit-server", "never-seen"))
        self.assertIn("something-new", no_page_reason("something-new", None))

    def test_an_image_bundle_registers_no_route(self):
        # Each tt-dit app picks its own routes; the image view reads them off the
        # container's OpenAPI document instead.
        impl = build_community_model_impl(DIT_BUNDLE)
        self.assertEqual(impl.model_type, ModelTypes.IMAGE_GENERATION)
        self.assertEqual(impl.service_route, "")
        self.assertEqual(impl.display_model_type, "IMAGE")

    def test_a_bundle_without_a_page_builds_as_unknown(self):
        impl = build_community_model_impl({**DIT_BUNDLE, "task": "robotics"})
        self.assertEqual(impl.model_type, ModelTypes.UNKNOWN)
        self.assertEqual(impl.service_route, "")
        self.assertEqual(impl.display_model_type, "OTHER")


class HardwareMappingTests(unittest.TestCase):
    def test_known_labels(self):
        self.assertEqual(devices_for_hardware("p150"), frozenset({DeviceConfigurations.P150}))
        self.assertEqual(devices_for_hardware("P300X2"), frozenset({DeviceConfigurations.P300x2}))

    def test_unknown_label_is_empty_not_wrong(self):
        # Empty reads as "compatibility unknown"; a new device target must not
        # silently hide a model.
        self.assertEqual(devices_for_hardware("p999x9"), frozenset())
        self.assertEqual(devices_for_hardware(None), frozenset())

    def test_board_to_arch(self):
        self.assertEqual(arch_for_board("P300x2"), "blackhole")
        self.assertEqual(arch_for_board("N300"), "wormhole")
        self.assertEqual(arch_for_board("T3K"), "wormhole")
        self.assertIsNone(arch_for_board("unknown"))
        self.assertIsNone(arch_for_board(None))


class LauncherDispatchTests(unittest.TestCase):
    def test_dispatch_by_model_id(self):
        from docker_control import launchers

        self.assertEqual(
            launchers.source_for_model_id(community_model_id("ns/name")),
            launchers.COMMUNITY,
        )
        self.assertEqual(
            launchers.source_for_model_id("id_mock_vllm_modelv0.0.1"),
            launchers.INFERENCE_SERVER,
        )
        self.assertIs(
            type(launchers.for_model_id(community_model_id("ns/name"))),
            launchers.TTModelManagerLauncher,
        )

    def test_community_impl_is_coding_agent_eligible_on_structure(self):
        # It has no catalog entry to allowlist, so it qualifies the way an
        # externally-registered model does; tool_calling_enabled still gates usability.
        from shared_config.coding_agent_config import is_coding_agent_eligible

        self.assertTrue(
            is_coding_agent_eligible(build_community_model_impl(BUNDLE, "long-context"))
        )


class ImplFromDeploymentTests(unittest.TestCase):
    class _Deployment:
        model_name = "ns/name"
        community_model_id = community_model_id("ns/name", "fast")
        service_route = "/v1/chat/completions"
        port = 7001
        hf_model_id = "org/weights"
        tool_calling_enabled = True
        device_ids = [1]
        device = "blackhole"

    def test_rebuilds_without_a_hub_request(self):
        from shared_config.community_model_config import community_impl_from_deployment

        impl = community_impl_from_deployment(self._Deployment())
        self.assertIsInstance(impl, CommunityModelImpl)
        self.assertEqual(impl.repo_id, "ns/name")
        self.assertEqual(impl.profile, "fast")
        self.assertEqual(impl.service_port, 7001)
        self.assertTrue(impl.tool_calling_enabled)

    def test_an_image_record_keeps_its_type_and_empty_route(self):
        from shared_config.community_model_config import community_impl_from_deployment

        dep = self._Deployment()
        dep.model_type = "image_generation"
        dep.service_route = ""
        impl = community_impl_from_deployment(dep)
        self.assertEqual(impl.model_type, ModelTypes.IMAGE_GENERATION)
        self.assertEqual(impl.service_route, "")

    def test_returns_none_for_a_non_community_record(self):
        class Plain:
            model_name = "Llama-3.1-8B-Instruct"
            community_model_id = None

        from shared_config.community_model_config import community_impl_from_deployment

        self.assertIsNone(community_impl_from_deployment(Plain()))


class ReservationTests(unittest.TestCase):
    """A community deploy must reserve exactly the chips the bundle's profile declares.

    tt-model-manager scopes the container to the chips it is handed, so the reservation
    can match the manifest instead of claiming the board: a 1-chip bundle has to leave
    the other slots of a P300x2 free for another model.
    """

    class _Allocator:
        """Stands in for ChipSlotAllocator, recording what it was asked to allocate."""

        total_slots = 4
        board_type = "P300x2"

        def __init__(self, base=0, error=None):
            self._base = base
            self._error = error
            self.call = None

        def allocate_chip_slot(self, model_name, manual_override=None, chips_required=None):
            self.call = (model_name, manual_override, chips_required)
            if self._error:
                raise self._error
            return self._base if manual_override is None else manual_override

        def slot_group(self, device_id, chips_required):
            if chips_required >= 4 or chips_required >= self.total_slots:
                return list(range(self.total_slots))
            return list(range(device_id, device_id + chips_required))

    def _allocate(self, allocator, bundle=BUNDLE, manual=None):
        from docker_control.community_deploy import _allocate_slots

        with patch("docker_control.community_deploy.ChipSlotAllocator", lambda: allocator):
            return _allocate_slots(build_community_model_impl(bundle), manual)

    @staticmethod
    def _bundle_with(**profile_overrides):
        bundle = dict(BUNDLE)
        bundle["profiles"] = [{**BUNDLE["profiles"][0], **profile_overrides}]
        bundle["default_profile"] = bundle["profiles"][0]["name"]
        return bundle

    def test_a_whole_board_bundle_still_takes_every_slot(self):
        allocator = self._Allocator()
        device_id, device_ids = self._allocate(allocator)
        self.assertEqual(device_id, 0)
        self.assertEqual(device_ids, [0, 1, 2, 3])
        self.assertEqual(allocator.call[2], 4)

    def test_a_single_chip_bundle_reserves_one_slot(self):
        bundle = self._bundle_with(hardware="p150", mesh_device="P150", chips_required=1)
        allocator = self._Allocator(base=2)
        device_id, device_ids = self._allocate(allocator, bundle)
        self.assertEqual(device_id, 2)
        self.assertEqual(device_ids, [2])
        self.assertEqual(allocator.call[2], 1)

    def test_a_two_chip_bundle_reserves_one_card(self):
        bundle = self._bundle_with(hardware="p300", mesh_device="(2, 1)", chips_required=2)
        allocator = self._Allocator(base=2)
        _, device_ids = self._allocate(allocator, bundle)
        self.assertEqual(device_ids, [2, 3])

    def test_a_pinned_slot_is_passed_through_as_the_manual_override(self):
        bundle = self._bundle_with(hardware="p150", mesh_device="P150", chips_required=1)
        allocator = self._Allocator()
        device_id, device_ids = self._allocate(allocator, bundle, manual=3)
        self.assertEqual((device_id, device_ids), (3, [3]))
        self.assertEqual(allocator.call[1], 3)

    def test_a_bundle_larger_than_the_board_is_refused(self):
        from docker_control.chip_allocator import AllocationError

        bundle = self._bundle_with(hardware="p150x8", mesh_device="(8, 1)", chips_required=8)
        with self.assertRaises(AllocationError):
            self._allocate(self._Allocator(), bundle)

    def test_a_busy_board_is_refused(self):
        from docker_control.chip_allocator import MultiChipConflictError

        conflict = MultiChipConflictError("board busy")
        with self.assertRaises(MultiChipConflictError):
            self._allocate(self._Allocator(error=conflict))

    def test_a_profile_for_another_board_is_refused(self):
        from docker_control.chip_allocator import AllocationError

        allocator = self._Allocator()
        allocator.board_type = "N300"
        with self.assertRaises(AllocationError):
            self._allocate(allocator)
        self.assertIsNone(allocator.call)


class RequestedDeviceIdTests(unittest.TestCase):
    """Parsing the deploy form's device_id, which arrives as an int or "0,1"."""

    def _parse(self, raw):
        from docker_control.community_deploy import _requested_device_ids

        return _requested_device_ids(raw)

    def test_auto_placement_when_absent_or_blank(self):
        for raw in (None, "", "   "):
            self.assertEqual(self._parse(raw), [])

    def test_reads_an_int_or_a_string(self):
        self.assertEqual(self._parse(2), [2])
        self.assertEqual(self._parse("2"), [2])

    def test_reads_every_slot_of_a_group(self):
        self.assertEqual(self._parse("2, 3"), [2, 3])

    def test_junk_falls_back_to_auto_placement(self):
        self.assertEqual(self._parse("nope"), [])


# One profile per mesh, like jashansinghTT/olmo-3.1-32b-instruct-blackhole.
TIERED_BUNDLE = {
    **BUNDLE,
    "repo_id": "ns/tiered",
    "default_profile": "p150",
    "profiles": [
        {"name": "p150", "hardware": "p150", "chips_required": 1},
        {"name": "p300", "hardware": "p300", "chips_required": 2},
        {"name": "p300-long", "hardware": "p300", "chips_required": 2},
        {"name": "p300x2", "hardware": "p300x2", "chips_required": 4},
    ],
}


class ProfileForChipsTests(unittest.TestCase):
    def test_picks_the_profile_with_that_mesh(self):
        self.assertEqual(profile_for_chips(TIERED_BUNDLE, 4), "p300x2")

    def test_first_in_manifest_order_wins_a_tie(self):
        self.assertEqual(profile_for_chips(TIERED_BUNDLE, 2), "p300")

    def test_the_preferred_profile_wins_a_tie(self):
        self.assertEqual(profile_for_chips(TIERED_BUNDLE, 2, "p300-long"), "p300-long")

    def test_a_preferred_profile_of_another_size_is_ignored(self):
        self.assertEqual(profile_for_chips(TIERED_BUNDLE, 2, "p150"), "p300")

    def test_no_matching_mesh(self):
        self.assertIsNone(profile_for_chips(TIERED_BUNDLE, 8))
        self.assertIsNone(profile_for_chips({}, 1))


class PinnedProfileTests(unittest.TestCase):
    """An explicit multi-device pin deploys the profile with that mesh."""

    def _resolve(self, pinned, profile=None):
        from docker_control.community_deploy import _impl_for_pinned_devices

        impl = build_community_model_impl(TIERED_BUNDLE, profile)
        with patch(
            "docker_control.community_deploy.fetch_bundle", return_value=TIERED_BUNDLE
        ):
            return _impl_for_pinned_devices(impl, pinned)

    def test_a_card_pin_switches_to_the_two_chip_profile(self):
        impl = self._resolve([2, 3])
        self.assertEqual((impl.profile, impl.chips_required), ("p300", 2))
        self.assertEqual(impl.model_id, community_model_id("ns/tiered", "p300"))

    def test_a_board_pin_switches_to_the_four_chip_profile(self):
        self.assertEqual(self._resolve([0, 1, 2, 3]).profile, "p300x2")

    def test_a_pin_matching_the_requested_profile_keeps_it(self):
        self.assertEqual(self._resolve([0, 1], "p300-long").profile, "p300-long")

    def test_a_lone_slot_keeps_the_requested_profile(self):
        # For a multi-chip profile a single slot only names the base.
        self.assertEqual(self._resolve([2], "p300x2").profile, "p300x2")

    def test_a_pin_no_profile_matches_keeps_the_requested_profile(self):
        self.assertEqual(self._resolve([0, 1, 2]).profile, "p150")


if __name__ == "__main__":
    unittest.main()


class CommunityHealthRouteTests(unittest.TestCase):
    """Each tt-dit app picks its own health route; it is read off the app's OpenAPI."""

    def setUp(self):
        from docker_control import docker_utils

        self.docker_utils = docker_utils
        docker_utils._community_health_routes.clear()

    def _route(self, con_id, response=None, error=None):
        with patch("docker_control.docker_utils.requests.get") as get:
            if error:
                get.side_effect = error
            else:
                get.return_value.json.return_value = response
            return self.docker_utils._community_health_route(con_id, "app:7000"), get

    def test_a_v1_health_app_is_probed_there(self):
        # Fish S2 Pro serves /v1/health only.
        route, _ = self._route("c1", {"paths": {"/v1/health": {}, "/v1/tts": {}}})
        self.assertEqual(route, "/v1/health")

    def test_plain_health_is_preferred(self):
        route, _ = self._route("c2", {"paths": {"/health": {}, "/v1/health": {}}})
        self.assertEqual(route, "/health")

    def test_the_route_is_read_once_per_container(self):
        self._route("c3", {"paths": {"/v1/health": {}}})
        route, get = self._route("c3", {"paths": {"/health": {}}})
        self.assertEqual(route, "/v1/health")
        get.assert_not_called()

    def test_an_app_still_loading_is_retried_later(self):
        import requests

        route, _ = self._route("c4", error=requests.ConnectionError("refused"))
        self.assertEqual(route, "/health")
        self.assertNotIn("c4", self.docker_utils._community_health_routes)

    def test_healthz_is_found_when_it_is_the_only_route(self):
        route, _ = self._route("c5", {"paths": {"/healthz": {}, "/generate": {}}})
        self.assertEqual(route, "/healthz")

    def test_a_registered_dit_video_server_uses_v1_health(self):
        # tt-dit's LTX video server: /health 404s, /v1/health and /healthz answer.
        paths = {"/v1/health": {}, "/healthz": {}, "/v1/videos/generations": {}}
        route, _ = self._route("c6", {"paths": paths})
        self.assertEqual(route, "/v1/health")


class _FakeApp:
    """A real local server for health probing. ``routes`` maps a path to a status
    code, or to a dict served as a 200 JSON body; any other path is a 404, as on a
    server that publishes no /openapi.json."""

    def __init__(self, routes):
        import http.server
        import json
        import threading

        self.requests = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                outer.requests.append(self.path)
                answer = routes.get(self.path, 404)
                status = 200 if isinstance(answer, dict) else answer
                body = json.dumps(answer if isinstance(answer, dict) else {}).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


class HealthRouteProbeTests(unittest.TestCase):
    """An externally registered server need not publish /openapi.json; the health
    route is then found by trying the candidates (/health, /v1/health, /healthz)."""

    def setUp(self):
        from docker_control import docker_utils

        self.docker_utils = docker_utils
        docker_utils._community_health_routes.clear()

    def _route(self, con_id, routes):
        with _FakeApp(routes) as app:
            return self.docker_utils._community_health_route(con_id, app.base), app

    def test_a_v1_health_server_without_openapi_is_probed_there(self):
        route, _ = self._route("p1", {"/v1/health": {}, "/healthz": {}})
        self.assertEqual(route, "/v1/health")

    def test_a_healthz_only_server_without_openapi_is_probed_there(self):
        route, _ = self._route("p2", {"/healthz": {}})
        self.assertEqual(route, "/healthz")

    def test_plain_health_is_preferred_among_the_probed_routes(self):
        route, _ = self._route("p3", {"/health": {}, "/v1/health": {}, "/healthz": {}})
        self.assertEqual(route, "/health")

    def test_a_route_that_answers_not_ready_still_exists(self):
        # tt-media-server style: 503 until the model is warm, but the route is real.
        route, _ = self._route("p4", {"/v1/health": 503})
        self.assertEqual(route, "/v1/health")

    def test_a_route_that_wants_auth_still_exists(self):
        route, _ = self._route("p5", {"/healthz": 401})
        self.assertEqual(route, "/healthz")

    def test_a_route_that_is_not_a_get_does_not_count(self):
        route, _ = self._route("p6", {"/health": 405, "/v1/health": {}})
        self.assertEqual(route, "/v1/health")

    def test_the_openapi_route_is_preferred_and_nothing_is_probed(self):
        routes = {"/openapi.json": {"paths": {"/v1/health": {}}}, "/health": {}}
        route, app = self._route("p7", routes)
        self.assertEqual(route, "/v1/health")
        self.assertEqual(app.requests, ["/openapi.json"])

    def test_a_route_missing_from_a_served_openapi_document_is_still_found(self):
        # include_in_schema=False keeps a route out of the document it still serves.
        routes = {"/openapi.json": {"paths": {"/generate": {}}}, "/healthz": {}}
        route, _ = self._route("p8", routes)
        self.assertEqual(route, "/healthz")

    def test_the_probed_route_is_read_once_per_container(self):
        with _FakeApp({"/v1/health": {}}) as app:
            self.docker_utils._community_health_route("p9", app.base)
            seen = len(app.requests)
            route = self.docker_utils._community_health_route("p9", app.base)
        self.assertEqual(route, "/v1/health")
        self.assertEqual(len(app.requests), seen)

    def test_a_server_serving_no_health_route_defaults_to_health(self):
        route, _ = self._route("p10", {})
        self.assertEqual(route, "/health")
        self.assertEqual(self.docker_utils._community_health_routes["p10"], "/health")

    def test_a_server_that_is_not_listening_yet_is_retried_later(self):
        import socket

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            closed = f"127.0.0.1:{sock.getsockname()[1]}"
        route = self.docker_utils._community_health_route("p11", closed)
        self.assertEqual(route, "/health")
        self.assertNotIn("p11", self.docker_utils._community_health_routes)

    def test_probing_stops_at_the_first_request_that_fails_outright(self):
        import requests

        with patch("docker_control.docker_utils.requests.get") as get:
            get.side_effect = requests.Timeout("blackholed")
            route = self.docker_utils._community_health_route("p12", "app:7000")
        self.assertEqual(route, "/health")
        # The OpenAPI request and one probe, not one probe per candidate.
        self.assertEqual(get.call_count, 2)
        self.assertNotIn("p12", self.docker_utils._community_health_routes)


class ExternalContainerHealthUrlTests(IsolatedStoreTestCase):
    """The route the probe finds is the one Studio's health check then calls."""

    def setUp(self):
        super().setUp()
        from docker_control import docker_utils

        docker_utils._community_health_routes.clear()

    def test_a_registered_server_without_openapi_is_checked_on_its_own_route(self):
        from docker_control import docker_utils
        from docker_control.models import ModelDeployment
        from shared_config.backend_config import backend_config

        con_id = "e" * 64
        # tt-dit's LTX video server: /health 404s, /v1/health answers, no /openapi.json.
        with _FakeApp({"/v1/health": {}, "/healthz": {}}) as app:
            host, port = app.base.split(":")
            ModelDeployment.objects.create(
                container_id=con_id, container_name="ltx", model_name="ltx",
                device="external", device_id=0, device_ids=[0], status="running",
                port=int(port), model_type="video",
            )
            con = {
                "name": "ltx",
                "image_name": "ghcr.io/x/ltx:1",
                "port_bindings": {f"{port}/tcp": [{"HostPort": port}]},
                "networks": {backend_config.docker_bridge_network_name: {"DNSNames": [host]}},
                "env_vars": {},
            }
            self.assertTrue(docker_utils._enrich_container_with_model_impl(con, con_id))
        self.assertEqual(con["health_url"], f"{app.base}/v1/health")


class VerifiedCatalogTests(unittest.TestCase):
    """A community deploy is checked against the verified catalog, as a catalog
    deploy is against models_from_inference_server.json."""

    def _deploy(self, model_id, verified=True, bundle=BUNDLE, **data):
        from types import SimpleNamespace

        from docker_control import community_deploy

        impl = build_community_model_impl(bundle, parse_community_model_id(model_id)[1])
        with patch.object(community_deploy, "is_verified_bundle", return_value=verified), \
             patch.object(community_deploy, "get_community_impl", return_value=impl) as resolve:
            response = community_deploy.deploy_community_model(
                SimpleNamespace(data={"model_id": model_id, **data})
            )
        return response, resolve

    def test_an_unverified_repo_needs_confirmation_before_it_is_resolved(self):
        response, resolve = self._deploy(community_model_id("someone/anything"), verified=False)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["error_type"], "unverified_community_model")
        resolve.assert_not_called()

    def test_a_confirmed_unverified_repo_is_resolved(self):
        _, resolve = self._deploy(
            community_model_id("someone/anything"), verified=False, allow_unverified=True
        )
        resolve.assert_called_once()

    def test_the_confirmation_reaches_inference_api(self):
        # inference-api enforces the catalog too, so the opt-in must travel with the run.
        from docker_control import tt_model_client
        from docker_control.launchers import model_manager
        from docker_control.launchers.base import StartRequest

        impl = build_community_model_impl(BUNDLE, None)
        with patch.object(tt_model_client.requests, "post") as post, \
             patch("shared_config.user_config.get_hf_token", return_value=None):
            post.return_value.status_code = 200
            post.return_value.json.return_value = {"job_id": "j1"}
            model_manager.TTModelManagerLauncher().start(StartRequest(
                model_impl=impl, device="", device_ids=[0], service_port=7000,
                options={"allow_unverified": True},
            ))
        self.assertIs(post.call_args.kwargs["json"]["allow_unverified"], True)

    def test_an_unknown_profile_is_refused(self):
        response, _ = self._deploy(community_model_id(BUNDLE["repo_id"], "no-such-profile"))
        self.assertEqual(response.status_code, 400)
        self.assertIn("no-such-profile", response.data["message"])

    def test_reads_the_catalog_file(self):
        import json
        import tempfile
        from pathlib import Path

        from shared_config import community_model_config as config

        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "catalog.json"
            path.write_text(json.dumps({"schema_version": 1, "bundles": [{"repo": "ns/listed"}]}))
            with patch.object(config, "_CATALOG", path):
                self.assertTrue(config.is_verified_bundle("ns/listed"))
                self.assertFalse(config.is_verified_bundle("ns/other"))


class StopInFlightTests(unittest.TestCase):
    """Stopping a deploy that has no container yet cancels its job instead."""

    def _stop(self, container_id, cancel_reply):
        from types import SimpleNamespace

        from docker_control.launchers import model_manager

        deployment = SimpleNamespace(
            container_id=container_id,
            model_name=BUNDLE["repo_id"],
            community_model_id=community_model_id(BUNDLE["repo_id"], "batch1-latency"),
        )
        with patch.object(model_manager, "cancel_community_deployment", return_value=cancel_reply) as cancel, \
             patch.object(model_manager, "stop_community_deployment",
                          return_value={"status": "success"}) as stop:
            result = model_manager.TTModelManagerLauncher().stop(deployment)
        return result, cancel, stop

    def test_an_in_flight_job_is_cancelled(self):
        result, cancel, stop = self._stop("ab12cd34", {"status": "cancelled", "community": True})
        self.assertEqual(result.status, "success")
        cancel.assert_called_once_with("ab12cd34")
        stop.assert_not_called()

    def test_a_job_that_already_finished_is_stopped(self):
        result, _, stop = self._stop("ab12cd34", {"status": "cancelled", "community": False})
        self.assertEqual(result.status, "success")
        stop.assert_called_once()

    def test_a_failed_cancel_is_reported(self):
        result, _, stop = self._stop("ab12cd34", {"status": "error", "message": "stop failed"})
        self.assertEqual(result.status, "error")
        stop.assert_not_called()

    def test_a_running_container_is_stopped_without_a_cancel(self):
        result, cancel, stop = self._stop("a" * 64, {})
        cancel.assert_not_called()
        stop.assert_called_once()


class AlreadyRunningBundleTests(IsolatedStoreTestCase):
    """tt-model-manager runs one copy per bundle and profile, so a second deploy of a
    running one is refused before it takes a chip."""

    def _deploy(self, profile="batch1-latency"):
        from types import SimpleNamespace

        from docker_control import community_deploy

        impl = build_community_model_impl(BUNDLE, profile)
        with patch.object(community_deploy, "is_verified_bundle", return_value=True), \
             patch.object(community_deploy, "get_community_impl", return_value=impl), \
             patch.object(community_deploy.launchers, "get") as get_launcher, \
             patch.object(community_deploy, "hugging_face_access_refusal", return_value=None), \
             patch.object(
                 community_deploy, "_allocate_slots",
                 side_effect=community_deploy.AllocationError("board is full"),
             ) as allocate:
            response = community_deploy.deploy_community_model(
                SimpleNamespace(data={"model_id": impl.model_id})
            )
        get_launcher.return_value.start.assert_not_called()
        return response, allocate

    def _record(self, status):
        from docker_control.models import ModelDeployment

        ModelDeployment.objects.create(
            container_id="a" * 64,
            container_name="tt-model-qwen3.8-flash-next-p300x2-batch1-latency",
            model_name=BUNDLE["repo_id"],
            device="blackhole",
            status=status,
            community_model_id=community_model_id(BUNDLE["repo_id"], "batch1-latency"),
        )

    def test_a_second_copy_is_refused_before_a_chip_is_reserved(self):
        self._record("running")
        response, allocate = self._deploy()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["error_type"], "already_running")
        self.assertIn(BUNDLE["repo_id"], response.data["message"])
        allocate.assert_not_called()

    def test_another_profile_of_the_bundle_is_not_refused(self):
        self._record("running")
        _, allocate = self._deploy(profile="long-context")
        allocate.assert_called_once()

    def test_a_copy_that_has_ended_can_be_deployed_again(self):
        for ended in ("stopped", "dead", "exited"):
            self._record(ended)
        _, allocate = self._deploy()
        allocate.assert_called_once()


class ServicePortTests(unittest.TestCase):
    """A community deploy publishes on the same 20000+ block as a catalog deploy,
    not on a port derived from its chip slot."""

    class _Launcher:
        def __init__(self):
            self.request = None

        def available(self):
            return True

        def start(self, request):
            from types import SimpleNamespace

            self.request = request
            return SimpleNamespace(ok=True, job_id="j1", message="", api_response={})

    def _deploy(self, port):
        from types import SimpleNamespace

        from docker_control import community_deploy

        launcher = self._Launcher()
        impl = build_community_model_impl(BUNDLE)
        with patch.object(community_deploy, "is_verified_bundle", return_value=True), \
             patch.object(community_deploy, "get_community_impl", return_value=impl), \
             patch.object(community_deploy.launchers, "get", return_value=launcher), \
             patch.object(community_deploy, "hugging_face_access_refusal", return_value=None), \
             patch.object(community_deploy, "deploy_in_flight_refusal", return_value=None), \
             patch.object(community_deploy, "_allocate_slots", return_value=(2, [2])), \
             patch("docker_control.docker_utils.get_next_service_port", return_value=port), \
             patch.object(community_deploy, "_create_placeholder") as placeholder, \
             patch("docker_control.deployment_sync.start_deployment_sync"):
            response = community_deploy.deploy_community_model(
                SimpleNamespace(data={"model_id": community_model_id(BUNDLE["repo_id"])})
            )
        return response, launcher, placeholder

    def test_the_port_comes_from_the_shared_20000_block(self):
        response, launcher, placeholder = self._deploy(20003)
        self.assertEqual(response.status_code, 201)
        # Slot 2 must not leak into the port (the old 7000 + device_id scheme).
        self.assertEqual(launcher.request.service_port, 20003)
        self.assertEqual(launcher.request.model_impl.service_port, 20003)
        self.assertEqual(placeholder.call_args.args[4], 20003)

    def test_an_exhausted_port_block_refuses_before_starting(self):
        response, launcher, placeholder = self._deploy(None)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["error_type"], "allocation_failed")
        self.assertIsNone(launcher.request)
        placeholder.assert_not_called()
