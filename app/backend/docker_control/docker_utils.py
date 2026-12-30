# SPDX-License-Identifier: Apache-2.0
#
# SPDX-FileCopyrightText: © 2024 Tenstorrent AI ULC

# docker_control/docker_utils.py
import contextlib
import copy
import json
import os
import pickle
import re
import signal
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional
from urllib.parse import urlunsplit

import requests
from board_control.services import SystemResourceService
from django.core.cache import caches
from django.core.cache.backends.locmem import LocMemCache
from shared_config.backend_config import backend_config
from shared_config.coding_agent_config import has_thinking_toggle, is_coding_agent_eligible
from shared_config.device_config import DeviceConfigurations
from shared_config.community_model_config import (
    community_impl_from_deployment,
    parse_community_model_id,
)
from shared_config.external_model_config import build_external_model_impl
from shared_config.logger_config import get_logger
from shared_config.model_config import (
    _impl_selector,
    model_implmentations,
    pick_impl_for_container,
)
from shared_config.model_overrides import (
    MEDIA_IMAGE_OVERRIDES as _MEDIA_IMAGE_OVERRIDES,
    TRACE_REGION_OVERRIDES as _TRACE_REGION_OVERRIDES,
    VLLM_MESH_SPEC_FALLBACK as _VLLM_MESH_SPEC_FALLBACK,
)
from shared_config.model_type_config import ModelTypes
from shared_config.training_volume import (
    TRAINING_VOLUME_SUBDIR,
    ensure_training_volume_dir,
)
from docker_control.artifact_resolution import (
    resolve_artifact_ref,
    resolve_override_docker_image,
    training_image_override,
)
from docker_control.docker_control_client import (
    get_docker_client,
    is_service_unreachable,
)
from docker_control.models import ModelDeployment
from docker_control.tt_model_client import bare_metal_servers

CONFIG_PATH = Path(backend_config.backend_cache_root).joinpath("tenstorrent", "reset_config.json")
logger = get_logger(__name__)
logger.info(f"importing {__name__}")

# Deployment timeout: 5 hours to allow for large model downloads
DEPLOYMENT_TIMEOUT_SECONDS = 5 * 60 * 60  # 5 hours

FASTAPI_BASE_URL = backend_config.tt_inference_api_url

# Shared host-volume subdirectory (under the TT-Studio persistent volume) that
# training deploys bind-mount via --host-volume.
TRAINING_HOST_VOLUME_SUBDIR = TRAINING_VOLUME_SUBDIR


def get_training_host_volume(*, strict: bool = False) -> str:
    """
    Host path passed to run.py as --host-volume for training deploys.
    """
    ensure_training_volume_dir(
        backend_config.persistent_storage_volume,
        host_persistent_storage_volume=backend_config.host_peristent_storage_volume,
        strict=strict,
        log=logger,
    )
    return os.path.join(
        backend_config.host_peristent_storage_volume, TRAINING_HOST_VOLUME_SUBDIR
    )


def _poll_deployment_to_completion(job_id: str, timeout_seconds: int = DEPLOYMENT_TIMEOUT_SECONDS) -> dict:
    """Poll FastAPI /run/progress/{job_id} until the job reaches a terminal state.

    Returns the final progress dict (status=="completed") or raises RuntimeError on failure/timeout.
    """
    poll_interval = 5  # seconds between polls
    deadline = time.time() + timeout_seconds

    while time.time() < deadline:
        try:
            resp = requests.get(
                f"{FASTAPI_BASE_URL}/run/progress/{job_id}",
                timeout=10,
            )
            if resp.status_code == 200:
                progress = resp.json()
                job_status = progress.get("status")
                if job_status == "completed":
                    return progress
                if job_status in ("failed", "error"):
                    raise RuntimeError(
                        progress.get("message", f"Deployment job {job_id} failed")
                    )
                if job_status == "not_found":
                    raise RuntimeError(f"Deployment job {job_id} not found in progress store")
                logger.debug(
                    "Job %s: status=%s progress=%s%%",
                    job_id,
                    job_status,
                    progress.get("progress", 0),
                )
        except requests.exceptions.RequestException as e:
            logger.warning("Progress poll failed for job %s: %s", job_id, e)

        time.sleep(poll_interval)

    raise TimeoutError(f"Deployment job {job_id} did not complete within {timeout_seconds}s")

# Ensure the bridge network exists on startup
def _ensure_network():
    """Ensure the tt_studio_network exists via docker-control-service"""
    try:
        docker_client = get_docker_client()
        networks = docker_client.list_networks()

        network_names = [net.get("Name") for net in networks]
        if backend_config.docker_bridge_network_name not in network_names:
            docker_client.create_network(
                name=backend_config.docker_bridge_network_name,
                driver="bridge"
            )
            logger.info(f"Created Docker network via docker-control-service: {backend_config.docker_bridge_network_name}")
        else:
            logger.info(f"Docker network already exists: {backend_config.docker_bridge_network_name}")
    except Exception as e:
        logger.warning(f"Could not create Docker network: {e}")


# Initialize network on module load
_ensure_network()

# When deploying a single-chip model on a multi-chip board, the inference
# server needs the constituent single-chip device name (e.g. "n300" for one
# chip of a T3K board), not the board-level name ("t3k").
_BOARD_TO_SINGLE_CHIP_DEVICE = {
    # Multi-chip Wormhole boards → constituent N300 chip
    "T3K":    "n300",
    "T3000":  "n300",
    "N300x4": "n300",
    "N150X4": "n150",
    # Multi-chip Blackhole boards → constituent single-chip device
    "P150X4":  "p150",
    "P150X8":  "p150",
    "P300x2": "p150",   # single-chip mode only: each P300 card uses --tt-device p150
    "P300Cx4": "p150",  # single-chip mode only: each P300 card uses --tt-device p150
    # Galaxy (N300-based)
    "GALAXY":     "n300",
    "GALAXY_T3K": "n300",
    # True single-chip boards are unchanged
    "N150":  "n150",
    "N300":  "n300",
    "E150":  "e150",
    "P100":  "p100",
    "P150":  "p150",
    "P300": "p300",
    "unknown": "cpu",
}

# Wormhole mesh boards: a single-chip-capable model deploys across the whole board by
# default (--tt-device t3k, no --device-id), and the inference server selects the
# physical chips itself. The user can still pin one constituent chip (e.g. n300) via the
# advanced "1 Device" mode. Per-chip-default boards (e.g. P300x2/QB2) are intentionally
# absent so their existing per-card behavior is preserved.
WHOLE_BOARD_DEFAULT_BOARDS = {"T3K", "T3000", "N300x4", "N150X4", "GALAXY", "GALAXY_T3K"}

# Inference-server device names that denote a single chip/card (as opposed to a
# whole-board mesh like p300x2/p150x4/t3k). Only these get pinned to a device_id;
# mesh deployments let the inference server claim the full board itself.
_SINGLE_CHIP_DEVICE_NAMES = {"n150", "n300", "e150", "p100", "p150", "p300"}


def map_board_type_to_device_name(board_type):
    """Map our internal board type names to TT Inference Server device names"""
    board_to_device_map = {
        # Wormhole devices
        "N150": "n150",
        "N300": "n300",
        "E150": "e150",
        
        # Wormhole multi-device
        "N150X4": "n150x4",
        "T3000": "t3k",  # T3000 maps to t3k for TT Inference Server
        "T3K": "t3k",
        
        # Blackhole devices
        "P100": "p100",
        "P150": "p150",
        "P300": "p300",

        # Blackhole multi-device
        "P150X4": "p150x4",
        "P150X8": "p150x8",
        "P300x2": "p300x2",   # 2 cards (4 chips)
        "P300Cx4": "p300cx4",  # 4 cards (8 chips)
        
        # Galaxy systems
        "GALAXY": "galaxy",
        "GALAXY_T3K": "galaxy_t3k",
        
        "unknown": "cpu"  # Fallback to cpu for unknown boards
    }

    device_name = board_to_device_map.get(board_type, "cpu")
    logger.info(f"Mapped board type '{board_type}' to device name '{device_name}'")
    return device_name

def _run_direct_container(impl, weights_id, device_id=0, host_port=None):
    """Run a docker container directly via docker-control-service (bypasses TT Inference Server).

    Used for model types that are not managed by TT Inference Server (e.g. FACE_RECOGNITION).
    """
    try:
        logger.info(f"run_container (direct) called for {impl.model_name} with device_id={device_id}, host_port={host_port}")

        run_kwargs = copy.deepcopy(impl.docker_config)

        # Device mounts
        device_mounts = get_devices_mounts(impl, device_id=device_id)
        if device_mounts:
            run_kwargs.update({"devices": device_mounts})

        # Port mounts (use provided host_port or auto-assign)
        run_kwargs.update({"ports": get_port_mounts(impl, host_port=host_port)})

        # Bridge network
        run_kwargs.update({"network": backend_config.docker_bridge_network_name})

        # Unique container name using host port
        actual_host_port = list(run_kwargs["ports"].values())[0]
        logger.info(f"host_port for container naming: {actual_host_port}")
        run_kwargs.update({"name": f"{impl.container_base_name}_p{actual_host_port}"})
        run_kwargs.update({"hostname": f"{impl.container_base_name}_p{actual_host_port}"})

        # Environment variables
        run_kwargs["environment"]["DEVICE_ID"] = str(device_id)
        run_kwargs["environment"]["MODEL_WEIGHTS_ID"] = weights_id

        # Convert volumes: {host_path: {"bind": container_path, "mode": "rw"}}
        # → {host_path_str: container_path_str} for docker-control-service API
        volumes_raw = run_kwargs.get("volumes", {})
        volumes = {}
        if volumes_raw:
            for h_path, mount_config in volumes_raw.items():
                h_path_str = str(h_path)
                if isinstance(mount_config, dict):
                    volumes[h_path_str] = mount_config.get("bind", str(mount_config))
                else:
                    volumes[h_path_str] = str(mount_config)

        # Convert ports to int values
        ports_raw = run_kwargs.get("ports", {})
        ports = {}
        if ports_raw:
            for container_port, h_port in ports_raw.items():
                ports[str(container_port)] = int(h_port) if isinstance(h_port, (int, str)) else h_port

        # Stringify all environment variable values (PosixPath → str)
        environment = run_kwargs.get("environment", {})
        if environment:
            environment = {str(k): str(v) if v is not None else "" for k, v in environment.items()}

        api_kwargs = {
            "image": impl.image_version,
            "name": run_kwargs.get("name"),
            "command": run_kwargs.get("command"),
            "environment": environment,
            "ports": ports,
            "volumes": volumes,
            "network": run_kwargs.get("network"),
            "detach": run_kwargs.get("detach", True),
        }

        if run_kwargs.get("devices"):
            api_kwargs["devices"] = run_kwargs["devices"]
        if "hostname" in run_kwargs:
            api_kwargs["hostname"] = run_kwargs["hostname"]

        # cap_add for hugepages memory pinning
        if "cap_add" in run_kwargs:
            cap_add = run_kwargs["cap_add"]
            if isinstance(cap_add, str):
                cap_add = [cap_add]
            api_kwargs["cap_add"] = cap_add

        # shm_size for shared memory
        if "shm_size" in run_kwargs:
            api_kwargs["shm_size"] = run_kwargs["shm_size"]

        docker_client = get_docker_client()
        container_result = docker_client.run_container(**api_kwargs)
        logger.info(f"Container started via docker-control-service: {container_result}")

        if isinstance(container_result, dict) and container_result.get("status") == "error":
            return {"status": "error", "message": container_result.get("message", "Unknown error")}

        container_id = container_result.get("container_id") or container_result.get("id")
        container_name = container_result.get("container_name") or container_result.get("name")

        # Save deployment record
        try:
            if container_id:
                if isinstance(device_id, str):
                    deployment_device_ids = [int(x.strip()) for x in device_id.split(",")]
                elif isinstance(device_id, (list, tuple)):
                    deployment_device_ids = [int(x) for x in device_id]
                else:
                    deployment_device_ids = [int(device_id)]
                ModelDeployment.objects.create(
                    container_id=container_id,
                    container_name=container_name or run_kwargs.get("name"),
                    model_name=impl.model_name,
                    model_id=impl.model_id,
                    device=f"device_{device_id}",
                    device_id=deployment_device_ids[0],
                    device_ids=deployment_device_ids,
                    status="running",
                    stopped_by_user=False,
                    port=actual_host_port,
                )
                logger.info(f"Saved deployment record for {container_name} (ID: {container_id})")
        except Exception as e:
            logger.error(f"Failed to save deployment record: {e}")

        update_deploy_cache()

        return {
            "status": "success",
            "container_name": container_name,
            "container_id": container_id,
            "job_id": None,
            "api_response": container_result,
        }

    except Exception as e:
        error_msg = f"Unexpected error in _run_direct_container: {str(e)}"
        logger.error(error_msg)
        return {"status": "error", "message": error_msg}


def _supported_devices(impl):
    """Inference-server device names this model declares a model_spec for."""
    return {map_board_type_to_device_name(cfg.name) for cfg in impl.device_configurations}


def _vllm_mesh_fallback_allowed(impl):
    """True for vLLM chat models; media/forge pin to one board topology."""
    engine = getattr(impl, "inference_engine", None)
    if engine:
        return str(engine).lower() == "vllm"
    return impl.model_type == ModelTypes.CHAT


def equivalent_mesh_device(impl, device):
    """For vLLM, swap `device` for the other four-chip Blackhole spec if needed.

    Returns `device` untouched when the model already declares it, when the
    engine is not vLLM, or when no fallback spec exists. Media models such as
    FLUX keep the board's own name even if they only list the other mesh.
    """
    if not _vllm_mesh_fallback_allowed(impl):
        return device
    supported = _supported_devices(impl)
    if device in supported:
        return device
    for alt in _VLLM_MESH_SPEC_FALLBACK.get(device, ()):
        if alt in supported:
            logger.info(
                f"{impl.model_name}: no '{device}' vLLM model_spec; using "
                f"'{alt}' (four-chip Blackhole mesh fallback)"
            )
            return alt
    return device


def vllm_mesh_fallback_fits(impl, board_type):
    """True when a vLLM model has no native spec for `board_type` but does for
    the other four-chip Blackhole mesh, so the catalog can still offer it."""
    if not _vllm_mesh_fallback_allowed(impl):
        return False
    board_device = map_board_type_to_device_name(board_type)
    supported = _supported_devices(impl)
    if board_device in supported:
        return False
    return any(alt in supported for alt in _VLLM_MESH_SPEC_FALLBACK.get(board_device, ()))


def claims_whole_board(device, board_device):
    """True when `device` takes every chip: the board's own name or a vLLM fallback."""
    return device == board_device or device in _VLLM_MESH_SPEC_FALLBACK.get(
        board_device, ()
    )


def trace_region_override(model_name, device):
    """Forced trace region size (bytes) for this pair, or None."""
    size = _TRACE_REGION_OVERRIDES.get((model_name, device))
    if size:
        logger.info(f"{model_name} on {device}: forcing trace_region_size {size} B")
    return size


def media_image_override(model_name, device):
    """Docker image to force for this model/device pair, or None.

    Shared by run_container and the media pre-pull resolver so the image whose
    download the UI reports progress for is the image the deploy actually runs.
    """
    image = _MEDIA_IMAGE_OVERRIDES.get(
        (model_name, device)
    ) or _MEDIA_IMAGE_OVERRIDES.get((model_name, "*"))
    if image:
        logger.info(f"{model_name} on {device}: pinning docker image {image}")
    return image


def infer_inference_server_device(impl, board_type=None, device_ids=None):
    """The inference-server device name (n150/p300/…) for `impl`. Single source of
    truth shared by run_container and the pre-pull image resolver so they never
    disagree on which model_spec (and therefore which image) the deploy uses.

    `device_ids` is accepted for call-site symmetry but no longer affects the
    result (training is always pinned to a single p150 chip)."""
    from shared_config.model_config import infer_chips_required
    if board_type is None:
        board_type = detect_board_type()
    chips_required = infer_chips_required(impl.device_configurations)
    board_device = map_board_type_to_device_name(board_type)
    if chips_required == 1:
        device = _BOARD_TO_SINGLE_CHIP_DEVICE.get(board_type, "cpu")
        # A constituent single-chip device (e.g. p150 on a P300x2 board) is only valid
        # if the model actually declares support for it. Media models like FLUX have no
        # p150 spec — only the whole-board mesh (p300x2). When the single chip isn't a
        # supported device for this model but the whole board is, deploy on the board mesh.
        supported = _supported_devices(impl)
        if device not in supported and board_device in supported:
            device = board_device
    else:
        device = board_device
        device = equivalent_mesh_device(impl, device)
    # LoRA training is single-chip only upstream, so always pin it to one p150
    # chip.
    if impl.model_type == ModelTypes.TRAINING and "p150" in _supported_devices(impl):
        device = "p150"
    # Speech models need a single n150-class chip even on n300-based boards.
    if impl.model_type in [ModelTypes.TTS, ModelTypes.SPEECH_RECOGNITION]:
        if device == "n300" and board_type in {"T3K", "T3000", "N300x4", "GALAXY", "GALAXY_T3K"}:
            device = "n150"
    return device


def deploys_whole_board(impl, board_type=None):
    """True when the inference server claims the entire board for this model, so
    every chip slot must be reserved and recorded.

    A model occupies the whole board whenever it resolves to a mesh device rather
    than a single chip — this covers genuinely multi-chip models and media models
    like FLUX that have no single-chip spec on a multi-chip board (e.g. p300x2),
    even though `infer_chips_required` reports 1. Mirrors the device_id gate in
    run_container, which omits device_id for exactly these mesh deployments."""
    return infer_inference_server_device(impl, board_type) not in _SINGLE_CHIP_DEVICE_NAMES



CUSTOM_WEIGHTS_NAMESPACE = "tt-studio-finetuned"


def derive_custom_weights_label(host_weights_dir) -> Optional[str]:
    """Namespace a merged-checkpoint directory into a --custom-weights label.

    Uniqueness already comes from the directory name (a merge-job uuid4), so this
    only prefixes the namespace and clamps the charset. The clamp matters because
    the inference server turns the label's basename into model_name and builds the
    docker volume name from it — and merged_models/ entries can be renamed by hand.
    """
    if not host_weights_dir:
        return None
    dir_name = os.path.basename(os.path.normpath(str(host_weights_dir)))
    safe = re.sub(r"[^a-zA-Z0-9_.-]", "-", dir_name)
    return f"{CUSTOM_WEIGHTS_NAMESPACE}/{safe}"


def run_container(impl, weights_id, device_id=0, host_port=None, use_image_override=True, force_full_board=False, host_weights_dir=None):
    """Run a docker container.

    For FACE_RECOGNITION model type, uses docker-control-service directly.
    For all other model types, uses TT Inference Server API.

    force_full_board: opt-in whole-board mesh deploy for a model whose default is
    single-chip via a runtime_model_spec_overrides entry (see
    shared_config.model_config.ModelImpl and
    sync_models_from_inference_server.STUDIO_CHIP_TIER_MODELS), but which
    also has a genuine, already-working whole-board spec upstream (e.g.
    Qwen3-Embedding-0.6B/4B and bge-m3 on P300x2, at 4x throughput). Set by
    docker_control.views.DeployView from the request's force_full_board flag,
    gated to models it actually applies to. Bypasses the single-chip override
    entirely: device resolves to the board mesh name, so runtime_model_spec_json
    is never set below and normal (already-working) spec resolution runs instead.
    """
    # Face recognition bypasses TT Inference Server — deploy via docker-control-service
    if impl.model_type == ModelTypes.FACE_RECOGNITION:
        return _run_direct_container(impl, weights_id, device_id=device_id, host_port=host_port)

    try:
        logger.info(f"Calling TT Inference Server API")
        logger.info(f"run_container called for {impl.model_name}")

        # Determine the correct inference-server device name.
        # A single-chip model on a multi-chip board (e.g. Llama-8B on T3K)
        # must use the constituent chip device ("n300"), not the board device
        # ("t3k"). We use chips_required + board_type to pick the right name.
        from shared_config.model_config import infer_chips_required
        board_type = detect_board_type()
        if force_full_board:
            chips_required = 4
            device = map_board_type_to_device_name(board_type)
        else:
            chips_required = infer_chips_required(impl.device_configurations)
            device = infer_inference_server_device(impl, board_type, device_ids=device_id)
            # Card-pair promotion: a model with a P300 (2-chip) override spec that's
            # asked for an explicit 2-slot device_id forming one physical P300 card
            # ((0,1) or (2,3)) runs as that one card, not two independent p150 chips.
            # Gated on the override existing so this never touches ordinary
            # single-chip models -- see STUDIO_CHIP_TIER_MODELS.
            requested_ids = [x.strip() for x in str(device_id).split(",") if x.strip() != ""]
            if (
                device == "p150"
                and board_type == "P300x2"
                and len(requested_ids) == 2
                and sorted(int(x) for x in requested_ids) in ([0, 1], [2, 3])
                and "p300" in {k.lower() for k in (impl.runtime_model_spec_overrides or {})}
            ):
                device = "p300"
                chips_required = 2
        logger.info(
            f"Device name '{device}' for {impl.model_name} "
            f"(board={board_type}, chips_required={chips_required}, force_full_board={force_full_board})"
        )

        # Create payload for the API call
        payload = {
            "model": impl.model_name,
            "workflow": "server",  # Default workflow for container runs
            "device": device,  # Use mapped device name
            "docker_server": True,
            "container_name": impl.deployment_container_name,
        }

        # device_id may be a comma-separated string (e.g. "0,1") for multi-chip
        # single-card deployments; use the first slot for chip pinning below.
        primary_device_id = int(str(device_id).split(",")[0].strip())
        service_port = get_next_service_port()
        if service_port is None:
            raise RuntimeError(
                "No free host port available for the model server. "
                "Stop an unused deployment and try again."
            )
        payload["service_port"] = str(service_port)

        # Pin to a specific chip slot only for single-chip models. For multi-chip
        # single-card mode (chips_required == 1 with an explicit slot list) this is a
        # comma-separated string the inference server passes as --device-id 0,1.
        #
        # Whole-board mesh deployments resolve `device` to the board device name
        # (e.g. p300x2/p150x4/p150x8/t3k/galaxy); the inference server claims the full
        # mesh itself. Passing a single device_id would wrongly pin the mesh to one chip
        # and crash on mesh init. We gate on the resolved device name (not chips_required)
        # because a model with no single-chip spec — e.g. FLUX, which only supports the
        # p300x2 mesh — resolves to a mesh device even when chips_required == 1. Mirror the
        # CHAT path, which omits device_id for whole-board p300x2 deployments.
        if device in _SINGLE_CHIP_DEVICE_NAMES:
            payload["device_id"] = str(device_id)

        # A model with no upstream ModelConfigs entry for this device (e.g. it only
        # ships a multi-chip mesh spec, but genuinely runs on one chip -- see
        # sync_models_from_inference_server.STUDIO_CHIP_TIER_MODELS) needs a
        # hand-authored spec file: run.py's own spec resolution hard-rejects an
        # undeclared (model, device) pair before any override flag ever runs, and
        # --runtime-model-spec-json is the documented bypass -- it's used as-is, so
        # override_tt_config below would be silently ignored and is skipped.
        spec_overrides = {
            k.lower(): v for k, v in (impl.runtime_model_spec_overrides or {}).items()
        }
        spec_path = spec_overrides.get(device)
        if spec_path:
            payload["runtime_model_spec_json"] = str(
                Path(backend_config.host_tt_studio_root) / spec_path
            )
            logger.info(f"Using hand-authored runtime model spec for {impl.model_name} on {device}: {spec_path}")
        else:
            # The inference server merges override_tt_config over the spec's, key by key.
            trace_region_size = trace_region_override(impl.model_name, device)
            if trace_region_size:
                payload["override_tt_config"] = json.dumps(
                    {"trace_region_size": trace_region_size}
                )

        # media/forge models require skipping hw validation; vLLM models do not
        if impl.model_type != ModelTypes.CHAT:
            payload["skip_system_sw_validation"] = True

        # TEMP: disabled — do not force dev_mode for TTS / Speech Recognition
        # if impl.model_type in [ModelTypes.TTS, ModelTypes.SPEECH_RECOGNITION]:
        #     payload["dev_mode"] = True

        # TEMP: disabled — do not override docker image for QB2 media models
        # if use_image_override and impl.model_name in {"whisper-large-v3", "speecht5_tts"} and board_type == "P300x2":
        #     payload["override_docker_image"] = "ghcr.io/tenstorrent/tt-media-inference-server:qb2_launch-6900b0c-dev"

        # Training rows deploy whatever image the catalog pins (the server's own
        # training spec names a locally built tag). Otherwise, some per-device
        # model_specs resolve to an image too old to serve our requests, so force
        # the known-good one.
        pinned_image = training_image_override(impl) or media_image_override(
            impl.model_name, device
        )
        if pinned_image:
            payload["override_docker_image"] = pinned_image

        # Point this deploy at a per-model tt-inference-server build, when the
        # catalog pins one, same functionality as the CHAT path (which calls the
        # same helpers in artifact_resolution.py before start_chat_deployment).
        #
        if impl.requires_dev_catalog:
            if not payload.get("override_docker_image"):
                dev_image = resolve_override_docker_image(impl)
                if dev_image:
                    payload["override_docker_image"] = dev_image
            artifact_ref = resolve_artifact_ref(impl, device, board_type)
            if artifact_ref:
                payload["dev_mode"] = True
                payload["artifact_ref"] = artifact_ref
                logger.info(
                    f"{impl.model_name}: deploying against tt-inference-server "
                    f"ref '{artifact_ref}' (dev_mode)"
                )
            else:
                payload["dev_mode"] = True
                logger.info(
                    f"{impl.model_name}: dev_mode on, no artifact ref for "
                    f"device='{device}' board='{board_type}'; using pinned artifact"
                )

        # Disambiguate the target model_spec. Some models share a name+device across
        # engines (e.g. Llama-3.1-8B-Instruct has both a vLLM chat spec and a forge
        # training spec); without an impl the server defaults to the wrong engine and
        # pulls the wrong image. `impl.inference_impl` comes from the catalog.
        # The server declares `impl: Optional[str]` and matches it against
        # spec.impl.impl_name, so send the hyphenated impl_name. _impl_selector()
        # is belt-and-braces: the catalog loader already reduces this field, but a
        # directly-constructed ModelImpl would otherwise 422 here.
        inference_impl = _impl_selector(getattr(impl, "inference_impl", None))
        if inference_impl:
            payload["impl"] = inference_impl

        if impl.model_type == ModelTypes.TRAINING:
            payload["host_volume"] = get_training_host_volume(strict=True)
        elif host_weights_dir:
            payload["host_weights_dir"] = host_weights_dir
            payload["custom_weights"] = derive_custom_weights_label(host_weights_dir)

        # Pass UI-managed secrets explicitly. The inference server runs on the host
        # and cannot read user_config.env in the persistent volume when the backend
        # container (root) wrote it, so the request payload is its reliable source.
        # Mirrors start_chat_deployment in tt_inference_client.py; without this,
        # media/forge deploys (e.g. FLUX) reach run.py with no JWT_SECRET and fall
        # back to an interactive getpass prompt that EOFs in the non-TTY subprocess.
        from shared_config.user_config import get_hf_token, get_jwt_secret
        hf_token = get_hf_token()
        if hf_token:
            payload["hf_token"] = hf_token
        jwt_secret = get_jwt_secret()
        if jwt_secret:
            payload["jwt_secret"] = jwt_secret

        # Redact secrets before logging the payload.
        _redacted_payload = {
            k: ("***" if k in ("jwt_secret", "hf_token") else v)
            for k, v in payload.items()
        }
        logger.info(f"API payload: {_redacted_payload}")

        # Make POST request to TT Inference Server API
        api_url = f"{FASTAPI_BASE_URL}/run"

        response = requests.post(
            api_url,
            json=payload,
            timeout=60  # Short timeout: the /run endpoint returns 202 immediately
        )

        if response.status_code in [200, 202]:
            api_result = response.json()
            logger.info(f"API call successful (status {response.status_code}): {api_result}")
            logger.info(f"api_result contains docker_log_file_path: {'docker_log_file_path' in api_result}")
            if 'docker_log_file_path' in api_result:
                logger.info(f"api_result['docker_log_file_path'] = {api_result.get('docker_log_file_path')}")
            else:
                logger.warning(f"docker_log_file_path NOT found in api_result. Available keys: {list(api_result.keys())}")

            job_id = api_result.get("job_id")
            logger.info(f"Deployment job submitted with job_id={job_id}; handing off to background sync")

            if job_id:
                try:
                    from docker_control.chip_allocator import (
                        ChipSlotAllocator,
                        _WHOLE_BOARD_MESH_DEVICES,
                    )

                    # Record the full set of chip slots the model occupies even when only
                    # device_id=0 was passed (e.g. direct caller or whole-board mesh model).
                    explicit_device_ids = [int(x.strip()) for x in str(device_id).split(",")]
                    if device in _WHOLE_BOARD_MESH_DEVICES:
                        deployment_device_ids = list(range(ChipSlotAllocator().total_slots))
                        primary_device_id = 0
                    elif len(explicit_device_ids) > 1:
                        # Caller passed an explicit multi-slot list — respect it as-is.
                        deployment_device_ids = explicit_device_ids
                    elif chips_required > 1:
                        # Multi-chip models occupy `chips_required` contiguous slots starting at the allocated base slot.
                        base_slot = explicit_device_ids[0]
                        deployment_device_ids = list(range(base_slot, base_slot + chips_required))
                    else:
                        deployment_device_ids = explicit_device_ids
                    ModelDeployment.objects.create(
                        container_id=job_id,
                        container_name=impl.deployment_container_name,
                        model_name=impl.model_name,
                        model_id=impl.model_id,
                        device=device,
                        device_id=primary_device_id,
                        device_ids=deployment_device_ids,
                        status="starting",
                        stopped_by_user=False,
                        port=service_port,
                    )
                    logger.info(f"Created starting deployment record for {impl.model_name} (job_id={job_id})")
                except Exception as e:
                    logger.warning(f"Could not create ModelDeployment for job {job_id}: {e}")
                try:
                    from docker_control.deployment_sync import start_deployment_sync
                    start_deployment_sync(job_id)
                except Exception as e:
                    logger.warning(f"Could not start deployment sync for job {job_id}: {e}")
            else:
                logger.warning("No job_id in 202 response")

            return {
                "status": "success",
                "job_id": job_id,
                "message": "Deployment started",
                "service_port": service_port,
            }
        else:
            error_msg = f"API call failed with status {response.status_code}: {response.text}"
            logger.error(error_msg)

            # Try to extract job_id and error details from response
            job_id = None
            error_detail = error_msg
            try:
                error_data = response.json()
                if isinstance(error_data, dict):
                    # Extract job_id if present
                    job_id = error_data.get('job_id')
                    # Extract error message if present
                    error_detail = error_data.get('message', error_msg)
                    logger.info(f"Extracted job_id from error response: {job_id}")
            except Exception as parse_error:
                logger.warning(f"Could not parse error response: {parse_error}")

            return {
                "status": "error",
                "message": error_detail,
                "job_id": job_id
            }

    except requests.exceptions.RequestException as e:
        error_msg = f"Network error calling TT Inference Server API: {str(e)}"
        logger.error(error_msg)
        return {"status": "error", "message": error_msg}
    except Exception as e:
        error_msg = f"Unexpected error in run_container: {str(e)}"
        logger.error(error_msg)
        return {"status": "error", "message": error_msg}

def stop_container(container_id):
    """Stop and remove a specific docker container"""
    try:
        docker_client = get_docker_client()
        result = docker_client.stop_container(container_id)
        logger.info(f"Stop container result: {result}")

        # Remove container after stopping to prevent name conflicts on redeploy
        try:
            remove_result = docker_client.remove_container(container_id, force=True)
            logger.info(f"Remove container result: {remove_result}")
        except Exception as remove_error:
            logger.warning(f"Failed to remove container {container_id}: {remove_error}")
            # Continue even if remove fails — container may already be removed

        # on changes to containers, update deploy cache
        update_deploy_cache()
        return result
    except Exception as e:
        return {"status": "error", "message": str(e)}


def get_runtime_device_configuration(device_configurations):
    # TODO: add device management
    # choose supported device configuration for the implementation
    return next(iter(device_configurations))


def get_devices_mounts(impl, device_id=0):
    device_config = get_runtime_device_configuration(impl.device_configurations)
    assert isinstance(device_config, DeviceConfigurations)

    # Single-chip device configurations: pin to the requested chip slot(s).
    # device_id may be an int, a comma-separated string ("0,1"), or a list of ints
    # for multi-chip single-card deployments (--device-id 0,1).
    single_chip_configs = {
        DeviceConfigurations.E150,
        DeviceConfigurations.N150,
        DeviceConfigurations.N150_WH_ARCH_YAML,
        DeviceConfigurations.N300,
        DeviceConfigurations.N300_WH_ARCH_YAML,
        DeviceConfigurations.P100,
        DeviceConfigurations.P150,
        DeviceConfigurations.P300,
    }

    # Multi-chip configurations manage their own chip allocation; expose full directory
    all_device_mounts = ["/dev/tenstorrent:/dev/tenstorrent"]

    if device_config in single_chip_configs:
        # Normalise device_id to a list of ints
        if isinstance(device_id, str) and "," in device_id:
            ids = [int(x.strip()) for x in device_id.split(",")]
        elif isinstance(device_id, (list, tuple)):
            ids = [int(x) for x in device_id]
        else:
            ids = [int(device_id)]
        return [f"/dev/tenstorrent/{d}:/dev/tenstorrent/{d}" for d in ids]

    # Multi-chip (T3K, Galaxy, N300x4, P150X4, P150X8, etc.)
    multi_chip_configs = {
        DeviceConfigurations.N150X4,
        DeviceConfigurations.N300x4,
        DeviceConfigurations.N300x4_WH_ARCH_YAML,
        DeviceConfigurations.T3K,
        DeviceConfigurations.T3K_RING,
        DeviceConfigurations.T3K_LINE,
        DeviceConfigurations.P150X4,
        DeviceConfigurations.P150X8,
        DeviceConfigurations.P300x2,
        DeviceConfigurations.P300Cx4,
        DeviceConfigurations.GALAXY,
        DeviceConfigurations.GALAXY_T3K,
    }
    if device_config in multi_chip_configs:
        return all_device_mounts

    return None


def get_port_mounts(impl, host_port=None):
    """Get port mappings for a container.

    Args:
        impl: ModelImpl configuration
        host_port: Specific host port to use, or None for auto-assignment
    """
    if host_port is None:
        host_port = get_host_port(impl)
    return {f"{impl.service_port}/tcp": host_port}


def get_host_port(impl):
    # Reserve ports used by TT-Studio services and the control plane:
    #   8000 = Django backend, 8001 = FastAPI/inference-api, 8002 = reserved
    # control-plane port. Docker Control itself is internal-only, but keeping
    # 8002 out of model allocation prevents any model from recreating a host
    # listener on the retired public control port.
    # Direct-container models (legacy YOLOv4/Stable-Diffusion) start at 21003.
    # A live scan of used ports (below) means this can never actually collide
    # with get_next_service_port()'s 20000+ block even though both can grow.
    managed_containers = get_managed_containers()
    port_mappings = get_port_mappings(managed_containers)
    used_host_ports = get_used_host_ports(port_mappings)
    RESERVED_PORTS = ["8000", "8001", "8002"]
    used_host_ports.extend(RESERVED_PORTS)
    logger.info(f"used_host_ports={used_host_ports}")
    BASE_MODEL_PORT = 21003
    for port in range(BASE_MODEL_PORT, BASE_MODEL_PORT + 100):
        if str(port) not in used_host_ports:
            return port
    logger.warning("Could not find an unused port in block: 21003-21102")
    return None


_service_port_lock = threading.Lock()


def get_next_service_port(start_port=20000, max_tries=1000):
    """First free host port at/after start_port, across all currently running
    managed containers and any deployment still starting up.

    Deliberately independent of chip/device_id: a model still needs only one
    port no matter how many chip slots it occupies, and scanning live usage
    (rather than deriving the port from a slot number) means a port freed by
    a stopped deployment gets reused before this ever has to grow past the
    lowest few ports in the block.

    A deploy's container can take a while to actually start (image pull,
    etc.), so live Docker port mappings alone would let two near-simultaneous
    deploys both pick the same free port before either container exists.
    Also treating any "starting"/"running" ModelDeployment's port as taken
    closes most of that window; the lock closes the rest (two callers
    literally scanning at the same instant), though full atomicity would
    still need the caller's deployment record created inside this same lock.
    """
    with _service_port_lock:
        managed_containers = get_managed_containers()
        port_mappings = get_port_mappings(managed_containers)
        used_host_ports = set(get_used_host_ports(port_mappings))
        in_flight_ports = {
            str(dep.port)
            for dep in ModelDeployment.objects.filter(status__in=["starting", "running"])
            if dep.port is not None
        }
        used_host_ports |= in_flight_ports
        for port in range(start_port, start_port + max_tries):
            if str(port) not in used_host_ports:
                return port
        logger.warning(
            f"Could not find an unused port in block: {start_port}-{start_port + max_tries - 1}"
        )
        return None



def get_managed_containers(quiet_unreachable: bool = False):
    """get containers configured in model_config.py for LLM-studio management"""
    docker_client = get_docker_client()
    response = (
        docker_client.list_containers(all=False, quiet_unreachable=True)
        if quiet_unreachable
        else docker_client.list_containers(all=False)
    )

    # Extract containers array from response
    containers_list = response.get("containers", []) if isinstance(response, dict) else []

    managed_images = set([impl.image_version for impl in model_implmentations.values()])

    # Containers TT Studio was explicitly told about. An externally-registered
    # container can run an arbitrary image with none of the env vars checked
    # below (nothing forces it to be a tt-inference-server image), so without
    # this it never appears in the listing and get_canonical_deployments
    # reconciles its perfectly healthy record to "stopped".
    registered_ids, registered_names = set(), set()
    community_active = community_known = False
    try:
        for dep in ModelDeployment.objects.filter(status__in=["starting", "running"]):
            if dep.container_id:
                registered_ids.add(dep.container_id)
                registered_ids.add(dep.container_id[:12])
            if dep.container_name:
                registered_names.add(dep.container_name)
            community_active = community_active or bool(dep.community_model_id)
        # Whatever a community deployment's record says, its server may be alive: a
        # dead record's is to be re-adopted like a container, and a stopped one's has
        # to stay visible, since it holds chips the record says are free.
        community_known = community_active or any(
            dep.community_model_id for dep in ModelDeployment.objects.all()
        )
    except Exception as e:
        logger.warning(f"Could not load registered containers: {e}")

    # A v6 community bundle runs on the host, not in a container; listed alongside
    # them, it is matched to its record like any registered container.
    # Unlisted, a running one would be reconciled to stopped, so only a record that
    # is not running may do without the listing.
    if community_known:
        try:
            servers = bare_metal_servers()
        except requests.RequestException:
            if community_active:
                raise
            servers = []
        containers_list = containers_list + [_bare_metal_container(s) for s in servers]
        registered_ids.update(s["id"] for s in servers)  # only TT Studio starts them

    managed_containers = []

    for container_data in containers_list:
        # Convert API response to container-like object for backwards compatibility
        class ContainerWrapper:
            def __init__(self, data):
                self.id = data.get("id")
                self.name = data.get("name")
                self.status = data.get("status")
                self.attrs = data
                # Create image object
                self.image = type('obj', (object,), {
                    'tags': data.get("image_tags", [])
                })()

            @property
            def health(self):
                """Extract health status from nested attrs structure"""
                # Try to get from State.Health (Docker SDK structure)
                # Health can be in attrs["State"]["Health"] or attrs["attrs"]["State"]["Health"]

                # First try: attrs["State"]["Health"] (if attrs is the Docker container.attrs directly)
                state = self.attrs.get("State", {})
                if state and "Health" in state:
                    return state["Health"]

                # Second try: attrs["attrs"]["State"]["Health"] (if data has nested attrs)
                nested_attrs = self.attrs.get("attrs", {})
                if nested_attrs:
                    nested_state = nested_attrs.get("State", {})
                    if nested_state and "Health" in nested_state:
                        return nested_state["Health"]

                # Return empty dict if no health info found
                return {}

        container = ContainerWrapper(container_data)
        # Method 1: Check if container uses a managed image (legacy models)
        if managed_images.intersection(set(container.image.tags)):
            managed_containers.append(container)
        # Method 2: it has an active deployment record (deployed or registered by us)
        elif (
            (container.id and (container.id in registered_ids or container.id[:12] in registered_ids))
            or (container.name and container.name in registered_names)
        ):
            managed_containers.append(container)
        else:
            # Method 3: Check for TT Inference Server containers by environment variables
            # TT Inference Server containers have specific env vars like CACHE_ROOT, TT_CACHE_PATH
            env_list = container.attrs.get("Config", {}).get("Env", [])
            if not env_list:
                env_list = container.attrs.get("environment", [])
            env_vars = parse_env_var_str(env_list) if env_list else {}
            if "CACHE_ROOT" in env_vars or "TT_CACHE_PATH" in env_vars:
                managed_containers.append(container)

    return managed_containers


# What a host server's listing carries that a container's does not: that it is one, the
# deploy job that started it, and the chips it holds.
BARE_METAL_LABEL = "org.tenstorrent.tt-studio.bare-metal"
BARE_METAL_JOB_LABEL = "org.tenstorrent.tt-studio.job-id"
BARE_METAL_DEVICES_LABEL = "org.tenstorrent.tt-studio.devices"


def _bare_metal_container(server):
    """A v6 bundle's host server in docker-control's container shape.

    Its port is published on the host, so the backend reaches it the way it reaches
    inference-api: through host.docker.internal.
    """
    port = server["port"]
    labels = {TT_MODEL_LABEL: server["repo_id"], BARE_METAL_LABEL: "true"}
    if server.get("job_id"):
        labels[BARE_METAL_JOB_LABEL] = server["job_id"]
    if server.get("devices"):
        labels[BARE_METAL_DEVICES_LABEL] = ",".join(str(d) for d in server["devices"])
    return {
        "id": server["id"],
        "name": server["name"],
        "status": "running",
        "image_tags": [],
        "Config": {"Labels": labels, "Env": []},
        "NetworkSettings": {
            "Ports": {f"{port}/tcp": [{"HostIp": "0.0.0.0", "HostPort": str(port)}]},
            "Networks": {
                backend_config.docker_bridge_network_name: {
                    "DNSNames": ["host.docker.internal"]
                }
            },
        },
    }


def unowned_host_servers(servers):
    """The host servers no deployment record accounts for.

    One is owned by a record that is starting or running, or one that went dead and
    will be re-adopted, under the server's id or, until the job completes and the
    record swaps its job id for the server's, the id of the job that started it.
    """
    owners = {
        dep.container_id
        for dep in ModelDeployment.objects.filter(status__in=["starting", "running", "dead", "exited"])
        if dep.container_id
    }
    return [
        server for server in servers
        if server["id"] not in owners and (server.get("job_id") or "") not in owners
    ]


def get_port_mappings(managed_containers):
    port_mappings = []
    for container in managed_containers:
        ports = container.attrs["NetworkSettings"]["Ports"]
        for port, mappings in ports.items():
            if mappings is not None:
                for mapping in mappings:
                    port_mappings.append(mapping)
    return port_mappings


def get_used_host_ports(port_mappings):
    used_host_ports = []
    for mapping in port_mappings:
        used_host_ports.append(mapping["HostPort"])
    return used_host_ports


def verify_container(impl, run_kwargs, container):
    verify_port_mappings(run_kwargs, container)


def verify_port_mappings(run_kwargs, container):
    impl_port_bindings = run_kwargs["ports"]
    container_ports = container.attrs["HostConfig"]["PortBindings"]
    for service_port, host_port in impl_port_bindings.items():
        assert container_ports[service_port][0]["HostPort"] == str(host_port)


def parse_env_var_str(env_var_list):
    return {
        var.split("=", 1)[0]: var.split("=", 1)[1] if "=" in var else None
        for var in env_var_list
    }


def get_container_status(quiet_unreachable: bool = False):
    containers = get_managed_containers(quiet_unreachable=quiet_unreachable)

    # Build container_id → device slot lookup from deployment database
    device_id_lookup: dict = {}
    device_ids_lookup: dict = {}
    try:
        for dep in ModelDeployment.objects.filter(status__in=["starting", "running"]):
            device_id_lookup[dep.container_id] = dep.device_id
            dep_device_ids = getattr(dep, "device_ids", None)
            if isinstance(dep_device_ids, list) and dep_device_ids:
                normalized = []
                for slot_id in dep_device_ids:
                    try:
                        normalized.append(int(slot_id))
                    except (TypeError, ValueError):
                        continue
                if normalized:
                    device_ids_lookup[dep.container_id] = normalized
                    continue
            if dep.device_id is not None:
                device_ids_lookup[dep.container_id] = [dep.device_id]
    except Exception as e:
        logger.warning(f"Could not load device slot lookup: {e}")

    data = {}
    for con in containers:
        try:
            attrs = con.attrs or {}
            config = attrs.get("Config") or {}
            network_settings = attrs.get("NetworkSettings") or {}
            raw_networks = network_settings.get("Networks") or {}
            env_list = config.get("Env") or attrs.get("environment") or []

            data[con.id] = {
                "name": con.name,
                "status": con.status,
                "health": con.health,
                "create": attrs.get("Created"),
                "image_id": attrs.get("Image"),
                "image_name": config.get("Image"),
                "port_bindings": network_settings.get("Ports") or {},
                "labels": config.get("Labels") or {},
                "networks": {
                    k: {"DNSNames": (v or {}).get("DNSNames")}
                    for k, v in raw_networks.items()
                },
                "env_vars": parse_env_var_str(env_list),
                "device_id": device_id_lookup.get(con.id),
                "device_ids": device_ids_lookup.get(con.id),
            }
        except Exception as e:
            # A single malformed container payload should never fail the entire
            # status endpoint. We skip this container and continue.
            logger.warning(
                "Skipping container %s in get_container_status due to parsing error: %s",
                getattr(con, "id", "unknown"),
                e,
            )
    return data


def _external_model_impl(con_id, con):
    """Synthetic model_impl for a container registered via Register Model whose
    model has no catalog entry. Returns None when the container was not
    externally registered (so callers keep their existing "unmatched" behaviour).

    The identity was derived from the container at registration time and stored on
    the deployment record, so we don't have to re-inspect the container here.
    """
    try:
        # Match on either id form: registration stores whatever id the caller
        # passed (usually the short one), the live listing keys on the full one.
        # Do not fall back to container_name here: a stale external record can
        # legitimately share a name with a newer catalog deployment, and external
        # registration is supposed to describe one specific container identity.
        active = ModelDeployment.objects.filter(
            device="external", status__in=["running", "starting"]
        )
        dep = active.filter(container_id__in=[con_id, con_id[:12]]).first()
    except Exception as e:
        logger.warning(f"Could not look up external deployment for {con_id}: {e}")
        return None
    if dep is None:
        return None

    impl = build_external_model_impl(
        model_name=dep.model_name or con["name"],
        model_type=dep.model_type,
        hf_model_id=dep.hf_model_id,
        service_port=dep.port or 20000,
        tool_calling_enabled=bool(getattr(dep, "tool_calling_enabled", False)),
        service_route=getattr(dep, "service_route", None),
    )
    logger.debug(
        f"Using external model_impl for '{con['name']}' "
        f"(type={impl.model_type.value}, not in catalog)"
    )
    return impl


# tt-model-manager labels every container it starts (tt_kernel/container.py):
# org.tenstorrent.tt-model=<name>, plus .profile. Unlike the tt-inference-server
# containers — identified by sniffing cache env vars — this is an exact signal.
TT_MODEL_LABEL = "org.tenstorrent.tt-model"


def _community_model_impl(con_id, con):
    """Synthetic model_impl for a container started by tt-model-manager.

    Returns None when the container is not one of ours, so callers keep their
    existing "unmatched" behaviour. The impl is rebuilt from the deployment record
    rather than the bundle manifest: the record holds everything read off a
    model_impl here, and the canonical listing runs too often to fetch a manifest
    per container.
    """
    if TT_MODEL_LABEL not in (con.get("labels") or {}):
        return None
    try:
        dep = (
            ModelDeployment.objects.filter(
                container_id__in=[con_id, con_id[:12]]
            ).first()
            or ModelDeployment.objects.filter(container_name=con["name"]).first()
        )
    except Exception as e:
        logger.warning(f"Could not look up community deployment for {con_id}: {e}")
        return None
    if dep is None:
        return None

    impl = community_impl_from_deployment(dep)
    if impl is None:
        logger.warning(
            f"Community container {con['name']} has no bundle id on its deployment record"
        )
        return None
    logger.debug(f"Using community model_impl for '{con['name']}' ({impl.repo_id})")
    return impl


# Health routes a community or externally-registered app may serve, preferred first.
_COMMUNITY_HEALTH_ROUTES = ("/health", "/v1/health", "/healthz")
_community_health_routes = {}  # container id -> the route found for it
# A route that answers either of these is not there: a missing path, or one that is
# not a GET. Anything else (200, a 503 while warming, a 401) is a route that exists.
_HEALTH_ROUTE_ABSENT = (404, 405)


# Local containers, and servers registered on the Docker network, serve plain HTTP:
# Studio reaches them over the host's own bridge network.
_CONTAINER_SCHEME = "http"
# A container's address as Studio resolves it: a DNS name (or IP address) and a port.
_CONTAINER_BASE = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*):([0-9]{1,5})")


def _container_url(base, path):
    """The URL of ``path`` on the container at ``base`` (``host:port``).

    Raises ValueError when ``base`` is not a ``host:port`` address.
    """
    match = _CONTAINER_BASE.fullmatch(base or "")
    if not match or not 0 < int(match.group(2)) <= 65535:
        raise ValueError(f"not a container address: {base!r}")
    return urlunsplit((_CONTAINER_SCHEME, base, path, "", ""))


def _openapi_health_route(base):
    """The first candidate route the app's OpenAPI document lists, or None when the
    document is missing, unreachable or names none of them."""
    try:
        response = requests.get(_container_url(base, "/openapi.json"), timeout=2)
        paths = response.json().get("paths")
    except (requests.RequestException, ValueError, AttributeError):
        return None
    return next((r for r in _COMMUNITY_HEALTH_ROUTES if r in (paths or {})), None)


def _probe_health_route(base):
    """``(route, answered)``: the first candidate route the app serves, found by asking.

    For an app that publishes no OpenAPI document, or leaves its health route out of
    it. ``answered`` is False when a request fails outright, which ends the probe:
    the app is not listening (yet), and the rest of the candidates would only wait
    out their own timeouts. An address that is not one never answers.
    """
    for route in _COMMUNITY_HEALTH_ROUTES:
        try:
            status = requests.get(_container_url(base, route), timeout=2).status_code
        except (requests.RequestException, ValueError):
            return None, False
        if status not in _HEALTH_ROUTE_ABSENT:
            return route, True
    return None, True


def _community_health_route(con_id, base):
    """The health route a community or registered container serves.

    Read off its OpenAPI document when that names one, else found by trying each
    candidate, and kept once found. Until the app answers (a model still loading in
    its lifespan) the default is probed and nothing is kept, so the badge reads
    "starting" rather than wrong.
    """
    route = _community_health_routes.get(con_id)
    if route:
        return route
    route = _openapi_health_route(base)
    if route is None:
        route, answered = _probe_health_route(base)
        if route is None and not answered:
            return _COMMUNITY_HEALTH_ROUTES[0]
    _community_health_routes[con_id] = route or _COMMUNITY_HEALTH_ROUTES[0]
    return _community_health_routes[con_id]


def _enrich_container_with_model_impl(con, con_id):
    """Resolve ``model_impl`` for a live Docker container and populate the
    derived fields (``model_id``, ``weights_id``, ``model_impl``,
    ``internal_url``, ``health_url``) directly on the ``con`` dict.

    Returns True if a ``model_impl`` was matched and the container is on the
    tt-studio network (URLs are now set). Returns False otherwise — callers
    decide whether to keep the partial entry or skip it.

    This is the matching logic previously inline in ``update_deploy_cache``.
    It is now reusable from both that function and ``get_canonical_deployments``.
    """
    con_model_id = con['env_vars'].get("MODEL_ID")
    # A container the user registered is described by its deployment record, not
    # by the catalog: it gets the external stand-in impl even when a catalog model
    # shares its name (e.g. a community gpt-oss-120b build). Matching it to the
    # catalog entry instead would judge it by the catalog allowlist and route it
    # with the catalog's port/route rather than the ones registration observed.
    model_impl = _external_model_impl(con_id, con)
    if not model_impl:
        model_impl = model_implmentations.get(con_model_id)
    if not model_impl:
        model_impl = _community_model_impl(con_id, con)
    if not model_impl:
        # TT Inference Server containers identify themselves via cache env vars.
        is_tt_inference_container = (
            "CACHE_ROOT" in con['env_vars']
            or "TT_CACHE_PATH" in con['env_vars']
        )

        if is_tt_inference_container:
            logger.info(
                f"Detected TT Inference Server container: {con['name']} (ID: {con_id})"
            )

            # Try the deployment_store first (its model_name is authoritative).
            deployment_found = False
            try:
                from docker_control.models import ModelDeployment
                # Match on either id form (records may hold the short id the
                # caller passed) and fall back to the name. Registration does not
                # rename the container, so the record is the only link between a
                # container and the model it serves — this lookup has to be robust.
                deployment = (
                    ModelDeployment.objects.filter(
                        container_id__in=[con_id, con_id[:12]]
                    ).first()
                    or ModelDeployment.objects.filter(
                        container_name=con["name"]
                    ).first()
                )

                if deployment:
                    # model_name alone is ambiguous when two model specs share a name
                    # (e.g. the CHAT and TRAINING "Llama-3.1-8B-Instruct")
                    stored_model_id = getattr(deployment, "model_id", "") or ""
                    if stored_model_id and stored_model_id in model_implmentations:
                        model_impl = model_implmentations[stored_model_id]
                        logger.info(
                            f"Matched TT Inference Server container to model_impl by id: {model_impl.model_id}"
                        )
                        deployment_found = True
                    if not model_impl:
                        # Stored id missing or stale, e.g. a trainer deployed before
                        # training ids got their -training- suffix.
                        model_impl = pick_impl_for_container(
                            [
                                v for v in model_implmentations.values()
                                if v.model_name == deployment.model_name
                            ],
                            con["env_vars"],
                        )
                        if model_impl:
                            logger.info(
                                f"Matched TT Inference Server container to model_impl: {model_impl.model_id}"
                            )
                            deployment_found = True
                    if not model_impl:
                        logger.warning(
                            f"Could not find model_impl for {deployment.model_name} in container {con['name']}"
                        )
                else:
                    logger.debug(
                        f"No deployment record found for TT Inference Server container {con_id}"
                    )
            except Exception as e:
                error_str = str(e).lower()
                if "no such table" in error_str or "operationalerror" in error_str:
                    logger.warning(
                        f"Database table not found for container {con_id} (migrations may not be applied). Using fallback logic."
                    )
                else:
                    logger.error(
                        f"Error looking up deployment record for container {con_id}: {e}"
                    )

            if not deployment_found:
                # Fallback: exact container-name match against catalog
                model_impl = pick_impl_for_container(
                    [
                        v for v in model_implmentations.values()
                        if v.model_name == con["name"]
                    ],
                    con["env_vars"],
                )
                if model_impl:
                    logger.info(
                        f"Matched container by exact name to model_impl: {model_impl.model_id}"
                    )

                # Fallback: longest-substring match. A trainer is named
                # "<model_name>-training", so this is where it lands without a record.
                if not model_impl:
                    substring_matches = [
                        v for v in model_implmentations.values()
                        if v.model_name in con["name"]
                    ]
                    if substring_matches:
                        best_match_len = max(len(v.model_name) for v in substring_matches)
                        model_impl = pick_impl_for_container(
                            [
                                v for v in substring_matches
                                if len(v.model_name) == best_match_len
                            ],
                            con["env_vars"],
                        )
                        logger.info(
                            f"Matched container by name substring to model_impl: {model_impl.model_id}"
                        )

                if not model_impl:
                    model_impl = _external_model_impl(con_id, con)
                if not model_impl:
                    logger.warning(
                        f"Could not match TT Inference Server container {con['name']} to any model_impl."
                    )
                    return False
        else:
            # Legacy containers: match by container name then by image version.
            candidates = [
                v for _k, v in model_implmentations.items()
                if v.model_name == con["name"]
            ]
            if not candidates:
                candidates = [
                    v for _k, v in model_implmentations.items()
                    if v.image_version == con["image_name"]
                ]
            if not candidates:
                model_impl = _external_model_impl(con_id, con)
                if not model_impl:
                    logger.warning(
                        f"Cannot find model_impl for container {con['name']} with image {con['image_name']}"
                    )
                    return False
            else:
                model_impl = pick_impl_for_container(candidates, con["env_vars"])

    con["model_id"] = model_impl.model_id
    con["weights_id"] = con["env_vars"].get("MODEL_WEIGHTS_ID")
    con["model_impl"] = model_impl

    if backend_config.docker_bridge_network_name in con["networks"].keys():
        hostname = con["networks"][backend_config.docker_bridge_network_name]["DNSNames"][0]
        # Resolve the real bound port (allocated from 20000+) instead of
        # the static catalog service_port.
        actual_port = model_impl.service_port
        port_bindings = con.get("port_bindings", {})
        if port_bindings:
            container_port_key = next(iter(port_bindings.keys()), None)
            if container_port_key:
                try:
                    actual_port = int(container_port_key.split("/")[0])
                except (ValueError, IndexError):
                    pass
        health_route = model_impl.health_route
        if getattr(model_impl, "is_community", False) or getattr(model_impl, "is_external", False):
            health_route = _community_health_route(con_id, f"{hostname}:{actual_port}")
        con["internal_url"] = f"{hostname}:{actual_port}{model_impl.service_route}"
        con["health_url"] = f"{hostname}:{actual_port}{health_route}"
        return True

    return False


# Mirrors ChipSlotAllocator._STARTING_GRACE_SECONDS. Records younger than this are trusted during the placeholder
# window between Django creating the row and deployment_sync swapping in the real container_id.
_CANONICAL_STARTING_GRACE_SECONDS = 60        # chat/LLM: container appears within seconds
_CANONICAL_STARTING_GRACE_MEDIA_SECONDS = 3600  # media: weight download can take 60+ min on host

# Grace window before a running deployment that briefly vanishes from the Docker listing is reconciled to stopped.
_CANONICAL_RUNNING_GRACE_SECONDS = 30
_running_missing_since: dict = {}


_CONTAINER_ID_RE = re.compile(r"^[0-9a-f]{12,64}$")

# Whether the last canonical read fell back to cache because docker-control-service
# was unreachable. Used only to log the outage once per transition.
_canonical_outage_logged = False


def _looks_like_container_id(value) -> bool:
    """True if ``value`` is a Docker container ID rather than a placeholder.

    Deployment records hold one of two things in ``container_id``: a real Docker
    ID (hex), or a placeholder during the deploy window — a FastAPI ``job_id`` or
    a ``pending_*`` string. Telling them apart decides whether a name-based
    container match is trustworthy.
    """
    return bool(_CONTAINER_ID_RE.match(str(value or "").strip()))


def _readopt_recency_key(dep):
    """Sortable recency for a deployment record, never raising on odd timestamps.

    Comparing ``deployed_at`` values directly is unsafe: a missing timestamp, or a
    legacy naive one mixed with timezone-aware ones, raises TypeError mid-sort.
    Reducing to a float (with the record id as a last resort) keeps ordering total
    for any data the store happens to hold.
    """
    dt = getattr(dep, "deployed_at", None)
    try:
        return (1, dt.timestamp())
    except Exception:
        try:
            return (0, float(getattr(dep, "id", 0) or 0))
        except Exception:
            return (0, 0.0)


def _readopt_live_containers(live_containers: dict, live_by_name: dict) -> None:
    """Flip records marked dead/exited back to running when their container is alive.

    Marking a record dead used to be a one-way door: only starting/running rows are
    ever read back, so a healthy model vanished from the UI while its chip slot read
    as free — and the next deploy was handed that slot and collided with the
    container still holding the chip and port. A user-initiated stop is left alone.
    """
    # Healing is best-effort and must never break the read it runs inside: this is
    # called on every deployments fetch, so an exception here would take the whole
    # Models Deployed page down rather than just skip a recovery.
    try:
        from docker_control.models import ModelDeployment
        stale = list(ModelDeployment.objects.filter(status__in=["dead", "exited"]))
        if not stale:
            return
        active = list(ModelDeployment.objects.filter(status__in=["starting", "running"]))

        # Containers already accounted for by a live record — never hand one to a
        # second record, or a duplicate row would become a phantom running entry.
        claimed_ids, claimed_names = set(), set()
        for dep in active:
            if dep.container_id:
                claimed_ids.add(dep.container_id)
                claimed_ids.add(dep.container_id[:12])
            if dep.container_name:
                claimed_names.add(dep.container_name)

        # Newest first, so when several records could match, the most recent wins.
        stale.sort(key=_readopt_recency_key, reverse=True)

        for dep in stale:
            if getattr(dep, "stopped_by_user", False):
                continue

            full_id = dep.container_id or ""
            live_key = None
            live = None
            matched_by_name = False

            if full_id and full_id in live_containers:
                live_key, live = full_id, live_containers[full_id]
            elif full_id[:12] and full_id[:12] in live_containers:
                live_key, live = full_id[:12], live_containers[full_id[:12]]
            elif dep.container_name and not _looks_like_container_id(full_id):
                # Deploy-window placeholder: the container exists under its name
                # while the record still holds a job_id. Safe to match by name
                # here because the record was never bound to a real container ID.
                live_key, live = live_by_name.get(dep.container_name) or (None, None)
                matched_by_name = live is not None

            if live is None or live.get("status") not in ("running", "restarting"):
                continue
            if live_key in claimed_ids:
                continue
            # Only a name match has to defer to a live record holding that name.
            # An ID match is authoritative — IDs are unique and never reused — so a
            # coincidental name clash must not block healing.
            if matched_by_name and dep.container_name in claimed_names:
                continue

            logger.info(
                f"Re-adopting {dep.container_name}: record was '{dep.status}' but the "
                f"container is {live.get('status')}"
            )
            if matched_by_name and live_key:
                # Bind the record to the real container. It was matched by name
                # because its container_id is still a deploy-window placeholder,
                # and every later lookup — stop, remove, logs — resolves by
                # container_id, so leaving the placeholder in place would revive a
                # row that no operation can find. This is the same swap
                # deployment_sync performs when a job resolves.
                logger.info(
                    f"Re-adopting {dep.container_name}: binding placeholder "
                    f"container_id '{dep.container_id}' to {live_key[:12]}"
                )
                dep.container_id = live_key
            dep.status = "running"
            dep.stopped_at = None
            dep.save()
            claimed_ids.add(live_key)
    except Exception as e:
        logger.warning(f"get_canonical_deployments: orphan re-adoption skipped: {e}")


def _started_by_job(dep, labels, port):
    """Whether this stopped community record is the deploy that started a host server.

    By the job id the server records. A server from before it did is matched by its
    bundle and service port instead.
    """
    job_id = labels.get(BARE_METAL_JOB_LABEL)
    if job_id:
        return dep.container_id == job_id
    try:
        repo_id, _ = parse_community_model_id(dep.community_model_id)
    except ValueError:
        return False
    return repo_id == labels.get(TT_MODEL_LABEL) and dep.port == port


def _readopt_cancelled_servers(live_containers: dict) -> None:
    """Bind a cancelled deploy's record back to its server when that is still running.

    Cancelling a v6 deploy stops its server before the record is marked stopped, so a
    stopped record whose server is alive means that stop did not take (or the server
    was started by a version that cancelled in the other order). Left alone, the server
    holds chips and a port that the record says are free, with nothing in Studio to
    show for it and so nothing to stop. The record is bound to the server as a
    completed deploy's is, so the model shows as deployed and can be stopped.

    Best-effort, like _readopt_live_containers: it runs inside every deployments read.
    """
    try:
        servers = {
            con_id: data for con_id, data in live_containers.items()
            if (data.get("labels") or {}).get(BARE_METAL_LABEL)
        }
        if not servers:
            return
        stopped = [
            dep for dep in ModelDeployment.objects.filter(status="stopped")
            if dep.community_model_id and getattr(dep, "stopped_by_user", False)
        ]
        if not stopped:
            return
        claimed = set()
        for dep in ModelDeployment.objects.filter(status__in=["starting", "running"]):
            if dep.container_id:
                claimed.add(dep.container_id)
                claimed.add(dep.container_id[:12])
        stopped.sort(key=_readopt_recency_key, reverse=True)

        for con_id, data in servers.items():
            if con_id in claimed or con_id[:12] in claimed:
                continue
            labels = data.get("labels") or {}
            port = next(
                (int(key.split("/")[0]) for key in (data.get("port_bindings") or {})
                 if key.split("/")[0].isdigit()),
                None,
            )
            dep = next((d for d in stopped if _started_by_job(d, labels, port)), None)
            if dep is None:
                continue
            logger.warning(
                f"Re-adopting {dep.model_name}: its deploy was cancelled but the server "
                f"{data.get('name')} is still running, so it is listed rather than hidden"
            )
            dep.container_id = con_id
            dep.container_name = data.get("name") or dep.container_name
            devices = [
                int(d) for d in (labels.get(BARE_METAL_DEVICES_LABEL) or "").split(",")
                if d.strip().isdigit()
            ]
            if devices:
                dep.device_ids = devices
                dep.device_id = devices[0]
            dep.status = "running"
            dep.stopped_by_user = False
            dep.stopped_at = None
            dep.save()
            stopped.remove(dep)
            claimed.add(con_id)
    except Exception as e:
        logger.warning(f"get_canonical_deployments: cancelled-server re-adoption skipped: {e}")


def _last_known_good_deployments(exc):
    """Canonical view rebuilt from the deploy cache when Docker can't be reached.

    Returns the cached entry for every deployment the store still considers
    active, so a docker-control-service outage degrades to a slightly stale view
    rather than an empty Models Deployed page or a wave of false deaths. Marks
    each entry ``status_stale`` so callers can tell this apart from a live read.
    """
    # Logged once per transition into the outage, not once per read. This runs on
    # every deployments fetch, and the UI polls every 5s, so an unguarded warning
    # here buries the rest of the log during a long outage.
    global _canonical_outage_logged
    if not _canonical_outage_logged:
        _canonical_outage_logged = True
        logger.warning(
            "get_canonical_deployments: docker-control-service unreachable (%s); "
            "serving last known good deployments from cache until it responds",
            exc,
        )
    else:
        logger.debug("get_canonical_deployments: still unreachable (%s)", exc)

    try:
        from docker_control.models import ModelDeployment
        active_deployments = list(
            ModelDeployment.objects.filter(status__in=["starting", "running"])
        )
    except Exception as store_err:
        logger.warning(f"_last_known_good_deployments: deployment_store unavailable: {store_err}")
        return {}

    cache = caches[backend_config.django_deploy_cache_name]
    result = {}
    for dep in active_deployments:
        full_id = dep.container_id or ""
        for key in (full_id, full_id[:12]):
            cached = cache.get(key) if key else None
            if cached is not None:
                entry = dict(cached)
                entry["status_stale"] = True
                result[key] = entry
                break
    return result


def get_canonical_deployments():
    """Single source of truth for current deployed models.

    Joins DB records with live Docker container information by matching on container_id OR container_name. 
    The name match fallback is load-bearing for the CHAT-model placeholder window: until
    deployment_sync swaps the real container_id in, the store's container_id is the FastAPI job_id, but the actual container exists under its name.
    Records with status="running" or status="starting" beyond the grace window that have no matching live container are reconciled to status="stopped".
    Conversely, records marked dead/exited whose container is still alive are re-adopted as running.
    """
    from datetime import datetime as _dt
    from datetime import timezone as _dt_timezone

    try:
        live_containers = get_container_status(quiet_unreachable=True)
    except Exception as e:
        if is_service_unreachable(e):
            # No container listing means no evidence about anything. Serve the last 
            # known good view and leave the store untouched until the service is back.
            return _last_known_good_deployments(e)
        raise
    live_by_name = {
        data.get("name"): (cid, data)
        for cid, data in live_containers.items()
        if data.get("name")
    }

    global _canonical_outage_logged
    if _canonical_outage_logged:
        _canonical_outage_logged = False
        logger.info(
            "get_canonical_deployments: docker-control-service reachable again; "
            "serving live deployment state"
        )

    _readopt_live_containers(live_containers, live_by_name)
    _readopt_cancelled_servers(live_containers)

    try:
        from docker_control.models import ModelDeployment
        active_deployments = list(
            ModelDeployment.objects.filter(status__in=["starting", "running"])
        )
    except Exception as e:
        logger.warning(f"get_canonical_deployments: deployment_store unavailable: {e}")
        active_deployments = []

    result = {}
    matched_live_ids = set()
    now_utc = _dt.now(_dt_timezone.utc)

    for dep in active_deployments:
        full_id = dep.container_id or ""
        short_id = full_id[:12]

        match_id = None
        match_data = None
        if full_id and full_id in live_containers:
            match_id, match_data = full_id, live_containers[full_id]
        elif short_id and short_id in live_containers:
            match_id, match_data = short_id, live_containers[short_id]
        elif (
            dep.container_name
            and not full_id.startswith("imgpull_")
            and dep.container_name in live_by_name
        ):
            # Name matching exists so a record whose real container_id hasn't been
            # swapped in yet still resolves to its container. An imgpull_ placeholder
            # provably has no container — it is created before the image is even
            # pulled — so a name hit there is a *previous* deploy's container. Treating
            # it as live marks a genuinely in-flight deploy "not pending", which hides
            # it from the deployment tray and, on redeploy, from slot accounting.
            match_id, match_data = live_by_name[dep.container_name]

        if match_data is not None:
            matched_live_ids.add(match_id)
            _running_missing_since.pop(dep.id, None)
            entry = dict(match_data)  # shallow copy so we don't mutate the original
            enriched = _enrich_container_with_model_impl(entry, match_id)
            entry["source"] = "managed"
            entry["is_pending"] = False
            entry["deployed_at"] = dep.deployed_at.isoformat() if dep.deployed_at else None
            entry["stopped_by_user"] = bool(getattr(dep, "stopped_by_user", False))
            entry["deployment_id"] = dep.id
            entry["deployment_model_name"] = dep.model_name
            entry["tool_calling_enabled"] = getattr(dep, "tool_calling_enabled", False)
            entry["jwt_secret"] = getattr(dep, "jwt_secret", None)
            # Fine-tuned deployments carry the merged-weights dir; the chat UI keys
            # its completion/template testing mode off this being set.
            entry["host_weights_dir"] = getattr(dep, "host_weights_dir", None)
            if not enriched:
                # Container is alive but we can't resolve a model_impl. Keep it in the canonical view so the allocator sees the slot is occupied.
                entry.setdefault("model_impl", None)
            result[match_id] = entry
            continue

        # No live container — placeholder window or ghost?
        if dep.status == "starting" and dep.deployed_at is not None:
            age = (now_utc - dep.deployed_at).total_seconds()
            _stored_model_id = getattr(dep, "model_id", "") or ""
            if _stored_model_id and _stored_model_id in model_implmentations:
                _impl_id, _impl = _stored_model_id, model_implmentations[_stored_model_id]
            else:
                _impl_id, _impl = next(
                    (
                        (k, v)
                        for k, v in model_implmentations.items()
                        if v.model_name == dep.model_name
                    ),
                    (None, None),
                )
            _grace = (
                _CANONICAL_STARTING_GRACE_MEDIA_SECONDS
                if _impl and getattr(_impl, "inference_engine", None) == "media"
                else _CANONICAL_STARTING_GRACE_SECONDS
            )
            if age < _grace:
                # Legitimate placeholder window — surface but flag as pending.
                result[full_id or f"pending-{dep.id}"] = {
                    "name": dep.container_name,
                    "status": "starting",
                    "health": "unknown",
                    "image_id": None,
                    "image_name": None,
                    "port_bindings": {},
                    "networks": {},
                    "env_vars": {},
                    "device_id": dep.device_id,
                    "device_ids": list(getattr(dep, "device_ids", None) or [])
                                  or ([dep.device_id] if dep.device_id is not None else None),
                    "model_impl": None,
                    # Resolved from model_name so clients can tie an in-flight start
                    # back to a catalog entry (or, for a community bundle, to the
                    # bundle id on its record). model_impl stays None: this deployment
                    # has no container yet, and consumers key "is it deployed?" off it.
                    "model_id": getattr(dep, "community_model_id", None) or _impl_id,
                    "weights_id": None,
                    "internal_url": None,
                    "health_url": None,
                    "source": "managed",
                    "is_pending": True,
                    "deployed_at": dep.deployed_at.isoformat() if dep.deployed_at else None,
                    "stopped_by_user": False,
                    "deployment_id": dep.id,
                    "deployment_model_name": dep.model_name,
                    "tool_calling_enabled": getattr(dep, "tool_calling_enabled", False),
                }
                continue

        # Running but absent from this listing — likely a transient/partial
        # listing. Re-surface the last-known-good cached entry within the grace
        # window instead of demoting it; only reconcile once the miss persists.
        if dep.status == "running":
            first_missed = _running_missing_since.setdefault(dep.id, now_utc)
            if (now_utc - first_missed).total_seconds() < _CANONICAL_RUNNING_GRACE_SECONDS:
                cache = caches[backend_config.django_deploy_cache_name]
                for key in (full_id, short_id):
                    cached = cache.get(key) if key else None
                    if cached is not None:
                        result[key] = cached
                        break
                continue
            _running_missing_since.pop(dep.id, None)

        # Stale: reconcile to stopped so the slot frees up.
        try:
            dep.status = "stopped"
            if dep.stopped_at is None:
                dep.stopped_at = now_utc
            dep.save()
            logger.info(
                f"Auto-marked stale deployment {dep.container_id} "
                f"({dep.model_name}) as stopped: not found in Docker (canonical reconcile)"
            )
        except Exception as upd_err:
            logger.warning(
                f"Could not reconcile stale deployment {dep.container_id}: {upd_err}"
            )

    # Surface unmatched live containers under source="docker_only" so the allocator sees them, even though they're not registered in the store.
    for cid, data in live_containers.items():
        if cid in matched_live_ids:
            continue
        entry = dict(data)
        _enrich_container_with_model_impl(entry, cid)
        entry["source"] = "docker_only"
        entry["is_pending"] = False
        entry.setdefault("model_impl", None)
        result[cid] = entry

    return result


def serialize_canonical_entry_for_http(entry):
    """JSON-friendly view of a single canonical entry.

    The in-process record keeps model_impl as the Python ModelImpl
    object so callers like _resolve_model_identity can read attributes off
    it. For HTTP responses we serialize and strip env_vars /docker_config for security.
    """
    out = {k: v for k, v in entry.items() if k not in ("env_vars", "jwt_secret")}

    model_impl = entry.get("model_impl")
    # Top-level eligibility echo for navbar gating (SSOT: coding_agent_config)
    out["coding_agent_eligible"] = is_coding_agent_eligible(model_impl)
    out["thinking_toggle"] = model_impl is not None and has_thinking_toggle(model_impl)
    if model_impl is None:
        out["model_impl"] = None
        out.setdefault("model_type", None)
    else:
        try:
            impl_dict = model_impl.asdict()
        except Exception:
            impl_dict = {}
        # device_configurations is a list of enums — render names
        if "device_configurations" in impl_dict and impl_dict["device_configurations"] is not None:
            impl_dict["device_configurations"] = [
                getattr(e, "name", str(e)) for e in impl_dict["device_configurations"]
            ]
        for enum_key in ("model_type", "setup_type"):
            v = impl_dict.get(enum_key)
            if v is not None and hasattr(v, "value"):
                impl_dict[enum_key] = v.value
        # Drop sensitive nested values
        impl_dict.pop("docker_config", None)
        out["model_impl"] = impl_dict
        # Top-level model_type echo for navbar routing
        mt = impl_dict.get("model_type")
        out["model_type"] = mt if mt is not None else None

    return out


def deploy_cache_lock(cache):
    """Return the cache's own lock when present, else a no-op context manager."""
    lock = getattr(cache, "_lock", None)
    return lock if lock is not None else contextlib.nullcontext()


def read_locmem_entry(cache, con_id):
    """Read and unpickle an entry while the caller holds ``cache._lock``.

    Returns None if the key is missing or expired. Avoids calling ``cache.get()``
    because ``LocMemCache._lock`` is a non-reentrant ``threading.Lock``.
    """
    cache_key = cache.make_and_validate_key(con_id)
    raw = cache._cache.get(cache_key)
    if raw is None:
        return None
    if cache._has_expired(cache_key):
        cache._delete(cache_key)
        return None
    return pickle.loads(raw)


def write_locmem_entry(cache, con_id, entry):
    """Pickle and store an entry while the caller holds ``cache._lock``.

    Calls ``cache._set()`` directly instead of ``cache.set()`` to avoid
    deadlocking on ``LocMemCache``'s non-reentrant ``threading.Lock``.
    """
    cache_key = cache.make_and_validate_key(con_id)
    protocol = getattr(cache, "pickle_protocol", pickle.HIGHEST_PROTOCOL)
    if not isinstance(protocol, int):
        protocol = pickle.HIGHEST_PROTOCOL
    cache._set(cache_key, pickle.dumps(entry, protocol), timeout=None)


def _merge_probed_fields(entry, existing):
    """Preserve already-probed metadata across cache refreshes."""
    if isinstance(existing, dict):
        for field in ("max_model_len", "cached_model_name"):
            if field in existing and field not in entry:
                entry[field] = existing[field]


def update_deploy_cache(canonical=None):
    """Materialize get_canonical_deployments() into the LocMemCache.

    Only running, fully-enriched "managed" deployments (those with a resolved model_impl and an internal_url) are written. 
    This preserves the existing semantics callers of get_deploy_cache() rely on: every cached entry has a Python-object model_impl they can read attributes off.
    """
    if canonical is None:
        canonical = get_canonical_deployments()
    cache = caches[backend_config.django_deploy_cache_name]

    keepable_ids = {
        con_id for con_id, entry in canonical.items()
        if entry.get("source") == "managed"
        and entry.get("model_impl") is not None
        and entry.get("internal_url")
    }

    removed_ids = []
    added_entries = []
    with deploy_cache_lock(cache):
        is_locmem = isinstance(cache, LocMemCache)
        raw_cache = cache._cache if is_locmem else getattr(cache, "_cache", None)
        cached_container_ids = (
            {key.replace(":version:", "") for key in list(raw_cache.keys())}
            if isinstance(raw_cache, dict)
            else set()
        )

        for stale_id in cached_container_ids - keepable_ids:
            if is_locmem:
                cache._delete(cache.make_and_validate_key(stale_id))
            else:
                cache.delete(stale_id)
            removed_ids.append(stale_id)

        for con_id, entry in canonical.items():
            if con_id not in keepable_ids:
                continue
            # Preserve already-probed attributes so healthy models aren't re-queried every 5s
            existing = read_locmem_entry(cache, con_id) if is_locmem else cache.get(con_id)
            _merge_probed_fields(entry, existing)
            if is_locmem:
                write_locmem_entry(cache, con_id, entry)
            else:
                cache.set(con_id, entry, timeout=None)
            added_entries.append((entry.get("name"), con_id))

    for stale_id in removed_ids:
        logger.info(f"Removing stopped container from deploy cache: {stale_id}")
    for name, con_id in added_entries:
        logger.info(
            f"Added container {name} (ID: {con_id[:12]}) to deploy cache"
        )


def get_model_weights_path(weights_dir_path, weights_id):
    """used for both backend (for validation) and model container"""
    if not weights_id:
        # uses default weights and location
        return ""

    def remove_id_prefix(s):
        ID_PREFIX = "id_"
        if s.startswith(ID_PREFIX):
            return s[len(ID_PREFIX) :]
        return s

    # weights_id is the dir name of the weights

    dir_name = remove_id_prefix(weights_id)
    return weights_dir_path.joinpath(dir_name)


def perform_reset():
    """
    Reset the TT board using tt-smi -r (up to 2 attempts, 30-second timeout each).

    The tt-smi -s pre-check has been intentionally removed: when the board is in
    a bad state tt-smi -s itself hangs, which makes recovery worse.  We go
    straight to tt-smi -r and let the result speak for itself.
    """
    try:
        logger.info("Starting board reset — running tt-smi -r directly (no pre-check)")

        # Signal that a reset is in progress so the device-state endpoint reports RESETTING
        SystemResourceService.set_resetting_state()

        MAX_ATTEMPTS = 2
        last_output = ""

        for attempt in range(1, MAX_ATTEMPTS + 1):
            logger.info(f"Reset attempt {attempt} of {MAX_ATTEMPTS}")
            try:
                process = subprocess.Popen(
                    ["tt-smi", "-r"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    text=True,
                    preexec_fn=os.setsid,
                )

                try:
                    stdout, _ = process.communicate(timeout=90)
                    last_output = stdout
                    logger.info(f"tt-smi -r attempt {attempt} output: {stdout.strip()!r:.200}")

                    if process.returncode == 0:
                        logger.info(f"Reset succeeded on attempt {attempt}")
                        SystemResourceService.clear_device_state_cache()
                        return {
                            "status": "success",
                            "message": f"Board reset successfully after {attempt} attempt(s)",
                            "attempts_used": attempt,
                            "output": stdout,
                            "http_status": 200,
                        }

                    logger.warning(
                        f"Reset attempt {attempt} failed: exit code {process.returncode}"
                    )

                except subprocess.TimeoutExpired:
                    logger.warning(f"Reset attempt {attempt} timed out after 90s")
                    try:
                        os.killpg(os.getpgid(process.pid), signal.SIGTERM)
                        process.wait(timeout=2)
                    except Exception:
                        try:
                            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
                        except Exception:
                            pass
                    last_output = "(timeout)"

            except Exception as exc:
                logger.error(f"Reset attempt {attempt} raised exception: {exc}")
                last_output = str(exc)

        # All attempts failed
        logger.error(f"All {MAX_ATTEMPTS} reset attempts failed")
        SystemResourceService.clear_device_state_cache()
        return {
            "status": "error",
            "message": (
                f"Board did not recover after {MAX_ATTEMPTS} reset attempts. "
                "Manual intervention may be required."
            ),
            "attempts_used": MAX_ATTEMPTS,
            "output": last_output,
            "http_status": 500,
        }

    except Exception as e:
        logger.exception("Unexpected error during reset operation")
        SystemResourceService.clear_device_state_cache()
        return {
            "status": "error",
            "message": str(e),
            "attempts_used": 0,
            "output": "",
            "http_status": 500,
        }

def perform_device_reset(device_id: int):
    """
    Reset a specific TT chip/device using tt-smi -r <device_id>.
    Up to 2 attempts with 30-second timeout each.
    """
    try:
        logger.info(f"Starting chip reset for device {device_id} — running tt-smi -r {device_id}")

        SystemResourceService.set_resetting_state()

        MAX_ATTEMPTS = 2
        last_output = ""

        for attempt in range(1, MAX_ATTEMPTS + 1):
            logger.info(f"Device {device_id} reset attempt {attempt} of {MAX_ATTEMPTS}")
            try:
                process = subprocess.Popen(
                    ["tt-smi", "-r", str(device_id)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    text=True,
                    preexec_fn=os.setsid,
                )

                try:
                    stdout, _ = process.communicate(timeout=30)
                    last_output = stdout
                    logger.info(f"tt-smi -r {device_id} attempt {attempt} output: {stdout.strip()!r:.200}")

                    if process.returncode == 0:
                        logger.info(f"Device {device_id} reset succeeded on attempt {attempt}")
                        SystemResourceService.clear_device_state_cache()
                        return {
                            "status": "success",
                            "message": f"Device {device_id} reset successfully after {attempt} attempt(s)",
                            "attempts_used": attempt,
                            "output": stdout,
                            "http_status": 200,
                        }

                    logger.warning(
                        f"Device {device_id} reset attempt {attempt} failed: exit code {process.returncode}"
                    )

                except subprocess.TimeoutExpired:
                    logger.warning(f"Device {device_id} reset attempt {attempt} timed out after 30s")
                    try:
                        os.killpg(os.getpgid(process.pid), signal.SIGTERM)
                        process.wait(timeout=2)
                    except Exception:
                        try:
                            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
                        except Exception:
                            pass
                    last_output = "(timeout)"

            except Exception as exc:
                logger.error(f"Device {device_id} reset attempt {attempt} raised exception: {exc}")
                last_output = str(exc)

        logger.error(f"All {MAX_ATTEMPTS} reset attempts for device {device_id} failed")
        SystemResourceService.clear_device_state_cache()
        return {
            "status": "error",
            "message": (
                f"Device {device_id} did not recover after {MAX_ATTEMPTS} reset attempts. "
                "Manual intervention may be required."
            ),
            "attempts_used": MAX_ATTEMPTS,
            "output": last_output,
            "http_status": 500,
        }

    except Exception as e:
        logger.exception(f"Unexpected error during device {device_id} reset operation")
        SystemResourceService.clear_device_state_cache()
        return {
            "status": "error",
            "message": str(e),
            "attempts_used": 0,
            "output": "",
            "http_status": 500,
        }


def perform_devices_reset(device_ids):
    """
    Reset a set of TT chips/devices in a single tt-smi invocation:
    ``tt-smi -r <id1> <id2> ...``. This calls ``full_lds_reset`` once with
    the full PCI-interface list, which on multi-chip boards coordinates the
    PCIe secondary-bus reset and ethernet bring-up across all chips at once.
    Calling ``tt-smi -r <id>`` per chip in a Python loop disturbs the
    neighbouring chips' links on every invocation and is strictly worse.

    Returns the same dict shape ``_reset_devices`` previously assembled,
    including a synthesised ``device_results`` list so existing callers
    keep working.
    """
    # Normalise & dedupe while preserving order
    ids = []
    seen = set()
    for d in device_ids or []:
        try:
            i = int(d)
        except (TypeError, ValueError):
            continue
        if i not in seen:
            seen.add(i)
            ids.append(i)

    if not ids:
        return {
            "status": "success",
            "message": "No devices to reset",
            "output": "",
            "device_results": [],
            "http_status": 200,
        }

    id_args = [str(i) for i in ids]
    pretty = " ".join(id_args)

    try:
        logger.info(f"Starting batched chip reset — running tt-smi -r {pretty}")

        SystemResourceService.set_resetting_state()

        MAX_ATTEMPTS = 2
        # Per-chip timeout headroom, with a sensible floor; batched resets are
        # roughly constant-time but allow extra slack for larger boards.
        timeout_s = max(30, 15 * len(ids))
        last_output = ""

        for attempt in range(1, MAX_ATTEMPTS + 1):
            logger.info(
                f"Batched reset attempt {attempt} of {MAX_ATTEMPTS} for devices {pretty} "
                f"(timeout {timeout_s}s)"
            )
            try:
                process = subprocess.Popen(
                    ["tt-smi", "-r", *id_args],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    text=True,
                    preexec_fn=os.setsid,
                )

                try:
                    stdout, _ = process.communicate(timeout=timeout_s)
                    last_output = stdout
                    logger.info(
                        f"tt-smi -r {pretty} attempt {attempt} output: {stdout.strip()!r:.200}"
                    )

                    if process.returncode == 0:
                        logger.info(
                            f"Batched reset of devices {pretty} succeeded on attempt {attempt}"
                        )
                        SystemResourceService.clear_device_state_cache()
                        per_device = [
                            {
                                "device_id": i,
                                "status": "success",
                                "message": f"Device {i} reset successfully (batched)",
                                "attempts_used": attempt,
                                "output": stdout,
                                "http_status": 200,
                            }
                            for i in ids
                        ]
                        return {
                            "status": "success",
                            "message": f"Devices {pretty} reset successfully after {attempt} attempt(s)",
                            "output": stdout,
                            "device_results": per_device,
                            "http_status": 200,
                        }

                    logger.warning(
                        f"Batched reset attempt {attempt} for devices {pretty} failed: "
                        f"exit code {process.returncode}"
                    )

                except subprocess.TimeoutExpired:
                    logger.warning(
                        f"Batched reset attempt {attempt} for devices {pretty} "
                        f"timed out after {timeout_s}s"
                    )
                    try:
                        os.killpg(os.getpgid(process.pid), signal.SIGTERM)
                        process.wait(timeout=2)
                    except Exception:
                        try:
                            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
                        except Exception:
                            pass
                    last_output = "(timeout)"

            except Exception as exc:
                logger.error(
                    f"Batched reset attempt {attempt} for devices {pretty} raised exception: {exc}"
                )
                last_output = str(exc)

        logger.error(
            f"All {MAX_ATTEMPTS} batched reset attempts for devices {pretty} failed"
        )
        SystemResourceService.clear_device_state_cache()
        per_device = [
            {
                "device_id": i,
                "status": "error",
                "message": f"Device {i} did not recover after {MAX_ATTEMPTS} batched reset attempt(s)",
                "attempts_used": MAX_ATTEMPTS,
                "output": last_output,
                "http_status": 500,
            }
            for i in ids
        ]
        return {
            "status": "error",
            "message": (
                f"Devices {pretty} did not recover after {MAX_ATTEMPTS} batched reset attempts. "
                "Manual intervention may be required."
            ),
            "output": last_output,
            "device_results": per_device,
            "http_status": 500,
        }

    except Exception as e:
        logger.exception(
            f"Unexpected error during batched reset of devices {pretty}"
        )
        SystemResourceService.clear_device_state_cache()
        per_device = [
            {
                "device_id": i,
                "status": "error",
                "message": str(e),
                "attempts_used": 0,
                "output": "",
                "http_status": 500,
            }
            for i in ids
        ]
        return {
            "status": "error",
            "message": str(e),
            "output": "",
            "device_results": per_device,
            "http_status": 500,
        }


def check_image_exists(image_name, image_tag):
    """Check if a Docker image exists locally with robust matching"""
    try:
        target_image = f"{image_name}:{image_tag}"
        logger.info(f"Checking for image: {target_image}")

        docker_client = get_docker_client()

        # Try using docker-control-service API
        exists = docker_client.image_exists(image_name, image_tag)

        if exists:
            # Get all images to find size info
            response = docker_client.list_images()
            # Extract images array from response dict
            images_list = response.get("images", []) if isinstance(response, dict) else []
            for image_data in images_list:
                tags = image_data.get("tags", [])
                if target_image in tags or any(image_name in tag and image_tag in tag for tag in tags):
                    size_bytes = image_data.get("size", 0)
                    size_mb = round(size_bytes / (1024 * 1024), 2)
                    logger.info(f"Found image: {target_image}")
                    return {
                        "exists": True,
                        "size": f"{size_mb}MB",
                        "status": "available"
                    }

            # Image exists but no size info
            return {
                "exists": True,
                "size": "unknown",
                "status": "available"
            }

        logger.warning(f"Image not found: {target_image}")
        return {
            "exists": False,
            "size": "0MB",
            "status": "not_pulled"
        }

    except Exception as e:
        logger.error(f"Error checking image status: {str(e)}")
        return {
            "exists": False,
            "size": "0MB",
            "status": "error"
        }

def detect_board_type():
    """Detect board type using cached data from SystemResourceService"""
    try:
        return SystemResourceService.get_board_type()
    except Exception as e:
        logger.error(f"Error detecting board type: {str(e)}")
        return "unknown"


def notify_agent_of_new_container(container_name):
    """Notify the agent about a new container deployment"""
    try:
        import requests
        agent_url = "http://tt_studio_agent:8080/refresh"
        response = requests.post(agent_url, timeout=10)
        
        if response.status_code == 200:
            logger.info(f"Successfully notified agent about new container: {container_name}")
        else:
            logger.warning(f"Failed to notify agent (status {response.status_code}): {response.text}")
            
    except Exception as e:
        logger.warning(f"Failed to notify agent about new container {container_name}: {e}")
        # Don't fail the deployment if agent notification fails
