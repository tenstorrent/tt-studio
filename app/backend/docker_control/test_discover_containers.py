# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Tests for telling model servers apart from other containers at discovery."""

from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch, MagicMock
from django.test import SimpleTestCase
from rest_framework.test import APIRequestFactory
import requests

from docker_control.chip_allocator import _detect_device_ids_from_mounts
from docker_control import docker_utils, views
from docker_control.docker_control_client import DockerControlClient
from docker_control.views import DiscoverContainersView, _model_server_signal


def _signal(container):
    return _model_server_signal(container, _detect_device_ids_from_mounts(container))


class ModelServerSignalTests(SimpleTestCase):
    def test_bound_chips_mark_a_model_whatever_its_image(self):
        # Locally built bundles show only an image hash.
        container = {
            "HostConfig": {"Devices": [{"PathOnHost": "/dev/tenstorrent/0"}]},
            "Config": {"Image": "4ee43e47ad5d"},
        }
        self.assertEqual(_signal(container), "Tenstorrent devices bound")

    def test_a_whole_device_mount_counts(self):
        container = {"HostConfig": {"Devices": [{"PathOnHost": "/dev/tenstorrent"}]}}
        self.assertIsNotNone(_signal(container))

    def test_a_privileged_container_counts(self):
        self.assertEqual(
            _signal({"HostConfig": {"Privileged": True}}), "privileged container"
        )

    def test_tt_launch_arguments_count(self):
        container = {"Config": {"Cmd": ["vllm", "serve", "--tt-device", "p150"]}}
        self.assertEqual(_signal(container), "Tenstorrent launch settings")

    def test_a_mesh_env_counts(self):
        container = {"Config": {"Env": ["MESH_DEVICE=P300x2"]}}
        self.assertEqual(_signal(container), "Tenstorrent launch settings")

    def test_a_model_server_image_counts(self):
        container = {"Config": {"Image": "ghcr.io/tenstorrent/tt-media-inference-server:0.2.0"}}
        self.assertEqual(_signal(container), "model server image")

    def test_an_unrelated_container_has_no_signal(self):
        container = {
            "HostConfig": {"Devices": []},
            "Config": {"Image": "ghcr.io/open-webui/open-webui:main", "Env": ["PORT=8080"]},
        }
        self.assertIsNone(_signal(container))


class DiscoverContainersViewTests(SimpleTestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.view = DiscoverContainersView.as_view()
        views._discovery_outage_logged = False

    def tearDown(self):
        views._discovery_outage_logged = False

    @patch("docker_control.views.get_docker_client")
    def test_unreachable_service_returns_empty_list_200_ok(self, mock_get_client):
        """When docker-control-service cannot be reached, return 200 OK with an empty list."""
        mock_client = MagicMock()
        mock_client.list_containers.side_effect = requests.exceptions.ConnectionError("Connection refused")
        mock_get_client.return_value = mock_client

        request = self.factory.get("/docker/discover-containers/")
        response = self.view(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, [])
        self.assertEqual(response["X-Docker-Control-Status"], "unreachable")
        self.assertIn("X-Docker-Control-Status", response["Access-Control-Expose-Headers"])

    @patch("docker_control.views.get_docker_client")
    def test_unconfigured_service_returns_empty_list_200_ok(self, mock_get_client):
        """When docker-control-service client is unconfigured (missing URL), return 200 OK with an empty list."""
        mock_get_client.side_effect = ValueError("DOCKER_CONTROL_SERVICE_URL environment variable is required")

        request = self.factory.get("/docker/discover-containers/")
        response = self.view(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, [])
        self.assertEqual(response["X-Docker-Control-Status"], "unconfigured")
        self.assertIn("X-Docker-Control-Status", response["Access-Control-Expose-Headers"])

    @patch("docker_control.views.logger")
    @patch("docker_control.views.get_docker_client")
    def test_outage_logging_dampened_across_consecutive_polls(self, mock_get_client, mock_logger):
        """Warning is logged once upon transition into outage; subsequent polls log debug and reset on recovery."""
        mock_client = MagicMock()
        mock_client.list_containers.side_effect = requests.exceptions.ConnectionError("Connection refused")
        mock_get_client.return_value = mock_client

        request = self.factory.get("/docker/discover-containers/")

        # 1st poll: Transition to outage -> logs warning
        resp1 = self.view(request)
        self.assertEqual(resp1.status_code, 200)
        self.assertEqual(resp1.data, [])
        mock_logger.warning.assert_called_once()
        self.assertFalse(mock_logger.error.called)
        self.assertTrue(views._discovery_outage_logged)

        # 2nd poll: Same outage continues -> logs debug, no new warning or error
        mock_logger.warning.reset_mock()
        resp2 = self.view(request)
        self.assertEqual(resp2.status_code, 200)
        self.assertEqual(resp2.data, [])
        self.assertFalse(mock_logger.warning.called)
        self.assertFalse(mock_logger.error.called)
        mock_logger.debug.assert_called_once()
        self.assertTrue(views._discovery_outage_logged)

        # 3rd poll: Service recovers -> list succeeds and resets outage flag
        mock_client.list_containers.side_effect = None
        mock_client.list_containers.return_value = {"containers": []}
        resp3 = self.view(request)
        self.assertEqual(resp3.status_code, 200)
        self.assertEqual(resp3.data, [])
        self.assertFalse(views._discovery_outage_logged)

    @patch("docker_control.views.logger")
    @patch("docker_control.views.get_docker_client")
    def test_unexpected_error_returns_500(self, mock_get_client, mock_logger):
        """Unexpected internal exceptions (non-transport) continue to log error and return 500."""
        mock_client = MagicMock()
        mock_client.list_containers.side_effect = RuntimeError("Fatal internal memory corruption")
        mock_get_client.return_value = mock_client

        request = self.factory.get("/docker/discover-containers/")
        response = self.view(request)

        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.data.get("status"), "error")
        mock_logger.error.assert_called_once()

    @patch("docker_control.views.logger")
    @patch("docker_control.views.get_docker_client")
    def test_http_error_from_service_returns_500(self, mock_get_client, mock_logger):
        """HTTP errors from docker-control (e.g. 401 or 500) must return 500 and not be swallowed."""
        mock_client = MagicMock()
        mock_response = MagicMock()
        mock_response.status_code = 401
        http_error = requests.exceptions.HTTPError("401 Client Error: Unauthorized", response=mock_response)
        mock_client.list_containers.side_effect = http_error
        mock_get_client.return_value = mock_client

        request = self.factory.get("/docker/discover-containers/")
        response = self.view(request)

        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.data.get("status"), "error")
        mock_logger.error.assert_called_once()

    @patch("docker_control.models.ModelDeployment.objects.filter")
    @patch("docker_control.views.get_docker_client")
    def test_normal_discovery_flow_preserved(self, mock_get_client, mock_dep_filter):
        """Normal discovery returns valid model candidate containers."""
        mock_dep_filter.return_value = []
        mock_client = MagicMock()
        mock_client.list_containers.return_value = {
            "containers": [
                {
                    "id": "container_abc_123",
                    "name": "tt_model_server",
                    "Config": {
                        "Image": "ghcr.io/tenstorrent/tt-media-inference-server:0.2.0",
                    },
                    "status": "running",
                    "NetworkSettings": {"Ports": {}, "Networks": {}},
                    "HostConfig": {"Devices": []},
                }
            ]
        }
        mock_get_client.return_value = mock_client

        request = self.factory.get("/docker/discover-containers/")
        response = self.view(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]["id"], "container_abc_123")
        self.assertEqual(response.data[0]["name"], "tt_model_server")
        self.assertNotIn("X-Docker-Control-Status", response)

    @patch("docker_control.views.logger")
    @patch("docker_control.docker_control_client.logger")
    @patch("docker_control.docker_control_client.requests.request")
    @patch("docker_control.views.get_docker_client")
    def test_real_client_outage_suppresses_client_error_logs_and_logs_http_errors(
        self, mock_get_client, mock_request, mock_client_logger, mock_view_logger
    ):
        """Real DockerControlClient path suppresses ERROR logs during outage but logs HTTP errors."""
        real_client = DockerControlClient(url="http://docker-control:8002", jwt_secret="test-secret")
        mock_get_client.return_value = real_client
        request = self.factory.get("/docker/discover-containers/")

        # Poll 1: ConnectionError -> 1 view WARNING, 0 client ERRORs
        mock_request.side_effect = requests.exceptions.ConnectionError("Connection refused")
        resp1 = self.view(request)
        self.assertEqual(resp1.status_code, 200)
        self.assertEqual(resp1.data, [])
        self.assertEqual(resp1["X-Docker-Control-Status"], "unreachable")
        mock_view_logger.warning.assert_called_once()
        mock_client_logger.error.assert_not_called()
        mock_client_logger.debug.assert_called_once()

        # Poll 2: Same outage continues -> view DEBUG only, still 0 client ERRORs
        mock_view_logger.warning.reset_mock()
        mock_client_logger.debug.reset_mock()
        resp2 = self.view(request)
        self.assertEqual(resp2.status_code, 200)
        self.assertEqual(resp2["X-Docker-Control-Status"], "unreachable")
        mock_view_logger.warning.assert_not_called()
        mock_view_logger.debug.assert_called_once()
        mock_client_logger.error.assert_not_called()
        mock_client_logger.debug.assert_called_once()

        # Poll 3: Recovery -> resets outage latch and omits outage header
        ok_response = MagicMock()
        ok_response.raise_for_status.return_value = None
        ok_response.json.return_value = {"containers": []}
        mock_request.side_effect = None
        mock_request.return_value = ok_response
        resp3 = self.view(request)
        self.assertEqual(resp3.status_code, 200)
        self.assertEqual(resp3.data, [])
        self.assertNotIn("X-Docker-Control-Status", resp3)
        self.assertFalse(views._discovery_outage_logged)

        # Poll 4: HTTP 500 from reachable docker-control -> both client & view log ERROR and return 500
        err_response = MagicMock()
        err_response.status_code = 500
        err_response.raise_for_status.side_effect = requests.exceptions.HTTPError(
            "500 Server Error", response=err_response
        )
        mock_request.return_value = err_response
        resp4 = self.view(request)
        self.assertEqual(resp4.status_code, 500)
        mock_client_logger.error.assert_called_once()
        mock_view_logger.error.assert_called_once()
        self.assertFalse(views._discovery_outage_logged)

    @patch("docker_control.views.logger")
    @patch("docker_control.views.get_docker_client")
    def test_http_error_after_outage_resets_outage_latch(self, mock_get_client, mock_logger):
        """An HTTP error after an outage proves reachability and resets the outage latch."""
        mock_client = MagicMock()
        mock_get_client.return_value = mock_client
        request = self.factory.get("/docker/discover-containers/")

        # Enter outage -> sets latch and logs warning
        mock_client.list_containers.side_effect = requests.exceptions.ConnectionError("Connection refused")
        resp1 = self.view(request)
        self.assertEqual(resp1.status_code, 200)
        self.assertTrue(views._discovery_outage_logged)
        self.assertEqual(mock_logger.warning.call_count, 1)

        # Service responds with HTTP 401 -> 500 and clears latch
        mock_response = MagicMock()
        mock_response.status_code = 401
        mock_client.list_containers.side_effect = requests.exceptions.HTTPError(
            "401 Unauthorized", response=mock_response
        )
        resp2 = self.view(request)
        self.assertEqual(resp2.status_code, 500)
        self.assertFalse(views._discovery_outage_logged)

        # Subsequent transport outage -> logs a fresh warning
        mock_client.list_containers.side_effect = requests.exceptions.ConnectionError("Connection refused")
        resp3 = self.view(request)
        self.assertEqual(resp3.status_code, 200)
        self.assertTrue(views._discovery_outage_logged)
        self.assertEqual(mock_logger.warning.call_count, 2)

    @patch("docker_control.views.logger")
    @patch("docker_control.views.get_docker_client")
    def test_concurrent_outage_polls_emit_single_warning(self, mock_get_client, mock_logger):
        """Concurrent outage polls log at most one transition warning."""
        mock_client = MagicMock()
        mock_client.list_containers.side_effect = requests.exceptions.ConnectionError("Connection refused")
        mock_get_client.return_value = mock_client

        def poll():
            return self.view(self.factory.get("/docker/discover-containers/"))

        with ThreadPoolExecutor(max_workers=8) as pool:
            responses = list(pool.map(lambda _: poll(), range(8)))

        self.assertTrue(all(r.status_code == 200 for r in responses))
        self.assertTrue(all(r["X-Docker-Control-Status"] == "unreachable" for r in responses))
        mock_logger.warning.assert_called_once()


class DockerControlClientLoggingTests(SimpleTestCase):
    def setUp(self):
        self.client = DockerControlClient(url="http://docker-control:8002", jwt_secret="test-secret")

    @patch("docker_control.docker_control_client.logger")
    @patch("docker_control.docker_control_client.requests.request")
    def test_list_containers_quiet_unreachable_behavior(self, mock_request, mock_logger):
        mock_request.side_effect = requests.exceptions.Timeout("Timed out")

        with self.assertRaises(requests.exceptions.Timeout):
            self.client.list_containers(all=False, quiet_unreachable=True)
        mock_logger.error.assert_not_called()
        mock_logger.debug.assert_called_once()

        mock_logger.reset_mock()
        with self.assertRaises(requests.exceptions.Timeout):
            self.client.list_containers(all=False, quiet_unreachable=False)
        mock_logger.error.assert_called_once()

    @patch("docker_control.docker_control_client.logger")
    @patch("docker_control.docker_control_client.requests.request")
    def test_list_containers_quiet_unreachable_still_logs_http_errors(self, mock_request, mock_logger):
        err_response = MagicMock()
        err_response.status_code = 502
        err_response.raise_for_status.side_effect = requests.exceptions.HTTPError(
            "502 Bad Gateway", response=err_response
        )
        mock_request.return_value = err_response

        with self.assertRaises(requests.exceptions.HTTPError):
            self.client.list_containers(all=False, quiet_unreachable=True)
        mock_logger.error.assert_called_once()

    @patch("docker_control.docker_utils._last_known_good_deployments", return_value={})
    @patch("docker_control.docker_control_client.logger")
    @patch("docker_control.docker_control_client.requests.request")
    @patch("docker_control.docker_utils.get_docker_client")
    def test_get_canonical_deployments_suppresses_client_error_logs(
        self, mock_get_client, mock_request, mock_client_logger, mock_lkg
    ):
        """Canonical deployment polling passes quiet_unreachable=True down to _request()."""
        mock_get_client.return_value = self.client
        mock_request.side_effect = requests.exceptions.ConnectionError("Connection refused")

        result = docker_utils.get_canonical_deployments()

        self.assertEqual(result, {})
        mock_lkg.assert_called_once()
        mock_client_logger.error.assert_not_called()
        mock_client_logger.debug.assert_called_once()
