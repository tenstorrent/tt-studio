# SPDX-License-Identifier: Apache-2.0
#
# SPDX-FileCopyrightText: © 2024 Tenstorrent AI ULC

"""
Chip slot allocator for automatic device_id assignment.

Manages automatic chip slot allocation based on:
- Current deployments (from deployment_store)
- Model chip requirements (single vs multi-chip)
- Board topology
"""

import re
import threading
from datetime import timedelta
from datetime import timezone as datetime_timezone
from typing import Dict, List, Optional, Set, Tuple

from shared_config.logger_config import get_logger
from shared_config.model_config import get_model_chip_requirement
from docker_control.deployment_store import ModelDeployment

logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# Exception Classes
# ---------------------------------------------------------------------------

class AllocationError(Exception):
    """Base exception for chip slot allocation errors"""
    pass


class MultiChipConflictError(AllocationError):
    """
    Exception raised when multi-chip model deployment conflicts with existing deployments.

    Attributes:
        message: Error message
        conflicts: List of conflicting deployment info dicts
    """
    def __init__(self, message: str, conflicts: List[Dict] = None):
        super().__init__(message)
        self.conflicts = conflicts or []


# ---------------------------------------------------------------------------
# Chip Slot Allocator
# ---------------------------------------------------------------------------

# Board type to slot count mapping (matching frontend MULTI_CHIP_BOARD_SLOTS)
MULTI_CHIP_BOARD_SLOTS = {
    "T3K": 4,
    "T3000": 4,
    "N150X4": 4,
    "N300x4": 4,
    "P150X4": 4,
    "P150X8": 8,
    "P300x2": 4,
    "P300Cx4": 8,
    "GALAXY": 32,
    "GALAXY_T3K": 32,
}

# Inference-server mesh device names that occupy the entire board rather than a
# single constituent chip/card. Used as defense-in-depth alongside model specs.
_WHOLE_BOARD_MESH_DEVICES = {
    "t3k",
    "t3000",
    "n150x4",
    "n300x4",
    "p150x4",
    "p150x8",
    "p300x2",
    "p300cx4",
    "galaxy",
    "galaxy_t3k",
}

STARTING_DEPLOYMENT_GRACE_PERIOD = timedelta(minutes=3)


# Container name prefixes that belong to the TT-Studio infrastructure itself. These
# containers may bind /dev/tenstorrent (the backend does, for tt-smi) without
# running a model on it.
INFRA_CONTAINER_PREFIXES = ("tt_studio_", "tt-studio-", "tt_studio-", "docker-control")

# A specific Tenstorrent chip node bound into a container, e.g. /dev/tenstorrent/2
_TT_DEVICE_NODE = re.compile(r"^/dev/tenstorrent/(\d+)$")


def _detect_device_ids_from_mounts(container_info: dict):
    """Derive the chips a container occupies from its bound /dev/tenstorrent nodes.

    This is the ground truth: the launcher binds exactly the chip nodes the model
    was granted (e.g. /dev/tenstorrent/2 + /dev/tenstorrent/3 → chips 2,3), so it
    works regardless of how or where the container was started. Returns a sorted
    int list of specific chips, the string "whole" if the entire /dev/tenstorrent
    directory is bound (no per-chip granularity), or None if no TT device is bound.
    """
    hc = container_info.get("HostConfig") or {}
    ids = []
    whole = False
    for d in (hc.get("Devices") or []):
        if not isinstance(d, dict):
            continue
        path = (d.get("PathOnHost") or d.get("PathInContainer") or "").rstrip("/")
        m = _TT_DEVICE_NODE.match(path)
        if m:
            ids.append(int(m.group(1)))
        elif path == "/dev/tenstorrent":
            whole = True
    if ids:
        return sorted(set(ids))
    return "whole" if whole else None


class ChipSlotAllocator:
    """
    Manages automatic chip slot allocation.

    Thread-safe allocator that determines the best chip slot for a model
    based on current deployments and chip requirements.
    """

    def __init__(self):
        """Initialize allocator with current board type and slot count"""
        self._lock = threading.Lock()
        self.board_type = self._detect_board_type()
        self.total_slots = self._get_total_slots()
        logger.info(f"ChipSlotAllocator initialized: board={self.board_type}, slots={self.total_slots}")

    def _detect_board_type(self) -> str:
        """Detect current board type"""
        from docker_control.docker_utils import detect_board_type
        return detect_board_type()

    def _get_total_slots(self) -> int:
        """Get total number of chip slots for current board"""
        # P300C "compute" cards are single-chip: one tt-smi device == one chip
        # == one slot. Derive the count from actual hardware rather than a fixed
        # constant so any P300C card count (e.g. 4) is sized correctly and the
        # allocator never hands out slots for chips that aren't present.
        if self.board_type == "P300Cx4":
            detected = self._detect_device_count()
            if detected:
                return detected

        # Multi-chip boards have multiple slots
        if self.board_type in MULTI_CHIP_BOARD_SLOTS:
            return MULTI_CHIP_BOARD_SLOTS[self.board_type]

        # Single-chip boards (N150, N300, E150, P100, P150, P300) have 1 slot
        return 1

    def _detect_device_count(self) -> int:
        """Number of physical TT devices reported by tt-smi (0 if unavailable)."""
        try:
            from board_control.services import SystemResourceService
            data = SystemResourceService.get_tt_smi_data(timeout=10)
            if data and data.get("device_info"):
                return len(data["device_info"])
        except Exception as e:
            logger.warning(f"Could not detect device count, using static slot map: {e}")
        return 0

    def get_chip_status(self) -> Dict:
        """
        Returns current chip slot occupancy status.

        Returns:
            Dictionary with board_type, total_slots, and per-slot status:
            {
              "board_type": "T3K",
              "total_slots": 4,
              "slots": [
                {"slot_id": 0, "status": "occupied", "model_name": "...", "deployment_id": 123, "is_multi_chip": False},
                {"slot_id": 1, "status": "available"},
                ...
              ]
            }
        """
        active_deployments = self._get_active_deployments()
        slots_info = []
        occupied_map = {}

        # Build occupied slots map
        for deployment in active_deployments:
            slots, is_multi = self._deployment_slots(deployment)
            for slot_id in slots:
                occupied_map[slot_id] = {
                    "model_name": deployment.model_name,
                    "deployment_id": deployment.id,
                    "is_multi_chip": is_multi,
                    "port": deployment.port,
                }

        # Chips held by containers TT-Studio did not deploy (another launcher, a
        # manual docker run, ...). A TT-Studio record wins when both claim a slot.
        for slot_id, info in self._get_external_occupancy(active_deployments).items():
            occupied_map.setdefault(slot_id, info)

        # Build slot status list
        for slot_id in range(self.total_slots):
            if slot_id in occupied_map:
                slots_info.append({
                    "slot_id": slot_id,
                    "status": "occupied",
                    **occupied_map[slot_id]
                })
            else:
                slots_info.append({
                    "slot_id": slot_id,
                    "status": "available"
                })

        return {
            "board_type": self.board_type,
            "total_slots": self.total_slots,
            "slots": slots_info
        }

    def allocate_chip_slot(
        self,
        model_name: str,
        manual_override: Optional[int] = None,
        chips_required: Optional[int] = None,
    ) -> int:
        """
        Auto-allocate chip slot or use manual override.

        Args:
            model_name: Name of the model being deployed
            manual_override: Optional manual device_id for advanced mode
            chips_required: Chip count to allocate for, when the caller already knows
                it. Community bundles carry their own count in the manifest and are
                absent from model_implmentations, so the name lookup cannot find them.

        Returns:
            Allocated device_id (0-based slot number)

        Raises:
            AllocationError: If allocation fails (all slots occupied)
            MultiChipConflictError: If multi-chip model conflicts with existing deployments
        """
        with self._lock:
            if chips_required is None:
                chips_required = self._get_chips_required(model_name)
                # The catalog's 4 means "whole board" (infer_chips_required only
                # returns 1 or 4); an explicit count is a real mesh size.
                if chips_required >= 4 or (
                    chips_required == 1 and self._requires_whole_board(model_name)
                ):
                    chips_required = self.total_slots

            # Whole-board models on multi-chip boards always occupy every chip slot,
            # even when called with manual_override=0 (e.g. All Devices or CLI --device-id 0).
            if self.total_slots > 1 and chips_required >= self.total_slots:
                if manual_override not in (None, 0):
                    raise AllocationError(
                        f"{model_name} requires all {self.total_slots} chip slots "
                        f"and cannot be pinned to device_id={manual_override}."
                    )
                device_id = self._allocate_multi_chip(model_name)
                logger.info(
                    f"Allocated whole-board device_id={device_id} for {model_name} "
                    f"({chips_required} chips)"
                )
                return device_id

            # Advanced mode: manual override (single chip or card-aligned group)
            if manual_override is not None:
                validation = self._validate_manual_allocation(manual_override, chips_required, model_name)
                if not validation["valid"]:
                    raise AllocationError(validation["message"])
                logger.info(f"Manual allocation: device_id={manual_override} for {model_name}")
                return manual_override

            # Auto-allocation
            if chips_required > 1:
                device_id = self._allocate_chip_group(model_name, chips_required)
            else:
                device_id = self._allocate_single_chip(model_name)

            logger.info(f"Auto-allocated: device_id={device_id} for {model_name} ({chips_required} chips)")
            return device_id

    def slot_group(self, device_id: int, chips_required: int) -> List[int]:
        """Every slot a deployment of ``chips_required`` chips based at ``device_id`` holds."""
        if chips_required >= self.total_slots:
            return list(range(self.total_slots))
        return list(range(device_id, min(device_id + chips_required, self.total_slots)))

    def _allocate_chip_group(self, model_name: str, chips_required: int) -> int:
        """
        Find the lowest free group of `chips_required` contiguous slots.

        Groups are aligned to a multiple of `chips_required` because the slots of a
        multi-chip card are adjacent: a 2-chip mesh on a P300x2 must land on one card
        ([0,1] or [2,3]), never straddle two ([1,2]).

        Returns:
            Base device ID of the free group

        Raises:
            AllocationError: If no aligned group is fully free
        """
        occupied_slots = self._get_occupied_slots()

        for base in range(0, self.total_slots, chips_required):
            group = list(range(base, base + chips_required))
            if group[-1] < self.total_slots and not any(s in occupied_slots for s in group):
                return base

        raise AllocationError(
            f"{model_name} needs {chips_required} adjacent chip slots on one card, "
            f"and no such group is free ({len(occupied_slots)} of {self.total_slots} "
            f"slot(s) in use). Stop a running model to free a card."
        )

    def _allocate_single_chip(self, model_name: str) -> int:
        """
        Find first available slot for single-chip model.

        Args:
            model_name: Name of the model

        Returns:
            Device ID of first available slot

        Raises:
            AllocationError: If all slots are occupied
        """
        occupied_slots = self._get_occupied_slots()

        for slot_id in range(self.total_slots):
            if slot_id not in occupied_slots:
                return slot_id

        raise AllocationError(
            f"All {self.total_slots} chip slots are occupied. "
            f"Stop at least one model to free up a slot."
        )

    def _allocate_multi_chip(self, model_name: str) -> int:
        """
        Validate all slots are free for multi-chip model, return 0.

        Args:
            model_name: Name of the model

        Returns:
            Device ID 0 (multi-chip models always use device_id=0)

        Raises:
            MultiChipConflictError: If any slots are occupied
        """
        occupied_slots = self._get_occupied_slots()

        if occupied_slots:
            # Build detailed conflict information
            active_deployments = self._get_active_deployments()
            conflicts = []

            for deployment in active_deployments:
                slots, _ = self._deployment_slots(deployment)
                conflicts.append({
                    "model": deployment.model_name,
                    "deployment_id": deployment.id,
                    "slot": deployment.device_id,
                    "chips": len(slots) or self._get_chips_required(deployment.model_name),
                })

            seen_external = set()
            for slot_id, info in sorted(self._get_external_occupancy().items()):
                if info["model_name"] in seen_external:
                    continue
                seen_external.add(info["model_name"])
                conflicts.append({
                    "model": info["model_name"],
                    "deployment_id": None,
                    "slot": slot_id,
                    "chips": 4 if info["is_multi_chip"] else 1,
                    "source": "external",
                })

            raise MultiChipConflictError(
                f"{model_name} requires all {self.total_slots} chip slots. "
                f"Currently occupied: {len(occupied_slots)} slot(s). "
                f"Stop all running models first.",
                conflicts=conflicts
            )

        return 0  # Multi-chip models always use device_id=0

    def _validate_manual_allocation(self, device_id: int, chips_required: int, model_name: str) -> Dict:
        """
        Validate manual chip slot selection in advanced mode.

        Args:
            device_id: Manually selected device ID
            chips_required: Number of chips required by model
            model_name: Name of the model

        Returns:
            Dictionary with "valid" boolean and optional "message"
        """
        # Check bounds
        if device_id < 0 or device_id >= self.total_slots:
            return {
                "valid": False,
                "message": f"Invalid device_id {device_id}. Must be 0-{self.total_slots - 1}."
            }

        occupied_slots = self._get_occupied_slots()

        if chips_required >= self.total_slots:
            # Multi-chip: ensure all slots are free
            if occupied_slots:
                return {
                    "valid": False,
                    "message": f"{model_name} requires all {self.total_slots} chip slots. Currently occupied: {len(occupied_slots)} slot(s)."
                }
        elif chips_required > 1:
            # A real mesh size from a manifest: the pinned slot is the base of a group
            # that must sit on one card, so validate the whole group, not just the base.
            if device_id % chips_required != 0:
                return {
                    "valid": False,
                    "message": (
                        f"{model_name} needs {chips_required} chips on one card, so "
                        f"device_id must be a multiple of {chips_required}, not {device_id}."
                    )
                }
            group = list(range(device_id, device_id + chips_required))
            if group[-1] >= self.total_slots:
                return {
                    "valid": False,
                    "message": (
                        f"{model_name} needs {chips_required} chips starting at slot "
                        f"{device_id}, which runs past this board's {self.total_slots} slots."
                    )
                }
            busy = [s for s in group if s in occupied_slots]
            if busy:
                return {
                    "valid": False,
                    "message": (
                        f"Chip slot(s) {', '.join(map(str, busy))} are occupied, so "
                        f"{model_name} cannot take slots {group[0]}-{group[-1]}."
                    )
                }
        else:
            # Single-chip: ensure selected slot is free
            if device_id in occupied_slots:
                # Find which model is using this slot
                active_deployments = self._get_active_deployments()
                occupying_model = None
                for deployment in active_deployments:
                    slots, is_multi = self._deployment_slots(deployment)
                    if device_id in slots:
                        occupying_model = (
                            f"{deployment.model_name} (multi-chip)"
                            if is_multi and device_id != getattr(deployment, "device_id", None)
                            else deployment.model_name
                        )
                        break

                if occupying_model is None:
                    external = self._get_external_occupancy().get(device_id)
                    if external:
                        occupying_model = f"{external['model_name']} (container not deployed by TT-Studio)"

                return {
                    "valid": False,
                    "message": f"Chip slot {device_id} is occupied by {occupying_model or 'another model'}."
                }

        return {"valid": True}

    def _get_active_deployments(self) -> List[ModelDeployment]:
        """
        Get list of active deployments (starting or running status), reconciled
        against live Docker.

        Delegates to get_canonical_deployments as its the single source of truth for current deployed models. Canonical handles the container_id-or-name
        match, the 60s placeholder grace window, and marks stale records as status="stopped" so the slot frees up immediately.
        """
        from docker_control.docker_utils import get_canonical_deployments

        try:
            canonical = get_canonical_deployments()
        except Exception as e:
            logger.warning(
                f"Falling back to raw deployment_store list: canonical query failed: {e}"
            )
            return list(ModelDeployment.objects.filter(status__in=["starting", "running"]))

        live_deployment_ids = {
            entry.get("deployment_id")
            for entry in canonical.values()
            if entry.get("source") == "managed" and entry.get("deployment_id") is not None
        }
        if not live_deployment_ids:
            return []
        
        # To comply with the current interface, we return a list of ModelDeployment objects despite having canonical data.
        return list(ModelDeployment.objects.filter(id__in=live_deployment_ids))

    _STARTING_GRACE_SECONDS = 60

    def _reconcile_deployment_record(
        self,
        deployment: ModelDeployment,
        live_containers: Dict[str, Dict],
        live_containers_by_name: Dict[str, tuple],
    ) -> Optional[ModelDeployment]:
        """
        Reconcile a single deployment record against live Docker state.

        Returns the deployment if still active, or None if it should be
        considered stopped (marking the DB record accordingly).
        """
        from datetime import datetime as _dt

        # Trust recently-created "starting" records — the container may not
        # yet be visible in Docker and the sync thread will handle transition.
        if deployment.status == "starting":
            now_utc = _dt.now(datetime_timezone.utc)
            age = (now_utc - deployment.deployed_at).total_seconds() if deployment.deployed_at else 0
            if age < self._STARTING_GRACE_SECONDS:
                return deployment

        # Check by container_id (full or short form)
        short_id = (deployment.container_id or "")[:12]
        full_id = deployment.container_id or ""
        if full_id in live_containers or short_id in live_containers:
            return deployment

        # Check by container_name
        if deployment.container_name and deployment.container_name in live_containers_by_name:
            return deployment

        # Container is gone — free the slot immediately.
        try:
            deployment.status = "stopped"
            deployment.save()
            logger.info(
                f"Auto-marked stale deployment {deployment.container_id} "
                f"({deployment.model_name}) as stopped: container not found in Docker"
            )
        except Exception as upd_err:
            logger.warning(
                f"Could not update stale deployment status for {deployment.model_name}: {upd_err}"
            )
        return None

    def _get_live_container_status(self) -> Optional[Dict[str, Dict]]:
        """Return a snapshot of currently running managed containers."""
        from docker_control.docker_utils import get_container_status

        try:
            return get_container_status()
        except Exception as e:
            logger.warning(f"Could not query Docker for live containers; using DB records as-is: {e}")
            return None

    def _requires_whole_board(self, model_name: str) -> bool:
        """True when a non-training catalog model has no single-chip spec on this board."""
        if self.total_slots <= 1 or self.board_type == "unknown":
            return False
        # Llama-3.1-8B also runs on one P300 card (the QB2 paired-chip path); a
        # whole-board run of it is still caught by its recorded p300x2 device.
        if self.board_type == "P300x2" and "llama-3.1-8b" in (model_name or "").lower():
            return False
        try:
            from docker_control.docker_utils import deploys_whole_board
            from shared_config.model_config import model_implmentations
            from shared_config.model_type_config import ModelTypes
        except Exception:
            return False

        matching = [
            impl
            for impl in model_implmentations.values()
            if impl.model_name == model_name
            and impl.model_type != ModelTypes.TRAINING
        ]
        return bool(matching) and all(
            deploys_whole_board(impl, self.board_type) for impl in matching
        )

    def _deployment_slots(self, deployment: ModelDeployment) -> Tuple[List[int], bool]:
        """Return (occupied_slot_ids, is_multi_chip) for an active deployment."""
        model_chips = self._get_chips_required(deployment.model_name)
        raw_device = getattr(deployment, "device", None)
        device_name = raw_device.strip().lower() if isinstance(raw_device, str) else ""
        if (
            model_chips >= 4
            or device_name in _WHOLE_BOARD_MESH_DEVICES
            or self._requires_whole_board(deployment.model_name)
        ):
            return list(range(self.total_slots)), True

        slots = [
            slot for slot in self._get_deployment_device_ids(deployment)
            if 0 <= slot < self.total_slots
        ]
        return slots, len(slots) > 1

    def _get_occupied_slots(self) -> Set[int]:
        """
        Returns set of occupied slot IDs.

        Multi-chip deployments occupy all board slots.
        Single-chip deployments occupy their specific device_id slot(s).

        Returns:
            Set of occupied slot IDs
        """
        active = self._get_active_deployments()
        occupied = set()

        for deployment in active:
            slots, _ = self._deployment_slots(deployment)
            occupied.update(slots)

        occupied.update(self._get_external_occupancy(active).keys())
        return occupied

    def _get_external_occupancy(self, active_deployments: Optional[List[ModelDeployment]] = None) -> Dict[int, Dict]:
        """
        Chips held by running containers that TT-Studio did not deploy.

        Any running container that binds a /dev/tenstorrent node holds that chip,
        no matter which tool started it (tt-model CLI, tt-inference-server run.py,
        a manual docker run). The deployment table alone misses those, so the UI
        showed the chips as free and deploys blocked on the driver's chip lock.

        Skips TT-Studio's own infrastructure containers (the backend binds the whole
        device directory for tt-smi) and containers already tracked as active
        deployments, which are counted from their records.

        Returns:
            {slot_id: {"model_name", "deployment_id", "is_multi_chip", "port", "source"}}
            Empty when Docker cannot be queried, so status and deploys still work.
        """
        try:
            from docker_control.docker_control_client import get_docker_client
            response = get_docker_client().list_containers(all=False)
        except Exception as e:
            logger.warning(f"Could not list containers for external chip occupancy: {e}")
            return {}

        if isinstance(response, dict):
            if response.get("status") == "error":
                logger.warning(
                    "Docker control returned an error while listing containers: %s",
                    response.get("message", "unknown error"),
                )
                return {}
            containers = response.get("containers", []) or []
        else:
            containers = response or []

        tracked_ids: Set[str] = set()
        deployments = (
            active_deployments
            if active_deployments is not None
            else self._get_active_deployments()
        )
        for deployment in deployments:
            container_id = getattr(deployment, "container_id", None) or ""
            if container_id:
                tracked_ids.update({container_id, container_id[:12]})

        occupancy: Dict[int, Dict] = {}
        for container in containers:
            if not isinstance(container, dict):
                continue
            name = (container.get("name") or "").lstrip("/")
            container_id = container.get("id") or ""
            if any(name.lower().startswith(prefix) for prefix in INFRA_CONTAINER_PREFIXES):
                continue
            if container_id in tracked_ids or container_id[:12] in tracked_ids:
                continue

            bound = _detect_device_ids_from_mounts(container)
            if bound is None:
                continue
            if bound == "whole":
                slots = list(range(self.total_slots))
            else:
                slots = [slot for slot in bound if 0 <= slot < self.total_slots]
            if not slots:
                continue

            info = {
                "model_name": name or container_id[:12],
                "deployment_id": None,
                "is_multi_chip": len(slots) > 1,
                "port": None,
                "source": "external",
            }
            for slot in slots:
                occupancy.setdefault(slot, info)

        if occupancy:
            logger.debug(
                "Chips held by containers not deployed by TT-Studio: "
                + ", ".join(f"{slot}={info['model_name']}" for slot, info in sorted(occupancy.items()))
            )
        return occupancy

    def _get_deployment_device_ids(self, deployment: ModelDeployment) -> List[int]:
        """Return normalized slot IDs occupied by a deployment."""
        raw_device_ids = getattr(deployment, "device_ids", None)
        if isinstance(raw_device_ids, list) and raw_device_ids:
            normalized_ids = []
            for slot_id in raw_device_ids:
                try:
                    normalized_ids.append(int(slot_id))
                except (TypeError, ValueError):
                    continue
            if normalized_ids:
                return normalized_ids
        try:
            return [int(deployment.device_id)]
        except (TypeError, ValueError):
            return [0]

    def _get_chips_required(self, model_name: str) -> int:
        """
        Get number of chips required for a model.

        Args:
            model_name: Name of the model

        Returns:
            Number of chips required (1 or 4)
        """
        return get_model_chip_requirement(model_name)
