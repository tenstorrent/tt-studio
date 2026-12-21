# SPDX-License-Identifier: Apache-2.0
#
# SPDX-FileCopyrightText: © 2024 Tenstorrent AI ULC

import json
from unittest.mock import MagicMock, patch

import requests
import jwt

from shared_config.backend_config import backend_config
from shared_config.logger_config import get_logger
from shared_config.model_config import model_implmentations

from .test_docker_utils import (
    wait_for_vllm_healthy_endpoint,
    valid_vllm_api_call,
)

from rest_framework.test import APITestCase
from django.urls import reverse
from rest_framework import status

logger = get_logger(__name__)
logger.info(f"importing {__name__}")


def create_auth_token():
    json_payload = json.loads('{"team_id": "tenstorrent", "token_id":"debug-test"}')
    return jwt.encode(json_payload, backend_config.jwt_secret, algorithm="HS256")


def get_available_models(backend_host):
    route = f"{backend_host}docker/get_containers/"
    logger.info(f"calling: {route}")
    response = requests.get(route)
    data = response.json()
    logger.info(f"response json:= {data}")
    assert isinstance(data[0], dict)
    return data[0]["name"]


def deploy_model(backend_host, model_id):
    route = f"{backend_host}docker/deploy/"
    logger.info(f"calling: {route}")
    response = requests.post(route, json={"model_id": model_id, "weights_path": ""})
    data = response.json()
    logger.info(f"response json:= {data}")
    assert data["status"] == "success"
    return data


def get_service_details(deployment_data, impl, on_bridge_network):
    port_bindings = deployment_data["port_bindings"]
    if on_bridge_network:
        # The container's internal port is now the dynamically-assigned
        # service_port for vLLM models (previously always 7000), so read
        # whichever single port mapping is actually present instead of a
        # hardcoded key.
        ((_, host_port_value),) = port_bindings.items()
        service_port = (
            host_port_value[0]["HostPort"]
            if isinstance(host_port_value, list)
            else host_port_value
        )
    else:
        service_port = impl.service_port
    return {
        "host": deployment_data["container_name"],
        "port": service_port,
        "container_id": deployment_data["container_id"],
        "service_route": deployment_data["service_route"],
    }


def verify_model_status(backend_host, container_id):
    route = f"{backend_host}docker/status/"
    logger.info(f"calling: {route}")
    response = requests.get(route)
    data = response.json()
    logger.info(f"response json:= {data}")
    assert container_id in data.keys()


def stop_model(backend_host, container_id):
    route = f"{backend_host}docker/stop/stream/{container_id}/"
    logger.info(f"calling: {route}")
    response = requests.get(route, stream=True)
    final = None
    for line in response.iter_lines():
        if line and line.startswith(b"data: "):
            event = json.loads(line[len(b"data: "):])
            if event.get("type") == "complete":
                final = event
    logger.info(f"final event:= {final}")
    assert final is not None and final["status"] == "success"


def test_model_life_cycle():
    # if running outside container, set on_bridge_network to False
    on_bridge_network = False
    if on_bridge_network:
        backend_host = "http://tt_studio_backend_api:8000/"
    else:
        backend_host = "http://0.0.0.0:8000/"
    model_id = "id_mock_vllm_modelv0.0.1"
    encoded_jwt = create_auth_token()

    try:
        # 1. Get available models
        model_name = get_available_models(backend_host)
        impl = model_implmentations[model_id]

        # 2. Deploy model
        deployment_data = deploy_model(backend_host, model_id)

        # 3. Make API call
        service = get_service_details(deployment_data, impl, on_bridge_network)
        headers = {"Authorization": f"Bearer {encoded_jwt}"}

        health_url = f"http://{service['host']}:{service['port']}/health"
        api_url = (
            f"http://{service['host']}:{service['port']}{service['service_route']}"
        )

        wait_for_vllm_healthy_endpoint(health_url, headers, timeout=30)
        logger.info(f"calling: {api_url}")
        valid_vllm_api_call(api_url, headers, vllm_model=model_name)

        # 4. Verify model status
        verify_model_status(backend_host, service["container_id"])

    except Exception as e:
        logger.error(f"Error: {e}")
        raise e
    finally:
        # 5. Stop model
        if "service" in locals():
            stop_model(backend_host, service["container_id"])


class ModelCatalogViewTests(APITestCase):
    def setUp(self):
        # Get a valid model_id from model_implmentations
        self.model_id = list(model_implmentations.keys())[0]
        self.model = model_implmentations[self.model_id]
        self.url = reverse('model_catalog')

    @patch("docker_control.views.check_image_exists")
    def test_get_catalog_status(self, mock_check_image_exists):
        """Test getting catalog status"""
        mock_check_image_exists.return_value = {
            "exists": True,
            "size": "123.45MB",
            "status": "available",
        }
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['status'], 'success')
        self.assertIn('models', response.data)
        self.assertIn(self.model_id, response.data['models'])

        model_data = response.data['models'][self.model_id]
        for key in (
            'model_name',
            'model_type',
            'image_version',
            'exists',
            'size',
            'status',
            'disk_usage',
        ):
            self.assertIn(key, model_data)

    def test_pull_and_cancel_methods_not_allowed(self):
        """POST/PATCH were removed when image pulling moved to TT Inference Server."""
        post_response = self.client.post(
            self.url,
            {'model_id': self.model_id},
            format='json',
        )
        patch_response = self.client.patch(
            self.url,
            {'model_id': self.model_id},
            format='json',
        )
        self.assertEqual(post_response.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)
        self.assertEqual(patch_response.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)

    @patch("docker_control.views.shutil.rmtree")
    @patch("docker_control.views.get_docker_client")
    def test_eject_model(self, mock_get_client, mock_rmtree):
        """Test ejecting a model"""
        mock_client = MagicMock()
        mock_client.remove_image.return_value = {"status": "success"}
        mock_get_client.return_value = mock_client

        response = self.client.delete(
            self.url,
            {'model_id': self.model_id},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['status'], 'success')
        image_name, image_tag = self.model.image_version.split(':')
        mock_client.remove_image.assert_called_once_with(
            image_name, image_tag, force=True
        )
        if self.model.volume_path.exists():
            mock_rmtree.assert_called_once_with(self.model.volume_path)
        else:
            mock_rmtree.assert_not_called()

    @patch("docker_control.views.shutil.rmtree")
    @patch("docker_control.views.get_docker_client")
    def test_eject_model_image_not_found_returns_404(self, mock_get_client, mock_rmtree):
        """Test ejecting a model whose image removal fails returns 404"""
        mock_client = MagicMock()
        mock_client.remove_image.return_value = {
            "status": "error",
            "message": "not found",
        }
        mock_get_client.return_value = mock_client

        response = self.client.delete(
            self.url,
            {'model_id': self.model_id},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(response.data['status'], 'error')
        mock_rmtree.assert_not_called()

    def test_eject_invalid_model(self):
        """Test ejecting an invalid model"""
        response = self.client.delete(
            self.url,
            {'model_id': 'invalid_model'},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)


class ImageStatusViewTests(APITestCase):
    """Test suite for the docker-image-status endpoint."""

    def setUp(self):
        # Get a valid model_id from model_implmentations
        self.model_id = list(model_implmentations.keys())[0]
        self.model = model_implmentations[self.model_id]
        self.status_url = reverse('docker-image-status', kwargs={'model_id': self.model_id})

    @patch("docker_control.views.check_image_exists")
    def test_image_status_found(self, mock_check_image_exists):
        """Test getting image status for a known model returns pull_in_progress=False."""
        mock_check_image_exists.return_value = {
            "exists": True,
            "size": "123.45MB",
            "status": "available",
        }
        response = self.client.get(self.status_url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data['exists'])
        self.assertEqual(response.data['size'], '123.45MB')
        self.assertEqual(response.data['status'], 'available')
        self.assertFalse(response.data['pull_in_progress'])
        image_name, image_tag = self.model.image_version.split(':')
        mock_check_image_exists.assert_called_once_with(image_name, image_tag)

    def test_image_status_unknown_model_returns_404(self):
        """Test getting image status for an unknown model returns 404."""
        unknown_url = reverse('docker-image-status', kwargs={'model_id': 'invalid_model_id'})
        response = self.client.get(unknown_url)
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(response.data['status'], 'error')

    @patch("docker_control.views.check_image_exists")
    def test_image_status_client_error_returns_500(self, mock_check_image_exists):
        """Test getting image status returns 500 if image inspection raises."""
        mock_check_image_exists.side_effect = RuntimeError("docker unavailable")
        response = self.client.get(self.status_url)
        self.assertEqual(response.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
        self.assertEqual(response.data['status'], 'error')
        self.assertIn('docker unavailable', response.data['message'])
