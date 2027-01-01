# SPDX-License-Identifier: Apache-2.0
#
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

from django.shortcuts import render
from django.http import StreamingHttpResponse, JsonResponse
from django.views import View
from rest_framework import status
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.renderers import JSONRenderer
from django.views.decorators.csrf import csrf_exempt
from django.utils.decorators import method_decorator
import json
import shutil
import subprocess
import signal
import os
from pathlib import Path

import re
import os
import asyncio
import threading
import concurrent.futures
import requests
import json
from .forms import DockerForm
from .docker_utils import (
    run_container,
    get_container_status,
    get_canonical_deployments,
    serialize_canonical_entry_for_http,
    check_image_exists,
    detect_board_type,
    map_board_type_to_device_name,
    infer_inference_server_device,
    deploys_whole_board,
    claims_whole_board,
    equivalent_mesh_device,
    media_image_override,
    trace_region_override,
    vllm_mesh_fallback_fits,
    _BOARD_TO_SINGLE_CHIP_DEVICE,
    WHOLE_BOARD_DEFAULT_BOARDS,
    update_deploy_cache,
    DEPLOYMENT_TIMEOUT_SECONDS,
)
from .artifact_resolution import resolve_artifact_ref as _resolve_artifact_ref
from .artifact_resolution import (
    resolve_override_docker_image as _resolve_override_docker_image,
)
from .artifact_resolution import training_image_override as _training_image_override
from .tt_inference_client import start_chat_deployment, tool_calling_launch_flags, resolve_deploy_image
from .tt_model_client import bare_metal_servers, cancel_community_deployment, stop_host_server
from .docker_control_client import (
    ContainerNotFound,
    get_docker_client,
    http_status_of,
    is_service_unreachable,
)
from docker_control.chip_allocator import (
    INFRA_CONTAINER_PREFIXES,
    _WHOLE_BOARD_MESH_DEVICES,
    _detect_device_ids_from_mounts,
)
from .host_checks import iommu_passthrough_refusal
from .image_pull import start_prepull_and_deploy, get_pull_job, clamp_progress_pct, request_pull_cancel
from . import notifications
from .notifications import notify_model_failed, notify_reset
from types import SimpleNamespace
from uuid import uuid4
from shared_config.model_config import model_implmentations, infer_chips_required, _impl_selector
from shared_config.community_model_config import (
    arch_for_board,
    community_model_id,
    is_community_model_id,
    vllm_mesh_fallback,
)
from docker_control import launchers
from docker_control.community_deploy import deploy_community_model
from docker_control.deploy_guards import (
    claim_service_port,
    deploy_in_flight_refusal,
    hugging_face_access_refusal,
)
from shared_config.model_type_config import ModelTypes
from .serializers import DeploymentSerializer
from shared_config.logger_config import get_logger
from shared_config.backend_config import backend_config
from shared_config.device_config import DeviceConfigurations
from board_control.services import SystemResourceService

logger = get_logger(__name__)
logger.info(f"importing {__name__}")


def _build_fastapi_url(path: str) -> str:
    """Build a full URL for the TT Inference Server API."""
    return f"{backend_config.tt_inference_api_url}/{path.lstrip('/')}"


def _split_image_version(image_version: str):
    """Split an 'name:tag' image ref into (name, tag), defaulting tag to 'latest'.

    ghcr refs have no registry port, so a single rsplit on ':' is safe.
    """
    if not image_version:
        return "", "latest"
    if ":" in image_version:
        name, tag = image_version.rsplit(":", 1)
        return name, tag
    return image_version, "latest"

_CATALOG_PATH = Path(__file__).parent.parent / "shared_config/models_from_inference_server.json"

# Manual compatibility overrides: model names always shown as compatible regardless of board.
# HARDCODED: whisper-large-v3 and speecht5_tts are intentionally NOT listed here for P300x2
# until proper board support is confirmed. Edit model_compatibility_overrides.json to re-enable.
_OVERRIDE_PATH = Path(__file__).parent.parent / "shared_config/model_compatibility_overrides.json"
try:
    _override_data = json.loads(_OVERRIDE_PATH.read_text())
    _compatibility_override_names: set[str] = set(_override_data.get("model_names", []))
except Exception:
    _compatibility_override_names = set()



# Models whose tt-metal implementation ignores the HF_MODEL env var and instead
# derives its weights path from vLLM's --model value (hf_config._name_or_path).
# For these, a repo ID means the loader globs a non-existent relative directory,
# finds no safetensors, and falls back to AutoModelForCausalLM.from_pretrained(),
# re-downloading the full weights into the container's ephemeral HF cache on
# every start -- even though run.py already placed them on the persistent volume.
_LOCAL_WEIGHTS_MODEL_ARG = {"gemma-4-31B-it"}

_CONTAINER_WEIGHTS_SYMLINK_ROOT = "/home/container_app_user/cache_root/model_file_symlinks_map"


def _local_weights_overrides(impl) -> dict:
    """vLLM args that point an HF_MODEL-ignoring model at its in-container weights.

    Sets --model to the weights symlink so the loader takes its fast safetensors
    path, and pins --served-model-name back to the HF repo ID so the API identity
    (and every client referencing it) is unchanged.

    Only effective for requires_dev_catalog models: this rides in via
    --vllm-override-args, whose "model" key run_docker_server rejects as a
    reserved wrapper flag. It lands instead through the model spec merge, which
    the container only reads when dev mode mounts the resolved runtime spec.
    """
    if impl.model_name not in _LOCAL_WEIGHTS_MODEL_ARG:
        return {}
    if not impl.requires_dev_catalog:
        logger.warning(
            f"{impl.model_name}: needs a local --model path to avoid re-downloading "
            f"weights, but that only applies to requires_dev_catalog deploys. "
            f"Skipping; expect a duplicate weights download."
        )
        return {}
    hf_model_id = getattr(impl, "hf_model_id", "") or impl.model_name
    # model_setup() names the symlink after the HF repo basename, not model_name.
    symlink_name = hf_model_id.split("/")[-1]
    return {
        "model": f"{_CONTAINER_WEIGHTS_SYMLINK_ROOT}/{symlink_name}",
        "served-model-name": hf_model_id,
    }


# Track when deployment started
deployment_start_times = {}  # {job_id: timestamp} - Track when deployment started


def _is_llama31_8b_model(model_name: str) -> bool:
    token = (model_name or "").lower().replace("_", "").replace(" ", "")
    return "llama-3.1-8b" in token or "llama3.18b" in token

def _is_qwen3_embedding_06b_model(model_name: str) -> bool:
    token = (model_name or "").lower().replace("_", "").replace(" ", "")
    return "qwen3-embedding-0.6b" in token or "qwen3embedding0.6b" in token

def _is_qwen3_embedding_4b_model(model_name: str) -> bool:
    token = (model_name or "").lower().replace("_", "").replace(" ", "")
    return "qwen3-embedding-4b" in token or "qwen3embedding4b" in token

def _is_bge_m3_model(model_name: str) -> bool:
    token = (model_name or "").lower().replace("_", "").replace(" ", "")
    return "bge-m3" in token or "bgem3" in token

def _has_chip_tier_overrides(model_name: str) -> bool:
    """True for models with a hand-authored P150/P300 override (see
    shared_config.sync_models_from_inference_server.STUDIO_CHIP_TIER_MODELS)
    alongside a genuine whole-board P300x2 spec -- these can opt into 4x
    throughput via force_full_board, unlike single-chip-only models."""
    return (
        _is_qwen3_embedding_06b_model(model_name)
        or _is_qwen3_embedding_4b_model(model_name)
        or _is_bge_m3_model(model_name)
    )

def _lookup_deployment_device_ids(container_id):
    """Return the list of device slot ids associated with a deployment, or []."""
    try:
        from docker_control.chip_allocator import ChipSlotAllocator
        from docker_control.models import ModelDeployment
        deployment = ModelDeployment.objects.filter(container_id=container_id).first()
        if not deployment:
            return []
        ids = getattr(deployment, "device_ids", None) or []
        normalized = []
        for d in ids:
            try:
                normalized.append(int(d))
            except (TypeError, ValueError):
                continue
        raw_device = getattr(deployment, "device", None)
        device_name = raw_device.strip().lower() if isinstance(raw_device, str) else ""
        if device_name in _WHOLE_BOARD_MESH_DEVICES:
            board_slots = ChipSlotAllocator().total_slots
            if board_slots > 1:
                return list(range(board_slots))
        if normalized:
            return normalized
        single = getattr(deployment, "device_id", None)
        if single is not None:
            try:
                return [int(single)]
            except (TypeError, ValueError):
                return []
        return []
    except Exception as e:
        logger.warning(f"Failed to look up device_ids for container {container_id}: {e}")
        return []


def _card_groups():
    """Chips grouped by the card they sit on, from tt-smi's board_id.

    A P300 card carries two chips, so on a P300x2 this is [[0, 1], [2, 3]].
    Single-chip cards come back as one-element groups; [] when tt-smi is
    unavailable.
    """
    tt_smi = SystemResourceService.get_tt_smi_data() or {}
    cards = {}
    for index, dev in enumerate(tt_smi.get("device_info") or []):
        board_id = (dev.get("board_info") or {}).get("board_id")
        if board_id:
            cards.setdefault(board_id, []).append(index)
    return sorted(cards.values())


def _chips_bound_by_containers():
    """Chips bound by any running container other than TT-Studio's own.

    Raises when Docker cannot be listed: callers must treat that as "unknown",
    never as "free", before resetting anything.
    """
    from docker_control.docker_control_client import get_docker_client

    response = get_docker_client().list_containers(all=False)
    if isinstance(response, dict):
        if response.get("status") == "error":
            raise RuntimeError(response.get("message", "container listing failed"))
        containers = response.get("containers", []) or []
    else:
        containers = response or []
    bound = set()
    for container in containers:
        if not isinstance(container, dict):
            continue
        name = (container.get("name") or "").lstrip("/").lower()
        if any(name.startswith(prefix) for prefix in INFRA_CONTAINER_PREFIXES):
            continue
        chips = _detect_device_ids_from_mounts(container)
        if chips == "whole":
            return None  # holds every chip
        bound.update(chips or [])
    return bound


def _card_reset_device_ids(device_ids, container_id):
    """Widen a post-stop reset to whole cards whose other chips are free.

    A P300 card carries two chips. Resetting them one at a time (chip 3 when its
    model stops, chip 2 later) leaves the card unable to open a 2-chip mesh
    ("Requested mesh shape [1, 2] requires 2 devices") until both are reset in a
    single tt-smi call. So when no other model holds a chip on the same card,
    reset the whole card; otherwise reset only the stopped model's chips.

    A sibling only counts as free when both the deployment records and a fresh
    container listing say so; if either cannot be read, nothing is widened.
    """
    ids = sorted(set(device_ids))
    try:
        cards = [card for card in _card_groups() if set(card) & set(ids)]
        if not any(set(card) - set(ids) for card in cards):
            return ids

        from docker_control.chip_allocator import ChipSlotAllocator
        from docker_control.models import ModelDeployment

        stopped = ModelDeployment.objects.filter(container_id=container_id).first()
        stopped_id = getattr(stopped, "id", None)
        busy = {
            slot["slot_id"]
            for slot in ChipSlotAllocator().get_chip_status()["slots"]
            if slot["status"] == "occupied"
            and (stopped_id is None or slot.get("deployment_id") != stopped_id)
        }
        bound = _chips_bound_by_containers()
        if bound is None:
            return ids
        busy |= bound

        widened = set(ids)
        for card in cards:
            if not (set(card) - set(ids)) & busy:
                widened |= set(card)
        return sorted(widened)
    except Exception as e:
        logger.warning(f"Could not check card siblings for chips {ids}: {e}")
        return ids


# Board type -> the device configurations a model may declare to run on it. Module
# level so the catalog and community compatibility checks share one table.
_BOARD_TO_DEVICE_CONFIGS = {
    # Wormhole single devices
    'N150': [DeviceConfigurations.N150, DeviceConfigurations.N150_WH_ARCH_YAML],
    'N300': [DeviceConfigurations.N300, DeviceConfigurations.N300_WH_ARCH_YAML],
    'E150': [DeviceConfigurations.E150],
    
    # Wormhole multi-device
    'N150X4': [DeviceConfigurations.N150X4, DeviceConfigurations.N150, DeviceConfigurations.N150_WH_ARCH_YAML],
    'T3000': [DeviceConfigurations.N300x4, DeviceConfigurations.N300x4_WH_ARCH_YAML, DeviceConfigurations.N300, DeviceConfigurations.N300_WH_ARCH_YAML],
    'T3K': [DeviceConfigurations.T3K, DeviceConfigurations.N300x4, DeviceConfigurations.N300x4_WH_ARCH_YAML, DeviceConfigurations.N300, DeviceConfigurations.N300_WH_ARCH_YAML],
    
    # Blackhole single devices
    'P100': [DeviceConfigurations.P100],
    'P150': [DeviceConfigurations.P150],
    'P300': [DeviceConfigurations.P300],

    # Blackhole multi-device
    # Do not list P300x2 here: four chips is not the same topology (4×P150 vs
    # 2×P300), and media specs (FLUX, Wan) fail if we pretend they are. vLLM
    # models that only have the other mesh still show via vllm_mesh_fallback_fits.
    'P150X4': [DeviceConfigurations.P150X4, DeviceConfigurations.P150],
    'P150X8': [DeviceConfigurations.P150X8, DeviceConfigurations.P150],
    # P300x2/P300Cx4: include P150 so single-chip models (--tt-device p150) show as compatible
    'P300x2': [DeviceConfigurations.P300x2, DeviceConfigurations.P150, DeviceConfigurations.P300],
    'P300Cx4': [DeviceConfigurations.P300Cx4, DeviceConfigurations.P150, DeviceConfigurations.P300],
    
    # Galaxy systems
    'GALAXY': [DeviceConfigurations.GALAXY, DeviceConfigurations.N300, DeviceConfigurations.N300_WH_ARCH_YAML],
    'GALAXY_T3K': [DeviceConfigurations.GALAXY_T3K, DeviceConfigurations.N300, DeviceConfigurations.N300_WH_ARCH_YAML],
    
    'unknown': []  # Empty list for unknown board type
}


class ContainersView(APIView):
    def get(self, request, *args, **kwargs):
        return Response(self.catalog_rows(), status=status.HTTP_200_OK)

    @staticmethod
    def catalog_rows():
        """Every deployable model (catalog and verified community bundles) with
        its compatibility for this board."""
        # Detect current board type using tt-smi command
        current_board = detect_board_type()
        logger.info(f"Detected board type: {current_board}")
        
        # Get the device configurations for current board
        current_board_devices = set(_BOARD_TO_DEVICE_CONFIGS.get(current_board, []))
        logger.info(f"Current board devices: {current_board_devices}")
        
        data = []
        for impl_id, impl in model_implmentations.items():
            # Calculate compatibility
            is_compatible = False
            if current_board == 'unknown':
                # If board type is unknown, show all models but mark them as potentially incompatible
                is_compatible = None
            else:
                # Check if any of the current board's device configurations are in the model's configurations
                is_compatible = bool(current_board_devices.intersection(impl.device_configurations))
                if not is_compatible:
                    is_compatible = vllm_mesh_fallback_fits(impl, current_board)
                if current_board in impl.excluded_boards:
                    is_compatible = False
                logger.info(f"Model {impl.model_name}: is_compatible={is_compatible}")
            
            # Get all boards this model can run on
            compatible_boards = []
            for board, devices in _BOARD_TO_DEVICE_CONFIGS.items():
                if board == 'unknown' or board in impl.excluded_boards:
                    continue
                if bool(set(devices).intersection(impl.device_configurations)) or vllm_mesh_fallback_fits(impl, board):
                    compatible_boards.append(board)

            # Manual override: always show certain models as compatible (e.g. whisper when sync JSON is incomplete)
            if impl.model_name in _compatibility_override_names:
                is_compatible = True
                if current_board != 'unknown' and current_board not in compatible_boards:
                    compatible_boards = list(compatible_boards) + [current_board]
                logger.info(f"Model {impl.model_name}: compatibility overridden to True")
            
            logger.info(f"Model {impl.model_name}: compatible={is_compatible}, boards={compatible_boards}")

            # Infer chip requirements for this model
            from shared_config.model_config import infer_chips_required
            chips_required = infer_chips_required(impl.device_configurations)

            data.append({
                "id": impl_id,
                "name": impl.model_name,
                "is_compatible": is_compatible,
                "compatible_boards": compatible_boards,
                "model_type": impl.model_type.value,
                "display_model_type": impl.display_model_type,
                "current_board": current_board,
                "status": impl.status,
                "chips_required": chips_required,
                "deploys_whole_board": bool(
                    current_board != "unknown"
                    and impl.model_type != ModelTypes.TRAINING
                    and deploys_whole_board(impl, current_board)
                ),
                # Lets the UI pre-flight the HF gate before attempting a deploy.
                "hf_model_id": impl.hf_model_id,
                "source": launchers.INFERENCE_SERVER,
            })

        data.extend(_community_model_entries(current_board))
        return data


class HfLookupView(View):
    """What TT-Studio can do with a pasted Hugging Face link.

    ``GET ?repo=<link or owner/name>`` returns the catalog models built from that
    repo, with their compatibility for this board, and what the Hub says about it.
    Async so its slow outbound calls run off the event loop (see hf_lookup.lookup).
    The saved HF token is used server-side only and never returned.
    """

    async def get(self, request, *args, **kwargs):
        from docker_control import hf_lookup
        from shared_config.user_config import get_hf_token

        token = await asyncio.to_thread(get_hf_token)
        code, body = await hf_lookup.lookup(
            request.GET.get("repo", ""),
            ContainersView.catalog_rows,
            token,
            fits=_hardware_labels_fit,
        )
        return JsonResponse(body, status=code)


def _hardware_labels_fit(labels, current_board, vllm=None):
    """Whether any of ``labels`` (tt-cli / tt-model-manager hardware names such as
    ``p300x2``) fits this board: True if one does, False if every label is known and
    none does, None when that can't be told.

    A vLLM model also fits the other four-chip Blackhole mesh (p150x4 on a P300x2),
    as the catalog grants; other engines are built for their own mesh. ``vllm`` is
    None when the engine is unknown, which leaves that case undecided.
    """
    from shared_config.community_model_config import devices_for_hardware

    if not current_board or current_board == "unknown":
        return None
    board_devices = set(_BOARD_TO_DEVICE_CONFIGS.get(current_board, []))
    undecided = False
    for label in labels:
        devices = devices_for_hardware(label)
        if not devices:
            undecided = True  # a label this map doesn't know
            continue
        if board_devices.intersection(devices):
            return True
        if vllm is not False and vllm_mesh_fallback_fits(
            SimpleNamespace(device_configurations=devices, inference_engine="vllm"),
            current_board,
        ):
            if vllm:
                return True
            undecided = True
    if undecided or not labels:
        return None
    return False


def _community_model_entries(current_board):
    """Verified community bundles, in the same row shape ContainersView returns for
    the catalog, so the deploy UI lists both as one.

    Every row is described from its manifest, downloaded or not, because that is what
    carries the mesh size and engine the UI needs: a row listed without them would
    either hide a deployable model or offer chips the deploy cannot take.

    Best-effort by design: tt-model-manager may not be installed and the Hub may be
    unreachable, and neither must break the catalog model list.
    """
    from docker_control.tt_model_client import fetch_catalog
    from shared_config.community_model_config import (
        VERIFIED_COMMUNITY_STATUS,
        build_community_model_impl,
        devices_for_hardware,
        no_page_reason,
        unavailable_mark,
    )

    arch = arch_for_board(current_board)
    try:
        bundles = fetch_catalog(arch)
    except Exception as e:
        logger.warning(f"Could not list community models: {e}")
        return []

    # Used to rule out a mesh this board cannot hold, and as the reservation for a row
    # whose mesh could not be read at all.
    try:
        from docker_control.chip_allocator import ChipSlotAllocator

        board_slots = ChipSlotAllocator().total_slots
    except Exception as e:
        logger.warning(f"Could not read chip slot count: {e}")
        board_slots = 1

    entries = []
    for row in bundles:
        repo_id = row.get("repo_id")
        if not repo_id:
            continue
        # The catalog row carries the manifest `run.py` stored, so a bundle that has
        # never been pulled is described just as fully as an installed one.
        detail = row
        if detail.get("supported") is False:
            # An engine tt-model-manager cannot launch. Refused at deploy time anyway,
            # so listing it only wastes the user's click.
            continue
        mark = unavailable_mark(repo_id)
        if mark:
            logger.debug(f"Hiding community bundle {repo_id}: {mark[0]} - {mark[1]}")
            continue
        if not detail.get("profiles"):
            entries.append(_unreadable_community_entry(row, current_board, board_slots))
            continue
        profiles = [
            p
            for p in detail["profiles"]
            if not unavailable_mark(repo_id, p.get("name"))
        ]
        if not profiles:
            continue
        detail = {**detail, "profiles": profiles}

        impl = build_community_model_impl(
            detail, _preferred_community_profile(detail, current_board, board_slots)
        )
        profile_devices = [devices_for_hardware(p.get("hardware")) for p in profiles]
        entries.append({
            "id": impl.model_id,
            "name": impl.model_name,
            "is_compatible": _community_fit(
                impl.device_configurations,
                impl.chips_required,
                current_board,
                board_slots,
                impl.kind,
            ),
            "compatible_boards": _community_boards(profile_devices, impl.kind),
            "model_type": impl.model_type.value,
            "display_model_type": impl.display_model_type,
            "current_board": current_board,
            "status": VERIFIED_COMMUNITY_STATUS,
            # The mesh the bundle's default profile opens, which is exactly what the
            # deploy reserves — tt-model-manager scopes the container to those chips.
            "chips_required": impl.chips_required,
            "hf_model_id": impl.hf_model_id,
            "source": launchers.COMMUNITY,
            "author": impl.author,
            "profiles": _community_profiles(
                impl.repo_id, detail, current_board, board_slots
            ),
            "profile": impl.profile,
            # Why a bundle deployed as "unknown" gets no interaction page.
            "no_page_reason": no_page_reason(impl.kind, detail.get("task")),
        })
    return entries


def _community_profiles(repo_id, detail, current_board, board_slots):
    """Each serve profile's deploy id, mesh and fit on this board, in manifest order.

    The deploy UI offers one device tier per mesh that fits, then deploys the id of
    the profile matching the devices chosen.
    """
    from shared_config.community_model_config import devices_for_hardware

    return [
        {
            "name": p["name"],
            "id": community_model_id(repo_id, p["name"]),
            "chips_required": p.get("chips_required") or 1,
            "is_compatible": _community_fit(
                devices_for_hardware(p.get("hardware")),
                p.get("chips_required"),
                current_board,
                board_slots,
                detail.get("kind"),
            ),
        }
        for p in detail.get("profiles") or []
        if p.get("name")
    ]


def _preferred_community_profile(detail, current_board, board_slots):
    """The profile to present for a bundle, given this board.

    A bundle may declare several meshes, and the author's default need not be the one
    that runs here — a p150x4 default alongside a p300x2 profile built for exactly this
    box. Judging the row by the default alone marks the whole bundle incompatible and
    hides a model that would have run. Prefer the default when it fits, else the largest
    mesh that does: the closest runnable thing to what the author recommended.

    A mesh of unknown compatibility counts as runnable, for the same reason the row-level
    check reports None rather than False — an unrecognised board label is not a refusal.
    Returns None when nothing fits, leaving the caller on the default so the row still
    reports a mesh and still reads incompatible, which it is.
    """
    from shared_config.community_model_config import devices_for_hardware

    profiles = detail.get("profiles") or []

    def fits(profile):
        return _community_fit(
            devices_for_hardware(profile.get("hardware")),
            profile.get("chips_required"),
            current_board,
            board_slots,
            detail.get("kind"),
        ) is not False

    default_name = detail.get("default_profile")
    default = next((p for p in profiles if p.get("name") == default_name), None)
    if default is not None and fits(default):
        return default_name
    runnable = [p for p in profiles if fits(p)]
    if not runnable:
        return None
    return max(runnable, key=lambda p: p.get("chips_required") or 1).get("name")


def _unreadable_community_entry(row, current_board, board_slots):
    """A catalog row whose manifest could not be read — listed, but nothing asserted.

    Only reachable when the Hub refuses the manifest (gated, unpublished, offline).
    The row still names the boards the bundle was verified on, which is enough to
    rule out a mesh larger than this one; anything finer needs the manifest, so the
    mesh falls back to the whole board. That is pessimistic in the device preview
    but never wrong about placement, and the deploy re-reads the manifest before it
    allocates anything. The mesh is offered as the row's one profile, so the deploy
    UI places it like any other profiled model.
    """
    from shared_config.community_model_config import (
        VERIFIED_COMMUNITY_STATUS,
        community_model_type,
        devices_for_hardware,
        no_page_reason,
    )

    repo_id = row["repo_id"]
    model_id = community_model_id(repo_id)
    chips = row.get("chips_required") or board_slots
    devices = devices_for_hardware(row.get("hardware"))
    is_compatible = _community_fit(
        devices, chips, current_board, board_slots, row.get("kind")
    )
    # With no manifest there is no Hub task, so a task-served engine reads as having
    # no page until the deploy re-reads the manifest.
    model_type = community_model_type(row.get("kind"), None)
    return {
        "id": model_id,
        "name": repo_id,
        "is_compatible": is_compatible,
        "compatible_boards": _community_boards(
            [devices_for_hardware(h) for h in row.get("validated_hardware") or []],
            row.get("kind"),
        ),
        "model_type": model_type.value,
        "display_model_type": "LLM" if model_type is ModelTypes.CHAT else "OTHER",
        "no_page_reason": no_page_reason(row.get("kind"), None),
        "current_board": current_board,
        "status": VERIFIED_COMMUNITY_STATUS,
        "chips_required": chips,
        "hf_model_id": None,
        "source": launchers.COMMUNITY,
        "author": row.get("author"),
        "profiles": [
            {
                "name": "default",
                "id": model_id,
                "chips_required": chips,
                "is_compatible": is_compatible,
            }
        ],
    }


def _community_boards(profile_devices, kind):
    """Boards any of a bundle's profiles runs on, by the same rule as _community_fit."""
    return [
        board
        for board in _BOARD_TO_DEVICE_CONFIGS
        if board != "unknown"
        and any(_community_fit(devices, None, board, None, kind) for devices in profile_devices)
    ]


def _community_fit(
    device_configurations, chips_required, current_board, board_slots, kind=None
):
    """Whether a bundle's mesh fits this board. None when it cannot be determined.

    One rule for both listing paths, so an installed bundle and a catalog row are
    judged the same way. Beyond the board-to-device map the catalog path uses, a mesh
    with more chips than the board has is ruled out outright: that holds whatever the
    bundle's hardware label maps to, and it is the case a label-only check misses
    (a p150x8 bundle offered on a four-slot board).
    """
    if not current_board or current_board == "unknown":
        return None
    if chips_required and board_slots and chips_required > board_slots:
        return False
    if not device_configurations:
        return None
    board_devices = set(_BOARD_TO_DEVICE_CONFIGS.get(current_board, []))
    if board_devices.intersection(device_configurations):
        return True
    # The same four-chip Blackhole mesh equivalence the catalog grants a vLLM model,
    # where a p150x4 and a p300x2 mesh are interchangeable. A tt-dit app is built for
    # its own mesh (FLUX.2 rejects a 1x4 line), so it gets no such fallback.
    if kind is not None and not vllm_mesh_fallback(kind):
        return False
    return bool(
        vllm_mesh_fallback_fits(
            SimpleNamespace(
                device_configurations=device_configurations, inference_engine="vllm"
            ),
            current_board,
        )
    )


class StatusView(APIView):
    """Thin shim over get_canonical_deployments() preserving the historical
    /docker-api/status/ response shape: dict keyed by container_id with Docker fields (name, status, health, image, port_bindings, networks, device_id, device_ids) plus a model_type echo for navbar routing.
    """

    def get(self, request, *args, **kwargs):
        try:
            canonical = get_canonical_deployments()
        except Exception as e:
            logger.warning(f"StatusView: get_canonical_deployments failed: {e}")
            return Response({}, status=status.HTTP_200_OK)

        data = {}
        for con_id, entry in canonical.items():
            # Drop internal-only fields and the Python model_impl object;
            # echo model_type at the top level for navbar routing.
            model_impl = entry.get("model_impl")
            model_type = None
            if model_impl is not None:
                mt = getattr(model_impl, "model_type", None)
                if mt is not None:
                    model_type = getattr(mt, "value", str(mt))
            data[con_id] = {
                "name": entry.get("name"),
                "status": entry.get("status"),
                "health": entry.get("health"),
                "create": entry.get("create"),
                "image_id": entry.get("image_id"),
                "image_name": entry.get("image_name"),
                "port_bindings": entry.get("port_bindings") or {},
                "networks": entry.get("networks") or {},
                "device_id": entry.get("device_id"),
                "device_ids": entry.get("device_ids"),
                "model_type": model_type,
            }
        return Response(data, status=status.HTTP_200_OK)


class DeploymentsView(APIView):
    """Canonical endpoint — the single source of truth. 
    Returns a dict keyed by Docker container_id (or a pending-<id> key for placeholder records during the CHAT-model job_id window). 
    Each entry includes Docker container fields, deployment_store fields, a serialized model_impl, plus is_pending and source markers so callers can distinguish fully-deployed models from in-flight starts and from discovered-but-unregistered containers.

    Other endpoints (/docker-api/status/, /models-api/deployed/, /docker-api/chip-status/) are now thin shims over this view. Their response shapes are preserved for backwards compatibility.
    """

    def get(self, request, *args, **kwargs):
        try:
            canonical = get_canonical_deployments()
        except Exception as e:
            logger.exception("DeploymentsView: get_canonical_deployments failed")
            return Response(
                {"error": "Failed to compute deployments", "message": str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        return Response(
            {con_id: serialize_canonical_entry_for_http(entry) for con_id, entry in canonical.items()},
            status=status.HTTP_200_OK,
        )


class ChipStatusView(APIView):
    """API endpoint for chip slot occupancy status"""

    def get(self, request, *args, **kwargs):
        """
        Get current chip slot status.

        Returns JSON with board type, total slots, and per-slot occupancy info.
        """
        try:
            # Prune deploy cache of containers that are no longer running
            # so dead containers don't block device slots.
            update_deploy_cache()

            from docker_control.chip_allocator import ChipSlotAllocator

            allocator = ChipSlotAllocator()
            status_info = allocator.get_chip_status()
            # Which chips share a card, so the UI can preview a card-wide reset.
            status_info["cards"] = _card_groups()

            return Response(status_info, status=status.HTTP_200_OK)

        except Exception as e:
            logger.error(f"Error getting chip status: {str(e)}")
            return Response(
                {
                    "error": "Failed to get chip status",
                    "message": str(e)
                },
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )


class DeployView(APIView):
    def post(self, request, *args, **kwargs):
        # Block new deployments while a board/device reset is in progress — deploying
        # mid-reset conflicts with the hardware re-init and model teardown.
        if SystemResourceService.is_reset_in_progress():
            return Response(
                {"error": "A board reset is in progress. Wait for it to finish before deploying a model."},
                status=status.HTTP_409_CONFLICT,
            )
        # Community bundles are served by tt-model-manager, not tt-inference-server.
        # Dispatched before validation because DeploymentSerializer resolves model_id
        # against the tt-inference-server catalog, which never contains a bundle.
        if is_community_model_id(request.data.get("model_id")):
            return deploy_community_model(request)
        serializer = DeploymentSerializer(data=request.data)
        if serializer.is_valid():
            from docker_control.chip_allocator import ChipSlotAllocator, AllocationError, MultiChipConflictError

            impl_id = request.data.get("model_id")
            weights_id = request.data.get("weights_id")
            use_image_override = request.data.get("use_image_override", True)
            force_full_board_requested = serializer.validated_data.get("force_full_board", False)
            host_weights_dir = serializer.validated_data.get("host_weights_dir") or None

            # Get manual override if in advanced mode (optional).
            # device_id may be a single integer or a comma-separated list (e.g. "0,1")
            # for multi-chip single-card deployments (--device-id 0,1).
            raw_device_id = request.data.get("device_id")
            if raw_device_id is not None:
                requested_device_ids = [
                    int(x.strip()) for x in str(raw_device_id).split(",") if str(x).strip() != ""
                ]
                if not requested_device_ids:
                    requested_device_ids = [0]
                manual_device_id = requested_device_ids[0]  # primary slot for allocation
            else:
                requested_device_ids = []
                manual_device_id = None

            impl = model_implmentations[impl_id]
            chips_required = infer_chips_required(impl.device_configurations)
            board_type = detect_board_type()
            if board_type in impl.excluded_boards:
                return Response(
                    {"status": "error", "message": f"{impl.model_name} is not supported on {board_type} boards."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if impl.requires_iommu_passthrough:
                refusal = iommu_passthrough_refusal(impl.model_name)
                if refusal:
                    return Response(
                        {"status": "error", "error_type": "iommu_translated", "message": refusal},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
            # Catalog models (e.g. FLUX on Blackhole/Wormhole meshes, or Qwen2.5-7B on
            # N150X4) can be inferred as single-chip yet deploy across a whole
            # multi-chip board because they have no single-chip spec for the board's
            # constituent chip. The inference server then claims the full mesh, so we
            # must reserve and record every slot — even when device_id=0 was sent.
            # Llama-3.1-8B on one P300 card (device_id 0,1 / 2,3) is the QB2
            # paired-chip path below (--device p300). The base model has no p150
            # spec, but that only makes an unpinned deploy whole-board, not this one.
            llama_card_pair = (
                board_type == "P300x2"
                and _is_llama31_8b_model(impl.model_name)
                and sorted(requested_device_ids) in ([0, 1], [2, 3])
            )
            mesh_whole_board = (
                impl.model_type != ModelTypes.TRAINING
                and chips_required == 1
                and not llama_card_pair
                and deploys_whole_board(impl, board_type)
            )
            mandatory_whole_board = chips_required >= 4 or mesh_whole_board
            should_force_full_board_llama = (
                impl.model_type == ModelTypes.CHAT
                and force_full_board_requested
                and board_type == "P300x2"
                and _is_llama31_8b_model(impl.model_name)
            )
            # Qwen3-Embedding-0.6B and bge-m3 have chip-tier overrides (see
            # shared_config.model_config.ModelImpl.runtime_model_spec_overrides) that
            # make chips_required=1 their default, but both also have a genuine,
            # already-working whole-board P300x2 mesh spec for 4x throughput. Opt-in
            # only -- the default stays single-chip.
            should_force_full_board_embedding = (
                impl.model_type != ModelTypes.CHAT
                and force_full_board_requested
                and board_type == "P300x2"
                and _has_chip_tier_overrides(impl.model_name)
            )
            # Training on P300x2 can also claim the whole board (all 4 chips) instead
            # of a single P300 card, mirroring the flexible Llama card-pair choice.
            should_force_full_board_training = (
                impl.model_type == ModelTypes.TRAINING
                and force_full_board_requested
                and board_type == "P300x2"
            )
            if force_full_board_requested and not (
                should_force_full_board_llama
                or should_force_full_board_embedding
                or should_force_full_board_training
            ):
                logger.info(
                    "Ignoring force_full_board for model=%s board=%s",
                    impl.model_name,
                    board_type,
                )

            # Pre-check Hugging Face access before consuming a chip slot.
            refusal = hugging_face_access_refusal(getattr(impl, "hf_model_id", None))
            if refusal:
                return Response(refusal[0], status=refusal[1])

            # On Wormhole mesh boards a single-chip-capable model deploys across the whole
            # board by default; only an explicit slot selection ("1 Device") pins it to a
            # single constituent chip. Per-chip-default boards (e.g. P300x2) are excluded.
            use_whole_board_deploy = (
                impl.model_type == ModelTypes.CHAT
                and not should_force_full_board_llama
                and chips_required == 1
                and not requested_device_ids
                and board_type in WHOLE_BOARD_DEFAULT_BOARDS
            )
            # Any deploy that claims the entire board (reserve all slots, no device_id).
            whole_board_deploy = (
                should_force_full_board_llama
                or should_force_full_board_embedding
                or should_force_full_board_training
                or use_whole_board_deploy
                or mesh_whole_board
            )

            refusal = deploy_in_flight_refusal(impl.model_name)
            if refusal:
                return Response(refusal[0], status=refusal[1])

            # Allocate a chip slot for all model types so device_id is always set correctly.
            try:
                allocator = ChipSlotAllocator()
                if mandatory_whole_board and requested_device_ids:
                    full_slots = list(range(allocator.total_slots))
                    valid_whole_board_requests = {
                        (0,),
                        tuple(full_slots),
                        tuple(range(min(4, allocator.total_slots))),
                    }
                    if tuple(requested_device_ids) not in valid_whole_board_requests:
                        raise AllocationError(
                            f"{impl.model_name} requires all {allocator.total_slots} chip slots "
                            f"and cannot be pinned to device_id={','.join(map(str, requested_device_ids))}."
                        )

                whole_board_deploy = whole_board_deploy or mandatory_whole_board
                # Card-pair training on P300x2 (device_id "0,1"/"2,3") and full-board
                # training (force_full_board) are both driven by the frontend, exactly
                # like the flexible Llama path — no server-side slot normalization needed.
                if whole_board_deploy:
                    # Whole-board deploy (forced QB2 Llama, training, embedding models,
                    # a single-chip model on a Wormhole mesh board, or a mesh-only
                    # whole-board model like FLUX/70B) takes over the entire board —
                    # reserve all slots via multi-chip allocation so conflicts carry details.
                    device_id = allocator.allocate_chip_slot(
                        impl.model_name,
                        manual_override=0 if manual_device_id == 0 else None,
                        chips_required=allocator.total_slots,
                    )
                    device_ids = list(range(allocator.total_slots))
                else:
                    device_id = allocator.allocate_chip_slot(
                        impl.model_name,
                        manual_override=manual_device_id,
                        # The card pair is validated slot by slot below.
                        chips_required=1 if llama_card_pair else None,
                    )
                    # If multiple device IDs were requested, validate every slot and pass
                    # them all to the inference server call; otherwise use the allocated slot.
                    if requested_device_ids and len(requested_device_ids) > 1:
                        if chips_required != 1:
                            return Response(
                                {
                                    "status": "error",
                                    "error_type": "allocation_failed",
                                    "message": (
                                        f"{impl.model_name} does not support explicit multi-slot "
                                        "single-card device_id selection."
                                    ),
                                },
                                status=status.HTTP_409_CONFLICT,
                            )
                        normalized_requested_device_ids = []
                        for requested_slot in requested_device_ids:
                            if requested_slot in normalized_requested_device_ids:
                                continue
                            validation = allocator._validate_manual_allocation(
                                requested_slot, 1, impl.model_name
                            )
                            if not validation["valid"]:
                                return Response(
                                    {
                                        "status": "error",
                                        "error_type": "allocation_failed",
                                        "message": validation["message"],
                                    },
                                    status=status.HTTP_409_CONFLICT,
                                )
                            normalized_requested_device_ids.append(requested_slot)
                        device_ids = normalized_requested_device_ids
                    else:
                        device_ids = [device_id]
                device_ids_str = ",".join(str(d) for d in device_ids)
                # Full set of chip slots this model actually occupies, even though only the primary slot is passed to the inference server via device_ids_str
                if whole_board_deploy:
                    # Whole-board deploy takes over every slot on the board.
                    occupied_device_ids = list(range(allocator.total_slots))
                elif chips_required > 1:
                    # Multi-chip models occupy `chips_required` contiguous slots starting at the allocated base slot (device_id).
                    occupied_device_ids = list(
                        range(device_id, device_id + chips_required)
                    )
                else:
                    # Single-chip (including explicit multi-slot requests) — the exact allocated/requested slot list is already correct
                    occupied_device_ids = device_ids
                logger.info(
                    f"Allocated device_id={device_id} (request={device_ids_str}, "
                    f"occupies={occupied_device_ids}) for {impl.model_name}"
                )

            except MultiChipConflictError as e:
                logger.warning(f"Multi-chip conflict for {impl.model_name}: {str(e)}")
                return Response({
                    "status": "error",
                    "error_type": "multi_chip_conflict",
                    "message": str(e),
                    "conflicts": e.conflicts  # List of conflicting deployments
                }, status=status.HTTP_409_CONFLICT)

            except AllocationError as e:
                logger.warning(f"Allocation failed for {impl.model_name}: {str(e)}")
                return Response({
                    "status": "error",
                    "error_type": "allocation_failed",
                    "message": str(e)
                }, status=status.HTTP_409_CONFLICT)

            service_port, refusal = claim_service_port(impl.model_name)
            if refusal:
                return Response(refusal[0], status=refusal[1])

            # Chat models are deployed via the TT Inference Server (FastAPI) run endpoint.
            # We call it directly here so we can return job_id immediately for progress polling,
            # without requiring docker_utils.py to handle async "job started" responses.
            if impl.model_type == ModelTypes.CHAT:
                if should_force_full_board_llama:
                    device = "p300x2"
                    inference_device_id = None
                else:
                    if chips_required > 1 or use_whole_board_deploy or mesh_whole_board:
                        # Genuinely multi-chip model, a single-chip model deploying across
                        # a whole Wormhole mesh board, or a chat model with no constituent
                        # single-chip spec on this board — use the board-level device.
                        device = map_board_type_to_device_name(board_type)
                    else:
                        # User pinned a slot, or a per-chip-default board (e.g. P300x2) —
                        # use the single constituent chip device.
                        device = _BOARD_TO_SINGLE_CHIP_DEVICE.get(board_type, "cpu")
                    # Chat deploys resolve the device here instead of via
                    # infer_inference_server_device, so apply the vLLM mesh fallback
                    # too or a p300x2-only chat model sends --device p150x4 and 404s
                    # on spec lookup. Mesh names only: never promotes a pinned chip,
                    # and media models are not rewritten.
                    device = equivalent_mesh_device(impl, device)
                    # QB2 paired-chip path: Llama-3.1-8B on either P300 card pair
                    # (device-id 0,1 or 2,3) should run with --tt-device p300 (not p150).
                    if (
                        board_type == "P300x2"
                        and _is_llama31_8b_model(impl.model_name)
                        and sorted(device_ids) in ([0, 1], [2, 3])
                    ):
                        device = "p300"
                    # When using a multi-chip whole-board device (e.g. t3k, p300x2,
                    # p150x4), the inference server selects the physical chips itself —
                    # omit device_id. Single-board devices (n300/n150/p150) and slot-pinned
                    # constituent chips keep device_id so each model lands on its slot(s).
                    whole_board_device = map_board_type_to_device_name(board_type)
                    single_chip_device = _BOARD_TO_SINGLE_CHIP_DEVICE.get(board_type, "cpu")
                    is_multi_chip_board = whole_board_device != single_chip_device
                    # A vLLM fallback name still claims every chip, so it omits
                    # device_id exactly as the board's own name would.
                    if claims_whole_board(device, whole_board_device) and is_multi_chip_board:
                        inference_device_id = None
                    else:
                        inference_device_id = ",".join(str(d) for d in occupied_device_ids)
                # Sent two ways on purpose: override_tt_config is the documented
                # field, but run.py only mounts the resolved runtime spec in dev mode
                # / --custom-weights, so on an ordinary deploy the container re-reads
                # the stale spec baked into its image and drops it. The same value on
                # the container's own vllm command line wins over the spec default.
                override_tt_config = None
                overrides = {}
                trace_region_size = trace_region_override(impl.model_name, device)
                if trace_region_size:
                    tt_config = {"trace_region_size": trace_region_size}
                    override_tt_config = json.dumps(tt_config)
                    overrides["override_tt_config"] = tt_config
                # Enable vLLM tool calling for chat-completions models so coding
                # agents (Claude Code, Cursor) that send tool_choice:"auto" work.
                # Only for /v1/chat/completions models the catalog gives a parser —
                # base (/v1/completions) models and the rest are left untouched.
                vllm_override_args = None
                tool_calling_supported = False
                if impl.service_route == "/v1/chat/completions":
                    if impl.tool_call_parser:
                        overrides["enable-auto-tool-choice"] = True
                        overrides["tool-call-parser"] = impl.tool_call_parser
                        tool_calling_supported = True
                    # Reasoning models: split thinking into reasoning_content.
                    if impl.reasoning_parser:
                        overrides["reasoning-parser"] = impl.reasoning_parser
                    overrides.update(_local_weights_overrides(impl))
                if overrides:
                    vllm_override_args = json.dumps(overrides)
                override_docker_image = _resolve_override_docker_image(impl)
                artifact_ref = _resolve_artifact_ref(impl, device, board_type)
                chat_deploy_kwargs = dict(
                    model_name=impl.model_name,
                    device=device,
                    device_id=inference_device_id,
                    service_port=service_port,
                    timeout_seconds=30,
                    skip_system_sw_validation=True,
                    vllm_override_args=vllm_override_args,
                    override_tt_config=override_tt_config,
                    override_docker_image=override_docker_image,
                    host_weights_dir=host_weights_dir,
                    dev_mode=impl.requires_dev_catalog,
                    artifact_ref=artifact_ref,
                    # First-load weight remaps on experimental blackhole builds can
                    # exceed the default 5s metal op timeout and abort a healthy deploy.
                    disable_metal_timeout=bool(
                        impl.requires_dev_catalog or artifact_ref
                    ),
                )

                # If the image isn't cached yet, pull it here first so the UI can show real byte-level progress, then trigger the deployment
                # Resolve the real ref from inference-api so the pre-pull produces a genuine cache hit.
                deploy_image = override_docker_image or resolve_deploy_image(impl.model_name, device) or impl.image_version
                if deploy_image != impl.image_version:
                    logger.info(
                        f"Pre-pull image for {impl.model_name}: resolved {deploy_image} "
                        f"(catalog had {impl.image_version})"
                    )
                image_name, image_tag = _split_image_version(deploy_image)
                need_pull = False
                if image_name:
                    try:
                        need_pull = not get_docker_client().image_exists(image_name, image_tag)
                    except Exception as e:
                        # Deliberately fall through to an inline deploy: image_pull's
                        # design rule is that this feature never blocks a deploy. The
                        # inference server pulls the image itself as it always has —
                        # the only loss is the byte-level progress bar.
                        logger.warning(
                            f"image_exists check failed for {deploy_image}: {e}; "
                            "deploying without a pre-pull (no image-pull progress bar)"
                        )
                        need_pull = False

                if need_pull:
                    pull_id = f"imgpull_{uuid4().hex}"
                    # Create temporary ModelDeployment record now (placeholder container_id = pull_id) so the chip slot reads IN USE during the pull.
                    try:
                        from docker_control.models import ModelDeployment
                        ModelDeployment.objects.create(
                            container_id=pull_id,
                            container_name=impl.model_name,
                            model_name=impl.model_name,
                            model_id=impl.model_id,
                            device=device,
                            device_id=device_id,
                            device_ids=occupied_device_ids,
                            status="starting",
                            port=service_port,
                            tool_calling_enabled=tool_calling_supported,
                            host_weights_dir=host_weights_dir,
                        )
                    except Exception as e:
                        logger.warning(f"Could not create placeholder ModelDeployment for {pull_id}: {e}")

                    def _refresh_placeholder(_pull_id=pull_id):
                        # Keep the placeholder record's grace window fresh during the pull so get_canonical_deployments doesn't reconcile it to 'stopped' and free its chip slot.
                        from datetime import datetime, timezone
                        from docker_control.models import ModelDeployment
                        dep = ModelDeployment.objects.filter(container_id=_pull_id).first()
                        if dep and dep.status == "starting":
                            dep.deployed_at = datetime.now(timezone.utc)
                            dep.save()

                    def deploy_fn(_pull_id=pull_id, _kwargs=chat_deploy_kwargs):
                        from datetime import datetime, timezone
                        from docker_control.models import ModelDeployment
                        from docker_control.deployment_sync import start_deployment_sync
                        result = start_chat_deployment(**_kwargs)
                        if result.status != "success" or not result.job_id:
                            # Free the chip slot: mark the placeholder stopped.
                            try:
                                dep = ModelDeployment.objects.filter(container_id=_pull_id).first()
                                if dep:
                                    dep.status = "stopped"
                                    dep.save()
                                    notify_model_failed(dep, result.message)
                            except Exception:
                                pass
                            return None, (result.message or "TT Inference Server did not return a job_id")
                        # Repoint the placeholder record at the real inference job_id so the record is equivalent to a fresh non-pre-pull deploy from here on.
                        try:
                            dep = ModelDeployment.objects.filter(container_id=_pull_id).first()
                            if dep:
                                dep.container_id = result.job_id
                                dep.status = "starting"
                                dep.deployed_at = datetime.now(timezone.utc)
                                dep.save()
                        except Exception as e:
                            logger.warning(f"Could not repoint ModelDeployment {_pull_id} -> {result.job_id}: {e}")
                        try:
                            start_deployment_sync(result.job_id)
                        except Exception as e:
                            logger.warning(f"Could not start deployment sync for job {result.job_id}: {e}")
                        return result.job_id, None

                    start_prepull_and_deploy(
                        pull_id=pull_id,
                        image_name=image_name,
                        image_tag=image_tag,
                        image_ref=deploy_image,
                        deploy_fn=deploy_fn,
                        heartbeat_fn=_refresh_placeholder,
                    )
                    return Response(
                        {
                            "status": "success",
                            "job_id": pull_id,
                            "message": "Pulling Docker Image…",
                            "allocated_device_id": device_id,
                        },
                        status=status.HTTP_201_CREATED,
                    )

                # Image already cached - deploy inline (fast path).
                result = start_chat_deployment(**chat_deploy_kwargs)
                if result.status != "success":
                    return Response(
                        {"status": "error", "message": result.message},
                        status=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    )
                if not result.job_id:
                    logger.error(
                        f"start_chat_deployment returned status='success' but job_id is None/empty. "
                        f"api_response={result.api_response!r}"
                    )
                    return Response(
                        {
                            "status": "error",
                            "message": "Deployment started but no job_id was returned from TT Inference Server",
                        },
                        status=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    )
                # Create a ModelDeployment record immediately so the chip slot
                # shows IN USE and the allocator tracks this deployment.
                # Use job_id as a placeholder container_id until the real Docker
                # container_id is known (updated in DeploymentProgressView on completion).
                try:
                    from docker_control.models import ModelDeployment
                    ModelDeployment.objects.create(
                        container_id=result.job_id,
                        container_name=impl.model_name,
                        model_name=impl.model_name,
                        model_id=impl.model_id,
                        device=device,
                        device_id=device_id,
                        device_ids=occupied_device_ids,
                        status="starting",
                        port=service_port,
                        tool_calling_enabled=tool_calling_supported,
                        host_weights_dir=host_weights_dir,
                    )
                except Exception as e:
                    logger.warning(f"Could not create ModelDeployment for chat job {result.job_id}: {e}")
                # Spawn a background thread to poll FastAPI and transition the
                # 'starting' record to 'running' (or 'stopped' on failure).
                # This makes the lifecycle backend-owned so frontends that do
                # not poll DeploymentProgressView (e.g. Voice Agent) still get
                # correct records.
                try:
                    from docker_control.deployment_sync import start_deployment_sync
                    start_deployment_sync(result.job_id)
                except Exception as e:
                    logger.warning(f"Could not start deployment sync for job {result.job_id}: {e}")
                response = {
                    "status": "success",
                    "job_id": result.job_id,
                    "message": result.message or "Deployment started",
                    "api_response": result.api_response or {},
                    "allocated_device_id": device_id,
                    "service_port": service_port,
                }
                return Response(response, status=status.HTTP_201_CREATED)
            else:
                # Continue with deployment using allocated device_id(s) and optional host_port
                host_port = serializer.validated_data.get("host_port")

                # Pre-pull the media image first so the UI shows real progress.
                media_device = infer_inference_server_device(impl, device_ids=device_ids_str)
                # resolve-image declares `impl: Optional[str]` and matches on
                # impl_name. See the matching guard in docker_utils.run_container.
                inference_impl = _impl_selector(getattr(impl, "inference_impl", None))
                # A pinned image wins over what the server would resolve: run_container
                # sends it as override_docker_image, so pre-pulling the spec's image
                # would show progress for layers the deploy never uses and then stall
                # while run.py pulls the pinned one untracked.
                deploy_image = (
                    _training_image_override(impl)
                    or media_image_override(impl.model_name, media_device)
                    or resolve_deploy_image(impl.model_name, media_device, impl=inference_impl)
                    or impl.image_version
                )
                image_name, image_tag = _split_image_version(deploy_image)
                need_pull = False
                if image_name:
                    try:
                        need_pull = not get_docker_client().image_exists(image_name, image_tag)
                    except Exception as e:
                        # Deliberately fall through to an inline deploy: image_pull's
                        # design rule is that this feature never blocks a deploy. The
                        # inference server pulls the image itself as it always has —
                        # the only loss is the byte-level progress bar.
                        logger.warning(
                            f"image_exists check failed for {deploy_image}: {e}; "
                            "deploying without a pre-pull (no image-pull progress bar)"
                        )
                        need_pull = False

                if need_pull:
                    pull_id = f"imgpull_{uuid4().hex}"
                    # Reserve the slot for the duration of the pull, as the chat path
                    # does. Without a record the allocator reports these devices free
                    # for the whole pull (minutes) even though they are spoken for, and
                    # the deployment tray has nothing to show because nothing is
                    # is_pending -- the model's own card shows pull progress from the
                    # in-memory pull store, so the deploy looks invisible everywhere else.
                    from docker_control.models import ModelDeployment
                    try:
                        ModelDeployment.objects.create(
                            container_id=pull_id,
                            container_name=impl.deployment_container_name,
                            model_id=impl.model_id,
                            model_name=impl.model_name,
                            device=media_device,
                            device_id=device_id,
                            device_ids=occupied_device_ids,
                            status="starting",
                            port=service_port,
                            host_weights_dir=host_weights_dir,
                        )
                    except Exception as e:
                        logger.warning(f"Could not create placeholder ModelDeployment for {pull_id}: {e}")

                    def _refresh_media_placeholder(_pull_id=pull_id):
                        # A media image pull outlasts the canonical "starting" grace
                        # window, so keep the placeholder fresh or it gets reconciled
                        # away mid-pull and frees the slot.
                        from datetime import datetime, timezone
                        dep = ModelDeployment.objects.filter(container_id=_pull_id).first()
                        if dep and dep.status == "starting":
                            dep.deployed_at = datetime.now(timezone.utc)
                            dep.save()

                    def _retire_media_placeholder(_pull_id=pull_id):
                        try:
                            dep = ModelDeployment.objects.filter(container_id=_pull_id).first()
                            if dep and dep.status == "starting":
                                dep.status = "stopped"
                                dep.save()
                        except Exception as e:
                            logger.warning(f"Could not retire placeholder {_pull_id}: {e}")

                    def deploy_fn(_pull_id=pull_id, _host_port=host_port):
                        resp = run_container(impl, weights_id, device_id=device_ids_str, host_port=_host_port, use_image_override=use_image_override, force_full_board=should_force_full_board_embedding, host_weights_dir=host_weights_dir)
                        job_id = resp.get("job_id") or resp.get("container_id") or resp.get("container_name")
                        if resp.get("status") == "error" or not job_id:
                            # Free the slot: the deploy never started.
                            _retire_media_placeholder(_pull_id)
                            return None, resp.get("message", "Deployment failed")
                        # run_container has just created the real record keyed by the
                        # inference job id. Retire the placeholder after it exists, so
                        # the slot is continuously held and never counted twice.
                        _retire_media_placeholder(_pull_id)
                        try:
                            SystemResourceService.force_refresh_tt_smi_cache()
                        except Exception:
                            pass
                        return job_id, None

                    # Only Whisper/SpeechT5 (TTS, SPEECH_RECOGNITION) forcefully download their weights
                    # inside the media server container -- the pull is the whole deploy for
                    # those. Every other non-CHAT model on this path (embedding, image/
                    # video generation, ...) fetches its weights from HF after the pull,
                    # same as CHAT models.
                    expects_weights = impl.model_type not in (
                        ModelTypes.TTS,
                        ModelTypes.SPEECH_RECOGNITION,
                    )
                    start_prepull_and_deploy(
                        pull_id=pull_id,
                        image_name=image_name,
                        image_tag=image_tag,
                        image_ref=deploy_image,
                        deploy_fn=deploy_fn,
                        heartbeat_fn=_refresh_media_placeholder,
                        expects_weights=expects_weights,
                    )
                    return Response(
                        {"status": "success", "job_id": pull_id, "message": "Pulling Docker Image…", "allocated_device_id": device_id},
                        status=status.HTTP_201_CREATED,
                    )

                # Image already cached → deploy inline (existing path, unchanged).
                response = run_container(impl, weights_id, device_id=device_ids_str, host_port=host_port, use_image_override=use_image_override, force_full_board=should_force_full_board_embedding, host_weights_dir=host_weights_dir)

                # Add allocated_device_id to response
                response["allocated_device_id"] = device_id

                # Ensure job_id is set for progress tracking
                # Use job_id from API response, or fallback to container_id or container_name
                if not response.get("job_id"):
                    response["job_id"] = response.get("container_id") or response.get("container_name")

                # Check if deployment failed
                if response.get("status") == "error":
                    logger.error(f"Deployment failed: {response.get('message', 'Unknown error')}")
                    return Response(
                        response,
                        status=status.HTTP_500_INTERNAL_SERVER_ERROR
                    )

                # Refresh tt-smi cache after successful deployment
                if response.get("status") == "success":
                    try:
                        SystemResourceService.force_refresh_tt_smi_cache()
                    except Exception as e:
                        logger.warning(f"Failed to refresh tt-smi cache after deployment: {e}")

                return Response(response, status=status.HTTP_201_CREATED)
        else:
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


def _find_workflow_log_for_deployment(deployment) -> str | None:
    """Derive the docker-server workflow log path for a deployment.

    Log files are named: {prefix}_{YYYY-MM-DD}_{HH-MM-SS}_{model_name}_{device}_server.log
    where prefix is typically 'vllm' or 'media' depending on the model type.
    The timestamp in the filename matches deployment.deployed_at in UTC.

    Tries two candidate base directories to handle both Docker-mounted and
    local-run scenarios.  Returns the first path that exists on disk.

    Falls back progressively:
    1. Exact timestamp match (both known prefixes)
    2. Fuzzy timestamp match (model+device, within 300s window)
    3. Most-recent file matching model+device pattern (no timestamp constraint)
    """
    if not deployment.deployed_at:
        return None

    from datetime import datetime, timezone

    dt = deployment.deployed_at  # stored as UTC-aware datetime
    ts = dt.strftime("%Y-%m-%d_%H-%M-%S")
    model = deployment.model_name or ""
    device = deployment.device or ""

    tt_studio_root = backend_config.host_tt_studio_root
    candidate_dirs = [
        Path(tt_studio_root) / ".artifacts" / "tt-inference-server" / "workflow_logs" / "docker_server",
        Path(tt_studio_root) / "tt-inference-server" / "workflow_logs" / "docker_server",
    ]
    # Per-model artifact refs (e.g. Qwen3.5-9B) write under .artifacts/refs/<ref>/...
    refs_root = Path(tt_studio_root) / ".artifacts" / "refs"
    if refs_root.is_dir():
        for ref_dir in sorted(refs_root.iterdir()):
            ref_logs = ref_dir / "workflow_logs" / "docker_server"
            if ref_logs.is_dir():
                candidate_dirs.append(ref_logs)

    # Pass 1: exact timestamp match — try common prefixes (vllm, media, and bare model name)
    for prefix in ("vllm", "media", model.lower()):
        filename = f"{prefix}_{ts}_{model}_{device}_server.log"
        for base in candidate_dirs:
            candidate = base / filename
            if candidate.exists():
                logger.debug(f"Found exact log match for deployment {deployment.id}: {candidate}")
                return str(candidate)

    # Pass 2: fuzzy timestamp match — scan all *_server.log files for model+device,
    # accept the closest one within a 300-second window (increased from 60s to handle
    # slow deployments where the log file is created well after deployed_at is recorded).
    for base in candidate_dirs:
        if not base.is_dir():
            continue
        best = None
        best_delta = None
        for f in base.iterdir():
            if not f.name.endswith("_server.log"):
                continue
            if model not in f.name or device not in f.name:
                continue
            try:
                parts = f.name.split("_")
                # filename: prefix_YYYY-MM-DD_HH-MM-SS_...
                file_ts_str = f"{parts[1]}_{parts[2]}"
                file_dt = datetime.strptime(file_ts_str, "%Y-%m-%d_%H-%M-%S").replace(tzinfo=timezone.utc)
                delta = abs((file_dt - dt).total_seconds())
                if delta <= 300 and (best_delta is None or delta < best_delta):
                    best = f
                    best_delta = delta
            except (IndexError, ValueError):
                continue
        if best:
            logger.debug(
                f"Found fuzzy log match for deployment {deployment.id} "
                f"(delta={best_delta:.0f}s): {best}"
            )
            return str(best)

    # Pass 3: last-resort — return the most-recently modified file that contains both
    # model name and device in its filename, regardless of timestamp.
    for base in candidate_dirs:
        if not base.is_dir():
            continue
        matches = [
            f for f in base.iterdir()
            if f.name.endswith("_server.log") and model in f.name and device in f.name
        ]
        if matches:
            best = max(matches, key=lambda p: p.stat().st_mtime)
            logger.warning(
                f"Using last-resort log match for deployment {deployment.id} "
                f"(no timestamp match found): {best}"
            )
            return str(best)

    logger.warning(
        f"No workflow log found for deployment {deployment.id} "
        f"(model={model!r}, device={device!r}, deployed_at={dt.isoformat()!r})"
    )
    return None


def _sync_chat_deployment_record(job_id: str, progress_data: dict) -> None:
    """Keep the ModelDeployment placeholder record in sync with FastAPI progress.

    On completion: swap the job_id placeholder container_id for the real Docker
    container_id and mark status 'running', then refresh the deploy cache so the
    "Device" column and chip slot visualization reflect the running container.

    On terminal failure: mark the placeholder record as stopped so the chip slot
    is freed immediately.
    """
    job_status = progress_data.get("status")
    try:
        from docker_control.models import ModelDeployment
        dep = ModelDeployment.objects.filter(container_id=job_id).first()
        if dep is None:
            return

        if job_status == "completed":
            real_container_id = progress_data.get("container_id")
            real_container_name = progress_data.get("container_name")
            # User stopped/deleted this deployment mid-startup: don't resurrect it.
            # Remove the container FastAPI just created and keep the record stopped.
            if getattr(dep, "stopped_by_user", False):
                from docker_control.deployment_sync import stop_cancelled_job_server
                if real_container_id and not stop_cancelled_job_server(dep, real_container_id):
                    # Still running: show it as deployed, where it can be stopped.
                    logger.warning(
                        f"Job {job_id} completed after it was user-stopped and its server "
                        f"could not be stopped; keeping it as running"
                    )
                    dep.stopped_by_user = False
                else:
                    dep.status = "stopped"
                    dep.save()
                    logger.info(f"Job {job_id} completed but was user-stopped; cleaned up")
                    return
            if real_container_id:
                from docker_control.deployment_sync import _warn_if_resurrecting_reaped
                _warn_if_resurrecting_reaped(dep, job_id)
                dep.container_id = real_container_id
                if real_container_name:
                    dep.container_name = real_container_name
                dep.status = "running"
                dep.stopped_at = None
                docker_log_path = progress_data.get("docker_log_file_path")
                if docker_log_path:
                    dep.workflow_log_path = docker_log_path
                dep.save()
                logger.info(
                    f"Updated ModelDeployment for {dep.model_name}: "
                    f"container_id={real_container_id}, status=running, "
                    f"workflow_log_path={dep.workflow_log_path}"
                )
                try:
                    update_deploy_cache()
                except Exception as e:
                    logger.warning(f"Could not refresh deploy cache after chat deployment: {e}")

        elif job_status in ("error", "failed", "cancelled", "timeout"):
            dep.status = "stopped"
            dep.save()
            if job_status != "cancelled":
                notify_model_failed(dep, progress_data.get("message"))
            logger.info(
                f"Marked ModelDeployment for {dep.model_name} as stopped (job status: {job_status})"
            )
    except Exception as e:
        logger.warning(f"_sync_chat_deployment_record failed for job {job_id}: {e}")


class CancelDeploymentView(APIView):
    """Cancel an in-flight deployment during image pull or weight download.

    Tells any pre-pull worker to bail before starting the container, asks
    inference-api to kill the in-flight download, and frees the reserved chip slot
    by marking the placeholder deployment record stopped. Partial weight files are
    left on disk so a later deploy resumes them.
    """

    def post(self, request, job_id: str):
        from docker_control.models import ModelDeployment

        # job_id may be a pre-pull id or the real inference job id; target both.
        targets = {job_id}
        pull_job = get_pull_job(job_id)
        if pull_job is not None:
            request_pull_cancel(job_id)
            real = pull_job.get("real_job_id")
            if real:
                targets.add(real)

        not_stopped = []
        for target in targets:
            # The pre-pull id isn't an inference job — request_pull_cancel() above
            # handles it; only forward the real inference job id to inference-api.
            if pull_job is not None and target == job_id:
                continue
            # A community deploy's server can take minutes to stop (its engine closes
            # the mesh), and until it has, it holds its chips. So a cancel of one is
            # waited on, and one that fails does not mark the deploy stopped: that would
            # report the chips free, and nothing deployed, with the engine still running.
            community = _community_deployment_for(target)
            if community:
                # The intent is recorded first, as a stop does: the deploy can finish while
                # its server is being stopped, and deployment_sync must then see a deploy
                # the user cancelled, not adopt the dying server as a running one.
                was_stopped_by_user = community.stopped_by_user
                community.stopped_by_user = True
                community.save()
                outcome = cancel_community_deployment(target)
                if outcome.get("status") == "error":
                    current = ModelDeployment.objects.filter(id=community.id).first()
                    if current:
                        current.stopped_by_user = was_stopped_by_user
                        current.save()
                    not_stopped.append(
                        f"Could not cancel {community.model_name}: {outcome.get('message')}. "
                        "It may still be running; cancel it again, or stop it once it is listed."
                    )
                continue
            try:
                requests.post(_build_fastapi_url(f"run/cancel/{target}"), timeout=5)
            except Exception as e:
                logger.warning(f"cancel: inference-api cancel failed for {target}: {e}")

        if not_stopped:
            return Response(
                {"status": "error", "job_id": job_id, "message": " ".join(not_stopped)},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        stopped = 0
        for target in targets:
            try:
                dep = ModelDeployment.objects.filter(container_id=target).first()
                if dep and dep.status not in ("stopped", "dead"):
                    dep.status = "stopped"
                    dep.stopped_by_user = True
                    dep.save()
                    stopped += 1
            except Exception as e:
                logger.warning(f"cancel: could not mark deployment {target} stopped: {e}")

        return Response({"status": "cancelled", "job_id": job_id, "stopped_records": stopped})


class DeploymentProgressView(APIView):
    @staticmethod
    def _reconcile_orphaned_pull(pull_id):
        """Decide the true outcome of a pull whose progress record is gone.

        Returns a terminal progress Response either way, but never a bare status:
        the client can only explain itself to the user if we send a message.
        """
        from docker_control.models import ModelDeployment

        # The chat deploy path parks a placeholder record under the pull_id. If the
        # deploy went on to succeed, that record was updated with the real container
        # and the pull genuinely completed.
        try:
            placeholder = ModelDeployment.objects.filter(container_id=pull_id).first()
        except Exception as e:
            logger.warning(f"orphaned pull {pull_id}: could not read deployment record: {e}")
            placeholder = None

        if placeholder is not None:
            record_status = getattr(placeholder, "status", None)
            if record_status in ("running", "healthy", "ready"):
                logger.info(f"orphaned pull {pull_id} reconciled to a running deployment")
                return Response(
                    {
                        "status": "completed",
                        "stage": "complete",
                        "progress": 100,
                        "message": "Deployment completed successfully",
                    },
                    status=status.HTTP_200_OK,
                )
            # Still parked at "starting" with nobody driving it: the pull may have died.
            # However, a missing pull record can also be transient (e.g. persistent-store
            # hiccup or degraded per-process fallback). Only free the reserved slot once
            # the placeholder is clearly stale.
            try:
                import time
                from docker_control import image_pull_store as pull_store

                deployed_at = getattr(placeholder, "deployed_at", None)
                started_ts = deployed_at.timestamp() if deployed_at else None
                if started_ts and (time.time() - started_ts) < pull_store.STALL_AFTER_SECONDS:
                    return Response(
                        {
                            "status": "not_found",
                            "stage": "pulling_image",
                            "progress": 0,
                            "message": (
                                "Pull progress is temporarily unavailable; continuing to track it."
                            ),
                        },
                        status=status.HTTP_200_OK,
                    )
            except Exception:
                # If we cannot determine staleness, err on the side of not killing the placeholder.
                return Response(
                    {
                        "status": "not_found",
                        "stage": "pulling_image",
                        "progress": 0,
                        "message": (
                            "Pull progress is temporarily unavailable; continuing to track it."
                        ),
                    },
                    status=status.HTTP_200_OK,
                )

            # Pull is old enough to be considered dead: release its reserved chip slot.
            try:
                placeholder.status = "stopped"
                placeholder.save()
                logger.info(f"orphaned pull {pull_id}: released placeholder chip slot")
            except Exception as e:
                logger.warning(f"orphaned pull {pull_id}: could not release placeholder: {e}")

        return Response(
            {
                "status": "error",
                "stage": "error",
                "progress": 0,
                "message": (
                    "Image pull was interrupted and its progress was lost "
                    "(the server most likely restarted while it ran). Retry the "
                    "deployment — already-downloaded layers are reused, so it will "
                    "pick up where it left off."
                ),
            },
            status=status.HTTP_200_OK,
        )

    def get(self, request, job_id, *args, **kwargs):
        """Track deployment progress - proxy FastAPI progress endpoints with fallback"""
        import time

        try:
            logger.info(f"Fetching deployment progress for job_id: {job_id}")

            # Image pre-pull phase: if this job_id is a tracked image pull, report
            # byte-level pull progress until the real deployment is dispatched, then
            # hand off to the FastAPI proxy below using the real inference job_id.
            pull_job = get_pull_job(job_id)
            if pull_job is not None:
                real_job_id = pull_job.get("real_job_id")
                if real_job_id:
                    # Pull finished and /run dispatched — track the real job from here on.
                    job_id = real_job_id
                elif pull_job.get("status") in ("error", "cancelled"):
                    is_cancelled = pull_job.get("status") == "cancelled"
                    return Response(
                        {
                            "status": "cancelled" if is_cancelled else "error",
                            "stage": "cancelled" if is_cancelled else "error",
                            "progress": 0,
                            "message": pull_job.get("message")
                            or ("Deployment cancelled by user" if is_cancelled else "Image pull failed"),
                        },
                        status=status.HTTP_200_OK,
                    )
                else:
                    downloaded = pull_job.get("downloaded_bytes") or 0
                    total = pull_job.get("total_bytes") or 0
                    pct = int(round(downloaded / total * 100)) if total > 0 else 0
                    pct = max(0, min(99, pct))  # reserve 100% for the actual deploy handoff
                    # Docker reveals layers incrementally, so `total` grows mid-pull and the
                    # raw ratio can dip. Clamp to the running peak so the % never regresses.
                    pct = clamp_progress_pct(job_id, pct)
                    if pull_job.get("status") == "success":
                        msg = "Image ready — starting container…"
                    else:
                        layers_total = pull_job.get("layers_total") or 0
                        layers_done = pull_job.get("layers_done") or 0
                        msg = "Pulling Docker Image..."
                        if layers_total:
                            msg += f" ({layers_done}/{layers_total} layers)"
                    return Response(
                        {
                            "status": "running",
                            "stage": "pulling_image",
                            "progress": pct,
                            "message": msg,
                            "downloaded_bytes": downloaded,
                            "total_bytes": total or None,
                            "speed_bps": pull_job.get("speed_bps"),
                            "eta_seconds": pull_job.get("eta_seconds"),
                            "weights_repo": pull_job.get("image_ref"),
                            # Lets the client size the progress bands: a model with no
                            # weights-download phase gives the pull the whole bar.
                            "expects_weights": pull_job.get("expects_weights", True),
                        },
                        status=status.HTTP_200_OK,
                    )

            # An imgpull_ id that isn't a tracked pull job (job_id is reassigned to
            # the real inference id on handoff above) is an orphan — its pull record
            # is gone, e.g. it aged out or the persistent store was unavailable. It
            # maps to no real container, so the container fallback below would
            # fabricate endless fake progress.
            #
            # Before calling it a failure, reconcile against reality: a pull that
            # completed and handed off just before its record vanished did in fact
            # succeed, and reporting that as "Deployment failed" is simply wrong.
            if job_id.startswith("imgpull_"):
                return self._reconcile_orphaned_pull(job_id)

            # Track deployment start time if not already tracked
            if job_id not in deployment_start_times:
                deployment_start_times[job_id] = time.time()

            elapsed_time = time.time() - deployment_start_times[job_id]

            # First, try to get progress from FastAPI inference server
            try:
                fastapi_url = _build_fastapi_url(f"run/progress/{job_id}")
                response = requests.get(fastapi_url, timeout=5)

                if response.status_code == 200:
                    progress_data = response.json()
                    logger.info(f"Got progress from FastAPI: {progress_data}")

                    # FastAPI reports job_id doesn't exist.
                    # For directly-deployed models (e.g. face-recognition), the job_id IS the
                    # container ID and FastAPI never tracked the job. Fall through to the
                    # container-based tracking below so those deployments can reach "completed".
                    if progress_data.get("status") == "not_found":
                        pass  # Fall through to container-based tracking

                    # Normalize 'stalled' status to 'running' with appropriate message
                    # 'stalled' typically means downloading weights, which can take hours
                    if progress_data.get("status") == "stalled":
                        # Check if we've exceeded the 5-hour timeout
                        if elapsed_time > DEPLOYMENT_TIMEOUT_SECONDS:
                            progress_data["status"] = "timeout"
                            progress_data["message"] = f"Deployment timeout after {int(elapsed_time/60)} minutes"
                            # Clean up start time tracking
                            if job_id in deployment_start_times:
                                del deployment_start_times[job_id]
                        else:
                            # Still within timeout - treat as running with descriptive message
                            progress_data["status"] = "running"
                            progress_data["message"] = "Downloading model weights... (this may take several hours for large models)"

                    # Check timeout for other running statuses
                    elif progress_data.get("status") in ["starting", "running"]:
                        if elapsed_time > DEPLOYMENT_TIMEOUT_SECONDS:
                            progress_data["status"] = "timeout"
                            progress_data["message"] = f"Deployment timeout after {int(elapsed_time/60)} minutes"
                            # Clean up start time tracking
                            if job_id in deployment_start_times:
                                del deployment_start_times[job_id]

                    # Clean up start time tracking on terminal statuses
                    elif progress_data.get("status") in ["completed", "error", "failed", "cancelled"]:
                        if job_id in deployment_start_times:
                            del deployment_start_times[job_id]

                    # Sync ModelDeployment record for chat models tracked by job_id
                    _sync_chat_deployment_record(job_id, progress_data)

                    # Add support for new status types
                    # Note: "not_found" is intentionally excluded here so direct-deploy models
                    # (e.g. face-recognition) fall through to container-based tracking below.
                    if progress_data.get("status") in ["starting", "running", "completed", "error", "failed", "timeout", "cancelled", "retrying"]:
                        return Response(progress_data, status=status.HTTP_200_OK)

                logger.info(f"FastAPI progress not available (status: {response.status_code}), falling back to container-based progress")

            except requests.exceptions.RequestException as e:
                logger.info(f"FastAPI not available ({str(e)}), falling back to container-based progress")
            
            # Fallback: existing container-based progress tracking
            # elapsed_time already calculated above
            
            # job_id is container_id or container_name
            # Try to get container by ID first, then by name
            container = None
            try:
                # Try to get container via docker-control-service
                docker_client = get_docker_client()
                container_data = docker_client.get_container(job_id)
                # The response status is the Docker container status (e.g. "running", "exited"),
                # or "error" if the container was not found. A valid container has an "id" field.
                if container_data.get("status") != "error" and container_data.get("id"):
                    # Create container-like object for compatibility
                    class ContainerWrapper:
                        def __init__(self, data):
                            self.id = data.get("id")
                            self.name = data.get("name")
                            self.status = data.get("status")
                            self.attrs = data.get("attrs", {})
                    container = ContainerWrapper(container_data)
            except Exception as e:
                logger.warning(f"Error getting container {job_id}: {str(e)}")

            # Container not found - deployment in early stages
            # Map to actual FastAPI log stages with realistic timing
            if not container:
                logger.info(f"Container {job_id} not found yet - deployment in progress (elapsed: {elapsed_time:.1f}s)")

                # Check for timeout
                if elapsed_time > DEPLOYMENT_TIMEOUT_SECONDS:
                    # Clean up start time tracking
                    if job_id in deployment_start_times:
                        del deployment_start_times[job_id]
                    return Response(
                        {
                            "status": "timeout",
                            "stage": "error",
                            "progress": 0,
                            "message": f"Deployment timeout after {int(elapsed_time/60)} minutes"
                        },
                        status=status.HTTP_200_OK
                    )

                # Based on model run logs - realistic timing for each stage
                if elapsed_time < 3:
                    progress = 5
                    stage = "initialization"
                    message = "Loading environment files..."  # model_run.log (13-14)
                elif elapsed_time < 8:
                    progress = 15
                    stage = "setup"
                    message = "Running workflow configuration..."  # model_run.log (19-27)
                elif elapsed_time < 15:
                    progress = 25
                    stage = "model_preparation"
                    message = "Checking model setup and weights..."  # model_run.log (83-91)
                elif elapsed_time < 25:
                    progress = 40
                    stage = "model_preparation"
                    message = "Downloading model weights (if needed)..."
                elif elapsed_time < 35:
                    progress = 55
                    stage = "container_setup"
                    message = "Preparing Docker configuration..."  # model_run.log (100-113)
                elif elapsed_time < 45:
                    progress = 70
                    stage = "container_setup"
                    message = "Starting Docker container..."
                else:
                    # If taking longer than expected, show downloading/waiting state
                    # For very long operations (hours), show a more informative message
                    progress = min(75, 70 + int((elapsed_time - 45) / 10 * 5))
                    stage = "model_preparation"
                    if elapsed_time > 300:  # After 5 minutes, assume downloading weights
                        message = "Downloading model weights... (this may take several hours for large models)"
                    else:
                        message = "Waiting for container to initialize..."

                return Response(
                    {
                        "status": "running",
                        "stage": stage,
                        "progress": progress,
                        "message": message
                    },
                    status=status.HTTP_200_OK
                )
            
            # Container found - check its status and network connectivity
            container_status = container.status
            container_attrs = container.attrs
            networks = container_attrs.get("NetworkSettings", {}).get("Networks", {})
            container_name = container.name
            
            # Determine progress based on container state
            progress = 0
            stage = "container_setup"
            message = "Container found..."
            status_value = "running"
            
            if container_status == "created":
                # Container created but not running yet
                progress = 80
                stage = "container_setup"
                message = "Container created, starting services..."
            elif container_status == "restarting":
                progress = 82
                stage = "container_setup"
                message = "Container restarting..."
            elif container_status == "running":
                # Container is running - check network and finalization status
                if "tt_studio_network" in networks:
                    # Detect direct-deploy: job_id IS the container's own Docker ID.
                    # This applies to models like face-recognition that bypass FastAPI and
                    # are launched synchronously via docker-control-service. Their container
                    # is fully up by the time the first progress poll arrives.
                    container_id_str = container.id or ""
                    is_direct_deploy_by_id = (
                        job_id == container_id_str
                        or container_id_str.startswith(job_id)
                        or (len(job_id) >= 12 and container_id_str.startswith(job_id[:12]))
                    )

                    # FastAPI-deployed LLM containers start with a random Docker name
                    # (e.g. "romantic_khorana") and get renamed to the model name as the
                    # final step. The name-based check detects that rename for those models.
                    is_fastapi_deploy_complete = (
                        any(part in container_name.lower() for part in ['llama', 'instruct', 'model'])
                        or '-' not in container_name
                    )

                    if is_direct_deploy_by_id or is_fastapi_deploy_complete:
                        progress = 100
                        stage = "complete"
                        message = "Deployment complete!"
                        status_value = "completed"
                        if job_id in deployment_start_times:
                            del deployment_start_times[job_id]
                    else:
                        # On network but not renamed yet (FastAPI LLM deploy in progress)
                        progress = 95
                        stage = "finalizing"
                        message = "Finalizing container setup..."
                else:
                    # Running but not on network yet
                    progress = 85
                    stage = "finalizing"
                    message = "Connecting container to network..."
            elif container_status == "paused":
                progress = 85
                stage = "container_setup"
                message = "Container paused, resuming..."
            elif container_status == "exited":
                # Check exit code
                exit_code = container_attrs.get("State", {}).get("ExitCode", 0)
                if exit_code == 0:
                    # Successful completion
                    progress = 100
                    stage = "complete"
                    message = "Deployment completed successfully!"
                    status_value = "completed"
                    # Clean up start time tracking
                    if job_id in deployment_start_times:
                        del deployment_start_times[job_id]
                else:
                    # Failed with error
                    status_value = "error"
                    stage = "error"
                    message = f"Container failed with exit code {exit_code}"
                    progress = 0
                    # Clean up start time tracking
                    if job_id in deployment_start_times:
                        del deployment_start_times[job_id]
            elif container_status == "dead":
                status_value = "error"
                stage = "error"
                message = "Container failed to start properly"
                progress = 0
                # Clean up start time tracking
                if job_id in deployment_start_times:
                    del deployment_start_times[job_id]
            
            progress_data = {
                "status": status_value,
                "stage": stage,
                "progress": progress,
                "message": message,
                "container_status": container_status,
                "container_name": container_name
            }
            
            logger.info(f"Progress data: {progress_data} (elapsed: {elapsed_time:.1f}s, networks: {list(networks.keys())})")
            return Response(progress_data, status=status.HTTP_200_OK)

        except Exception as e:
            # Container not found or error - use time-based progress for early stages
            elapsed_time = time.time() - deployment_start_times.get(job_id, time.time())
            if elapsed_time < 0:
                elapsed_time = 0
            
            # Map to actual log stages
            if elapsed_time < 3:
                progress = 5
                stage = "initialization"
                message = "Loading environment files..."
            elif elapsed_time < 8:
                progress = 15
                stage = "setup"
                message = "Running workflow configuration..."
            elif elapsed_time < 15:
                progress = 25
                stage = "model_preparation"
                message = "Checking model setup..."
            else:
                progress = min(55, 25 + int((elapsed_time - 15) / 20 * 30))
                stage = "container_setup"
                message = "Preparing Docker container..."
            
            logger.info(f"Container {job_id} not found - deployment in progress (elapsed: {elapsed_time:.1f}s)")
            return Response(
                {
                    "status": "running",
                    "stage": stage,
                    "progress": progress,
                    "message": message
                },
                status=status.HTTP_200_OK
            )
        except Exception as e:
            logger.error(f"Error fetching progress: {str(e)}")
            return Response(
                {"status": "error", "message": f"Docker API error: {str(e)}"}, 
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )
        except Exception as e:
            logger.error(f"Unexpected error in DeploymentProgressView: {str(e)}", exc_info=True)
            return Response(
                {"status": "error", "message": f"Internal server error: {str(e)}"}, 
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )


class DeploymentLogsView(APIView):
    def get(self, request, job_id, *args, **kwargs):
        """Get deployment logs from FastAPI inference server"""
        try:
            logger.info(f"Fetching deployment logs for job_id: {job_id}")

            # An imgpull_ id is ours, not the inference server's — asking FastAPI for
            # it always 404s, which surfaced in the UI as a dead "View logs" button.
            # Resolve it to the real job once the handoff has happened; until then,
            # report the pull's own state so the button shows something useful.
            if job_id.startswith("imgpull_"):
                pull_job = get_pull_job(job_id)
                if pull_job is None:
                    return Response(
                        {
                            "job_id": job_id,
                            "logs": [
                                {
                                    "level": "ERROR",
                                    "message": (
                                        "Image pull was interrupted and its record is "
                                        "gone. Retry the deployment — already-downloaded "
                                        "layers are reused."
                                    ),
                                }
                            ],
                            "total_messages": 1,
                        },
                        status=status.HTTP_200_OK,
                    )
                real_job_id = pull_job.get("real_job_id")
                if real_job_id:
                    job_id = real_job_id
                else:
                    downloaded = pull_job.get("downloaded_bytes") or 0
                    total = pull_job.get("total_bytes") or 0
                    lines = [
                        {
                            "level": "ERROR" if pull_job.get("status") == "error" else "INFO",
                            "message": pull_job.get("message") or "Pulling image…",
                        },
                        {
                            "level": "INFO",
                            "message": (
                                f"Image: {pull_job.get('image_ref')} — "
                                f"{downloaded / 1e9:.2f} GB of "
                                f"{(total / 1e9) if total else 0:.2f} GB, "
                                f"{pull_job.get('layers_done') or 0}/"
                                f"{pull_job.get('layers_total') or 0} layers"
                            ),
                        },
                    ]
                    if pull_job.get("error"):
                        lines.append({"level": "ERROR", "message": str(pull_job["error"])})
                    return Response(
                        {"job_id": job_id, "logs": lines, "total_messages": len(lines)},
                        status=status.HTTP_200_OK,
                    )

            # Try to get logs from FastAPI inference server
            try:
                fastapi_url = _build_fastapi_url(f"run/logs/{job_id}")
                response = requests.get(fastapi_url, timeout=5)
                
                if response.status_code == 200:
                    logs_data = response.json()
                    logger.info(f"Got logs from FastAPI: {logs_data.get('total_messages', 0)} messages")
                    return Response(logs_data, status=status.HTTP_200_OK)
                
                logger.warning(f"FastAPI logs not available (status: {response.status_code})")
                return Response(
                    {"job_id": job_id, "logs": [], "total_messages": 0, "error": "Logs not available"},
                    status=status.HTTP_404_NOT_FOUND
                )
                
            except requests.exceptions.RequestException as e:
                logger.error(f"Error fetching logs from FastAPI: {str(e)}")
                return Response(
                    {"job_id": job_id, "logs": [], "total_messages": 0, "error": f"Failed to fetch logs: {str(e)}"},
                    status=status.HTTP_500_INTERNAL_SERVER_ERROR
                )
                
        except Exception as e:
            logger.error(f"Unexpected error in DeploymentLogsView: {str(e)}", exc_info=True)
            return Response(
                {"job_id": job_id, "logs": [], "total_messages": 0, "error": f"Internal server error: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )


class DeploymentProgressStreamView(APIView):
    """Stream deployment progress updates from FastAPI inference server via SSE"""
    
    def get(self, request, job_id, *args, **kwargs):
        """Proxy SSE stream from FastAPI inference server"""
        
        def event_stream():
            """Generator that forwards SSE events from FastAPI to frontend"""
            try:
                # Connect to FastAPI inference server SSE endpoint
                fastapi_url = _build_fastapi_url(f"run/stream/{job_id}")
                logger.info(f"Connecting to FastAPI SSE endpoint: {fastapi_url}")
                
                # Stream the response
                response = requests.get(fastapi_url, stream=True, timeout=300)
                
                if response.status_code != 200:
                    logger.error(f"FastAPI SSE endpoint returned status {response.status_code}")
                    error_data = {
                        "status": "error",
                        "message": f"SSE endpoint not available (status: {response.status_code})"
                    }
                    yield f"data: {json.dumps(error_data)}\n\n"
                    return
                
                logger.info(f"Successfully connected to FastAPI SSE for job {job_id}")
                
                # Forward all SSE events from FastAPI to frontend
                for line in response.iter_lines():
                    if line:
                        line_str = line.decode('utf-8')
                        # Forward the line as-is
                        yield f"{line_str}\n"
                        
                        # Check if this is the end of the stream
                        if line_str.startswith('data: '):
                            try:
                                data = json.loads(line_str[6:])  # Remove 'data: ' prefix
                                if data.get('status') in ['completed', 'error', 'failed', 'cancelled']:
                                    logger.info(f"Stream ended for job {job_id} with status {data.get('status')}")
                                    break
                            except json.JSONDecodeError:
                                pass
                    else:
                        # Empty line - part of SSE format
                        yield "\n"
                        
            except requests.exceptions.RequestException as e:
                logger.error(f"Error connecting to FastAPI SSE endpoint: {str(e)}")
                error_data = {
                    "status": "error",
                    "message": f"Connection error: {str(e)}"
                }
                yield f"data: {json.dumps(error_data)}\n\n"
            except Exception as e:
                logger.error(f"Unexpected error in SSE stream: {str(e)}", exc_info=True)
                error_data = {
                    "status": "error",
                    "message": f"Stream error: {str(e)}"
                }
                yield f"data: {json.dumps(error_data)}\n\n"
        
        # Return streaming response with proper SSE headers
        response = StreamingHttpResponse(
            event_stream(),
            content_type='text/event-stream'
        )
        response['Cache-Control'] = 'no-cache'
        response['Connection'] = 'keep-alive'
        response['X-Accel-Buffering'] = 'no'
        
        return response


class RedeployView(APIView):
    def post(self, request, *args, **kwargs):
        # TODO: stop existing container by container_id, get model_id
        serializer = DeploymentSerializer(data=request.data)
        if serializer.is_valid():
            impl_id = request.data.get("model_id")
            weights_id = request.data.get("weights_id")
            impl = model_implmentations[impl_id]
            response = run_container(impl, weights_id)
            
            # Refresh tt-smi cache after successful redeployment
            if response.get("status") == "success":
                try:
                    SystemResourceService.force_refresh_tt_smi_cache()
                except Exception as e:
                    logger.warning(f"Failed to refresh tt-smi cache after redeployment: {e}")
                    
            return Response(response, status=status.HTTP_201_CREATED)
        else:
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class ImageStatusView(APIView):
    def get(self, request, model_id):
        try:
            logger.info(f"Checking image status for model_id: {model_id}")
            impl = model_implmentations[model_id]
            image_name, image_tag = impl.image_version.split(':')
            logger.info(f"Checking status for image: {image_name}:{image_tag}")
            image_status = check_image_exists(image_name, image_tag)
            logger.info(f"Image status result: {image_status}")
            image_status['pull_in_progress'] = False
            return Response(image_status, status=status.HTTP_200_OK)
        except KeyError:
            logger.warning(f"Model {model_id} not found in model_implementations")
            return Response(
                {"status": "error", "message": f"Model {model_id} not found"},
                status=status.HTTP_404_NOT_FOUND
            )
        except Exception as e:
            logger.error(f"Error checking image status: {str(e)}")
            return Response(
                {"status": "error", "message": str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )


@method_decorator(csrf_exempt, name='dispatch')
class ModelCatalogView(APIView):
    """
    Model catalog management API that handles:
    - Model ejection (removal)
    - Space usage checking
    - Model status and metadata

    Note: Docker image pulling is now handled automatically by TT Inference Server
    during deployment via ensure_docker_image() function.
    """
    renderer_classes = [JSONRenderer]  # Allow JSON renderer to prevent content negotiation issues
    
    def options(self, request, *args, **kwargs):
        """Handle preflight requests for CORS"""
        response = Response(status=status.HTTP_200_OK)
        response['Access-Control-Allow-Origin'] = '*'
        response['Access-Control-Allow-Methods'] = 'GET, DELETE, OPTIONS'
        response['Access-Control-Allow-Headers'] = 'Content-Type, Accept, Authorization'
        response['Access-Control-Max-Age'] = '86400'
        return response
    
    def get(self, request, *args, **kwargs):
        """Get catalog status including available models, disk space, and pull status"""
        try:
            logger.info("Getting catalog status")
            # Get disk space info
            disk_usage = {}
            for impl_id, impl in model_implmentations.items():
                volume_path = impl.volume_path
                if volume_path.exists():
                    total, used, free = shutil.disk_usage(volume_path)
                    disk_usage[impl_id] = {
                        "total_gb": total / (1024**3),
                        "used_gb": used / (1024**3),
                        "free_gb": free / (1024**3)
                    }
                    logger.info(f"Disk usage for {impl_id}: {disk_usage[impl_id]}")
            
            # Get model status
            model_status = {}
            for impl_id, impl in model_implmentations.items():
                image_name, image_tag = impl.image_version.split(':')
                logger.info(f"Checking status for model {impl_id}: {image_name}:{image_tag}")
                image_status = check_image_exists(image_name, image_tag)
                model_status[impl_id] = {
                    "model_name": impl.model_name,
                    "model_type": impl.model_type.value,
                    "image_version": impl.image_version,
                    "exists": image_status["exists"],
                    "size": image_status["size"],
                    "status": image_status["status"],
                    "disk_usage": disk_usage.get(impl_id, None)
                }
                logger.info(f"Status for model {impl_id}: {model_status[impl_id]}")
            
            logger.info("Successfully retrieved catalog status")
            return Response({
                "status": "success",
                "models": model_status
            }, status=status.HTTP_200_OK)

        except Exception as e:
            logger.error(f"Error getting catalog status: {str(e)}")
            return Response(
                {"status": "error", "message": str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    def delete(self, request, *args, **kwargs):
        """Eject (remove) a model"""
        try:
            model_id = request.data.get("model_id")
            logger.info(f"Received request to eject model: {model_id}")
            
            if not model_id or model_id not in model_implmentations:
                logger.warning(f"Invalid model_id provided: {model_id}")
                return Response(
                    {"status": "error", "message": f"Invalid model_id: {model_id}"},
                    status=status.HTTP_400_BAD_REQUEST
                )

            impl = model_implmentations[model_id]
            image_name, image_tag = impl.image_version.split(':')
            logger.info(f"Attempting to remove image: {image_name}:{image_tag}")

            # Remove the image via docker-control-service
            try:
                docker_client = get_docker_client()
                result = docker_client.remove_image(image_name, image_tag, force=True)
                if result.get("status") == "success":
                    logger.info(f"Successfully removed image: {image_name}:{image_tag}")
                else:
                    raise Exception(result.get("message", "Unknown error"))
                logger.info(f"Successfully removed image: {image_name}:{image_tag}")
                
                # Remove volume if it exists
                volume_path = impl.volume_path
                if volume_path.exists():
                    logger.info(f"Removing volume at path: {volume_path}")
                    shutil.rmtree(volume_path)
                    logger.info(f"Successfully removed volume for model {model_id}")
                
                return Response({
                    "status": "success",
                    "message": f"Successfully removed model {model_id}"
                }, status=status.HTTP_200_OK)

            except Exception as e:
                logger.warning(f"Image {image_name}:{image_tag} not found: {str(e)}")
                return Response({
                    "status": "error",
                    "message": f"Image {image_name}:{image_tag} not found"
                }, status=status.HTTP_404_NOT_FOUND)
                
        except Exception as e:
            logger.error(f"Error ejecting model: {str(e)}")
            return Response(
                {"status": "error", "message": str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

@method_decorator(csrf_exempt, name='dispatch')
class BoardInfoView(APIView):
    """
    API endpoint to provide board information to the frontend.
    This helps the frontend filter models based on board compatibility.
    """
    def get(self, request, *args, **kwargs):
        try:
            # Detect board type using tt-smi command
            board_type = detect_board_type()
            logger.info(f"BoardInfoView detected board type: {board_type}")
            
            # Map board types to friendly names
            board_name_map = {
                # Wormhole devices
                'N150': 'Tenstorrent N150',
                'N300': 'Tenstorrent N300',
                'E150': 'Tenstorrent E150',
                
                # Wormhole multi-device
                'N150X4': 'Tenstorrent N150x4',
                'T3000': 'Tenstorrent T3000',
                'T3K': 'Tenstorrent T3K',
                
                # Blackhole devices
                'P100': 'Tenstorrent P100',
                'P150': 'Tenstorrent P150',
                'P300': 'Tenstorrent P300',

                # Blackhole multi-device
                'P150X4': 'Tenstorrent P150x4',
                'P150X8': 'Tenstorrent P150x8',
                'P300x2': 'Tenstorrent P300x2',    # 2 cards (4 chips)
                'P300Cx4': 'Tenstorrent P300Cx4',  # 4 cards (8 chips)
                
                # Galaxy systems
                'GALAXY': 'Tenstorrent Galaxy',
                'GALAXY_T3K': 'Tenstorrent Galaxy T3K',
                
                'unknown': 'Unknown Board'
            }
            board_name = board_name_map.get(board_type, 'Unknown Board')
            
            return Response({
                'type': board_type,
                'name': board_name
            }, status=status.HTTP_200_OK)
            
        except Exception as e:
            logger.error(f"Error getting board info: {str(e)}")
            return Response(
                {"status": "error", "message": str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

@method_decorator(csrf_exempt, name='dispatch')
class DockerServiceLogsView(APIView):
    """Get recent logs from Docker services for bug reporting"""
    
    def get(self, request, *args, **kwargs):
        try:
            logger.info("Fetching Docker service logs for bug report")
            
            # Build logs for all TT Studio containers dynamically (backend, frontend, agent, chroma)
            # and include any that look like part of the stack, regardless of exact name
            logs_data = {}
            docker_logs_found = False

            try:
                def classify_service(container) -> str:
                    name = (container.name or "").lower()
                    image = (container.image.tags[0] if container.image.tags else container.image.short_id).lower()
                    candidates = name + " " + image
                    if "backend" in candidates:
                        return "tt_studio_backend"
                    if "frontend" in candidates:
                        return "tt_studio_frontend"
                    if "agent" in candidates:
                        return "tt_studio_agent"
                    if "chroma" in candidates:
                        return "tt_studio_chroma"
                    if "tt-studio" in candidates or "tt_studio" in candidates:
                        return "tt_studio_other"
                    return "other"

                # Get containers via docker-control-service
                docker_client = get_docker_client()
                containers_data = docker_client.list_containers(all=True)

                # Convert to container-like objects
                class ContainerWrapper:
                    def __init__(self, data):
                        self.id = data.get("id")
                        self.name = data.get("name")
                        self.status = data.get("status")
                        self.attrs = data.get("attrs", {})
                        self.image = type('obj', (object,), {
                            'tags': data.get("image_tags", [])
                        })()
                    def logs(self, tail=200, timestamps=False):
                        # This is a stub - docker-control-service doesn't support logs yet
                        return b"Logs not available via docker-control-service"

                containers = [ContainerWrapper(c) for c in containers_data.get("containers", [])]

                service_to_containers = {}
                for c in containers:
                    service = classify_service(c)
                    if service == "other":
                        continue
                    service_to_containers.setdefault(service, []).append(c)

                def fetch_logs_for_container(container) -> str:
                    try:
                        raw = container.logs(tail=200, timestamps=False)
                        txt = raw.decode('utf-8', errors='replace').strip()
                        if len(txt) > 2000:
                            txt = txt[-2000:] + "\n\n... (truncated)"
                        header = f"Container {container.name} ({container.id[:12]})\n"
                        return header + txt
                    except Exception as e:
                        return f"Container {container.name}: Failed to fetch logs: {str(e)[:500]}"

                with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
                    futures = {}
                    for service, conts in service_to_containers.items():
                        for c in conts:
                            futures[executor.submit(fetch_logs_for_container, c)] = (service, c.name)

                    combined: dict[str, list[str]] = {}
                    for future in concurrent.futures.as_completed(futures):
                        service, _ = futures[future]
                        try:
                            content = future.result()
                            combined.setdefault(service, []).append(content)
                            if content and "Failed to fetch" not in content and "No logs" not in content:
                                docker_logs_found = True
                        except Exception as e:
                            combined.setdefault(service, []).append(f"Unexpected error: {str(e)[:500]}")

                # Flatten combined results to string blocks
                for service, blocks in combined.items():
                    title = service
                    logs_data[title] = "\n\n".join(blocks)

            except Exception as e:
                logger.error(f"Error initializing or fetching Docker logs: {str(e)}")
                logs_data["docker"] = f"Docker client error: {str(e)[:500]}"
            
            if not docker_logs_found:
                if not logs_data:
                    logs_data["docker"] = "Docker logs not accessible from container"
            
            # Also try to get system logs if available
            try:
                # Check if model_run.log exists in multiple possible locations using relative paths
                possible_model_run_logs = [
                    os.path.join(os.getenv("TT_STUDIO_ROOT", ""), "logs", "model_run.log"),  # Consolidated logs/ dir (current location)
                    "logs/model_run.log",  # Relative to current directory
                    os.path.join(os.getcwd(), "model_run.log"),  # Current working directory
                    "/app/model_run.log",  # Container path as fallback
                    # Legacy fastapi.log locations (pre-rename) kept for backward compatibility
                    os.path.join(os.getenv("TT_STUDIO_ROOT", ""), "logs", "fastapi.log"),
                    "logs/fastapi.log",
                    "fastapi.log",
                    "/app/fastapi.log",
                ]

                model_run_log_found = False
                for model_run_log_path in possible_model_run_logs:
                    if os.path.exists(model_run_log_path):
                        try:
                            with open(model_run_log_path, 'r') as f:
                                lines = f.readlines()
                                # Get last 8 lines and limit size
                                log_content = ''.join(lines[-8:])
                                if len(log_content) > 800:
                                    log_content = log_content[-800:] + "\n\n... (truncated)"
                                logs_data["model_run"] = log_content
                            model_run_log_found = True
                            break
                        except Exception as read_error:
                            logger.error(f"Error reading {model_run_log_path}: {str(read_error)}")
                            continue

                if not model_run_log_found:
                    logs_data["model_run"] = "model_run.log not accessible from container (logs available from Docker containers above)"

            except Exception as e:
                logger.error(f"Error reading model_run.log: {str(e)}")
                logs_data["model_run"] = f"Error reading model_run.log: {str(e)[:500]}"
            
            # Try to get backend log file if available
            try:
                # Try multiple possible paths for backend logs
                possible_backend_log_paths = [
                    os.path.join(os.getenv("INTERNAL_PERSISTENT_STORAGE_VOLUME", "/path/to/fallback"), "backend_volume", "python_logs"),
                    os.path.join(os.getenv("INTERNAL_PERSISTENT_STORAGE_VOLUME", "/path/to/fallback"), "python_logs"),
                    "/tt_studio_persistent_volume/backend_volume/python_logs",
                    "/tt_studio_persistent_volume/python_logs"
                ]
                
                backend_log_found = False
                for backend_log_path in possible_backend_log_paths:
                    if os.path.exists(backend_log_path):
                        try:
                            # Get the most recent log file
                            log_files = [f for f in os.listdir(backend_log_path) if f.endswith('.log')]
                            if log_files:
                                latest_log = max(log_files, key=lambda x: os.path.getctime(os.path.join(backend_log_path, x)))
                                latest_log_path = os.path.join(backend_log_path, latest_log)
                                with open(latest_log_path, 'r') as f:
                                    lines = f.readlines()
                                    # Get last 8 lines and limit size
                                    log_content = ''.join(lines[-8:])
                                    if len(log_content) > 800:
                                        log_content = log_content[-800:] + "\n\n... (truncated)"
                                    logs_data["backend_log"] = log_content
                                backend_log_found = True
                                break
                        except Exception as read_error:
                            logger.error(f"Error reading from {backend_log_path}: {str(read_error)}")
                            continue
                
                if not backend_log_found:
                    logs_data["backend_log"] = "Backend logs directory not found in any expected location"
                    
            except Exception as e:
                logger.error(f"Error reading backend logs: {str(e)}")
                logs_data["backend_log"] = f"Error reading backend logs: {str(e)[:500]}"
            
            # Add a summary of total log size
            total_size = sum(len(str(logs)) for logs in logs_data.values())
            logs_data["_summary"] = f"Total log size: {total_size} characters"
            
            return Response(logs_data, status=status.HTTP_200_OK)
            
        except Exception as e:
            logger.error(f"Error fetching Docker service logs: {str(e)}")
            return Response(
                {"error": "Failed to fetch Docker service logs", "details": str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )


class ContainerEventsView(APIView):
    """Server-Sent Events stream for container death notifications"""
    
    def get(self, request):
        """Stream container death events to frontend"""
        import time
        from docker_control.models import ModelDeployment
        
        def event_stream():
            """Generator that yields SSE-formatted events"""
            # Keep track of last check time
            last_check = {}
            
            # Send initial connection message
            yield f"data: {json.dumps({'event': 'connected', 'message': 'Container events stream connected'})}\n\n"
            
            while True:
                try:
                    # Check for containers that died since last check
                    recent_deaths = ModelDeployment.objects.filter(
                        status__in=['exited', 'dead'],
                        stopped_by_user=False
                    ).order_by('-stopped_at')[:10]  # Get last 10 unexpected deaths
                    
                    for deployment in recent_deaths:
                        # Only send if we haven't sent this one before
                        if deployment.container_id not in last_check or last_check[deployment.container_id] != deployment.stopped_at:
                            event_data = {
                                'event': 'container_died',
                                'container_id': deployment.container_id,
                                'container_name': deployment.container_name,
                                'model_name': deployment.model_name,
                                'device': deployment.device,
                                'status': deployment.status,
                                'stopped_at': deployment.stopped_at.isoformat() if deployment.stopped_at else None
                            }
                            yield f"data: {json.dumps(event_data)}\n\n"
                            last_check[deployment.container_id] = deployment.stopped_at
                    
                    # Send heartbeat every 30 seconds
                    yield f"data: {json.dumps({'event': 'heartbeat', 'timestamp': time.time()})}\n\n"
                    
                    # Wait before next check
                    time.sleep(30)
                    
                except Exception as e:
                    logger.error(f"Error in SSE stream: {e}")
                    yield f"data: {json.dumps({'event': 'error', 'message': str(e)})}\n\n"
                    break
        
        response = StreamingHttpResponse(
            event_stream(),
            content_type='text/event-stream'
        )
        response['Cache-Control'] = 'no-cache'
        response['X-Accel-Buffering'] = 'no'
        return response


_SINCE_RE = re.compile(r"[0-9]{1,18}")


class NotificationEventsView(APIView):
    """``GET /docker-api/events/?since=N``: notifications newer than ``N``.

    Returns ``{"events": [...], "latest": <newest seq>, "feed_id": <id>}``, events
    oldest first. ``since`` defaults to 0 (everything still in the ring). A new
    ``feed_id`` means the feed was recreated and seq numbering restarted.
    """

    def get(self, request):
        raw = request.query_params.get("since", "0")
        if not _SINCE_RE.fullmatch(raw or ""):
            return Response(
                {"error": "since must be a non-negative integer"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        since = int(raw)
        log = notifications.event_log
        return Response(
            {"events": log.since(since), "latest": log.latest(), "feed_id": log.feed_id()}
        )


class DeploymentHistoryView(APIView):
    """Get deployment history from database"""
    
    def get(self, request):
        """Return all deployments ordered by most recent first"""
        try:
            from docker_control.models import ModelDeployment
            
            # Get all deployments, ordered by most recent first
            deployments = ModelDeployment.objects.all().order_by('-deployed_at')

            name_to_repo = {
                impl.model_name: impl.hf_model_id
                for impl in model_implmentations.values()
                if impl.hf_model_id
            }

            # Serialize the data, lazily backfilling workflow_log_path when missing
            deployment_data = []
            for deployment in deployments:
                if not deployment.workflow_log_path:
                    logger.debug(
                        f"Attempting lazy backfill for deployment {deployment.id} "
                        f"({deployment.model_name}, deployed_at={deployment.deployed_at})"
                    )
                    found_path = _find_workflow_log_for_deployment(deployment)
                    if found_path:
                        logger.info(
                            f"Backfilled workflow_log_path for deployment {deployment.id}: {found_path}"
                        )
                        deployment.workflow_log_path = found_path
                        try:
                            deployment.save()
                        except Exception as save_err:
                            logger.warning(f"Could not save workflow_log_path for deployment {deployment.id}: {save_err}")

                hf_repo = name_to_repo.get(deployment.model_name)
                deployment_data.append({
                    'id': deployment.id,
                    'container_id': deployment.container_id,
                    'container_name': deployment.container_name,
                    'model_name': deployment.model_name,
                    'device': deployment.device,
                    'device_id': deployment.device_id,
                    'deployed_at': deployment.deployed_at.isoformat() if deployment.deployed_at else None,
                    'stopped_at': deployment.stopped_at.isoformat() if deployment.stopped_at else None,
                    'status': deployment.status,
                    'stopped_by_user': deployment.stopped_by_user,
                    'port': deployment.port,
                    'workflow_log_path': deployment.workflow_log_path,
                    'failure_reason': deployment.failure_reason,
                    'failure_message': deployment.failure_message,
                    'hf_url': f"https://huggingface.co/{hf_repo}" if hf_repo else None,
                })
            
            return Response({
                'status': 'success',
                'deployments': deployment_data,
                'count': len(deployment_data)
            }, status=status.HTTP_200_OK)
            
        except Exception as e:
            logger.error(f"Error fetching deployment history: {e}")
            return Response(
                {'status': 'error', 'message': str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )


_discovery_outage_logged = False
_discovery_outage_lock = threading.Lock()


def _enter_discovery_outage() -> bool:
    """Mark discovery as in outage; return True only on the initial transition."""
    global _discovery_outage_logged
    with _discovery_outage_lock:
        if _discovery_outage_logged:
            return False
        _discovery_outage_logged = True
        return True


def _clear_discovery_outage() -> None:
    """Reset the discovery outage latch once docker-control responds."""
    global _discovery_outage_logged
    with _discovery_outage_lock:
        _discovery_outage_logged = False


def _discovery_outage_response(control_status: str, exc: BaseException) -> Response:
    """Log a dampened outage diagnostic and return 200 [] with status header."""
    if _enter_discovery_outage():
        logger.warning(
            "DiscoverContainersView: docker-control-service %s (%s); "
            "returning empty candidate list until service is %s",
            control_status,
            exc,
            "configured" if control_status == "unconfigured" else "restored",
        )
    else:
        logger.debug(
            "DiscoverContainersView: docker-control-service still %s (%s)",
            control_status,
            exc,
        )
    return Response(
        [],
        status=status.HTTP_200_OK,
        headers={
            "X-Docker-Control-Status": control_status,
            "Access-Control-Expose-Headers": "X-Docker-Control-Status",
        },
    )


class DiscoverContainersView(APIView):
    """List running containers that are candidates for registration.

    A candidate is any running container that is either unregistered, or registered
    but no longer on tt_studio_network (a disconnected stray). Being attached to the
    network is not itself a disqualifier — only a registered container that is still
    on the network is excluded; everything else is offered so it can be (re)registered.
    """

    # Container name prefixes that belong to the TT Studio infrastructure itself
    _INFRA_PREFIXES = INFRA_CONTAINER_PREFIXES

    def get(self, request, *args, **kwargs):
        try:
            docker_client = get_docker_client()
        except ValueError as e:
            return _discovery_outage_response("unconfigured", e)

        try:
            response = docker_client.list_containers(all=False, quiet_unreachable=True)
            containers_list = response.get("containers", []) if isinstance(response, dict) else []

            _clear_discovery_outage()

            # Containers already tracked as running/starting deployments are excluded (they're registered/managed)
            registered_ids = set()
            try:
                from docker_control.models import ModelDeployment
                for dep in ModelDeployment.objects.filter(status__in=["starting", "running"]):
                    if dep.container_id:
                        registered_ids.add(dep.container_id)
                        registered_ids.add(dep.container_id[:12])
            except Exception as e:
                logger.warning(f"DiscoverContainersView: could not read deployments: {e}")

            network_name = backend_config.docker_bridge_network_name
            results = []
            for c in containers_list:
                name = c.get("name", "")
                # Skip TT Studio infrastructure containers
                if any(name.startswith(p) or name.lower().startswith(p) for p in self._INFRA_PREFIXES):
                    continue

                # A registered container that has fallen off tt_studio_network is a
                # stray (shows as "unknown" on Models Deployed) — re-offer it so the
                # user can re-register, which reconnects it.
                cid = c.get("id", "") or ""
                is_registered = cid in registered_ids or cid[:12] in registered_ids
                networks = c.get("NetworkSettings", {}).get("Networks") or c.get("networks") or {}
                if is_registered and network_name in networks:
                    continue

                # Extract port bindings
                port_bindings = c.get("NetworkSettings", {}).get("Ports", {})
                if not port_bindings:
                    port_bindings = c.get("port_bindings", {})

                # Auto-detected chips. Specific bound nodes give the exact list;
                # a whole-/dev/tenstorrent mount (mesh model) has no per-chip
                # granularity, so enumerate the board's slots from its device type
                # so the UI still shows the real all-device mapping instead of a
                # single-device picker. null only when nothing can be determined.
                bound = _detect_device_ids_from_mounts(c)
                if isinstance(bound, list):
                    detected_device_ids = bound
                elif bound == "whole":
                    count = _board_to_chip_count(_detect_device_board(c))
                    detected_device_ids = list(range(count)) if count else None
                else:
                    detected_device_ids = None

                # Only model servers are offered for registration.
                if _model_server_signal(c, bound) is None:
                    continue
                results.append({
                    "id": cid,
                    "name": name,
                    "image": c.get("Config", {}).get("Image", c.get("image", "")),
                    "status": c.get("status", ""),
                    "port_bindings": port_bindings or {},
                    "device_ids": detected_device_ids,
                })

            return Response(results, status=status.HTTP_200_OK)

        except Exception as e:
            if is_service_unreachable(e):
                return _discovery_outage_response("unreachable", e)

            # Service answered (e.g. HTTP 401/500) or failed internally; clear any prior
            # outage latch so a future transport outage still logs a fresh warning.
            _clear_discovery_outage()
            logger.error(f"Error discovering containers: {e}")
            return Response(
                {"status": "error", "message": str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


# Device-related arguments in a container's launch command, in the forms tt-inference-server / vLLM accept.
_DEVICE_ID_ARG = re.compile(r"^--?device[-_]?ids?$", re.IGNORECASE)
_TT_DEVICE_ARG = re.compile(r"^--?tt[-_]?device$", re.IGNORECASE)
_MODEL_ARG = re.compile(r"^--?model$", re.IGNORECASE)
_SERVICE_PORT_ARG = re.compile(r"^--?service[-_]?port$", re.IGNORECASE)
# vLLM auto tool-choice, in the forms it can appear in a launch command.
_TOOL_CHOICE_ARG = re.compile(r"^--?enable[-_]auto[-_]tool[-_]choice$", re.IGNORECASE)
_TOOL_PARSER_ARG = re.compile(r"^--?tool[-_]call[-_]parser$", re.IGNORECASE)


def _parse_device_ids_token(value) -> list:
    """Parse a device-id argument value ("2" or "0,1") into a sorted int list."""
    ids = []
    for part in str(value).split(","):
        part = part.strip()
        if part.lstrip("-+").isdigit():
            ids.append(int(part))
    return sorted(set(ids))


def _cmd_tokens(container_info: dict) -> list:
    config = container_info.get("Config") or {}
    return [
        t for t in (list(config.get("Entrypoint") or []) + list(config.get("Cmd") or []))
        if isinstance(t, str)
    ]


def _find_arg_value(tokens: list, arg_re) -> "str | None":
    """Return the value of a `--flag value` or `--flag=value` arg, or None."""
    for i, tok in enumerate(tokens):
        if arg_re.match(tok) and i + 1 < len(tokens):
            return tokens[i + 1]
        if "=" in tok:
            key, _, rhs = tok.partition("=")
            if arg_re.match(key):
                return rhs
    return None


def _container_has_tool_calling(container_info: dict) -> bool:
    """True if the container's vLLM was launched for tool calling.

    vLLM can only emit tool calls (for ``tool_choice:"auto"`` requests that coding
    agents send) when started with BOTH ``--enable-auto-tool-choice`` AND
    ``--tool-call-parser <parser>`` — auto tool-choice without a parser fails to
    serve tool calls (and vLLM won't even start). This is set at process launch and
    can't be turned on afterward. TT-Studio's own deploy path injects both flags; an
    externally-launched container may not have them.

    Checks every place the flags can reach vLLM: the launch command, the
    ``VLLM_OVERRIDE_ARGS`` env (JSON dict or raw string, how TT-Studio's deploy
    passes it), and the deprecated ``ENABLE_AUTO_TOOL_CHOICE`` env. Requires both
    signals to be present before reporting the container as capable.
    """
    tokens = _cmd_tokens(container_info)
    env = _container_env(container_info)
    raw = str(env.get("VLLM_OVERRIDE_ARGS") or "")

    choice = (
        any(_TOOL_CHOICE_ARG.match(t) for t in tokens)
        or "enable-auto-tool-choice" in raw
        or str(env.get("ENABLE_AUTO_TOOL_CHOICE", "")).strip().lower() in ("1", "true", "yes")
    )
    parser = any(_TOOL_PARSER_ARG.match(t) for t in tokens) or "tool-call-parser" in raw

    try:
        overrides = json.loads(raw) if raw else None
    except (ValueError, TypeError):
        overrides = None
    if isinstance(overrides, dict):
        choice = choice or bool(overrides.get("enable-auto-tool-choice"))
        parser = parser or bool(overrides.get("tool-call-parser"))

    return choice and parser


def _container_env(container_info: dict) -> dict:
    """Container env as {KEY: value}, from Config.Env (and 'environment' fallback)."""
    config = container_info.get("Config") or {}
    env = {}
    for item in (config.get("Env") or []):
        if isinstance(item, str) and "=" in item:
            k, _, v = item.partition("=")
            env[k] = v
    extra = container_info.get("environment")
    if isinstance(extra, dict):
        for k, v in extra.items():
            env.setdefault(k, v)
    return env


def _detect_device_ids_from_command(container_info: dict):
    """Return the explicit device-id list pinned in a container's launch command
    (e.g. `--device-id 0,1`), or None if the command pins no specific devices.

    A missing device-id is NOT whole-board: single-chip servers omit it too. The
    caller decides the count from the detected board / catalog requirement instead.
    """
    val = _find_arg_value(_cmd_tokens(container_info), _DEVICE_ID_ARG)
    if val:
        ids = _parse_device_ids_token(val)
        if ids:
            return ids
    return None


def _detect_device_board(container_info: dict):
    """Best-effort board/device string the container actually runs on. Different
    servers expose it differently, so check in priority order: the vLLM
    `--tt-device` arg, the media server's MESH_DEVICE/DEVICE env, then the board
    encoded in TT_CACHE_PATH. Returns the raw string (e.g. "P150", "p300x2") or None.
    """
    v = _find_arg_value(_cmd_tokens(container_info), _TT_DEVICE_ARG)
    if v:
        return v
    env = _container_env(container_info)
    for key in ("MESH_DEVICE", "DEVICE", "TT_DEVICE"):
        if env.get(key):
            return env[key]
    cache = (env.get("TT_CACHE_PATH") or "").rstrip("/")
    if cache:
        seg = cache.split("/")[-1]
        if seg:
            return seg
    return None


# Images of the servers TT Studio and tt-model-manager launch models with.
_MODEL_SERVER_IMAGE = re.compile(
    r"tt-inference-server|tt-media|tt-model|tt-metal|vllm", re.IGNORECASE
)


def _model_server_signal(container_info: dict, bound) -> "str | None":
    """Why a container looks like a model server, or None when nothing says so.

    A Tenstorrent model cannot run without the chips, so bound devices (or a
    privileged container, which sees them unbound) are the main signal; TT launch
    arguments and known server images catch the rest.
    """
    if bound is not None:
        return "Tenstorrent devices bound"
    if (container_info.get("HostConfig") or {}).get("Privileged"):
        return "privileged container"
    tokens = _cmd_tokens(container_info)
    if _detect_device_board(container_info) or _find_arg_value(tokens, _DEVICE_ID_ARG):
        return "Tenstorrent launch settings"
    image = (container_info.get("Config") or {}).get("Image") or container_info.get("image") or ""
    if _MODEL_SERVER_IMAGE.search(image):
        return "model server image"
    return None


def _board_to_chip_count(board):
    """Map a board/device string to its chip count (case-insensitive), or None if
    unknown. Whole-board types come from MULTI_CHIP_BOARD_SLOTS; recognised
    single-chip boards (incl. one chip of a card, e.g. P150) are 1."""
    if not board:
        return None
    from docker_control.chip_allocator import MULTI_CHIP_BOARD_SLOTS
    from shared_config.model_config import SINGLE_CHIP_BOARDS_STR

    key = str(board).strip().upper()
    for k, v in MULTI_CHIP_BOARD_SLOTS.items():
        if k.upper() == key:
            return v
    if key in {b.upper() for b in SINGLE_CHIP_BOARDS_STR}:
        return 1
    return None


class RegisterExternalModelView(APIView):
    """Register an external Docker container with TT Studio."""

    # Accepted model types (routing itself is derived from the catalog model_impl).
    _VALID_MODEL_TYPES = frozenset({
        "chat", "vlm", "embedding", "tts", "speech_recognition",
        "image_generation", "video_generation", "object_detection", "cnn",
    })

    def post(self, request, *args, **kwargs):
        try:
            data = request.data
            container_id = data.get("container_id")
            model_type = (data.get("model_type") or "").lower()
            model_name = (data.get("model_name") or "").strip()
            hf_model_id = (data.get("hf_model_id") or "").strip() or None
            device_id = data.get("device_id", 0)
            chips_required = data.get("chips_required", 1)

            # Normalise device_id / chips_required / service_port to int
            try:
                device_id = int(device_id)
            except (TypeError, ValueError):
                device_id = 0
            try:
                chips_required = int(chips_required)
            except (TypeError, ValueError):
                chips_required = 1
            try:
                service_port = int(data.get("service_port", 20000))
            except (TypeError, ValueError):
                service_port = 20000

            # --- Only the container is required; model identity is derived below ---
            if not container_id:
                return Response(
                    {"status": "error", "message": "container_id is required."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            corrections = []

            # --- Verify container exists and is running ---
            docker_client = get_docker_client()
            try:
                container_info = docker_client.get_container(container_id)
            except Exception:
                return Response(
                    {"status": "error", "message": f"Container '{container_id}' not found or not accessible."},
                    status=status.HTTP_404_NOT_FOUND,
                )

            container_status = container_info.get("status", "")
            if "running" not in container_status.lower():
                return Response(
                    {"status": "error", "message": f"Container '{container_id}' is not running (status: {container_status})."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # --- Auto-detect model identity from the container when not supplied ---
            if not hf_model_id:
                detected = _detect_model_info(docker_client, container_id, container_info)
                if detected.get("hf_model_id"):
                    hf_model_id = detected["hf_model_id"]
                    corrections.append(f"Model auto-detected from the container: {hf_model_id}")
                if detected.get("model_type") and not model_type:
                    model_type = detected["model_type"]

            # --- Determine the chip slots this container occupies ---
            # Detection priority (the user should not need to pick a device):
            #   1. Bound /dev/tenstorrent/<n> nodes — ground truth of the exact
            #      chips the container was granted, whatever launched it.
            #   2. An explicit --device-id in the launch command.
            #   3. The board the container runs on (--tt-device / MESH_DEVICE / env)
            #      or the model's catalog requirement, for the count: whole-board →
            #      every slot; single-chip → the user-selected slot.
            #   4. The user's manual selection, only as a last resort.
            try:
                from docker_control.chip_allocator import ChipSlotAllocator
                total_slots = ChipSlotAllocator().get_chip_status().get("total_slots", 1)
            except Exception as e:
                logger.warning(f"Could not read chip status; assuming 1 slot: {e}")
                total_slots = 1
            total_slots = max(total_slots, 1)

            def _in_range(ids):
                return [d for d in ids if 0 <= d < total_slots]

            bound = _detect_device_ids_from_mounts(container_info)
            explicit_ids = _detect_device_ids_from_command(container_info)
            detected_board = _detect_device_board(container_info)
            required_chips = _board_to_chip_count(detected_board)
            if required_chips is None:
                try:
                    from shared_config.model_config import get_model_chip_requirement
                    required_chips = get_model_chip_requirement(model_name)
                except Exception as e:
                    logger.warning(f"Could not resolve chip requirement for '{model_name}': {e}")
                    required_chips = chips_required

            if isinstance(bound, list) and _in_range(bound):
                device_ids = _in_range(bound)
                corrections.append(f"Devices auto-detected from bound chip nodes: {device_ids}.")
            elif explicit_ids and _in_range(explicit_ids):
                device_ids = _in_range(explicit_ids)
                corrections.append(f"Devices detected from the launch command: {device_ids}.")
            elif bound == "whole" or (required_chips and required_chips > 1):
                count = required_chips if (required_chips and required_chips > 1) else total_slots
                device_ids = list(range(min(count, total_slots)))
                where = detected_board or model_name
                corrections.append(f"'{where}' uses all {len(device_ids)} devices (whole board).")
            else:
                device_ids = [device_id if 0 <= device_id < total_slots else 0]
                if detected_board:
                    corrections.append(f"Single-device model '{detected_board}' on slot {device_ids[0]}.")
            device_id = device_ids[0]

            # --- Derive the in-network service port from the container itself ---
            port_bindings = container_info.get("NetworkSettings", {}).get("Ports", {})
            if not port_bindings:
                port_bindings = container_info.get("port_bindings", {})
            exposed_ports = []
            for port_key in (port_bindings or {}):
                try:
                    exposed_ports.append(int(str(port_key).split("/")[0]))
                except (ValueError, IndexError):
                    pass

            arg_port = _find_arg_value(_cmd_tokens(container_info), _SERVICE_PORT_ARG)
            try:
                arg_port = int(arg_port) if arg_port else None
            except (TypeError, ValueError):
                arg_port = None

            if arg_port:
                service_port = arg_port
            elif exposed_ports:
                service_port = exposed_ports[0]

            # --- HF Model ID catalog matching ---
            if hf_model_id:
                try:
                    catalog_data = json.loads(_CATALOG_PATH.read_text())
                    for catalog_model in catalog_data.get("models", []):
                        catalog_hf_id = catalog_model.get("hf_model_id") or ""
                        catalog_model_name = catalog_model.get("model_name") or ""
                        hf_id_match = catalog_hf_id.lower() == hf_model_id.lower()
                        # A container that only ever advertises its bare catalog
                        # name (tt-media-server's MODEL=<name> convention, e.g.
                        # "Qwen3-Embedding-0.6B" rather than an org/repo id) won't
                        # match above; matching on model_name recovers the same
                        # entry so we can adopt its real HF id, which some
                        # embedding runners require verbatim (see
                        # model_control.model_utils.embed_text).
                        name_match = (
                            not hf_id_match
                            and catalog_model_name.lower() == hf_model_id.lower()
                        )
                        if not (hf_id_match or name_match):
                            continue
                        if name_match and catalog_hf_id:
                            corrections.append(
                                f"Model id resolved to catalog's '{catalog_hf_id}' "
                                f"(matched by short name '{hf_model_id}')"
                            )
                            hf_model_id = catalog_hf_id

                        # Found a catalog match — adopt its authoritative type and
                        # name (routing is derived from the catalog model_impl at
                        # enrichment time, not stored here).
                        catalog_type = catalog_model.get("model_type", "").lower()
                        if catalog_type and catalog_type != model_type:
                            if model_type:
                                corrections.append(
                                    f"Model type corrected from '{model_type}' to '{catalog_type}' based on catalog entry"
                                )
                            model_type = catalog_type

                        # Adopt the catalog's model name
                        if catalog_model_name and catalog_model_name != model_name:
                            if model_name:
                                corrections.append(
                                    f"Model name set to catalog name '{catalog_model_name}'"
                                )
                            model_name = catalog_model_name

                        break
                except Exception as e:
                    logger.warning(f"Could not check HF model ID against catalog: {e}")

            # What the container serves is a physical fact about it, so read the
            # routes before falling back to guessing from names. This is also the
            # only way to learn a route that diverges from the per-type convention
            # (a tt-dit image server serves /generate, not /v1/images/generations),
            # which is why the route is kept even when the type came from elsewhere.
            served_api = _detect_served_api(service_port)
            service_route = served_api.get("service_route") or None
            served_type = served_api.get("model_type")
            if served_type and served_type != model_type:
                if model_type:
                    corrections.append(
                        f"Model type corrected from '{model_type}' to '{served_type}' "
                        f"based on the routes the container actually serves "
                        f"({service_route})."
                    )
                else:
                    corrections.append(
                        f"Model type '{served_type}' detected from the container's "
                        f"own API ({service_route})."
                    )
                model_type = served_type

            # Derive any remaining identity fields, then settle on a model type
            if not model_type and hf_model_id:
                model_type = _infer_model_type(hf_model_id)
            if not model_type:
                # No HF id to go on — fall back to the container's name/image.
                model_type = _infer_model_type_from_container(container_info)
                if model_type:
                    corrections.append(
                        f"Model type '{model_type}' inferred from the container image."
                    )
            if not model_name:
                model_name = (
                    hf_model_id.split("/")[-1]
                    if hf_model_id
                    else (container_info.get("name") or container_id).lstrip("/")
                )

            # An unidentifiable model is still registerable: it is tracked, shown
            # with its status and manageable (logs/delete), just with no
            # interaction UI. Only a type we can actually route is kept.
            if model_type and model_type not in self._VALID_MODEL_TYPES and model_type != "mock":
                corrections.append(
                    f"Model type '{model_type}' is not one TT Studio can drive — "
                    "registering it without an interaction page."
                )
                model_type = ""
            if not model_type:
                model_type = "unknown"
                corrections.append(
                    "Could not determine what this container serves. It is registered "
                    "for monitoring only — no chat/TTS page will be offered."
                )

            # Record whether the container was launched with tool-calling support.
            # The container's own launch flags are authoritative: a model family we
            # have no parser mapping for can still be served with tool calling if
            # the user passed the flags themselves. Only warn (with the flags to
            # add) when we know the right parser and the container lacks it.
            launch_flags = tool_calling_launch_flags(model_name, hf_model_id or "")
            container_has_tools = _container_has_tool_calling(container_info)
            tool_calling_enabled = container_has_tools
            if launch_flags is not None and not container_has_tools:
                corrections.append(
                    "This container was started without vLLM tool-calling support, so "
                    "coding agents (opencode, Claude Code, Cursor) will get empty "
                    f"responses. Relaunch it with: {launch_flags}"
                )

            # Capture the container's JWT_SECRET so the backend can authenticate to its OpenAI API.
            jwt_secret = _container_env(container_info).get("JWT_SECRET") or None
            if jwt_secret:
                corrections.append("Detected the container's JWT secret for authenticated inference.")

            # --- Container name ---
            # Left exactly as the launching tool set it. TT Studio identifies the
            # container by id (the deployment record carries the model name for display)
            container_name = container_info.get("name", container_id).lstrip("/")

            # --- Connect container to tt_studio_network ---
            network_name = backend_config.docker_bridge_network_name
            networks = container_info.get("NetworkSettings", {}).get("Networks", {})
            if not networks:
                networks = container_info.get("networks", {})

            if network_name not in networks:
                try:
                    docker_client.connect_container_to_network(network_name, container_id)
                    logger.info(f"Connected container '{container_id}' to network '{network_name}'")
                except requests.exceptions.HTTPError as e:
                    if e.response is not None and e.response.status_code in (409, 500):
                        # Already connected or similar — treat as non-fatal
                        corrections.append(f"Container may already be on {network_name}")
                        logger.warning(f"Non-fatal error connecting to network: {e}")
                    else:
                        return Response(
                            {"status": "error", "message": f"Failed to connect container to {network_name}: {e}"},
                            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
                        )
                except Exception as e:
                    return Response(
                        {"status": "error", "message": f"Failed to connect container to {network_name}: {e}"},
                        status=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    )
            else:
                corrections.append(f"Container was already on {network_name}")

            # --- Create deployment record ---
            try:
                from docker_control.models import ModelDeployment

                # Reuse any record already pointing at this container, whatever its
                # status: re-registering the same container must revive its record
                # rather than leave a stopped duplicate behind for every attempt.
                rec = (
                    ModelDeployment.objects.filter(
                        container_id__in=[container_id, container_id[:12]]
                    )
                    .order_by("-deployed_at")
                    .first()
                )
                if rec is not None:
                    rec.status = "running"
                    rec.stopped_at = None
                    rec.stopped_by_user = False
                    rec.container_name = container_name
                    rec.device = "external"
                    rec.device_id = device_id
                    rec.device_ids = device_ids
                    rec.model_name = model_name
                    rec.port = int(service_port) if service_port else 20000
                    rec.tool_calling_enabled = tool_calling_enabled
                    rec.jwt_secret = jwt_secret
                    rec.model_type = model_type
                    rec.hf_model_id = hf_model_id
                    rec.service_route = service_route
                    rec.save()
                    corrections.append("Reused this container's existing deployment record.")
                    logger.info(f"Updated existing deployment record for '{container_name}' to device_ids={device_ids}")
                else:
                    ModelDeployment.objects.create(
                        container_id=container_id,
                        container_name=container_name,
                        model_name=model_name,
                        device="external",
                        device_id=device_id,
                        device_ids=device_ids,
                        status="running",
                        stopped_by_user=False,
                        port=int(service_port) if service_port else 20000,
                        tool_calling_enabled=tool_calling_enabled,
                        jwt_secret=jwt_secret,
                        model_type=model_type,
                        hf_model_id=hf_model_id,
                        service_route=service_route,
                    )
                    logger.info(f"Created deployment record for external container '{container_name}' on device_ids={device_ids}")
            except Exception as e:
                logger.error(f"Failed to create deployment record: {e}")
                # Continue — the network connection is the critical part

            # --- Refresh deploy cache ---
            try:
                update_deploy_cache()
            except Exception as e:
                logger.warning(f"Failed to update deploy cache after registration: {e}")

            return Response(
                {
                    "status": "success",
                    "container_id": container_id,
                    "container_name": container_name,
                    "corrections": corrections,
                },
                status=status.HTTP_200_OK,
            )

        except Exception as e:
            logger.error(f"Error registering external model: {e}")
            return Response(
                {"status": "error", "message": str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


@method_decorator(csrf_exempt, name='dispatch')
class WorkflowLogStreamView(View):
    """Stream workflow logs from file using Server-Sent Events"""
    
    def get(self, request, deployment_id, *args, **kwargs):
        """Stream workflow log file for a specific deployment"""
        try:
            from docker_control.models import ModelDeployment
            from django.http import HttpResponse
            
            # Get deployment record
            logger.info(f"Fetching workflow logs for deployment_id: {deployment_id}")
            deployment = ModelDeployment.objects.get(id=deployment_id)
            logger.info(f"Found deployment: {deployment.model_name}, workflow_log_path: {deployment.workflow_log_path}")
            
            if not deployment.workflow_log_path:
                found_path = _find_workflow_log_for_deployment(deployment)
                if found_path:
                    deployment.workflow_log_path = found_path
                    try:
                        deployment.save(update_fields=["workflow_log_path"])
                    except Exception as save_err:
                        logger.warning(
                            f"Could not save workflow_log_path for deployment {deployment_id}: {save_err}"
                        )
                else:
                    logger.warning(f"No workflow log path for deployment {deployment_id}")
                    return HttpResponse(
                        status=404,
                        content="No workflow log file available for this deployment"
                    )

            log_file_path = deployment.workflow_log_path
            
            # Check if file exists
            if not os.path.exists(log_file_path):
                logger.error(f"Log file not found at path: {log_file_path}")
                return HttpResponse(
                    status=404,
                    content=f"Log file not found: {log_file_path}"
                )
            
            def generate_log_data():
                try:
                    yield "retry: 1000\n\n"
                    
                    with open(log_file_path, 'r') as f:
                        for line in f:
                            line = line.rstrip('\n\r')
                            if line:
                                event_data = {
                                    "type": "log",
                                    "message": line
                                }
                                yield f"data: {json.dumps(event_data)}\n\n"
                    
                    # Send completion event
                    yield f"data: {json.dumps({'type': 'complete', 'message': 'End of log file'})}\n\n"
                    
                except Exception as e:
                    logger.error(f"Error streaming log file: {str(e)}")
                    error_data = {
                        "type": "error",
                        "message": f"Error reading log file: {str(e)}"
                    }
                    yield f"data: {json.dumps(error_data)}\n\n"
            
            response = StreamingHttpResponse(
                generate_log_data(),
                content_type='text/event-stream'
            )
            response['Cache-Control'] = 'no-cache, no-transform'
            response['X-Accel-Buffering'] = 'no'
            
            return response
            
        except ModelDeployment.DoesNotExist:
            logger.warning(f"Deployment {deployment_id} not found in database")
            return HttpResponse(
                status=404,
                content=f"Deployment {deployment_id} not found"
            )
        except Exception as e:
            import traceback
            logger.error(f"Error in WorkflowLogStreamView: {str(e)}\n{traceback.format_exc()}")
            return HttpResponse(
                status=500,
                content=str(e)
            )


# --- Server-Sent Events helpers -------------------------------------------------
#
# StopStreamView and ResetStreamView share one SSE protocol:
#   {"type": "step",     "step": <name>, "message": ...}   phase marker
#   {"type": "log",      "step": <name>, "message": ...}   live output line
#   {"type": "complete", "status": "success"|"partial"|"error", "message": ...}


def _sse_event(data: dict) -> str:
    """Frame a dict as an SSE `data:` line."""
    return f"data: {json.dumps(data)}\n\n"


def _sse_response(generator):
    """Wrap an async SSE generator in a streaming response that is not buffered."""
    response = StreamingHttpResponse(generator, content_type="text/event-stream")
    response["Cache-Control"] = "no-cache, no-transform"
    response["X-Accel-Buffering"] = "no"
    response["Content-Encoding"] = "identity"
    return response


class _StopFailed(Exception):
    """Raised when a container cannot be stopped; the stream aborts with an error."""


def _container_liveness(container_id, truncated):
    """True if the container is running, False if confirmed gone, None if unobservable.

    Only a confirmed death may be recorded as one: None means docker-control-service
    could not be reached, not that the container is gone.
    """
    try:
        if _community_deployment_for(container_id) and any(
            server["id"] == container_id for server in bare_metal_servers()
        ):
            return True
    except requests.RequestException:
        pass
    try:
        info = get_docker_client().get_container(container_id)
        return (info or {}).get("status") in ("running", "restarting")
    except ContainerNotFound:
        return False
    except Exception as e:
        if not is_service_unreachable(e):
            logger.warning(f"Could not determine liveness of {truncated}: {e}")
        return None


def _community_deployment_for(container_id):
    """The community deployment record for this container, or None."""
    from docker_control.models import ModelDeployment

    try:
        deployment = ModelDeployment.objects.filter(container_id=container_id).first()
    except Exception as e:
        logger.warning(f"Could not read deployment for {container_id[:12]}: {e}")
        return None
    if deployment is None or not getattr(deployment, "community_model_id", None):
        return None
    return deployment


def _host_server_for(container_id):
    """The v6 bundle host server with this id, or None.

    Only asked about once the backend has deployed a community model, so stopping a
    plain container costs no call to inference-api.
    """
    from docker_control.models import ModelDeployment

    try:
        if not any(dep.community_model_id for dep in ModelDeployment.objects.all()):
            return None
        return next((s for s in bare_metal_servers() if s["id"] == container_id), None)
    except requests.RequestException:
        return None


def _stop_community_deployment(deployment, truncated):
    """Stop a community deployment via its launcher and record the outcome.

    The record stays running until tt-model-manager confirms the stop, which can take
    minutes, so a slow or failed stop never hides a live container or frees its chips.
    Runs as one blocking call so the outcome is recorded even if the client disconnects.
    Returns ``{"lines", "error"}``.
    """
    from django.utils import timezone
    from docker_control.models import ModelDeployment

    alive = _container_liveness(deployment.container_id, truncated)
    was_stopped_by_user = deployment.stopped_by_user
    # Set before stopping so the death mid-stop is not reported as unexpected.
    deployment.stopped_by_user = True
    deployment.save()

    try:
        result = launchers.get(launchers.COMMUNITY).stop(deployment)
    except Exception as e:
        logger.error(f"Community stop of {truncated} raised: {e}")
        result = launchers.StopResult(status="error", message=str(e))

    current = ModelDeployment.objects.filter(id=deployment.id).first()
    if result.status != "success":
        if current:
            current.stopped_by_user = was_stopped_by_user
            current.save()
        message = result.message or f"Failed to stop {deployment.model_name}"
        return {"lines": [f"Error: {message}"], "error": message}

    if current:
        if alive is not False:
            current.status = "stopped"
        elif current.status not in ("exited", "dead", "failed"):
            current.status = "dead"
        if not current.stopped_at:
            current.stopped_at = timezone.now()
        current.save()

    lines = []
    if result.mesh_reset:
        lines.append("The server did not shut down cleanly, so the mesh was reset.")
    lines.append(f"{deployment.model_name} stopped and removed successfully")
    return {"lines": lines, "error": None}


async def _astream_stop_remove_container(container_id, truncated):
    """Stop and remove a model's container, yielding progress lines.

    Raises _StopFailed if the container could not be stopped.
    """
    from docker_control.models import ModelDeployment

    # A community bundle must be stopped through its launcher: tt-model-manager
    # SIGTERMs the server so it closes the mesh, and resets the mesh itself if docker
    # had to SIGKILL. A plain docker stop skips both and leaves the chips unusable
    # until the next board reset.
    community = await asyncio.to_thread(_community_deployment_for, container_id)
    if community is not None:
        yield f"Stopping {community.model_name} via tt-model-manager (this can take a few minutes)…"
        try:
            outcome = await asyncio.to_thread(_stop_community_deployment, community, truncated)
        except Exception as e:
            raise _StopFailed(f"Failed to stop {community.model_name}: {e}")
        for line in outcome["lines"]:
            yield line
        if outcome["error"]:
            raise _StopFailed(
                f"{outcome['error']}. The model is still running; try stopping it again."
            )
        try:
            await asyncio.to_thread(update_deploy_cache)
        except Exception:
            pass
        return

    # A v6 bundle's host server that no record leads to (its deploy was cancelled, or
    # its record is gone) is no container, so docker would call it already stopped
    # while it kept its chips. It is stopped through tt-model-manager by its bundle.
    server = await asyncio.to_thread(_host_server_for, container_id)
    if server is not None:
        yield f"Stopping {server['name']} via tt-model-manager (this can take a few minutes)…"
        error = await asyncio.to_thread(stop_host_server, server)
        if error:
            raise _StopFailed(f"{error}. The model is still running; try stopping it again.")
        try:
            await asyncio.to_thread(update_deploy_cache)
        except Exception:
            pass
        yield f"{server['name']} stopped and removed successfully"
        return

    def _mark_stopped():
        from django.utils import timezone
        deployment = ModelDeployment.objects.filter(container_id=container_id).first()
        if not deployment:
            return "No deployment record found — continuing"
        # Decide whether this is a user-initiated stop or the removal of a model that already died. The stored status can't be trusted: a model
        # The only reliable signal is whether the container is actually alive right now.
        alive = _container_liveness(container_id, truncated)

        # The user pressed stop — that much is a fact regardless of what we can
        # observe, and it keeps a later death from being reported as unexpected.
        deployment.stopped_by_user = True

        if alive is None:
            # We could not observe the container, and the stop below may fail for
            # the same reason. Writing a terminal status here would free the chip
            # slot while the container may still hold that chip and port — exactly
            # the collision this change exists to prevent. Leave the status alone:
            # if the stop does succeed, the canonical reconcile demotes the record
            # once the container is actually gone, and if it fails the record still
            # reflects a model that is really there.
            logger.info(
                f"Liveness of {truncated} could not be determined; leaving status "
                f"'{deployment.status}' until the container can be observed"
            )
            deployment.save()
            return f"Recorded stop intent for {truncated} (status unchanged — Docker unreachable)"

        if alive:
            # The user stopped a still-running model.
            deployment.status = "stopped"
        elif deployment.status not in ("exited", "dead", "failed"):
            # It terminated on its own but the status doesn't already reflect a death. Record it as dead so Deployment History shows "Died Unexpectedly" rather than "Stopped by User".
            deployment.status = "dead"
        if not deployment.stopped_at:
            deployment.stopped_at = timezone.now()
        deployment.save()
        return f"Marked deployment {truncated} as stopped in database"

    try:
        yield await asyncio.to_thread(_mark_stopped)
    except Exception as e:
        yield f"Warning: failed to update deployment record: {e}"

    yield f"Sending stop signal to container {truncated}…"
    docker_client = get_docker_client()
    container_gone = False
    try:
        stop_result = await asyncio.to_thread(docker_client.stop_container, container_id)
    except Exception as e:
        # A genuine 404 means the container is already gone — not an error. Match
        # on the response status, never on str(e): connection-error reprs embed a
        # memory address that can contain "404" by chance.
        if http_status_of(e) == 404:
            container_gone = True
            yield "Container already stopped"
        else:
            yield f"Error stopping container: {e}"
            raise _StopFailed(f"Failed to stop container {truncated}")
    else:
        stop_status = stop_result.get("status", "unknown")
        yield f"Stop result: {stop_status}"
        if stop_status != "success":
            raise _StopFailed(
                f"Failed to stop container: {stop_result.get('message', 'unknown error')}"
            )

    if not container_gone:
        yield f"Cleaning up container {truncated}…"
        try:
            await asyncio.to_thread(docker_client.remove_container, container_id, True)
            yield "Container removed"
        except Exception:
            yield "Container already removed"

    try:
        await asyncio.to_thread(update_deploy_cache)
    except Exception:
        pass

    yield f"Container {truncated} stopped and removed successfully"


# Held around every tt-smi reset, and around a stop's choice of chips to reset,
# so two stops on one card or a stop and a board reset never overlap. All reset
# paths run on uvicorn's single event loop.
_CHIP_RESET_LOCK = asyncio.Lock()


async def _astream_tt_smi_reset(device_ids, *, force_refresh, announce_success=False):
    """Run `tt-smi -r [ids]` (whole board when empty), streaming its output.

    A single batched invocation resets all of the given chips at once, which is
    safer than resetting each chip in a loop. Yields ("log", line) per output
    line, then ("ok", succeeded) once. Marks the resetting cache state before and
    clears it after; refreshes the tt-smi cache on success only when force_refresh.

    A failed reset is always added to the notifications feed. Success is only when
    ``announce_success`` is set: a reset the user asked for, not the one that follows
    every model stop.
    """
    ansi_re = re.compile(r'\x1b\[[0-9;]*m|\|[0-9;]*m')
    id_args = [str(d) for d in device_ids]
    label = ", ".join(id_args) if id_args else "board"
    command = " ".join(["tt-smi", "-r", *id_args])
    line_timeout = max(90, 30 * len(device_ids))  # allow longer gaps on bigger boards

    await asyncio.to_thread(SystemResourceService.set_resetting_state)

    MAX_ATTEMPTS = 2
    reset_ok = False
    for attempt in range(1, MAX_ATTEMPTS + 1):
        yield ("log", f"Running {command} (attempt {attempt}/{MAX_ATTEMPTS})…")
        try:
            proc = await asyncio.create_subprocess_exec(
                "tt-smi", "-r", *id_args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                stdin=asyncio.subprocess.DEVNULL,
            )
            try:
                while True:
                    raw = await asyncio.wait_for(proc.stdout.readline(), timeout=line_timeout)
                    if not raw:
                        break
                    line = ansi_re.sub("", raw.decode("utf-8", errors="replace")).strip()
                    if line:
                        yield ("log", line)
                await asyncio.wait_for(proc.wait(), timeout=10)
            except asyncio.TimeoutError:
                yield ("log", f"Reset of {label} timed out after {line_timeout}s")
                try:
                    proc.terminate()
                    await asyncio.sleep(2)
                    proc.kill()
                except Exception:
                    pass
            returncode = proc.returncode if proc.returncode is not None else -1
        except Exception as exc:
            yield ("log", str(exc))
            returncode = -1

        if returncode == 0:
            reset_ok = True
            yield ("log", f"Device(s) {label} reset succeeded on attempt {attempt}")
            break
        yield ("log", f"Reset of {label} attempt {attempt} failed (exit code {returncode})")

    await asyncio.to_thread(SystemResourceService.clear_device_state_cache)
    if not reset_ok or announce_success:
        await asyncio.to_thread(notify_reset, reset_ok, device_ids)
    if reset_ok and force_refresh:
        try:
            await asyncio.to_thread(SystemResourceService.force_refresh_tt_smi_cache)
            yield ("log", "tt-smi cache refreshed")
        except Exception as e:
            yield ("log", f"Warning: tt-smi cache refresh failed: {e}")

    yield ("ok", reset_ok)


async def _astream_reset_phase(
    device_ids, *, force_refresh, success_msg, partial_msg, announce_success=False
):
    """Stream a reset as SSE `resetting` logs followed by a `complete` event."""
    reset_ok = False
    async for kind, payload in _astream_tt_smi_reset(
        device_ids, force_refresh=force_refresh, announce_success=announce_success
    ):
        if kind == "log":
            yield _sse_event({"type": "log", "step": "resetting", "message": payload})
        else:
            reset_ok = payload
    yield _sse_event({
        "type": "complete",
        "status": "success" if reset_ok else "partial",
        "message": success_msg if reset_ok else partial_msg,
    })


class StopStreamView(View):
    """Stream a model stop/delete as Server-Sent Events.

    Stops and removes the container, then resets the chips it occupied. Pass
    ``?skip_device_reset=true`` to stop only (used when a whole-board reset runs
    afterwards, e.g. "reset all"). Async so yields flush through uvicorn's event
    loop instead of being batched.
    """

    async def get(self, request, container_id, *args, **kwargs):
        skip_device_reset = request.GET.get("skip_device_reset", "false").lower() == "true"

        async def generate():
            yield "retry: 1000\n\n"
            truncated = container_id[:12]
            try:
                # Step 1: stop and remove the container.
                yield _sse_event({"type": "step", "step": "deleting", "message": f"Stopping model {truncated}…"})
                try:
                    async for msg in _astream_stop_remove_container(container_id, truncated):
                        yield _sse_event({"type": "log", "step": "deleting", "message": msg})
                except _StopFailed as e:
                    yield _sse_event({"type": "complete", "status": "error", "message": str(e)})
                    return

                # Stop-only: leave the chips for a later whole-board reset.
                if skip_device_reset:
                    await asyncio.to_thread(SystemResourceService.force_refresh_tt_smi_cache)
                    yield _sse_event({"type": "complete", "status": "success", "message": f"Model {truncated} stopped"})
                    return

                # Step 2: reset the chips this model occupied.
                device_ids = await asyncio.to_thread(_lookup_deployment_device_ids, container_id)
                if not device_ids:
                    yield _sse_event({"type": "step", "step": "resetting", "message": "Skipping device reset (no device_ids on record)"})
                    yield _sse_event({"type": "complete", "status": "success", "message": "Model deleted (no device reset performed)"})
                    return

                if _CHIP_RESET_LOCK.locked():
                    yield _sse_event({"type": "log", "step": "resetting", "message": "Waiting for another reset to finish…"})
                async with _CHIP_RESET_LOCK:
                    # Mark the board as resetting before choosing chips, so no new
                    # deploy can claim a sibling between the check and the reset.
                    await asyncio.to_thread(SystemResourceService.set_resetting_state)
                    card_ids = await asyncio.to_thread(_card_reset_device_ids, device_ids, container_id)
                    if card_ids != sorted(device_ids):
                        yield _sse_event({
                            "type": "log",
                            "step": "resetting",
                            "message": (
                                f"Also resetting idle chip(s) {', '.join(str(d) for d in card_ids if d not in device_ids)} "
                                "on the same card, so the card is reset as a whole"
                            ),
                        })
                    device_ids = card_ids

                    label = ", ".join(str(d) for d in device_ids)
                    yield _sse_event({
                        "type": "step",
                        "step": "resetting",
                        "message": f"Resetting device(s) {label}…",
                        "device_ids": device_ids,
                    })
                    async for event in _astream_reset_phase(
                        device_ids,
                        force_refresh=True,
                        success_msg=f"Model deleted and device(s) {label} reset successfully",
                        partial_msg=(
                            f"Model deleted, but reset of device(s) {label} did not complete "
                            "successfully. Manual intervention may be required."
                        ),
                    ):
                        yield event
            except Exception as e:
                # Never let the stream die without a terminal event; the client
                # treats an abrupt close as "Connection to stream lost".
                logger.error(f"Stop stream for {truncated} failed: {e}", exc_info=True)
                yield _sse_event({"type": "complete", "status": "error", "message": f"Stop failed: {e}"})

        return _sse_response(generate())


class ResetStreamView(View):
    """Stream a hardware reset (`tt-smi -r`) as Server-Sent Events.

    Resets a single chip when ``device_id`` is given, otherwise the whole board.
    """

    async def get(self, request, device_id=None, *args, **kwargs):
        device_ids = [device_id] if device_id is not None else []
        label = ", ".join(str(d) for d in device_ids) if device_ids else "board"

        async def generate():
            yield "retry: 1000\n\n"
            finished = False  # the reset phase ran and recorded its own notification
            try:
                yield _sse_event({"type": "step", "step": "resetting", "message": f"Resetting {label}…"})
                if _CHIP_RESET_LOCK.locked():
                    yield _sse_event({"type": "log", "step": "resetting", "message": "Waiting for another reset to finish…"})
                async with _CHIP_RESET_LOCK:
                    async for event in _astream_reset_phase(
                        device_ids,
                        force_refresh=False,
                        success_msg=f"Reset of {label} completed successfully",
                        partial_msg=f"Reset of {label} did not complete successfully. Manual intervention may be required.",
                        announce_success=True,
                    ):
                        yield event
                finished = True
            except Exception as e:
                if not finished:
                    await asyncio.to_thread(notify_reset, False, device_ids)
                # Always emit a terminal event so the client never sees an abrupt
                # close ("Connection to stream lost") on an unexpected failure.
                logger.error(f"Reset stream for {label} failed: {e}", exc_info=True)
                yield _sse_event({"type": "complete", "status": "error", "message": f"Reset failed: {e}"})

        return _sse_response(generate())


# --- Whole-board "Reset All" as a background job (no SSE) ----------------------
#
# A multi-model board reset used to run as N concurrent `stop/stream` EventSources
# followed by a `reset_board/stream`; any one stream closing surfaced as
# "Connection to stream lost." and aborted the reset before `tt-smi -r` ran.
# Instead, the reset now runs as a detached task: the frontend starts it with one
# POST and polls /reset_all/status/. No EventSource → that failure mode is gone.
# Progress is persisted to a small JSON file on the shared backend volume so a
# status poll served by any uvicorn worker observes the same state.

_RESET_ALL_STATE_PATH = Path(backend_config.backend_cache_root) / "reset_all_status.json"
_reset_all_write_lock = threading.Lock()
_reset_all_task = None  # holds a reference so the detached task isn't garbage-collected


def _reset_all_read_state():
    try:
        with open(_RESET_ALL_STATE_PATH) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def _reset_all_write_state(state):
    from django.utils import timezone
    state["updated_at"] = timezone.now().isoformat()
    tmp = _RESET_ALL_STATE_PATH.with_name(_RESET_ALL_STATE_PATH.name + ".tmp")
    with _reset_all_write_lock:
        with open(tmp, "w") as f:
            json.dump(state, f)
        os.replace(tmp, _RESET_ALL_STATE_PATH)


async def _run_reset_all_job():
    """Stop every deployed model (verified), then reset the whole board.

    Reuses the same building blocks the per-model SSE delete path uses, writing
    progress to the shared state file after each step.
    """
    from django.utils import timezone
    state = {
        "step": "deleting",
        "logs": [],
        "done": False,
        "ok": False,
        "error": None,
        "deleted": [],
        "remaining": [],
        "started_at": timezone.now().isoformat(),
    }

    def _log(message):
        state["logs"].append(message)
        _reset_all_write_state(state)

    _reset_all_write_state(state)
    notified = False  # whether this job's outcome is already in the notifications feed
    try:
        # Phase 1: stop & remove every deployed model, then verify and retry any
        # survivors so a model is never left running.
        targets = await asyncio.to_thread(get_container_status)
        names = {cid: info.get("name", cid[:12]) for cid, info in targets.items()}
        _log(f"Stopping {len(targets)} deployed model(s)…")
        for cid in list(targets):
            try:
                async for msg in _astream_stop_remove_container(cid, cid[:12]):
                    _log(msg)
            except _StopFailed as e:
                _log(f"{names.get(cid, cid[:12])}: {e}")

        MAX_ROUNDS = 3
        remaining = await asyncio.to_thread(get_container_status)
        for round_no in range(1, MAX_ROUNDS + 1):
            if not remaining:
                break
            _log(f"{len(remaining)} model(s) still present; retry {round_no}/{MAX_ROUNDS}…")
            for cid in list(remaining):
                names.setdefault(cid, remaining[cid].get("name", cid[:12]))
                try:
                    async for msg in _astream_stop_remove_container(cid, cid[:12]):
                        _log(msg)
                except _StopFailed as e:
                    _log(f"{names.get(cid, cid[:12])}: {e}")
            remaining = await asyncio.to_thread(get_container_status)

        state["remaining"] = [info.get("name", cid[:12]) for cid, info in remaining.items()]
        state["deleted"] = [n for cid, n in names.items() if cid not in remaining]
        if remaining:
            state["step"] = "done"
            state["done"] = True
            state["ok"] = False
            state["error"] = "Could not delete: " + ", ".join(state["remaining"])
            _reset_all_write_state(state)
            notified = True
            await asyncio.to_thread(
                notify_reset, False, (), "Some models could not be stopped: " + ", ".join(state["remaining"])
            )
            return

        # Phase 2: reset the whole board (only once every model is gone).
        state["step"] = "resetting"
        _log("All models stopped — resetting board…")
        reset_ok = False
        async with _CHIP_RESET_LOCK:
            async for kind, payload in _astream_tt_smi_reset([], force_refresh=True, announce_success=True):
                if kind == "log":
                    _log(payload)
                else:
                    reset_ok = bool(payload)
                    notified = True

        state["step"] = "done"
        state["done"] = True
        state["ok"] = reset_ok
        if not reset_ok:
            state["error"] = "Board reset did not complete successfully. Manual intervention may be required."
        _reset_all_write_state(state)
    except Exception as e:
        logger.exception("reset_all job failed")
        if not notified:
            await asyncio.to_thread(notify_reset, False)
        state["step"] = "done"
        state["done"] = True
        state["ok"] = False
        state["error"] = f"Reset failed: {e}"
        _reset_all_write_state(state)


@method_decorator(csrf_exempt, name="dispatch")
class StartResetAllView(View):
    """Start a whole-board reset (stop all models, then `tt-smi -r`) as a detached
    background job. Returns immediately; progress is read via ResetAllStatusView."""

    async def post(self, request, *args, **kwargs):
        global _reset_all_task
        # Idempotent: if a reset is already in flight (fresh, not-done state),
        # don't launch a second `tt-smi -r`.
        existing = await asyncio.to_thread(_reset_all_read_state)
        if existing is not None and not existing.get("done"):
            from django.utils import timezone
            from django.utils.dateparse import parse_datetime
            updated = parse_datetime(existing.get("updated_at") or "")
            if updated is not None and (timezone.now() - updated).total_seconds() < 120:
                return JsonResponse({"status": "already_running"}, status=202)
        _reset_all_task = asyncio.create_task(_run_reset_all_job())
        return JsonResponse({"status": "started"}, status=202)


class ResetAllStatusView(View):
    """Return the current whole-board reset progress snapshot."""

    def get(self, request, *args, **kwargs):
        state = _reset_all_read_state()
        if state is None:
            return JsonResponse({
                "step": "idle", "logs": [], "done": True, "ok": True,
                "error": None, "deleted": [], "remaining": [],
            })
        return JsonResponse(state)


class AvailableDevicesView(APIView):
    """Get list of available Tenstorrent devices on the system"""

    def get(self, request, *args, **kwargs):
        import glob

        devices = []

        # Check for Tenstorrent devices in /dev/tenstorrent/ (devices 0-3)
        device_paths = sorted(glob.glob("/dev/tenstorrent/[0-3]"))

        for device_path in device_paths:
            try:
                device_id = int(os.path.basename(device_path))
                devices.append({
                    "id": device_id,
                    "path": device_path,
                    "available": os.access(device_path, os.R_OK | os.W_OK)
                })
            except (ValueError, OSError) as e:
                logger.warning(f"Error checking device {device_path}: {e}")

        return Response({
            "devices": devices,
            "count": len(devices)
        }, status=status.HTTP_200_OK)


def _infer_model_type(hf_id: str) -> str:
    """Best-effort model_type from an hf_model_id. This is only a prefill hint;
    registration still catalog-corrects the type on submit."""
    lower = hf_id.lower()
    # TTS before speech_recognition: names like "speecht5_tts" contain "speech".
    if any(x in lower for x in ["xtts", "-tts-", "_tts", "tts_", "bark", "speecht5", "fastspeech"]):
        return "tts"
    if any(x in lower for x in ["whisper", "wav2vec", "asr", "speech-to-text", "stt"]):
        return "speech_recognition"
    if any(x in lower for x in ["llava", "clip", "idefics", "vision", "blip"]):
        return "vlm"
    if any(x in lower for x in ["stable-diffusion", "sdxl", "dall-e"]):
        return "image_generation"
    if any(x in lower for x in ["-e5-", "/e5-", "gte-", "bge-", "embed", "sentence-t5"]):
        return "embedding"
    return "chat"


# Keyword -> model_type, applied to a container's name/image when the model has
# no HF id to infer from. Ordered: earlier entries win (a "*_tts" name contains
# "speech", so TTS must be tested before speech recognition).
_IMAGE_TYPE_HINTS = (
    (("-tts-", "_tts", "tts-", "tts_", "xtts", "bark", "speecht5", "fastspeech"), "tts"),
    (("whisper", "wav2vec", "-asr", "speech-recognition", "speech_recognition", "-stt"), "speech_recognition"),
    (("llava", "idefics", "vision", "blip", "-vl-", "-vl:"), "vlm"),
    (("stable-diffusion", "sdxl", "flux", "image-generation"), "image_generation"),
    (("yolo", "objdetection", "object-detection"), "object_detection"),
    (("wan2", "video-generation", "mochi"), "video_generation"),
    (("embed", "-e5-", "bge-", "gte-"), "embedding"),
    (("vllm", "llama", "qwen", "mistral", "gemma", "phi-", "deepseek"), "chat"),
)


def _infer_model_type_from_container(container_info: dict) -> str:
    """Best-effort model_type from a container's name and image, for models with
    no HF id to go on. Returns "" when nothing recognisable is found — unlike
    _infer_model_type there is no chat default, because a wrong guess here would
    offer an interaction page that cannot work."""
    config_image = (container_info.get("Config") or {}).get("Image")
    haystack = " ".join(
        str(v or "").lower()
        for v in (
            container_info.get("name"),
            container_info.get("image"),
            container_info.get("image_name"),
            config_image,
        )
    )
    for keywords, model_type in _IMAGE_TYPE_HINTS:
        if any(kw in haystack for kw in keywords):
            return model_type
    return ""


def _parse_vllm_logs(text: str) -> dict:
    """Extract the model id and serving port from vLLM startup log lines."""
    result = {}
    m = re.search(r"\bmodel='([^']+)'", text)
    if m:
        result["hf_model_id"] = m.group(1)
        result["model_type"] = _infer_model_type(m.group(1))
    m = re.search(r"Uvicorn running on http://[^:]+:(\d+)", text, re.IGNORECASE)
    if m:
        result["port"] = int(m.group(1))
    return result


def _first_host_port(container_info: dict):
    """First published host port for the container (what the backend can reach
    via host.docker.internal), across the shapes get_container may return."""
    sources = [
        (container_info.get("NetworkSettings") or {}).get("Ports"),
        container_info.get("ports"),
        container_info.get("port_bindings"),
    ]
    for src in sources:
        if isinstance(src, dict):
            for _cport, binds in src.items():
                if isinstance(binds, list) and binds and isinstance(binds[0], dict):
                    hp = binds[0].get("HostPort")
                    if hp:
                        try:
                            return int(hp)
                        except (TypeError, ValueError):
                            pass
    return None


def _hf_from_container(container_info: dict):
    """The HuggingFace model id declared by the container itself — the `--model`
    launch arg (vLLM/tt-inference-server) or a MODEL* env var. Authoritative and
    needs no network, so it works even when /v1/models is auth-gated."""
    v = _find_arg_value(_cmd_tokens(container_info), _MODEL_ARG)
    if v:
        return v
    env = _container_env(container_info)
    for key in ("HF_MODEL_ID", "MODEL_ID", "MODEL_NAME", "MODEL", "HF_MODEL"):
        val = env.get(key)
        if val and "/" in val:  # looks like an org/name HF id, not a bare label
            return val
    # No org/repo-shaped value anywhere -- fall back to a bare MODEL/MODEL_ID, the
    # tt-media-server launch convention for forge/media models (e.g. MODEL=bge-m3,
    # MODEL=Qwen3-Embedding-4B). Lower confidence than the slash-shaped pass above,
    # but still a real identity from the container itself, not a guess.
    for key in ("MODEL_ID", "MODEL"):
        val = env.get(key)
        if val:
            return val
    return None


def _detect_served_api(host_port) -> dict:
    """Read a container's OpenAPI document and report the API it actually serves.

    Returns {"routes": [...], "service_route": str, "model_type": str} for a
    container whose served routes identify a contract TT Studio can drive, else
    whatever subset could be determined ({} when the container has no OpenAPI doc).

    This is the strongest identity signal available and needs no name heuristics:
    a server that answers on ``/generate`` + ``/jobs/<id>/image`` is an image
    generator whatever its weights are called, and one that serves no route we
    recognise is not something we should offer an interaction page for.
    """
    if not host_port:
        return {}
    try:
        resp = requests.get(
            f"http://host.docker.internal:{host_port}/openapi.json", timeout=3
        )
        resp.raise_for_status()
        paths = resp.json().get("paths") or {}
    except Exception:
        return {}

    result = {"routes": sorted(paths)}

    # Image dialects are the case where the served route genuinely diverges from
    # the per-type convention, so consult the dialect table rather than
    # duplicating its route knowledge here.
    try:
        from model_control.image_dialects import dialect_from_openapi

        dialect = dialect_from_openapi(paths)
    except Exception:
        dialect = None
    if dialect is not None:
        result["service_route"] = dialect.submit_route
        result["model_type"] = "image_generation"
        return result

    # Otherwise fall back to the routes that identify the remaining types.
    for route, model_type in (
        ("/v1/chat/completions", "chat"),
        ("/v1/audio/transcriptions", "speech_recognition"),
        ("/v1/audio/speech", "tts"),
        ("/v1/videos/generations", "video_generation"),
        ("/objdetection_v2", "object_detection"),
        ("/v1/embeddings", "embedding"),
    ):
        if route in paths:
            result["service_route"] = route
            result["model_type"] = model_type
            break
    return result


def _detect_model_info(docker_client, container_id, container_info=None) -> dict:
    """Detect {hf_model_id, model_type, port, source} for a running container.

    Sources, most authoritative first: the container's own `--model` arg / MODEL
    env, then its live /v1/models endpoint (via the published host port), then a
    vLLM log scrape. Returns {} when nothing could be detected. Shared by the
    detect endpoint and the register flow so both derive identity the same way.
    """
    if container_info is None:
        try:
            container_info = docker_client.get_container(container_id)
        except Exception:
            container_info = {}

    result = {}
    host_port = _first_host_port(container_info)
    if host_port:
        result["port"] = host_port

    hf = _hf_from_container(container_info)
    if hf:
        result["hf_model_id"] = hf
        result["source"] = "container"

    # Live /v1/models is authoritative when reachable (unauth'd); fills/overrides.
    # Exception: tt-media-server's non-LLM services (embedding, CNN, etc.) report
    # settings.model_weights_path here instead of a clean id when SERVED_MODEL_NAME
    # isn't set at launch -- an absolute path, never a real "org/repo" HF id. Don't
    # let that clobber a real identity already found from the container itself.
    if host_port:
        try:
            api_resp = requests.get(
                f"http://host.docker.internal:{host_port}/v1/models", timeout=2
            )
            model_id = api_resp.json().get("data", [{}])[0].get("id")
            if model_id and not model_id.startswith("/"):
                result["hf_model_id"] = model_id
                result["source"] = "api"
        except Exception:
            pass

    # Last resort: scrape startup logs.
    if not result.get("hf_model_id"):
        try:
            log_lines = docker_client.tail_logs(container_id, tail=300, timeout=6.0)
        except Exception:
            log_lines = []
        parsed = _parse_vllm_logs("\n".join(log_lines))
        if parsed.get("hf_model_id"):
            result["hf_model_id"] = parsed["hf_model_id"]
            result.setdefault("source", "logs")
        if parsed.get("port") and not result.get("port"):
            result["port"] = parsed["port"]

    # What the container serves beats what its weights are named: a DiT image
    # server and a vLLM chat server can both be called "<org>/<model>", but they
    # do not expose the same routes.
    served = _detect_served_api(host_port)
    if served.get("model_type"):
        result["model_type"] = served["model_type"]
        result["service_route"] = served["service_route"]
        result.setdefault("source", "openapi")
        return result

    if result.get("hf_model_id"):
        result["model_type"] = _infer_model_type(result["hf_model_id"])
    else:
        # No model id anywhere — the container's name/image is all that's left.
        # Registration applies the same fallback, so the form shows what it will do.
        inferred = _infer_model_type_from_container(container_info)
        if inferred:
            result["model_type"] = inferred
    return result


class DetectModelFromLogsView(APIView):
    """Return model info (hf_model_id, model_type, port) auto-detected from a
    running container's logs / live /v1/models endpoint, to prefill the register
    form. Registration derives the same fields server-side, so this is UX sugar.
    """

    def get(self, request, container_id, *args, **kwargs):
        return Response(
            _detect_model_info(get_docker_client(), container_id),
            status=status.HTTP_200_OK,
        )
