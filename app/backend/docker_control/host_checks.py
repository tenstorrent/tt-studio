# SPDX-License-Identifier: Apache-2.0
#
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Host facts, read from sysfs, that decide whether a model can run here."""

import glob
import os
from typing import List

TT_PCI_DRIVER_DIR = "/sys/bus/pci/drivers/tenstorrent"
# iommu_group/type values for a group whose DMA the IOMMU translates. With the
# IOMMU off there is no iommu_group; in passthrough (iommu=pt) it reads "identity".
TRANSLATING_IOMMU_TYPES = frozenset({"DMA", "DMA-FQ"})


def iommu_translating_devices(driver_dir: str = TT_PCI_DRIVER_DIR) -> List[str]:
    """PCI addresses of Tenstorrent devices whose IOMMU group translates DMA.

    Empty when the IOMMU is off or in passthrough, and when sysfs can't be read.
    """
    found = []
    for device in sorted(glob.glob(os.path.join(driver_dir, "*:*"))):
        try:
            with open(os.path.join(device, "iommu_group", "type")) as f:
                kind = f.read().strip()
        except OSError:
            continue
        if kind in TRANSLATING_IOMMU_TYPES:
            found.append(os.path.basename(device))
    return found


def iommu_passthrough_refusal(model_name: str, driver_dir: str = TT_PCI_DRIVER_DIR):
    """Why ``model_name`` can't deploy on this host's IOMMU setup, or None."""
    translating = iommu_translating_devices(driver_dir)
    if not translating:
        return None
    return (
        f"{model_name} needs the IOMMU in passthrough mode. On this host it "
        f"translates DMA for the Tenstorrent devices ({', '.join(translating)}), "
        "and this model's warm-up hangs in the driver's page pinning there. Add "
        "iommu=pt to the kernel command line, reboot, and deploy again."
    )
