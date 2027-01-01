# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Regression tests for GitHub issue #1461: whole-board deploys via All Devices.

A whole-board model (both 4-chip catalog models and single-chip-inferred media
models such as FLUX.1-schnell that have no single-chip spec on multi-chip
boards) must reserve and record every slot on the board — even when device_id=0
is sent explicitly — and reset every chip on Stop.
"""

import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import TestCase
from rest_framework.test import APIClient

from docker_control import deployment_store
from docker_control.chip_allocator import (
    AllocationError,
    ChipSlotAllocator,
    MultiChipConflictError,
)
from docker_control.docker_utils import run_container
from docker_control.models import ModelDeployment
from docker_control.views import (
    _card_reset_device_ids,
    _lookup_deployment_device_ids,
)
from shared_config.model_config import model_implmentations
from shared_config.model_type_config import ModelTypes


_QB2_TT_SMI = {
    "device_info": [
        {"board_info": {"board_type": "p300c", "board_id": "card-a"}},
        {"board_info": {"board_type": "p300c", "board_id": "card-a"}},
        {"board_info": {"board_type": "p300c", "board_id": "card-b"}},
        {"board_info": {"board_type": "p300c", "board_id": "card-b"}},
    ]
}


class _IsolatedStoreMixin:
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        store_patch = patch.object(
            deployment_store, "_STORE_PATH", Path(self._tmp.name) / "deployments.json"
        )
        store_patch.start()
        self.addCleanup(store_patch.stop)


def _find_impl_id(model_name: str, model_type: ModelTypes | None = None) -> str:
    for mid, impl in model_implmentations.items():
        if impl.model_name == model_name and (
            model_type is None or impl.model_type == model_type
        ):
            return mid
    raise AssertionError(f"Expected {model_name} ({model_type}) in model_implmentations")


class WholeBoardAllocatorTests(_IsolatedStoreMixin, TestCase):
    def _make_allocator(self, board_type: str = "P300x2") -> ChipSlotAllocator:
        with patch.object(ChipSlotAllocator, "_detect_board_type", return_value=board_type):
            return ChipSlotAllocator()

    def test_flux_manual_override_zero_routes_through_multi_chip(self):
        allocator = self._make_allocator("P300x2")
        with patch.object(allocator, "_get_active_deployments", return_value=[]), \
             patch.object(allocator, "_get_external_occupancy", return_value={}):
            self.assertEqual(
                allocator.allocate_chip_slot("FLUX.1-schnell", manual_override=0), 0
            )

    def test_flux_manual_override_zero_raises_conflict_when_other_slot_busy(self):
        allocator = self._make_allocator("P300x2")
        dep = ModelDeployment.objects.create(
            container_id="c" * 64,
            container_name="whisper-large-v3",
            model_name="whisper-large-v3",
            device="p150",
            device_id=2,
            device_ids=[2],
            status="running",
            port=20000,
        )
        with patch.object(allocator, "_get_active_deployments", return_value=[dep]), \
             patch.object(allocator, "_get_external_occupancy", return_value={}):
            with self.assertRaises(MultiChipConflictError) as ctx:
                allocator.allocate_chip_slot("FLUX.1-schnell", manual_override=0)
        self.assertEqual(len(ctx.exception.conflicts), 1)
        self.assertEqual(ctx.exception.conflicts[0]["slot"], 2)

    def test_flux_manual_override_non_zero_is_rejected(self):
        allocator = self._make_allocator("P300x2")
        with patch.object(allocator, "_get_active_deployments", return_value=[]), \
             patch.object(allocator, "_get_external_occupancy", return_value={}):
            with self.assertRaises(AllocationError):
                allocator.allocate_chip_slot("FLUX.1-schnell", manual_override=2)

    def test_catalog_four_chip_model_manual_override_zero_checks_all_eight_slots(self):
        allocator = self._make_allocator("P150X8")
        dep = ModelDeployment.objects.create(
            container_id="d" * 64,
            container_name="whisper-large-v3",
            model_name="whisper-large-v3",
            device="p150",
            device_id=5,
            device_ids=[5],
            status="running",
            port=20000,
        )
        with patch.object(allocator, "_get_active_deployments", return_value=[dep]), \
             patch.object(allocator, "_get_external_occupancy", return_value={}):
            with self.assertRaises(MultiChipConflictError):
                allocator.allocate_chip_slot("Llama-3.1-70B-Instruct", manual_override=0)

    def test_chip_status_marks_all_slots_occupied_for_mesh_only_model(self):
        allocator = self._make_allocator("P300x2")
        dep = ModelDeployment.objects.create(
            container_id="e" * 64,
            container_name="FLUX.1-schnell",
            model_name="FLUX.1-schnell",
            device="p300x2",
            device_id=0,
            device_ids=[0],
            status="running",
            port=20000,
        )
        with patch.object(allocator, "_get_active_deployments", return_value=[dep]), \
             patch.object(allocator, "_get_external_occupancy", return_value={}):
            chip_status = allocator.get_chip_status()

        self.assertEqual(
            [s["status"] for s in chip_status["slots"]],
            ["occupied", "occupied", "occupied", "occupied"],
        )
        self.assertTrue(all(s["is_multi_chip"] for s in chip_status["slots"]))


    def test_base_llama_8b_on_one_card_occupies_only_that_card(self):
        # Llama-3.1-8B (base) has no p150 spec on a P300x2, but a run on one P300
        # card is the QB2 paired-chip path and must leave the other card free.
        allocator = self._make_allocator("P300x2")
        dep = ModelDeployment.objects.create(
            container_id="f" * 64,
            container_name="Llama-3.1-8B",
            model_name="Llama-3.1-8B",
            device="p300",
            device_id=2,
            device_ids=[2, 3],
            status="running",
            port=20000,
        )
        with patch.object(allocator, "_get_active_deployments", return_value=[dep]), \
             patch.object(allocator, "_get_external_occupancy", return_value={}):
            chip_status = allocator.get_chip_status()
            self.assertEqual(
                allocator.allocate_chip_slot("Llama-3.1-8B-Instruct", manual_override=0), 0
            )

        self.assertEqual(
            [s["status"] for s in chip_status["slots"]],
            ["available", "available", "occupied", "occupied"],
        )


class WholeBoardDeployViewTests(_IsolatedStoreMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.flux_id = _find_impl_id("FLUX.1-schnell", ModelTypes.IMAGE_GENERATION)
        self.whisper_id = _find_impl_id("whisper-large-v3", ModelTypes.SPEECH_RECOGNITION)
        self.llama8b_id = _find_impl_id("Llama-3.1-8B-Instruct", ModelTypes.CHAT)
        self.qwen25_7b_id = _find_impl_id("Qwen2.5-7B-Instruct", ModelTypes.CHAT)

    def _fake_docker_client(self):
        client = MagicMock()
        client.image_exists.return_value = True
        client.list_containers.return_value = {"containers": []}
        return client

    def _post_flux(self, payload: dict, board_type: str = "P300x2"):
        fake_response = MagicMock()
        fake_response.status_code = 202
        fake_response.json.return_value = {"job_id": "flux_job_1"}
        client = self._fake_docker_client()

        with patch("docker_control.views.detect_board_type", return_value=board_type), \
             patch("docker_control.docker_utils.detect_board_type", return_value=board_type), \
             patch("docker_control.chip_allocator.ChipSlotAllocator._detect_board_type", return_value=board_type), \
             patch("docker_control.views.hugging_face_access_refusal", return_value=None), \
             patch("docker_control.views.claim_service_port", return_value=(20000, None)), \
             patch("docker_control.docker_utils.get_next_service_port", return_value=20000), \
             patch("docker_control.views.get_docker_client", return_value=client), \
             patch("docker_control.docker_control_client.get_docker_client", return_value=client), \
             patch("docker_control.docker_utils.requests.post", return_value=fake_response) as post_mock, \
             patch("docker_control.deployment_sync.start_deployment_sync"), \
             patch("docker_control.views.SystemResourceService.force_refresh_tt_smi_cache"):
            response = self.client.post("/docker/deploy/", payload, format="json")
        return response, post_mock

    def test_flux_with_device_id_zero_books_all_slots_and_omits_run_device_id(self):
        response, post_mock = self._post_flux(
            {"model_id": self.flux_id, "weights_id": "", "device_id": 0}
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["allocated_device_id"], 0)

        run_payload = post_mock.call_args.kwargs["json"]
        self.assertEqual(run_payload["device"], "p300x2")
        self.assertNotIn("device_id", run_payload)

        dep = ModelDeployment.objects.filter(container_id="flux_job_1").first()
        self.assertIsNotNone(dep)
        self.assertEqual(dep.device, "p300x2")
        self.assertEqual(dep.device_id, 0)
        self.assertEqual(dep.device_ids, [0, 1, 2, 3])

        client = self._fake_docker_client()
        with patch("docker_control.chip_allocator.ChipSlotAllocator._detect_board_type", return_value="P300x2"), \
             patch("docker_control.docker_control_client.get_docker_client", return_value=client), \
             patch("docker_control.views.SystemResourceService.get_tt_smi_data", return_value=_QB2_TT_SMI), \
             patch("docker_control.views.update_deploy_cache"):
            status_resp = self.client.get("/docker/chip-status/")
            reset_ids = _card_reset_device_ids(
                _lookup_deployment_device_ids("flux_job_1"), "flux_job_1"
            )

        self.assertEqual(status_resp.status_code, 200)
        self.assertEqual(
            [s["status"] for s in status_resp.data["slots"]],
            ["occupied", "occupied", "occupied", "occupied"],
        )
        self.assertTrue(all(s["is_multi_chip"] for s in status_resp.data["slots"]))
        self.assertEqual(reset_ids, [0, 1, 2, 3])

    def test_flux_with_omitted_device_id_books_all_slots(self):
        response, _ = self._post_flux({"model_id": self.flux_id, "weights_id": ""})
        self.assertEqual(response.status_code, 201)
        dep = ModelDeployment.objects.filter(container_id="flux_job_1").first()
        self.assertEqual(dep.device_ids, [0, 1, 2, 3])

    def test_flux_with_device_id_zero_returns_409_when_slot_two_is_occupied(self):
        ModelDeployment.objects.create(
            container_id="busy_whisper_1",
            container_name="whisper-large-v3",
            model_name="whisper-large-v3",
            device="p150",
            device_id=2,
            device_ids=[2],
            status="starting",
            port=20001,
        )
        response, post_mock = self._post_flux(
            {"model_id": self.flux_id, "weights_id": "", "device_id": 0}
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["error_type"], "multi_chip_conflict")
        self.assertEqual(len(response.data["conflicts"]), 1)
        post_mock.assert_not_called()

    def test_flux_with_partial_nonzero_device_id_is_rejected(self):
        response, post_mock = self._post_flux(
            {"model_id": self.flux_id, "weights_id": "", "device_id": 2}
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["error_type"], "allocation_failed")
        post_mock.assert_not_called()

    def test_single_chip_model_pinned_to_zero_still_books_only_slot_zero(self):
        fake_response = MagicMock()
        fake_response.status_code = 202
        fake_response.json.return_value = {"job_id": "whisper_job_1"}
        client = self._fake_docker_client()

        with patch("docker_control.views.detect_board_type", return_value="P300x2"), \
             patch("docker_control.docker_utils.detect_board_type", return_value="P300x2"), \
             patch("docker_control.chip_allocator.ChipSlotAllocator._detect_board_type", return_value="P300x2"), \
             patch("docker_control.views.hugging_face_access_refusal", return_value=None), \
             patch("docker_control.views.claim_service_port", return_value=(20000, None)), \
             patch("docker_control.docker_utils.get_next_service_port", return_value=20000), \
             patch("docker_control.views.get_docker_client", return_value=client), \
             patch("docker_control.docker_control_client.get_docker_client", return_value=client), \
             patch("docker_control.docker_utils.requests.post", return_value=fake_response), \
             patch("docker_control.deployment_sync.start_deployment_sync"), \
             patch("docker_control.views.SystemResourceService.force_refresh_tt_smi_cache"):
            response = self.client.post(
                "/docker/deploy/",
                {"model_id": self.whisper_id, "weights_id": "", "device_id": 0},
                format="json",
            )

        self.assertEqual(response.status_code, 201)
        dep = ModelDeployment.objects.filter(container_id="whisper_job_1").first()
        self.assertEqual(dep.device_ids, [0])

    def test_wormhole_single_chip_chat_pin_keeps_single_slot(self):
        client = self._fake_docker_client()
        chat_result = SimpleNamespace(
            status="success", job_id="llama_job_1", message="ok", api_response={}
        )
        with patch("docker_control.views.detect_board_type", return_value="T3K"), \
             patch("docker_control.chip_allocator.ChipSlotAllocator._detect_board_type", return_value="T3K"), \
             patch("docker_control.views.hugging_face_access_refusal", return_value=None), \
             patch("docker_control.views.claim_service_port", return_value=(20000, None)), \
             patch("docker_control.views.get_docker_client", return_value=client), \
             patch("docker_control.docker_control_client.get_docker_client", return_value=client), \
             patch("docker_control.views.start_chat_deployment", return_value=chat_result) as chat_mock, \
             patch("docker_control.deployment_sync.start_deployment_sync"):
            response = self.client.post(
                "/docker/deploy/",
                {"model_id": self.llama8b_id, "weights_id": "", "device_id": 0},
                format="json",
            )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(chat_mock.call_args.kwargs["device"], "n300")
        self.assertEqual(chat_mock.call_args.kwargs["device_id"], "0")
        dep = ModelDeployment.objects.filter(container_id="llama_job_1").first()
        self.assertEqual(dep.device_ids, [0])

    def test_base_llama_8b_on_one_p300_card_keeps_the_card(self):
        base_id = _find_impl_id("Llama-3.1-8B", ModelTypes.CHAT)
        client = self._fake_docker_client()
        chat_result = SimpleNamespace(
            status="success", job_id="llama_base_card_1", message="ok", api_response={}
        )
        with patch("docker_control.views.detect_board_type", return_value="P300x2"), \
             patch("docker_control.docker_utils.detect_board_type", return_value="P300x2"), \
             patch("docker_control.chip_allocator.ChipSlotAllocator._detect_board_type", return_value="P300x2"), \
             patch("docker_control.views.hugging_face_access_refusal", return_value=None), \
             patch("docker_control.views.claim_service_port", return_value=(20000, None)), \
             patch("docker_control.views.get_docker_client", return_value=client), \
             patch("docker_control.docker_control_client.get_docker_client", return_value=client), \
             patch("docker_control.views.start_chat_deployment", return_value=chat_result) as chat_mock, \
             patch("docker_control.deployment_sync.start_deployment_sync"):
            response = self.client.post(
                "/docker/deploy/",
                {"model_id": base_id, "weights_id": "", "device_id": "2,3"},
                format="json",
            )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(chat_mock.call_args.kwargs["device"], "p300")
        self.assertEqual(chat_mock.call_args.kwargs["device_id"], "2,3")
        dep = ModelDeployment.objects.filter(container_id="llama_base_card_1").first()
        self.assertEqual(dep.device_ids, [2, 3])

    def test_run_container_direct_call_records_all_slots_for_mesh_model(self):
        flux_impl = model_implmentations[self.flux_id]
        fake_response = MagicMock()
        fake_response.status_code = 202
        fake_response.json.return_value = {"job_id": "direct_flux_1"}

        with patch("docker_control.docker_utils.detect_board_type", return_value="P300x2"), \
             patch("docker_control.chip_allocator.ChipSlotAllocator._detect_board_type", return_value="P300x2"), \
             patch("docker_control.docker_utils.get_next_service_port", return_value=20000), \
             patch("docker_control.docker_utils.requests.post", return_value=fake_response) as post_mock, \
             patch("docker_control.deployment_sync.start_deployment_sync"):
            result = run_container(flux_impl, "", device_id=0)

        self.assertEqual(result["status"], "success")
        self.assertNotIn("device_id", post_mock.call_args.kwargs["json"])
        dep = ModelDeployment.objects.filter(container_id="direct_flux_1").first()
        self.assertIsNotNone(dep)
        self.assertEqual(dep.device_ids, [0, 1, 2, 3])

    def test_run_container_records_the_weights_folder(self):
        """The delete guard in training_control finds a deploy by this folder."""
        fake_response = MagicMock()
        fake_response.status_code = 202
        fake_response.json.return_value = {"job_id": "direct_flux_2"}

        with patch("docker_control.docker_utils.detect_board_type", return_value="P300x2"), \
             patch("docker_control.chip_allocator.ChipSlotAllocator._detect_board_type", return_value="P300x2"), \
             patch("docker_control.docker_utils.get_next_service_port", return_value=20000), \
             patch("docker_control.docker_utils.requests.post", return_value=fake_response), \
             patch("docker_control.deployment_sync.start_deployment_sync"):
            run_container(
                model_implmentations[self.flux_id], "", device_id=0,
                host_weights_dir="/vol/merged_models/a-m2",
            )

        dep = ModelDeployment.objects.filter(container_id="direct_flux_2").first()
        self.assertEqual(dep.host_weights_dir, "/vol/merged_models/a-m2")

    def test_image_pull_placeholder_records_the_weights_folder(self):
        client = self._fake_docker_client()
        client.image_exists.return_value = False
        with patch.object(self, "_fake_docker_client", return_value=client), \
             patch("docker_control.views.start_prepull_and_deploy"):
            response, _ = self._post_flux(
                {
                    "model_id": self.flux_id, "weights_id": "", "device_id": 0,
                    "host_weights_dir": "/vol/merged_models/a-m2",
                }
            )
        self.assertEqual(response.status_code, 201, response.data)
        dep = ModelDeployment.objects.filter(container_id=response.data["job_id"]).first()
        self.assertEqual(dep.status, "starting")
        self.assertEqual(dep.host_weights_dir, "/vol/merged_models/a-m2")

    def test_flux_on_t3k_with_device_id_zero_books_all_slots(self):
        response, post_mock = self._post_flux(
            {"model_id": self.flux_id, "weights_id": "", "device_id": 0},
            board_type="T3K",
        )
        self.assertEqual(response.status_code, 201)
        run_payload = post_mock.call_args.kwargs["json"]
        self.assertEqual(run_payload["device"], "t3k")
        self.assertNotIn("device_id", run_payload)
        dep = ModelDeployment.objects.filter(container_id="flux_job_1").first()
        self.assertEqual(dep.device, "t3k")
        self.assertEqual(dep.device_ids, [0, 1, 2, 3])

    def test_flux_on_p150x8_accepts_all_eight_slots_and_books_eight(self):
        response, post_mock = self._post_flux(
            {"model_id": self.flux_id, "weights_id": "", "device_id": "0,1,2,3,4,5,6,7"},
            board_type="P150X8",
        )
        self.assertEqual(response.status_code, 201)
        run_payload = post_mock.call_args.kwargs["json"]
        self.assertEqual(run_payload["device"], "p150x8")
        self.assertNotIn("device_id", run_payload)
        dep = ModelDeployment.objects.filter(container_id="flux_job_1").first()
        self.assertEqual(dep.device_ids, [0, 1, 2, 3, 4, 5, 6, 7])

    def test_qwen25_7b_on_n150x4_with_device_id_zero_books_all_slots(self):
        client = self._fake_docker_client()
        chat_result = SimpleNamespace(
            status="success", job_id="qwen25_job_1", message="ok", api_response={}
        )
        with patch("docker_control.views.detect_board_type", return_value="N150X4"), \
             patch("docker_control.chip_allocator.ChipSlotAllocator._detect_board_type", return_value="N150X4"), \
             patch("docker_control.views.hugging_face_access_refusal", return_value=None), \
             patch("docker_control.views.claim_service_port", return_value=(20000, None)), \
             patch("docker_control.views.get_docker_client", return_value=client), \
             patch("docker_control.docker_control_client.get_docker_client", return_value=client), \
             patch("docker_control.views.start_chat_deployment", return_value=chat_result) as chat_mock, \
             patch("docker_control.deployment_sync.start_deployment_sync"):
            response = self.client.post(
                "/docker/deploy/",
                {"model_id": self.qwen25_7b_id, "weights_id": "", "device_id": 0},
                format="json",
            )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(chat_mock.call_args.kwargs["device"], "n150x4")
        self.assertIsNone(chat_mock.call_args.kwargs["device_id"])
        dep = ModelDeployment.objects.filter(container_id="qwen25_job_1").first()
        self.assertEqual(dep.device, "n150x4")
        self.assertEqual(dep.device_ids, [0, 1, 2, 3])

        with patch("docker_control.chip_allocator.ChipSlotAllocator._detect_board_type", return_value="N150X4"):
            allocator = ChipSlotAllocator()
            self.assertTrue(allocator._requires_whole_board("Qwen2.5-7B-Instruct"))

    def test_qwen25_7b_on_n150x4_rejects_partial_slot_pin(self):
        client = self._fake_docker_client()
        with patch("docker_control.views.detect_board_type", return_value="N150X4"), \
             patch("docker_control.chip_allocator.ChipSlotAllocator._detect_board_type", return_value="N150X4"), \
             patch("docker_control.views.hugging_face_access_refusal", return_value=None), \
             patch("docker_control.views.get_docker_client", return_value=client), \
             patch("docker_control.docker_control_client.get_docker_client", return_value=client):
            response = self.client.post(
                "/docker/deploy/",
                {"model_id": self.qwen25_7b_id, "weights_id": "", "device_id": 2},
                format="json",
            )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["error_type"], "allocation_failed")

    def test_get_containers_reports_deploys_whole_board_flag(self):
        with patch("docker_control.views.detect_board_type", return_value="T3K"), \
             patch("docker_control.views._community_model_entries", return_value=[]):
            resp = self.client.get("/docker/get_containers/")
        self.assertEqual(resp.status_code, 200)
        by_id = {row["id"]: row for row in resp.data}
        self.assertTrue(by_id[self.flux_id]["deploys_whole_board"])
        self.assertFalse(by_id[self.llama8b_id]["deploys_whole_board"])
