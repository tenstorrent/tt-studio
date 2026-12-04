# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""A v6 bundle's host server, tracked as if it were a community container."""

import asyncio
import json
import os
import tempfile
from unittest import TestCase
from unittest.mock import AsyncMock, MagicMock, patch

import requests

from docker_control import deploy_guards, docker_utils, health_monitor
from docker_control.docker_control_client import ContainerNotFound
from docker_control.models import ModelDeployment
from docker_control.test_deploy_reservation import IsolatedStoreTestCase
from model_control import views as model_views
from shared_config.community_model_config import community_model_id, community_model_type
from shared_config.model_type_config import ModelTypes

SERVER_ID = "b" * 64
SERVER = {
    "id": SERVER_ID,
    "repo_id": "moconnor/qwen3.8-27b-qb2-regen",
    "name": "tt-model-qwen3.8-27b-qb2-regen-default",
    "pid": 1234,
    "port": 20000,
    "engine_port": 41000,
    "devices": [0, 1, 2, 3],
    "started_at": 0,
}


class BareMetalTestCase(IsolatedStoreTestCase):
    def _deployment(self, community=True, status="running", port=SERVER["port"]):
        return ModelDeployment.objects.create(
            container_id=SERVER_ID,
            container_name=SERVER["name"],
            model_name=SERVER["repo_id"],
            device="blackhole",
            device_ids=SERVER["devices"],
            status=status,
            port=port,
            model_type="chat",
            community_model_id=(
                community_model_id(SERVER["repo_id"], "default") if community else None
            ),
        )


class ListingTests(BareMetalTestCase):
    def _canonical(self, servers):
        docker = MagicMock()
        docker.list_containers.return_value = {"containers": []}
        with patch.object(docker_utils, "get_docker_client", return_value=docker), \
             patch.object(docker_utils, "bare_metal_servers", servers), \
             patch.object(docker_utils, "_community_health_route", return_value="/health"):
            return docker_utils.get_canonical_deployments()

    def test_a_running_server_is_a_deployed_model_reached_through_the_host(self):
        self._deployment()
        entry = self._canonical(lambda: [SERVER])[SERVER_ID]
        self.assertEqual(entry["status"], "running")
        self.assertEqual(entry["model_impl"].repo_id, SERVER["repo_id"])
        self.assertEqual(entry["internal_url"], "host.docker.internal:20000/v1/chat/completions")
        self.assertEqual(entry["device_ids"], [0, 1, 2, 3])

    def test_its_port_is_taken_for_the_next_deploy(self):
        self._deployment(port=None)  # the port is known only from the listing
        docker = MagicMock()
        docker.list_containers.return_value = {"containers": []}
        with patch.object(docker_utils, "get_docker_client", return_value=docker), \
             patch.object(docker_utils, "bare_metal_servers", lambda: [SERVER]):
            self.assertEqual(docker_utils.get_next_service_port(), 20001)

    def test_inference_api_is_not_asked_without_a_community_deployment(self):
        self._deployment(community=False)
        servers = MagicMock(return_value=[])
        self._canonical(servers)
        servers.assert_not_called()

    def test_a_live_server_whose_record_went_dead_is_readopted(self):
        self._deployment(status="dead")
        self._canonical(lambda: [SERVER])
        self.assertEqual(ModelDeployment.objects.get(container_id=SERVER_ID).status, "running")

    def test_a_stale_record_does_without_an_unreachable_inference_api(self):
        self._deployment(status="dead")

        def unreachable():
            raise requests.ConnectionError()

        with patch.object(docker_utils, "_last_known_good_deployments") as kept:
            self.assertEqual(self._canonical(unreachable), {})
        kept.assert_not_called()

    def test_an_unreachable_inference_api_serves_the_last_known_view(self):
        self._deployment()

        def unreachable():
            raise requests.ConnectionError()

        with patch.object(docker_utils, "_last_known_good_deployments", return_value={}) as kept:
            self._canonical(unreachable)
        kept.assert_called_once()
        self.assertEqual(ModelDeployment.objects.get(container_id=SERVER_ID).status, "running")


class HealthTests(BareMetalTestCase):
    """Docker has never heard of a host server, so its 404 must not read as a death."""

    def _check(self, servers):
        docker = MagicMock()
        docker.get_container.side_effect = ContainerNotFound(SERVER_ID)
        with patch.object(health_monitor, "get_docker_client", return_value=docker), \
             patch.object(health_monitor, "_service_unreachable", False), \
             patch.object(health_monitor, "bare_metal_servers", servers):
            health_monitor.check_container_health()
        return ModelDeployment.objects.get(container_id=SERVER_ID).status, docker

    def test_a_listed_server_stays_running(self):
        self._deployment()
        status, docker = self._check(lambda: [SERVER])
        self.assertEqual(status, "running")
        docker.get_container.assert_not_called()

    def test_a_server_that_is_gone_is_recorded_dead(self):
        self._deployment()
        status, _ = self._check(lambda: [])
        self.assertEqual(status, "dead")

    def test_an_unreachable_listing_is_no_evidence(self):
        self._deployment()

        def unreachable():
            raise requests.ConnectionError()

        status, _ = self._check(unreachable)
        self.assertEqual(status, "running")


class LogStreamTests(TestCase):
    """The Logs tab reads a host server's log as it reads a container's."""

    def test_access_noise_is_dropped_and_lines_classified_until_the_server_exits(self):
        with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False) as log:
            log.write('INFO:     127.0.0.1:5 - "GET /health HTTP/1.1" 200 OK\n'
                      "RuntimeError: mesh failed\nloading weights\n")
        self.addCleanup(os.unlink, log.name)

        async def collect():
            with patch.object(model_views, "_bare_metal_log_path", return_value=None), \
                 patch.object(model_views.asyncio, "sleep", AsyncMock()):
                return [e async for e in model_views._follow_log(SERVER_ID, log.name)]

        events = [json.loads(e[len("data: "):]) for e in asyncio.run(collect())[1:]]
        self.assertEqual([(e["type"], e["message"]) for e in events],
                         [("error", "RuntimeError: mesh failed"), ("log", "loading weights")])


class WeightsAccessTests(TestCase):
    """A v6 bundle's weights repo holds only .ttq files: no config.json, no model_index.json."""

    def _refusal(self, codes):
        with patch("api.hf_access._check_repo", side_effect=codes) as probe, \
             patch("shared_config.user_config.get_hf_token", return_value=""):
            return deploy_guards.hugging_face_access_refusal("ns/m-ttq"), probe

    def test_a_ttq_only_repo_is_readable(self):
        refusal, probe = self._refusal([404, 404, 200])
        self.assertIsNone(refusal)
        self.assertEqual(probe.call_args_list[2].args[2], ".gitattributes")

    def test_a_missing_repo_is_still_refused(self):
        refusal, _ = self._refusal([404, 404, 404])
        self.assertEqual(refusal[0]["error_code"], "hf_model_not_found")


class ModelTypeTests(TestCase):
    def test_a_v6_openai_server_is_served_as_chat(self):
        self.assertIs(community_model_type("vllm", None), ModelTypes.CHAT)
