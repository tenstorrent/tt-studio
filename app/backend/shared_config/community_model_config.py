# SPDX-License-Identifier: Apache-2.0
#
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Model implementations for community bundles served by tt-model-manager.

Only bundles in tt-cli's verified community catalog are listed (see
tt_model_runner.cmd_catalog). They are published to the Hugging Face Hub, so they
cannot live in the tt-inference-server catalog: that file is regenerated from the release artifact
on every ``--resync`` and hand-added rows there are a maintenance burden by design
(see sync_models_from_inference_server.HAND_OWNED_KEYS). Instead a bundle's manifest,
read through tt-model-manager, is turned into a stand-in impl here.

This follows external_model_config.ExternalModelImpl: the rest of the backend reads
only a handful of attributes off ``model_impl``, so a lightweight frozen dataclass is
enough and avoids pretending a bundle has the deploy-time fields (image_version,
volume_path, env_file) that a catalog ModelImpl carries.

Which page drives each engine and Hub task lives in community_overrides.toml. A
bundle with no page is still listed and deployable, as ModelTypes.UNKNOWN: tracked
and manageable, but offered no interaction page that would 404.
"""

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, FrozenSet, Optional, Tuple

from shared_config.community_overrides import CommunityOverrides, Mark
from shared_config.device_config import DeviceConfigurations
from shared_config.model_type_config import ModelTypes

MODEL_ID_PREFIX = "id_community-"

# Every listed bundle is in tt-cli's verified community catalog: validated to deploy
# and serve, which is what the catalog's FUNCTIONAL grade means.
VERIFIED_COMMUNITY_STATUS = "FUNCTIONAL"

SERVICE_ROUTE = "/v1/chat/completions"
HEALTH_ROUTE = "/health"

# Per type: (service_route, display_model_type, inference_engine). A tt-dit app
# picks its own routes, so an image bundle registers none and the image view identifies
# the contract from the container's OpenAPI document (see image_dialects.resolve_dialect).
_TYPE_DEFAULTS = {
    ModelTypes.CHAT: (SERVICE_ROUTE, "LLM", "vllm"),
    ModelTypes.IMAGE_GENERATION: ("", "IMAGE", "tt-dit"),
    ModelTypes.TTS: ("/v1/audio/speech", "TEXT_TO_SPEECH", "tt-dit"),
    ModelTypes.SPEECH_RECOGNITION: ("/v1/audio/transcriptions", "AUDIO", "tt-dit"),
    ModelTypes.UNKNOWN: ("", "OTHER", "tt-model"),
}

OVERRIDES = CommunityOverrides(
    servable=[t for t in _TYPE_DEFAULTS if t is not ModelTypes.UNKNOWN]
)


def community_model_type(kind: Optional[str], task: Optional[str]) -> ModelTypes:
    """The model type TT Studio serves a bundle as; UNKNOWN when no page drives it."""
    engine = OVERRIDES.engines.get(kind or "")
    if engine is None:
        return ModelTypes.UNKNOWN
    return engine.serve_as or OVERRIDES.served_tasks.get(task or "", ModelTypes.UNKNOWN)


def no_page_reason(kind: Optional[str], task: Optional[str]) -> Optional[str]:
    """Why no TT Studio page drives a bundle, or None when one does."""
    if community_model_type(kind, task) is not ModelTypes.UNKNOWN:
        return None
    if kind not in OVERRIDES.engines:
        return f"TT Studio has no page for the {kind or 'unknown'} engine."
    if task in OVERRIDES.no_page_tasks:
        return OVERRIDES.no_page_tasks[task]
    return f"TT Studio has no page for the {task or 'undeclared'} task."


def vllm_mesh_fallback(kind: Optional[str]) -> bool:
    engine = OVERRIDES.engines.get(kind or "")
    return engine is not None and engine.vllm_mesh_fallback


def unavailable_mark(repo_id: str, profile: Optional[str] = None) -> Optional[Mark]:
    """Why a bundle (or one of its profiles) is hidden, or None when it is offered."""
    return OVERRIDES.unavailable_mark(repo_id, profile)

# A profile's `hardware` label is tt-model-manager's device target. Mapping it onto
# DeviceConfigurations lets a community model flow through the same board-compatibility
# check as a catalog model instead of needing a parallel one.
_HARDWARE_TO_DEVICES = {
    "p100": (DeviceConfigurations.P100,),
    "p150": (DeviceConfigurations.P150,),
    # A two-chip Blackhole mesh, which tt-model-manager scopes to the chips it is given:
    # one P300 card's pair, or two cards of a P150 board. Verified serving on one card
    # of a P300x2 (raahemnabeel/ornith-1.5-35b-a3b).
    "p150x2": (
        DeviceConfigurations.P300,
        DeviceConfigurations.P150X4,
        DeviceConfigurations.P150X8,
    ),
    "p150x4": (DeviceConfigurations.P150X4,),
    "p150x8": (DeviceConfigurations.P150X8,),
    "p300": (DeviceConfigurations.P300,),
    "p300x2": (DeviceConfigurations.P300x2,),
    "n150": (DeviceConfigurations.N150,),
    "n300": (DeviceConfigurations.N300,),
    "t3k": (DeviceConfigurations.T3K,),
}


# tt-model-manager filters the Hub catalog by architecture, while TT Studio detects a
# board. Blackhole boards are P-series, Wormhole boards N-series (T3K/Galaxy included).
_BOARD_PREFIX_TO_ARCH = (("p", "blackhole"), ("n", "wormhole"), ("e", "grayskull"))


def arch_for_board(board_type: Optional[str]) -> Optional[str]:
    """The tt-model-manager arch for a detected board, or None when unknown."""
    board = (board_type or "").lower()
    if not board or board == "unknown":
        return None
    if board.startswith(("t3k", "t3000", "galaxy")):
        return "wormhole"
    for prefix, arch in _BOARD_PREFIX_TO_ARCH:
        if board.startswith(prefix):
            return arch
    return None


def community_model_id(repo_id: str, profile: Optional[str] = None) -> str:
    """The model_id TT Studio uses for one (bundle, profile) pair.

    Namespaced so a Hub repo can never collide with a catalog entry: several lookups
    resolve a model by name, and a bundle called "Llama-3.1-8B-Instruct" must not
    shadow the catalog's.
    """
    return f"{MODEL_ID_PREFIX}{repo_id}@{profile}" if profile else f"{MODEL_ID_PREFIX}{repo_id}"


def is_community_model_id(model_id: Optional[str]) -> bool:
    return bool(model_id) and str(model_id).startswith(MODEL_ID_PREFIX)


# tt-cli's verified community catalog, as run.py stores it; the bundled copy is the
# offline fallback. The same files the listing reads through inference-api.
_CATALOG = Path(__file__).parent / "community_catalog_enriched.json"
_CATALOG_BUNDLED = Path(__file__).parent / "community_catalog_bundled.json"


def _verified_rows() -> list:
    path = _CATALOG if _CATALOG.exists() else _CATALOG_BUNDLED
    try:
        rows = json.loads(path.read_text()).get("bundles") or []
    except (OSError, ValueError, AttributeError):
        return []
    return [row for row in rows if isinstance(row, dict)]


def is_verified_bundle(repo_id: str) -> bool:
    """Whether ``repo_id`` is in the verified community catalog."""
    return any(row.get("repo") == repo_id for row in _verified_rows())


def verified_bundle_repos() -> FrozenSet[str]:
    """The verified community catalog's repo ids, lowercased (Hub ids are
    case-insensitive; tt-cli compares them that way)."""
    return frozenset(
        row["repo"].lower() for row in _verified_rows() if isinstance(row.get("repo"), str)
    )


def parse_community_model_id(model_id: str) -> Tuple[str, Optional[str]]:
    """Split a community model_id back into ``(repo_id, profile)``."""
    if not is_community_model_id(model_id):
        raise ValueError(f"not a community model_id: {model_id!r}")
    remainder = str(model_id)[len(MODEL_ID_PREFIX):]
    repo_id, _, profile = remainder.partition("@")
    return repo_id, profile or None


def devices_for_hardware(hardware: Optional[str]) -> FrozenSet[DeviceConfigurations]:
    """Device configurations a profile's hardware label corresponds to.

    An unknown label yields an empty set, which reads as "compatibility unknown"
    rather than "incompatible" — a new device target should not silently hide a model.
    """
    return frozenset(_HARDWARE_TO_DEVICES.get((hardware or "").lower(), ()))


def profile_for_chips(
    bundle: Dict[str, Any], chips: int, preferred: Optional[str] = None
) -> Optional[str]:
    """The profile opening exactly ``chips`` chips: ``preferred`` if it does, else the first."""
    names = [
        p.get("name")
        for p in bundle.get("profiles") or []
        if p.get("name") and int(p.get("chips_required") or 1) == chips
    ]
    return preferred if preferred in names else next(iter(names), None)


@dataclass(frozen=True)
class CommunityModelImpl:
    """Stand-in model_impl for a tt-model-manager bundle."""

    model_name: str
    model_id: str
    repo_id: str
    profile: str
    model_type: ModelTypes = ModelTypes.CHAT
    service_route: str = SERVICE_ROUTE
    health_route: str = HEALTH_ROUTE
    service_port: int = 7000
    hf_model_id: Optional[str] = None
    inference_engine: str = "vllm"
    display_model_type: str = "LLM"
    param_count: Optional[int] = None
    # Declared by the bundle author in the manifest, so unlike the catalog path this
    # needs no per-family parser heuristic.
    tool_calling_enabled: bool = False
    reasoning_parser: Optional[str] = None
    # Chips the profile's mesh opens. Authoritative for chip-slot reservation:
    # tt-model-manager grants the container every device and selects the mesh itself.
    chips_required: int = 1
    device_configurations: FrozenSet[DeviceConfigurations] = frozenset()
    arch: Optional[str] = None
    kind: str = "vllm-plugin"
    image: Optional[str] = None
    author: Optional[str] = None
    installed: bool = False
    max_model_len: Optional[int] = None
    # True for every instance — lets callers tell a community impl from a catalog one.
    is_community: bool = True
    profiles: Tuple[str, ...] = field(default_factory=tuple)

    def asdict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["model_type"] = self.model_type.value
        data["device_configurations"] = sorted(d.name for d in self.device_configurations)
        return data


def build_community_model_impl(
    bundle: Dict[str, Any],
    profile_name: Optional[str] = None,
    service_port: int = 7000,
) -> CommunityModelImpl:
    """Build an impl from a ``/community/models/{repo_id}`` document.

    ``bundle`` is the runner's ``inspect`` output: repo_id, kind, task, arch, image,
    weights_repo, default_profile and one entry per serve profile.
    """
    repo_id = bundle["repo_id"]
    profiles = bundle.get("profiles") or []
    wanted = profile_name or bundle.get("default_profile")
    profile = next(
        (p for p in profiles if p.get("name") == wanted),
        profiles[0] if profiles else {},
    )
    resolved_profile = profile.get("name") or wanted or "default"
    kind = bundle.get("kind") or "vllm-plugin"
    model_type = community_model_type(kind, bundle.get("task"))
    service_route, display_type, engine = _TYPE_DEFAULTS[model_type]
    return CommunityModelImpl(
        # The Hub id is the model's identity everywhere in the UI: it carries the
        # author, which is the whole point of showing a community model as community.
        model_name=repo_id,
        model_id=community_model_id(repo_id, resolved_profile),
        repo_id=repo_id,
        profile=resolved_profile,
        model_type=model_type,
        service_route=service_route,
        display_model_type=display_type,
        inference_engine=engine,
        service_port=service_port,
        hf_model_id=bundle.get("weights_repo"),
        tool_calling_enabled=bool(profile.get("tool_parser")),
        reasoning_parser=profile.get("reasoning_parser"),
        chips_required=int(profile.get("chips_required") or 1),
        device_configurations=devices_for_hardware(profile.get("hardware")),
        arch=bundle.get("arch"),
        kind=kind,
        image=bundle.get("image"),
        author=repo_id.split("/")[0] if "/" in repo_id else None,
        installed=bool(bundle.get("installed")),
        max_model_len=profile.get("max_model_len"),
        profiles=tuple(p.get("name") for p in profiles if p.get("name")),
    )


def community_impl_from_deployment(deployment) -> Optional[CommunityModelImpl]:
    """Rebuild an impl from a community deployment record, with no Hub request.

    Used when reconciling live containers: the record already holds everything the
    deploy cache and the inference views read, and the canonical listing runs often
    enough that re-reading a manifest per container would be a network call per poll.
    """
    model_id = getattr(deployment, "community_model_id", None)
    if not model_id:
        return None
    try:
        repo_id, profile = parse_community_model_id(model_id)
    except ValueError:
        return None
    try:
        model_type = ModelTypes(
            getattr(deployment, "model_type", None) or ModelTypes.CHAT
        )
    except ValueError:
        model_type = ModelTypes.CHAT
    default_route, display_type, engine = _TYPE_DEFAULTS.get(
        model_type, _TYPE_DEFAULTS[ModelTypes.CHAT]
    )
    return CommunityModelImpl(
        model_name=getattr(deployment, "model_name", None) or repo_id,
        model_id=model_id,
        repo_id=repo_id,
        profile=profile or "default",
        model_type=model_type,
        display_model_type=display_type,
        inference_engine=engine,
        service_route=getattr(deployment, "service_route", None) or default_route,
        service_port=getattr(deployment, "port", None) or 7000,
        hf_model_id=getattr(deployment, "hf_model_id", None),
        tool_calling_enabled=bool(getattr(deployment, "tool_calling_enabled", False)),
        reasoning_parser=getattr(deployment, "reasoning_parser", None),
        chips_required=len(getattr(deployment, "device_ids", None) or [0]),
        arch=getattr(deployment, "device", None) or None,
        author=repo_id.split("/")[0] if "/" in repo_id else None,
        installed=True,
    )
