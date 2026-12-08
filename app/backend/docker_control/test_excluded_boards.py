# SPDX-License-Identifier: Apache-2.0
#
# SPDX-FileCopyrightText: © 2024 Tenstorrent AI ULC

import os
import tempfile
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import django

# Runs under `manage.py test` and plain pytest alike (the backend container sets
# DJANGO_SETTINGS_MODULE; setup() is a no-op once the app registry is ready).
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "api.settings")
django.setup()

from django.test import SimpleTestCase, override_settings  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from docker_control.host_checks import (  # noqa: E402
    iommu_passthrough_refusal,
    iommu_translating_devices,
)
from shared_config.model_config import model_implmentations  # noqa: E402

OCR_ID = next(
    (mid for mid, impl in model_implmentations.items() if impl.model_name == "PaddleOCR-VL-1.6"),
    None,
)


def _deploy(client, impl_id):
    with (
        patch("api.hf_access._check_repo", return_value=200),
        patch("shared_config.user_config.get_hf_token", return_value="fake-token"),
        patch("docker_control.models.ModelDeployment.objects.filter"),
    ):
        return client.post(
            "/docker/deploy/", {"model_id": impl_id, "weights_id": ""}, format="json"
        )


@override_settings(ALLOWED_HOSTS=["testserver"])
class ExcludedBoardTests(SimpleTestCase):
    """A catalog row's excluded_boards hides and refuses it on those boards, even
    when one of its device_configurations maps onto the board (P150 on P300x2)."""

    board = "P300x2"

    def setUp(self):
        self.assertIsNotNone(OCR_ID, "expected PaddleOCR-VL-1.6 in the catalog")
        self.client = APIClient()
        excluded = replace(model_implmentations[OCR_ID], excluded_boards=(self.board,))
        patcher = patch.dict(model_implmentations, {OCR_ID: excluded})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _row(self, board):
        with patch("docker_control.views.detect_board_type", return_value=board):
            response = self.client.get("/docker/get_containers/")
        self.assertEqual(response.status_code, 200)
        return next(r for r in response.data if r["id"] == OCR_ID)

    def test_listed_as_incompatible_on_an_excluded_board(self):
        row = self._row(self.board)
        self.assertFalse(row["is_compatible"])
        self.assertNotIn(self.board, row["compatible_boards"])

    def test_still_compatible_on_its_own_board(self):
        row = self._row("P150")
        self.assertTrue(row["is_compatible"])
        self.assertIn("P150", row["compatible_boards"])

    def test_deploy_is_refused_on_an_excluded_board(self):
        with patch("docker_control.views.detect_board_type", return_value=self.board):
            response = _deploy(self.client, OCR_ID)
        self.assertEqual(response.status_code, 400)
        self.assertIn(f"not supported on {self.board}", response.data.get("message", ""))


def _sysfs(root, types):
    """A fake /sys/bus/pci/drivers/tenstorrent with one device per IOMMU type."""
    for i, kind in enumerate(types):
        group = Path(root) / f"0000:0{i + 1}:00.0" / "iommu_group"
        group.mkdir(parents=True)
        if kind is not None:
            (group / "type").write_text(kind + "\n")
    # driver control files sit beside the devices and must be ignored
    (Path(root) / "bind").write_text("")
    return root


class IommuCheckTests(SimpleTestCase):
    def test_translated_groups_are_reported(self):
        with tempfile.TemporaryDirectory() as root:
            _sysfs(root, ["DMA-FQ", "DMA", "identity", None])
            self.assertEqual(
                iommu_translating_devices(root), ["0000:01:00.0", "0000:02:00.0"]
            )

    def test_passthrough_or_no_iommu_reads_clean(self):
        with tempfile.TemporaryDirectory() as root:
            _sysfs(root, ["identity", None])
            self.assertEqual(iommu_translating_devices(root), [])
            self.assertIsNone(iommu_passthrough_refusal("PaddleOCR-VL-1.6", root))
        self.assertEqual(iommu_translating_devices("/nonexistent/driver/dir"), [])

    def test_refusal_names_the_fix(self):
        with tempfile.TemporaryDirectory() as root:
            _sysfs(root, ["DMA-FQ"])
            message = iommu_passthrough_refusal("PaddleOCR-VL-1.6", root)
        self.assertIn("0000:01:00.0", message)
        self.assertIn("iommu=pt", message)


@override_settings(ALLOWED_HOSTS=["testserver"])
class IommuPassthroughDeployTests(SimpleTestCase):
    """PaddleOCR-VL is offered on every board it maps onto, including P300x2, and
    refused at deploy time only when the host's IOMMU translates DMA."""

    def setUp(self):
        self.assertIsNotNone(OCR_ID, "expected PaddleOCR-VL-1.6 in the catalog")
        self.client = APIClient()

    def test_catalog_row_requires_passthrough_and_excludes_no_board(self):
        impl = model_implmentations[OCR_ID]
        self.assertTrue(impl.requires_iommu_passthrough)
        self.assertEqual(impl.excluded_boards, ())

    def test_offered_on_p300x2(self):
        with patch("docker_control.views.detect_board_type", return_value="P300x2"):
            response = self.client.get("/docker/get_containers/")
        row = next(r for r in response.data if r["id"] == OCR_ID)
        self.assertTrue(row["is_compatible"])

    def test_deploy_is_refused_when_the_iommu_translates(self):
        with (
            patch("docker_control.views.detect_board_type", return_value="P300x2"),
            patch(
                "docker_control.host_checks.iommu_translating_devices",
                return_value=["0000:03:00.0"],
            ),
        ):
            response = _deploy(self.client, OCR_ID)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data.get("error_type"), "iommu_translated")
        self.assertIn("iommu=pt", response.data.get("message", ""))
