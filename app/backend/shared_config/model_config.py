# SPDX-License-Identifier: Apache-2.0
#
# SPDX-FileCopyrightText: © 2024 Tenstorrent AI ULC

import json
import os
from dataclasses import dataclass, asdict
from typing import Set, Dict, Any, Union, Optional, Tuple
from pathlib import Path

from shared_config.device_config import DeviceConfigurations
from shared_config.backend_config import backend_config
from shared_config.setup_config import SetupTypes
from shared_config.model_type_config import ModelTypes
from shared_config.logger_config import get_logger

logger = get_logger(__name__)
logger.info(f"importing {__name__}")


def load_dotenv_dict(env_path: Union[str, Path]) -> Dict[str, str]:
    if not env_path:
        return {}

    # instead, use tt-studio configured JWT_SECRET
    exluded_keys = ["JWT_SECRET"]
    env_path = Path(env_path)
    if not env_path.exists():
        logger.error(f"Env file not found: {env_path}")
    env_dict = {}
    logger.info(f"Using env file: {env_path}")
    with open(env_path) as f:
        lines = f.readlines()
    for line in lines:
        if line.strip() and not line.startswith('#'):
            key, value = line.strip().split('=', 1)
            # expand any $VAR or ${VAR} and ~
            if key not in exluded_keys:
                env_dict[key] = value
    return env_dict


def _impl_selector(value) -> Optional[str]:
    """Reduce tt-inference-server's impl object to the string its endpoints match on.

    The server selects a spec with `spec.impl.impl_name == impl`
    (workflows/model_spec.py::get_runtime_model_spec) and run.py builds its
    --impl argparse choices from impl_name too. impl_name is the hyphenated
    form ("tt-transformers"); impl_id is the underscored one
    ("tt_transformers"). They differ for 9 of the 10 impls in the v0.19.0
    artifact, so sending impl_id resolves nothing. impl_id is only a fallback
    for an object that predates impl_name.
    """
    if isinstance(value, str):
        return value or None
    if isinstance(value, dict):
        for key in ("impl_name", "impl_id"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate:
                return candidate
    return None


@dataclass(frozen=True)
class ModelImpl:
    """
    Model implementation configuration defines everything known about a model
    implementations before runtime, e.g. not handling ports, available devices"""

    image_name: str
    image_tag: str
    device_configurations: Set["DeviceConfigurations"]
    docker_config: Dict[str, Any]
    service_route: str
    setup_type: SetupTypes
    model_type: ModelTypes
    hf_model_id: str = None
    model_name: str = None     # uses defaults based on hf_model_id
    model_id: str = None       # uses defaults based on hf_model_id
    impl_id: str = "tt-metal"  # implementation ID
    version: str = "0.0.1"
    shm_size: str = "32G"
    service_port: int = 7000
    env_file: str = ""
    health_route: str = "/health"
    display_model_type: str = "LLM"
    inference_engine: str = "vllm"
    # tt-inference-server impl_name (e.g. "training-lora", "tt-transformers"),
    # extracted from the catalog's impl object by _impl_selector(). Note the
    # hyphens: this is the value the server matches on, not the underscored
    # impl_id. Disambiguates models whose name+device match multiple engine
    # specs so the server deploys the intended one instead of another engine.
    inference_impl: Optional[str] = None
    param_count: Optional[int] = None
    # Model exists only in tt-inference-server's dev-tier catalog (not yet
    # promoted to prod), so its deploy must set MODEL_SPECS_ENV=dev or run.py
    # won't recognize --model.
    requires_dev_catalog: bool = False
    # Per-board tt-inference-server build this model needs, e.g.
    # {"P150": "stisi/feat-qwen35-9b-blackhole-devicespec"}. Keyed by device
    # because one catalog entry usually covers several boards and only some of
    # them may need a non-default build. Values accept a branch, tag, or 40-char
    # commit SHA. Absent/unmatched device -> the globally pinned artifact.
    # Only honoured for requires_dev_catalog models (see
    # docker_control.views._resolve_artifact_ref).
    inference_artifact_ref: Optional[Dict[str, str]] = None
    # Board types (detect_board_type names, e.g. "P300x2") this model must not
    # be offered or deployed on even though one of its device_configurations
    # maps onto them, e.g. a P150-only model on one chip of a multi-chip board
    # that has not been validated there.
    excluded_boards: Tuple[str, ...] = ()
    # True when the model's warm-up hangs on a host whose IOMMU translates DMA
    # for the Tenstorrent devices. UMD then pins ordinary memory through the
    # KMD's PIN_PAGES ioctl instead of mapping 1G hugepages, and PaddleOCR-VL
    # spins in that ioctl. Such a model deploys only with the IOMMU off or in
    # passthrough (iommu=pt); see docker_control.host_checks.
    requires_iommu_passthrough: bool = False
    # Hand-derived tt-inference-server ModelSpec JSON to pass as
    # --runtime-model-spec-json when deploying on the given device, for a
    # (model, device) pair the source artifact never declares -- e.g. a model
    # that only ships a multi-chip mesh spec but genuinely runs on one chip or
    # one card. Keyed by the tt-studio device name (e.g. "P150"); paths are
    # relative to TT_STUDIO_ROOT. See sync_models_from_inference_server's
    # STUDIO_CHIP_TIER_MODELS/apply_chip_tier_overrides, which generate the spec
    # files and populate this, and docker_utils.run_container, which consumes it.
    runtime_model_spec_overrides: Optional[Dict[str, str]] = None
    # Catalog readiness (COMPLETE/FUNCTIONAL/EXPERIMENTAL) of this impl's own
    # catalog row. Kept per impl, not per model_name: one model can have rows
    # on several engines (e.g. a vLLM chat row and a forge training row) with
    # different statuses.
    status: Optional[str] = None
    # vLLM --tool-call-parser / --reasoning-parser, from the model support spec.
    tool_call_parser: Optional[str] = None
    reasoning_parser: Optional[str] = None

    def __post_init__(self):
        # _init methods compute values that are dependent on other values
        self._init_model_name()
        
        self.docker_config.update({"volumes": self.get_volume_mounts()})
        self.docker_config["shm_size"] = self.shm_size
        self.docker_config["environment"]["HF_MODEL_PATH"] = self.hf_model_id
        self.docker_config["environment"]["HF_HOME"] = Path(
            backend_config.model_container_cache_root
        ).joinpath("huggingface")
        
        # Set environment variable if N150_WH_ARCH_YAML, N300_WH_ARCH_YAML, or N300x4_WH_ARCH_YAML is in the device configurations
        if (
            DeviceConfigurations.N150_WH_ARCH_YAML in self.device_configurations
            or DeviceConfigurations.N300_WH_ARCH_YAML in self.device_configurations
            or DeviceConfigurations.N300x4_WH_ARCH_YAML in self.device_configurations
        ):
            self.docker_config["environment"]["WH_ARCH_YAML"] = (
                "wormhole_b0_80_arch_eth_dispatch.yaml"
            )

        # Training containers: keep long-running jobs alive across restarts and enable persistence.
        # setdefault lets catalog `env_vars` or a model env file override these.
        if self.model_type == ModelTypes.TRAINING:
            training_job_env = {
                "JOB_CLEANUP_INTERVAL_SECONDS": "10000",
                "JOB_MAX_STUCK_TIME_SECONDS": "100000",
                "REQUEST_PROCESSING_TIMEOUT_SECONDS": "100000",
                "ENABLE_JOB_PERSISTENCE": "true",
            }
            for _key, _value in training_job_env.items():
                self.docker_config["environment"].setdefault(_key, _value)

        # Whisper is trained on 30-second windows. Left unset, the media server
        # sizes its internal audio chunks by worker count and drops to 3s on an
        # 8+ worker box, which costs accuracy and invites hallucination. Pinning
        # the window here rather than in the catalog keeps it through a
        # sync_models_from_inference_server run, which rewrites env_vars.
        if self.model_type == ModelTypes.SPEECH_RECOGNITION:
            speech_recognition_env = {
                "AUDIO_CHUNK_DURATION_SECONDS": "30",
                "AUDIO_LANGUAGE": "English",
            }
            for _key, _value in speech_recognition_env.items():
                self.docker_config["environment"].setdefault(_key, _value)

        # model env file must be interpreted here
        if not self.env_file:
            _env_file = self.get_model_env_file()
        else:
            _env_file = self.env_file

        # env file should be in persistent volume mounted
        env_dict = load_dotenv_dict(_env_file)
        # env file overrides any existing docker environment variables
        self.docker_config["environment"].update(env_dict)

    @property
    def image_version(self) -> str:
        return f"{self.image_name}:{self.image_tag}"

    @property
    def volume_name(self) -> str:
        # by default share volume with later versions of the image
        return f"volume_{self.model_id}"

    @property
    def container_base_name(self) -> str:
        return self.image_name.split("/")[-1]

    @property
    def deployment_container_name(self) -> str:
        # Mirrors get_default_model_id() so a training container doesn't fight a
        # chat container of the same model_name for one Docker name.
        if self.model_type == ModelTypes.TRAINING:
            return f"{self.model_name}-training"
        return self.model_name

    @property
    def host_path(self) -> Path:
        return Path(backend_config.host_peristent_storage_volume).joinpath(
            self.volume_name
        )

    @property
    def volume_path(self) -> Path:
        return Path(backend_config.persistent_storage_volume).joinpath(self.volume_name)

    @property
    def backend_weights_dir(self) -> Path:
        weights_dir = self.volume_path.joinpath(backend_config.weights_dir)
        return weights_dir

    @property
    def model_container_weights_dir(self) -> Path:
        weights_dir = Path(
            backend_config.model_container_cache_root, backend_config.weights_dir
        )
        return weights_dir

    @property
    def backend_hf_home(self) -> Path:
        return self.backend_weights_dir.joinpath("huggingface")

    def _init_model_name(self):
        # Note: ONLY run this in __post_init__
        # need to use __setattr__ because instance is frozen
        assert self.hf_model_id or self.model_name, "either hf_model_id or model_name must be set."
        if not self.model_name:
            # use basename of HF model ID to use same format as tt-transformers
            object.__setattr__(self, 'model_name', Path(self.hf_model_id).name)
        if not self.model_id:
            object.__setattr__(self, 'model_id', self.get_default_model_id())
        if not self.hf_model_id:
            logger.info(f"model_name:={self.model_name} does not have a hf_model_id set")

    def get_default_model_id(self):
        # A training row can share model_name and version with a chat row
        # (Llama-3.1-8B-Instruct), so it gets its own id.
        if self.model_type == ModelTypes.TRAINING:
            return f"id_{self.impl_id}-{self.model_name}-training-v{self.version}"
        return f"id_{self.impl_id}-{self.model_name}-v{self.version}"
        
    def get_model_env_file(self):
        ret_env_file = None
        model_env_dir_name = "model_envs"
        model_env_dir = Path(backend_config.persistent_storage_volume).joinpath(model_env_dir_name)
        if model_env_dir.exists():
            env_fname = f"{self.model_name}.env"
            model_env_fpath = model_env_dir.joinpath(env_fname)
            if model_env_fpath.exists():
                ret_env_file = model_env_fpath
            else:
                logger.warning(f"for model {self.model_name} env file: {model_env_fpath} does not exist, have you run tt-inference-server setup.sh for the model?")
        else:
            # Models deployed through the TT Inference Server /run endpoint never
            # populate model_envs — the inference server owns their environment. The
            # directory is legitimately absent on a normal install, so this is not a
            # warning, and "run setup.sh" is not advice a TT-Studio user should follow.
            logger.debug(f"{model_env_dir} does not exist; no per-model env file to load")
        return ret_env_file

    def get_volume_mounts(self):
        # use type=volume for persistent storage with a Docker managed named volume
        # target: this should be set to same location as the CACHE_ROOT environment var
        host_hugepages_path = "/dev/hugepages-1G"

        # Ensure host_path exists with proper permissions before Docker creates it as root
        host_path = self.host_path
        if not host_path.exists():
            host_path.mkdir(parents=True, exist_ok=True, mode=0o777)

        volume_mounts = {
            host_path: {
                "bind": backend_config.model_container_cache_root,
                "mode": "rw",
            },
            host_hugepages_path: {"bind": "/dev/hugepages-1G", "mode": "rw"},
        }
        return volume_mounts

    def setup(self):
        # verify model setup and runtime setup 
        self.init_volumes()

    def init_volumes(self):
        # check volumes
        if self.setup_type == SetupTypes.TT_INFERENCE_SERVER:
            if self.volume_path.exists():
                # logger.info(f"Found {self.volume_path}")  # Temporarily hidden
                pass
            else:
                # logger.info(f"Model volume does not exist: {self.volume_path}")  # Temporarily hidden
                # logger.error(f"Initialize this model by running the tt-inference-server setup.sh script")  # Temporarily hidden
                pass
        elif self.setup_type == SetupTypes.MAKE_VOLUMES:
            if not self.volume_path.exists():
                # if not setup is required for the model, backend can make the volume
                self.volume_path.mkdir(parents=True, exist_ok=True)
        elif self.setup_type == SetupTypes.NO_SETUP:
            # logger.info(f"Model {self.model_id} does not require a volume")  # Temporarily hidden
            pass

    def asdict(self):
        return asdict(self)


def base_docker_config():
    return {
        # Note: mounts and devices are determined in `docker_utils.py`
        "auto_remove": True,
        "cap_add": "ALL",  # TODO: add minimal permissions
        "detach": True,
        "environment": {
            "JWT_SECRET": backend_config.jwt_secret,
            "CACHE_ROOT": backend_config.model_container_cache_root,
        },
    }


# ---------------------------------------------------------------------------
# JSON-based model loader
# ---------------------------------------------------------------------------

CATALOG_JSON = Path(__file__).parent / "models_from_inference_server.json"

# device_type strings in the catalog → DeviceConfigurations member names
# (only names that actually exist in the enum; others are skipped)
_CATALOG_DEVICE_MAP = {
    "N150": "N150",
    "N300": "N300",
    "T3K": "T3K",
    "N150X4": "N150X4",
    "P100": "P100",
    "P150": "P150",
    "P150X4": "P150X4",
    "P150X8": "P150X8",
    "GALAXY": "GALAXY",
    "GALAXY_T3K": "GALAXY_T3K",
    # Blackhole P300 family
    "P300": "P300",
    "P300x2": "P300x2",
    "P300Cx2": "P300x2",   # stale name from older catalog syncs
}


def load_model_implementations_from_json(json_path: Path) -> list:
    with open(json_path) as f:
        catalog = json.load(f)
    impls = []
    for entry in catalog["models"]:
        # Models the catalog marks unavailable are not offered for deploy. The
        # row stays in the JSON (with the reason) rather than being deleted, so a
        # catalog resync can't quietly reintroduce a model we already know is
        # broken or has no UI yet. See STUDIO_UNAVAILABLE_MODELS in
        # sync_models_from_inference_server.py. Absent field == available.
        if entry.get("available_in_studio") is False:
            logger.info(
                f"Skipping {entry.get('model_name')}: "
                f"{entry.get('unavailable_reason')} - {entry.get('unavailable_details')}"
            )
            continue
        docker_image = entry.get("docker_image") or ""
        if ":" in docker_image:
            image_name, image_tag = docker_image.rsplit(":", 1)
        else:
            image_name, image_tag = docker_image, "latest"

        device_configs = {
            DeviceConfigurations[_CATALOG_DEVICE_MAP[d]]
            for d in entry.get("device_configurations", [])
            if d in _CATALOG_DEVICE_MAP
        }

        try:
            model_type = ModelTypes[entry["model_type"]]
        except KeyError:
            model_type = ModelTypes.CHAT

        try:
            setup_type = SetupTypes[entry["setup_type"]]
        except KeyError:
            setup_type = SetupTypes.TT_INFERENCE_SERVER

        cfg = base_docker_config()
        cfg["environment"].update(entry.get("env_vars") or {})

        impl = ModelImpl(
            model_name=entry["model_name"],
            hf_model_id=entry.get("hf_model_id"),
            image_name=image_name,
            image_tag=image_tag,
            device_configurations=device_configs,
            docker_config=cfg,
            service_route=entry["service_route"],
            health_route=entry.get("health_route", "/health"),
            setup_type=setup_type,
            model_type=model_type,
            version=entry.get("version", "0.0.1"),
            shm_size=entry.get("shm_size", "32G"),
            display_model_type=entry.get("display_model_type", "LLM"),
            inference_engine=entry.get("inference_engine", "vllm"),
            inference_impl=_impl_selector(entry.get("impl")),
            param_count=entry.get("param_count"),
            requires_dev_catalog=entry.get("requires_dev_catalog", False),
            inference_artifact_ref=entry.get("inference_artifact_ref"),
            excluded_boards=tuple(entry.get("excluded_boards") or ()),
            requires_iommu_passthrough=bool(entry.get("requires_iommu_passthrough", False)),
            runtime_model_spec_overrides=entry.get("runtime_model_spec_overrides"),
            status=entry.get("status"),
            tool_call_parser=entry.get("tool_call_parser"),
            reasoning_parser=entry.get("reasoning_parser"),
        )
        impls.append(impl)
    return impls


# ---------------------------------------------------------------------------
# Hardcoded models NOT present in tt-inference-server catalog
# ---------------------------------------------------------------------------

_ALL_WH_BOARDS = {
    DeviceConfigurations.N150,
    DeviceConfigurations.N150_WH_ARCH_YAML,
    DeviceConfigurations.N300,
    DeviceConfigurations.N300_WH_ARCH_YAML,
    DeviceConfigurations.N300x4,
    DeviceConfigurations.N300x4_WH_ARCH_YAML,
}

# All supported boards including Blackhole - for models that run on any hardware
_ALL_BOARDS = _ALL_WH_BOARDS | {
    DeviceConfigurations.E150,
    DeviceConfigurations.P100,
    DeviceConfigurations.P150,
    DeviceConfigurations.P150X4,
    DeviceConfigurations.P150X8,
}

_hardcoded_impls = [
    # Object Detection - legacy YOLOv4 (not in tt-inference-server catalog)
    ModelImpl(
        model_name="YOLOv4",
        model_id="id_yolov4v0.0.1",
        image_name="ghcr.io/tenstorrent/tt-inference-server/tt-metal-yolov4-src-base",
        image_tag="v0.0.1-tt-metal-65d246482b3f",
        device_configurations=_ALL_WH_BOARDS,
        docker_config=base_docker_config(),
        shm_size="32G",
        service_port=7000,
        service_route="/objdetection_v2",
        setup_type=SetupTypes.NO_SETUP,
        model_type=ModelTypes.OBJECT_DETECTION,
        display_model_type="CNN",
    ),
    # Legacy Stable-Diffusion-1.4 (not in tt-inference-server catalog)
    ModelImpl(
        model_name="Stable-Diffusion-1.4",
        model_id="id_stable_diffusionv0.1.0",
        image_name="ghcr.io/tenstorrent/tt-inference-server/tt-metal-stable-diffusion-1.4-src-base",
        image_tag="v0.0.1-tt-metal-cc8b4e1dac99",
        device_configurations=_ALL_WH_BOARDS,
        docker_config=base_docker_config(),
        shm_size="32G",
        service_port=7000,
        service_route="/enqueue",
        health_route="/",
        setup_type=SetupTypes.TT_INFERENCE_SERVER,
        model_type=ModelTypes.IMAGE_GENERATION,
        display_model_type="IMAGE",
    ),
]


def validate_model_implemenation_config(impl):
    # no / in model_id strings, model_id will be used in path names
    assert "/" not in impl.model_id


# ---------------------------------------------------------------------------
# Build final model_implmentations dict
# ---------------------------------------------------------------------------

# tt-inference-server names trainer runners `trainer-<variant>`; without a deployment
# record, that's the only way to tell a trainer from a same-named chat model.
TRAINER_MODEL_RUNNER_PREFIX = "trainer-"


def pick_impl_for_container(candidates, env_vars):
    """Pick TRAINING for a trainer runner, a non-training impl otherwise; fall back
    to the first candidate when none has the wanted type."""
    if not candidates:
        return None
    runner = str((env_vars or {}).get("MODEL_RUNNER") or "")
    wants_training = runner.startswith(TRAINER_MODEL_RUNNER_PREFIX)
    for impl in candidates:
        if (impl.model_type == ModelTypes.TRAINING) == wants_training:
            return impl
    return candidates[0]


def register_model_implementations(impls) -> dict:
    registry = {}
    for impl in impls:
        validate_model_implemenation_config(impl)
        # Only training ids are scoped, so same-name, same-version non-training rows
        # on different engines still collide. Fail loudly instead of overwriting.
        if impl.model_id in registry:
            existing = registry[impl.model_id]
            raise ValueError(
                f"Duplicate model_id '{impl.model_id}': "
                f"'{existing.model_name}' ({existing.inference_engine}) and "
                f"'{impl.model_name}' ({impl.inference_engine}) collide. "
                "Give them different versions or model_ids."
            )
        registry[impl.model_id] = impl
    return registry


_json_impls = load_model_implementations_from_json(CATALOG_JSON)

model_implmentations = register_model_implementations(_json_impls + _hardcoded_impls)


# ---------------------------------------------------------------------------
# Chip Requirement Inference
# ---------------------------------------------------------------------------

# Board type classifications for chip allocation
SINGLE_CHIP_BOARDS_STR = {"N150", "N300", "E150", "P100", "P150", "P300"}
MULTI_CHIP_ONLY_BOARDS_STR = {
    "T3K", "GALAXY", "GALAXY_T3K", "P150X4", "P150X8",
    "N150X4", "N300x4", "P300x2", "P300Cx4"
}


def infer_chips_required(device_configurations: Set[DeviceConfigurations]) -> int:
    """
    Infer chip requirements from device_configurations set.

    Logic:
    - If model supports ANY single-chip board → requires 1 chip
    - If model ONLY supports multi-chip boards → requires 4 chips
    - Default to 1 chip for unknown configurations

    Args:
        device_configurations: Set of DeviceConfigurations enum values

    Returns:
        Number of chips required (1 or 4)

    Examples:
        Single-chip model (supports N150, N300, etc.):
            infer_chips_required({DeviceConfigurations.N150, DeviceConfigurations.T3K}) → 1

        Multi-chip only model (only T3K, Galaxy, P150X4):
            infer_chips_required({DeviceConfigurations.T3K, DeviceConfigurations.GALAXY}) → 4
    """
    if not device_configurations:
        return 1  # Default to single chip

    # Convert DeviceConfigurations to string names for comparison
    config_names = {cfg.name for cfg in device_configurations}

    # If ANY single-chip board is supported → 1 chip
    if config_names.intersection(SINGLE_CHIP_BOARDS_STR):
        return 1

    # If ONLY multi-chip boards supported → 4 chips
    if config_names.intersection(MULTI_CHIP_ONLY_BOARDS_STR):
        return 4

    return 1  # Default to single chip for unknown boards


def get_model_chip_requirement(model_name: str) -> int:
    """
    Get chip requirement for a specific model by name.

    Searches through model_implmentations and infers chip requirement
    based on device_configurations.

    Args:
        model_name: Name of the model (e.g., "Llama-3.1-70B-Instruct")

    Returns:
        Number of chips required (1 or 4)
    """
    for impl in model_implmentations.values():
        if impl.model_name == model_name:
            return infer_chips_required(impl.device_configurations)

    # Model not found, default to 1 chip
    logger.warning(f"Model {model_name} not found in model_implmentations, defaulting to 1 chip")
    return 1