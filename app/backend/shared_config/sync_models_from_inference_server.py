# SPDX-License-Identifier: Apache-2.0
#
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""
Sync script: builds models_from_inference_server.json (co-located with this
script) from tt-cli's model support spec (model_support.json, fetched beside it
by run.py from TT_MODEL_SUPPORT_URL) when its release matches the
tt-inference-server artifact. The artifact's release_model_spec.json (or the
legacy model_specs_output.json / model_spec.json names) then fills only the
fields the spec lacks, and model_overrides.toml only adds what the spec does not
say. Without a matching spec it builds from the artifact and model_overrides.toml.

Run from any directory:
    python app/backend/shared_config/sync_models_from_inference_server.py
"""

import copy
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
SCRIPT_DIR = Path(__file__).parent
OUTPUT_JSON = SCRIPT_DIR / "models_from_inference_server.json"

# Source JSON resolution order:
#   1. Explicit --source CLI argument
#   2. TT_INFERENCE_ARTIFACT_PATH env var (set by run.py after artifact download)
#   3. .artifacts/tt-inference-server/ next to repo root (artifact default location)
#   4. tt-inference-server/ next to repo root (manual local dev checkout)
# Filenames tried per directory, newest release layout first:
_SOURCE_FILENAMES = ["release_model_spec.json", "model_specs_output.json", "model_spec.json"]
_REPO_ROOT = SCRIPT_DIR / "../../.."
_CANDIDATE_SOURCES = [
    _REPO_ROOT / f".artifacts/tt-inference-server/{name}" for name in _SOURCE_FILENAMES
] + [
    _REPO_ROOT / f"tt-inference-server/{name}" for name in _SOURCE_FILENAMES
]


# Catalog keys that are curated by hand and can never be derived from the
# tt-inference-server source JSON. Without explicit preservation, every resync
# rebuilds the catalog from scratch and silently drops them -- someone fixes a
# deploy by editing the catalog, then loses the fix on the next --resync with no
# error. Adding a future hand-owned field means adding it here. See issue #977.
HAND_OWNED_KEYS = (
    "requires_dev_catalog",
    "inference_artifact_ref",
    "hand_owned",
    "excluded_boards",
    "requires_iommu_passthrough",
)

# Marker for a hand-added entry (e.g. the forge TRAINING rows, absent from prod
# snapshots). It outranks a synced entry of the same identity -- (model_name,
# inference_engine); a same-name row on another engine (the vLLM CHAT beside the
# forge TRAINING "Llama-3.1-8B-Instruct") is left alone so both coexist.
HAND_OWNED_MARKER = "hand_owned"

# ---------------------------------------------------------------------------
# Studio availability
# ---------------------------------------------------------------------------
# The source artifact advertises models TT-Studio must not offer in its deploy
# dropdown. Deleting those rows from the catalog was the old approach and it
# does not survive: normalize() rebuilds from the source JSON, so every removal
# had to be re-done by hand after each resync (see the string of "remove
# non-working models" commits), and the catalog lost the record of *why* a model
# was pulled. Instead the rows stay and carry a mark, applied on every sync from
# model_overrides.toml's [[unavailable]] entries, so hiding a model is a
# one-line, reproducible edit there rather than a JSON deletion someone has to
# remember to repeat.
#
# Two distinct reasons, deliberately not conflated:
#   known_broken          - the model does not deploy or does not run correctly
#                           on TT hardware today. It is a bug, and the details
#                           say what breaks.
#   unsupported_in_studio - the model works fine on the inference server, but
#                           TT-Studio has no UI for its modality yet. Nothing is
#                           broken; there is just nowhere to put it.
#
# These marks are script-owned, NOT hand-owned: model_overrides.toml is the
# single source of truth, so deleting an entry there genuinely unhides the
# model on the next sync instead of a stale flag in the JSON resurrecting it.
from model_overrides import (
    CHIP_TIER_MODELS as STUDIO_CHIP_TIER_MODELS,
    CHIP_TIERS as STUDIO_CHIP_TIERS,
    PARSER_FIELDS,
    PARSER_OVERRIDES,
    STUDIO_UNAVAILABLE_DEVICES,
    STUDIO_UNAVAILABLE_MODELS,
    STUDIO_UNAVAILABLE_REASONS,
)

# Model types TT-Studio can deploy but has no interface for. These work.
# For models of types that TT-Studio can deploy but has no interface for, add them here.
UNSUPPORTED_STUDIO_MODEL_TYPES: dict[str, str] = {}



# Per-device unavailability and the chip-tier table (STUDIO_UNAVAILABLE_DEVICES,
# STUDIO_CHIP_TIER_MODELS, STUDIO_CHIP_TIERS) are imported above from
# model_overrides -- see model_overrides.toml's [[unavailable]] and
# [[chip_tier]] entries for the data and model_overrides.py's docstring for the
# exact shapes. Sync REMOVES a marked device from device_configurations and
# records why in an "unavailable_devices" object: every consumer already gates
# on device_configurations (docker_control's compatibility check, the
# frontend's is_compatible badge, infer_chips_required), so per-device hiding
# needs no new logic anywhere. If every device is removed this way, the model
# falls back to being hidden outright rather than left with an empty list.

RUNTIME_MODEL_SPECS_DIR = SCRIPT_DIR / "runtime_model_specs"


def _load_upstream_model_spec(hf_model_repo: str, board_device: str) -> dict | None:
    """The real, current upstream ModelSpec for hf_model_repo on board_device,
    as a plain dict, fetched straight from the tt-inference-server artifact's
    own workflows.model_spec (the same resolution run.py itself uses).

    Never raises -- returns None if the artifact isn't fetched yet or the pair
    can't be resolved, so callers can fall back to leaving an already-generated
    file in place instead of breaking the whole catalog sync.
    """
    try:
        artifact_root = resolve_source_json().parent
    except FileNotFoundError:
        return None
    artifact_root_str = str(artifact_root)
    if artifact_root_str not in sys.path:
        sys.path.insert(0, artifact_root_str)
    os.environ.setdefault(
        "OVERRIDE_BENCHMARK_TARGETS",
        str(artifact_root / "reference_config/benchmarking/benchmark_targets/model_performance_reference.json"),
    )
    try:
        import workflows.utils as _wf_utils

        _wf_utils.get_repo_root_path = lambda marker=".git", _root=artifact_root: _root
        from workflows.model_spec import get_runtime_model_spec

        spec, _impl, _engine = get_runtime_model_spec(hf_model_repo, board_device)
        return spec.get_serialized_dict()
    except Exception as e:
        print(
            f"chip-tier override: could not load upstream spec for "
            f"{hf_model_repo} on {board_device}: {e}"
        )
        return None


def _derive_chip_tier_spec(base: dict, device_type: str, device_ids: str) -> dict:
    """One P150/P300 variant of `base` (a real whole-board spec dict): same
    model/image/engine, with only the device identity and worker split
    overridden. VLLMForge on P300 already uses this exact DEVICE_IDS_2 pattern
    upstream (tt-media-server/config/constants.py) -- this just derives the
    equivalent spec for a model that has no native P150/P300 entry."""
    spec = copy.deepcopy(base)
    spec["device_type"] = device_type
    spec["device_model_spec"]["device"] = device_type
    spec["model_id"] = spec["model_id"].rsplit("_", 1)[0] + "_" + device_type.lower()
    vllm_overrides = json.dumps(
        {
            "model": spec["hf_model_repo"],
            "max_model_length": 2048,
            "max_num_batched_tokens": 16384,
            "min_context_length": 32,
            "max_num_seqs": 8,
        }
    )
    for env in (spec["device_model_spec"]["env_vars"], spec["env_vars"]):
        env["MESH_DEVICE"] = device_type
        env["DEVICE_IDS"] = device_ids
        env["IS_GALAXY"] = "false"
        env["VLLM"] = vllm_overrides
    return spec


def apply_chip_tier_overrides(models: list) -> list:
    """Regenerate the P150/P300 runtime_model_specs/*.json for each model in
    STUDIO_CHIP_TIER_MODELS from its real, current upstream board spec, and
    point device_configurations + runtime_model_spec_overrides at them.
    Returns the list of model_names touched.

    Idempotent, and safe to re-run even offline: each tier's file is
    regenerated from the live artifact every run (so it can never drift from
    the real spec), but a model whose upstream spec can't be fetched this run
    keeps whatever file already exists on disk instead of losing the override.
    """
    RUNTIME_MODEL_SPECS_DIR.mkdir(parents=True, exist_ok=True)
    by_name = {m["model_name"]: m for m in models}
    touched = []
    for model_name, board_device in STUDIO_CHIP_TIER_MODELS.items():
        model = by_name.get(model_name)
        if not model:
            continue
        base = _load_upstream_model_spec(model["hf_model_id"], board_device)
        devices = list(model.get("device_configurations") or [])
        specs = dict(model.get("runtime_model_spec_overrides") or {})
        for device_type, device_ids in STUDIO_CHIP_TIERS[model_name].items():
            spec_path = RUNTIME_MODEL_SPECS_DIR / f"{model_name.lower()}-{device_type.lower()}.json"
            if base is not None:
                derived = _derive_chip_tier_spec(base, device_type, device_ids)
                with open(spec_path, "w") as f:
                    json.dump(derived, f, indent=2)
                    f.write("\n")
            elif not spec_path.exists():
                continue  # No fresh base and no existing file -- can't offer this tier.
            if device_type not in devices:
                devices.append(device_type)
            specs[device_type] = str(spec_path.relative_to(_REPO_ROOT.resolve()))
        devices.sort()
        model["device_configurations"] = devices
        model["runtime_model_spec_overrides"] = specs
        touched.append(model_name)
    return touched


def apply_device_availability(models: list) -> list:
    """Drop per-device entries a board can't actually run, recording why.

    Marks start from the spec's own (`_spec_unavailable`, set by
    apply_model_support); the table only adds devices the spec does not mark,
    so it never rewrites the spec's reason. Returns
    [(model_name, device, reason)] for what was removed. Idempotent: the device
    is already gone on a re-run, and the recorded reason is rebuilt rather than
    trusted from the file.
    """
    removed = []
    for model in models:
        model.pop("unavailable_devices", None)
        marks = model.pop("_spec_unavailable", None) or {}
        spec_devices = set(model.pop("_spec_devices", None) or ())
        overrides = STUDIO_UNAVAILABLE_DEVICES.get(model["model_name"]) or {}
        if not marks and not overrides:
            continue

        devices = list(model.get("device_configurations") or [])
        for device, (reason, details) in overrides.items():
            if reason not in STUDIO_UNAVAILABLE_REASONS:
                raise ValueError(
                    f"{model['model_name']}/{device}: unknown reason {reason!r}; "
                    f"expected one of {STUDIO_UNAVAILABLE_REASONS}"
                )
            if device in marks:
                continue
            # Record the mark even if the artifact never claimed this device, so a
            # stale table entry is visible rather than silently doing nothing.
            marks[device] = {"reason": reason, "details": details}
            if device in devices:
                devices.remove(device)
                removed.append((model["model_name"], device, reason))
            elif device not in spec_devices:
                # The key matched no declared device, so nothing was blocked. Nearly
                # always a typo -- "P150x4" vs the catalog's "P150X4" shipped once
                # and left the model on offer on a board it was meant to be pulled
                # from. Say so loudly; a silent no-op is the whole failure mode.
                near = [d for d in devices if d.lower() == device.lower()]
                hint = f" Did you mean {near[0]!r}?" if near else ""
                print(
                    f"WARNING: {model['model_name']}: '{device}' is not one of its "
                    f"devices {devices}, so nothing was blocked.{hint}"
                )

        model["device_configurations"] = devices
        model["unavailable_devices"] = marks

        # Nothing left to deploy on: hide the model rather than shipping an entry
        # with an empty device list, which every board would read as incompatible
        # with no explanation.
        if not devices:
            model["available_in_studio"] = False
            model["unavailable_reason"] = "known_broken"
            model["unavailable_details"] = (
                "No supported device left: "
                + "; ".join(f"{d}: {m['details']}" for d, m in sorted(marks.items()))
            )

    return removed


def apply_parser_overrides(models: list) -> list:
    """Fill [[parser_override]] values into vLLM rows that lack them. Returns the names touched."""
    touched = []
    for model in models:
        parsers = PARSER_OVERRIDES.get(model["model_name"]) or {}
        if (model.get("inference_engine") or "").lower() != "vllm":
            continue
        missing = {k: v for k, v in parsers.items() if not model.get(k)}
        if missing:
            model.update(missing)
            touched.append(model["model_name"])
    return touched


def table_marks_beyond_spec(models: list) -> list:
    """model_overrides.toml availability marks the spec does not already make."""
    added = []
    for model in models:
        name = model["model_name"]
        if name in STUDIO_UNAVAILABLE_MODELS:
            added.append(name)
        spec_marks = model.get("_spec_unavailable") or {}
        added += [f"{name}/{d}" for d in STUDIO_UNAVAILABLE_DEVICES.get(name) or {} if d not in spec_marks]
    return added


def apply_studio_availability(models: list) -> list:
    """Stamp availability marks on every model, and return the hidden ones.

    Authoritative and idempotent: any pre-existing mark is cleared first, so the
    tables above fully determine what is hidden. A model that is available
    carries no availability fields at all -- the catalog stays readable, and a
    consumer treats "no mark" as available.
    """
    hidden = []
    for model in models:
        for key in ("available_in_studio", "unavailable_reason", "unavailable_details"):
            model.pop(key, None)

        override = STUDIO_UNAVAILABLE_MODELS.get(model["model_name"])
        if override:
            reason, details = override
        elif model.get("model_type") in UNSUPPORTED_STUDIO_MODEL_TYPES:
            reason = "unsupported_in_studio"
            details = UNSUPPORTED_STUDIO_MODEL_TYPES[model["model_type"]]
        else:
            continue

        if reason not in STUDIO_UNAVAILABLE_REASONS:
            raise ValueError(
                f"{model['model_name']}: unknown reason {reason!r}; "
                f"expected one of {STUDIO_UNAVAILABLE_REASONS}"
            )
        model["available_in_studio"] = False
        model["unavailable_reason"] = reason
        model["unavailable_details"] = details
        hidden.append((model["model_name"], reason))

    return hidden


def _impl_selector(value):
    """Reduce tt-inference-server's impl object to the string its endpoints match on.

    The server selects with `spec.impl.impl_name == impl` and run.py builds its
    --impl choices from impl_name, so the hyphenated impl_name ("tt-transformers")
    is the wire value -- not the underscored impl_id ("tt_transformers"). The two
    differ for 9 of the 10 impls in the v0.19.0 artifact. impl_id is a fallback
    for objects that predate impl_name.

    Stdlib-only, kept local: this script runs standalone on the host interpreter,
    so it can't import the Django-bound copy in model_config. Keep the two in
    step -- shared_config/test_sync_models.py and test_model_config.py assert the
    same vectors against each."""
    if isinstance(value, str):
        return value or None
    if isinstance(value, dict):
        for key in ("impl_name", "impl_id"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate:
                return candidate
    return None


def _entry_identity(entry: dict) -> tuple:
    """(model_name, inference_engine) -- distinguishes rows that share a name but
    differ by engine (forge TRAINING vs vLLM CHAT "Llama-3.1-8B-Instruct")."""
    return (
        entry.get("model_name"),
        (entry.get("inference_engine") or "").lower(),
    )


def load_existing_catalog(path: Path) -> dict:
    """Return {identity: entry} for the on-disk catalog, or {} if missing/corrupt.

    Keyed by identity, not name, so two same-named rows on different engines both
    survive (a name-keyed index would drop one).
    """
    if not path.exists():
        return {}
    try:
        with open(path) as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        print(f"Warning: could not read existing catalog ({e}); nothing to preserve")
        return {}
    return {
        _entry_identity(m): m
        for m in data.get("models", [])
        if isinstance(m, dict) and m.get("model_name")
    }


def merge_hand_owned(models: list, existing: dict) -> tuple[list, list, list]:
    """Fold hand-curated state from `existing` into freshly-synced `models`.

    Two distinct losses to prevent:
    - A hand-set field on a model that IS in the source JSON (e.g. a dev-catalog
      flag) has nothing in the source to regenerate it.
    - A model that exists ONLY in the dev-tier catalog can't appear in a prod
      release snapshot at all, so a rebuild deletes the whole entry.

    A third loss (the reason for HAND_OWNED_MARKER): a hand-added row displaced by
    a synced one of the same identity. The marked row wins; only a synced row of
    the SAME identity is dropped, so a same-name row on another engine coexists.
    Matching is by identity, so this ignores how `existing` was keyed.

    Returns (merged_models, preserved_field_names, retained_model_names).
    """
    preserved, retained = [], []
    by_identity = {_entry_identity(old): old for old in existing.values()}
    hand_owned = {
        ident for ident, old in by_identity.items() if old.get(HAND_OWNED_MARKER)
    }

    # Drop synced entries claimed by a hand-owned identity; retained below.
    displaced = [m["model_name"] for m in models if _entry_identity(m) in hand_owned]
    if displaced:
        models = [m for m in models if _entry_identity(m) not in hand_owned]
        print(
            f"Kept {len(displaced)} hand-owned entry(ies) over a same-identity source "
            f"entry: {', '.join(sorted(displaced))}"
        )

    synced_idents = {_entry_identity(m) for m in models}

    for model in models:
        old = by_identity.get(_entry_identity(model))
        if not old:
            continue
        for key in HAND_OWNED_KEYS:
            if key in old and key not in model:
                model[key] = old[key]
                preserved.append(f"{model['model_name']}.{key}")

    for ident, old in by_identity.items():
        if ident not in synced_idents:
            models.append(old)
            retained.append(old.get("model_name"))

    return models, preserved, retained


def resolve_source_json(override: str | None = None) -> Path:
    """Return the path to the model spec JSON, trying candidates in order."""
    if override:
        p = Path(override)
        if not p.exists():
            raise FileNotFoundError(f"--source path not found: {p}")
        return p.resolve()

    # Check env var set by run.py
    artifact_path = os.environ.get("TT_INFERENCE_ARTIFACT_PATH")
    if artifact_path:
        for name in _SOURCE_FILENAMES:
            p = Path(artifact_path) / name
            if p.exists():
                return p.resolve()

    # Try static candidates
    for candidate in _CANDIDATE_SOURCES:
        if candidate.exists():
            return candidate.resolve()

    raise FileNotFoundError(
        "Cannot find a model spec JSON. Tried:\n"
        + "\n".join(f"  {c.resolve()}" for c in _CANDIDATE_SOURCES)
    )

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
DEVICE_SPECIFIC_ENV_KEYS = {"WH_ARCH_YAML", "MESH_DEVICE", "ARCH_NAME"}

STATUS_ORDER = {"COMPLETE": 3, "FUNCTIONAL": 2, "EXPERIMENTAL": 1}

# device_type string (from tt-inference-server) → DeviceConfigurations member name
# Only include device_types that exist in DeviceConfigurations enum.
# Keyed by UPPERCASE artifact device_type; lookups normalize via .upper() so casing
# drift (e.g. artifact "P300X2" vs tt-studio enum "P300x2") can't silently drop devices.
DEVICE_TYPE_TO_CONFIG = {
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
    # Blackhole P300 family: artifact uses UPPERCASE, tt-studio enum uses lowercase "x"
    "P300": "P300",
    "P300X2": "P300x2",
}


def map_model_type(raw_model_type: str, inference_engine: str) -> str:
    """Map tt-inference-server model_type + inference_engine to tt-studio ModelTypes."""
    if raw_model_type == "LLM" and inference_engine == "vLLM":
        return "CHAT"
    if raw_model_type == "VLM":
        return "VLM"
    if raw_model_type == "IMAGE":
        return "IMAGE_GENERATION"
    if raw_model_type == "AUDIO":
        return "SPEECH_RECOGNITION"
    if raw_model_type == "TEXT_TO_SPEECH" or raw_model_type == "TTS":
        return "TTS"
    if raw_model_type == "VIDEO":
        return "VIDEO"
    if raw_model_type == "EMBEDDING":
        return "EMBEDDING"
    # CNN + media engine = image generation (FLUX, Motif, etc.)
    if raw_model_type == "CNN" and inference_engine == "media":
        return "IMAGE_GENERATION"
    # CNN + forge = computer vision / object detection (resnet, vit, etc.)
    if raw_model_type == "CNN" and inference_engine == "forge":
        return "CNN"
    if raw_model_type == "TRAINING":
        return "TRAINING"
    return "CHAT"


CHAT_CAPABLE_PATTERNS = [
    "instruct", "-chat", "chat-", "-it-", "-it", "assistant",
    # Reasoning / thinking models that do have chat templates
    "deepseek-r1", "qwq", "qwen3", "gpt-oss",
]


def is_chat_capable(hf_model_id: str) -> bool:
    lower = hf_model_id.lower()
    return any(p in lower for p in CHAT_CAPABLE_PATTERNS)


def map_service_route(inference_engine: str, hf_model_id: str = "", raw_model_type: str = "") -> str:
    """Derive service_route from inference_engine, model type, and model id.
    
    Args:
        inference_engine: Engine type (vLLM, media, forge)
        hf_model_id: HuggingFace model ID (for vLLM chat detection)
        raw_model_type: Raw model type from inference server (TEXT_TO_SPEECH, TTS, etc.)
    """
    # Embedding models register tt-media-server's embedding.router at "/v1" regardless of
    # which runner backs them (media or forge) -- see tt-media-server/open_ai_api/__init__.py
    # SERVICE_ROUTER_MAP[EMBEDDING]. Check this before the per-engine branches below, which
    # would otherwise route forge-backed embedding models (e.g. bge-m3) to /v1/chat/completions.
    if raw_model_type == "EMBEDDING":
        return "/v1/embeddings"
    if inference_engine == "vLLM":
        # A VLM has no image path on /v1/completions: InferenceView flattens the
        # messages list into a prompt string for that route, so any image_url
        # content part is stringified and silently dropped. Route on the declared
        # type rather than on whether the model id happens to contain one of the
        # CHAT_CAPABLE_PATTERNS substrings -- every VLM shipped so far was named
        # "-Instruct" or "-it" and matched by luck, which is why this held up.
        if raw_model_type == "VLM":
            return "/v1/chat/completions"
        return "/v1/chat/completions" if is_chat_capable(hf_model_id) else "/v1/completions"
    if inference_engine == "media":
        # TTS models use OpenAI-compatible /v1/audio/speech endpoint
        if raw_model_type in ("TEXT_TO_SPEECH", "TTS"):
            return "/v1/audio/speech"
        # Speech recognition models use OpenAI-compatible /v1/audio/transcriptions endpoint
        if raw_model_type in ("AUDIO", "SPEECH_RECOGNITION"):
            return "/v1/audio/transcriptions"
        # Image generation models use the OpenAI-compatible synchronous endpoint
        if raw_model_type in ("IMAGE", "IMAGE_GENERATION"):
            return "/v1/images/generations"
        # Video generation models use the OpenAI-compatible video endpoint
        if raw_model_type in ("VIDEO", "VIDEO_GENERATION"):
            if "i2v" in hf_model_id.lower():
                return "/v1/videos/generations/i2v"
            return "/v1/videos/generations"
        # Other media models use enqueue
        return "/enqueue"
    if inference_engine == "forge":
        if raw_model_type == "TRAINING":
            return "/v1/jobs"
        return "/v1/chat/completions"
    return "/v1/chat/completions"


def map_health_route(inference_engine: str, service_route: str) -> str:
    """Derive health_route from inference_engine and service_route.
    
    Args:
        inference_engine: Engine type (vLLM, media, forge)
        service_route: The service route (e.g., /enqueue, /v1/audio/speech)
    
    Returns:
        The appropriate health check endpoint
    """
    # All models (vLLM, forge, media) use /health — GET / returns 404 on the media server
    return "/health"


def filter_env_vars(env_vars: dict) -> dict:
    """Strip device-specific env vars that ModelImpl.__post_init__ handles.

    Values are coerced to str: they become Docker container environment
    variables (model_config.py applies them to cfg["environment"]), which
    must be strings. The artifact emits int-valued vars (e.g.
    VLLM_ALLOW_LONG_MAX_MODEL_LEN=1) that would otherwise break.
    """
    return {
        k: str(v)
        for k, v in env_vars.items()
        if k not in DEVICE_SPECIFIC_ENV_KEYS
    }


def pick_higher_status(current: str | None, candidate: str) -> str:
    """Return whichever status is higher priority."""
    if current is None:
        return candidate
    return current if STATUS_ORDER.get(current, 0) >= STATUS_ORDER.get(candidate, 0) else candidate


def _version_key(entry: dict) -> tuple[int, tuple[int, ...]]:
    """Sort key for selecting the highest-version device entry.

    The artifact stores one entry per device_type, each with its own version
    and docker_image. We pick the highest semantic version as the canonical
    source for model-level version/image (e.g. FLUX.1-dev P300X2=0.14.0 over
    the T3K=0.10.0 entry that happens to come first). Unparseable versions
    sort lowest so a valid version always wins.

    Stdlib-only (no `packaging`): the sync script runs on the host interpreter
    via run.py, where `packaging` is not a guaranteed dependency. We parse a
    version string like "0.14.0" / "0.10.1" / "0.14.0-rc1" into a tuple of ints
    by splitting on "." and dropping any non-numeric "-suffix" before parsing.
    Returns (1, tuple) for parseable versions and (0, ()) — which sorts lowest —
    for missing/unparseable ones, so a valid version always wins.
    """
    raw = entry.get("version") or "0.0.0"
    # Strip a pre-release/build suffix ("0.14.0-rc1" → "0.14.0") before splitting.
    core = str(raw).split("-", 1)[0]
    parts: list[int] = []
    for component in core.split("."):
        if not component.isdigit():
            # Non-numeric component (e.g. empty or "x"): treat as unparseable.
            return (0, ())
        parts.append(int(component))
    if not parts:
        return (0, ())
    return (1, tuple(parts))


def pick_canonical_entry(entries: list[dict]) -> dict:
    """Return the entry with the highest version (ties keep artifact order)."""
    return max(entries, key=_version_key)


def _iter_v1_entries(model_specs: dict):
    """Flatten schema_version=0.1.0 nested structure to leaf entry dicts."""
    for _hf_id, by_device in model_specs.items():
        for _device_type, by_engine in by_device.items():
            for _engine, by_impl in by_engine.items():
                for _impl_key, entry in by_impl.items():
                    if isinstance(entry, dict):
                        # Store the impl_name STRING so the catalog can disambiguate
                        # models whose name+device match multiple engine specs.
                        # No fallback to _impl_key: that nesting key is the
                        # underscored impl_id, which the server does not match on,
                        # and a wrong impl is a hard failure (argparse invalid
                        # choice / ValueError) whereas None just lets the server
                        # pick its default spec.
                        entry["impl"] = _impl_selector(entry.get("impl"))
                        yield entry


# Artifact metadata key -> catalog field.
ARTIFACT_PARSER_KEYS = {
    "tool_call_parser_name": "tool_call_parser",
    "reasoning_parser_name": "reasoning_parser",
}


def artifact_parsers(entries: list[dict]) -> dict:
    """The vLLM parsers an engine's artifact entries declare in their metadata."""
    parsers = {}
    for key, field in ARTIFACT_PARSER_KEYS.items():
        value = next(((e.get("metadata") or {}).get(key) for e in entries if (e.get("metadata") or {}).get(key)), None)
        if value:
            parsers[field] = value
    return parsers


def normalize(source_path: Path) -> list[dict]:
    with open(source_path) as f:
        raw = json.load(f)

    # Handle v0.1.0 schema (model_spec.json) vs legacy flat format (model_specs_output.json)
    if isinstance(raw, dict) and "model_specs" in raw:
        entries = list(_iter_v1_entries(raw["model_specs"]))
    else:
        entries = [v for v in raw.values() if isinstance(v, dict)]

    # group by model_name, skipping GPU entries
    by_model: dict[str, list[dict]] = {}
    for entry in entries:
        if entry.get("device_type") == "GPU":
            continue
        name = entry["model_name"]
        by_model.setdefault(name, []).append(entry)

    models = []
    for model_name, name_entries in by_model.items():
        # Split by engine: one name can span engines (vLLM CHAT + forge TRAINING
        # both "Llama-3.1-8B-Instruct") and those are separate entries. Merging by
        # name let the higher-versioned training spec clobber the chat image.
        # Record an impl only for the cross-engine case (name has >1 impl); a
        # redundant one 404s the server's (model, device, impl) lookup.
        name_distinct_impls = {_impl_selector(e.get("impl")) for e in name_entries}
        name_distinct_impls.discard(None)
        needs_disambiguating_impl = len(name_distinct_impls) > 1

        by_engine: dict[str, list[dict]] = {}
        for e in name_entries:
            by_engine.setdefault(e.get("inference_engine", "vLLM"), []).append(e)

        for inference_engine, entries in by_engine.items():
            # Model-level fields from the first entry; take the highest version
            # since version/docker_image vary per device.
            first = entries[0]
            canonical = pick_canonical_entry(entries)

            # Union of device_types; case-insensitive so casing drift can't drop one.
            device_configurations = sorted(
                {
                    DEVICE_TYPE_TO_CONFIG[(e.get("device_type") or "").upper()]
                    for e in entries
                    if (e.get("device_type") or "").upper() in DEVICE_TYPE_TO_CONFIG
                }
            )

            status = None
            for e in entries:
                status = pick_higher_status(status, e.get("status", "EXPERIMENTAL"))

            env_vars = filter_env_vars(first.get("env_vars") or {})

            raw_model_type = first.get("model_type", "LLM")
            service_route = map_service_route(inference_engine, hf_model_id=first.get("hf_model_repo", ""), raw_model_type=raw_model_type)

            disambiguating_impl = _impl_selector(first.get("impl")) if needs_disambiguating_impl else None
            parsers = artifact_parsers(entries)

            models.append({
                "model_name": model_name,
                "model_type": map_model_type(raw_model_type, inference_engine),
                "display_model_type": raw_model_type,
                "device_configurations": device_configurations,
                "hf_model_id": first.get("hf_model_repo"),
                "inference_engine": inference_engine,
                "impl": disambiguating_impl,
                "status": status,
                "version": canonical.get("version", "0.0.0"),
                "docker_image": canonical.get("docker_image"),
                "service_route": service_route,
                "health_route": map_health_route(inference_engine, service_route),
                "env_vars": env_vars,
                "param_count": first.get("param_count"),
                **parsers,
            })

    # Sort: by status (highest first), then alphabetically by model_name
    models.sort(key=lambda m: (-STATUS_ORDER.get(m["status"], 0), m["model_name"].lower()))
    return models


# ---------------------------------------------------------------------------
# Model support spec (tt-cli's model_support.json, fetched here by run.py)
# ---------------------------------------------------------------------------
MODEL_SUPPORT_JSON = SCRIPT_DIR / "model_support.json"

# Spec unsupported.reason -> catalog unavailable reason.
SPEC_UNSUPPORTED_REASONS = {"broken": "known_broken"}


def load_model_support(path: Path = MODEL_SUPPORT_JSON) -> dict | None:
    """The model support spec at `path`, or None if it is missing or malformed."""
    try:
        with open(path) as f:
            spec = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(spec, dict) or not isinstance(spec.get("models"), list) or not spec.get("release_version"):
        return None
    return spec


def _effective_engines(model: dict, entry: dict) -> list:
    return entry.get("engines") or model.get("engines") or []


def _row_from_spec(model: dict, engine: str, devices: dict, artifact: dict) -> dict:
    """A catalog row for one (model, engine) of the spec.

    Spec fields win. `artifact`, the same-release artifact row of this identity,
    fills only what the spec does not carry: env vars, the impl name the server
    selects on, and the status/version/image of an engine whose devices are all
    shared with another engine (a multi-engine device entry describes only one).
    """
    raw_type = (model.get("model_type") or "llm").upper()
    entries = list(devices.values())
    own = [e for e in entries if _effective_engines(model, e) == [engine]]
    if own or not artifact:
        status = None
        for e in own or entries:
            status = pick_higher_status(status, e.get("status", "EXPERIMENTAL"))
        canonical = pick_canonical_entry(own or entries)
        version, docker_image = canonical.get("version", "0.0.0"), canonical.get("docker_image")
    else:
        status, version, docker_image = (artifact.get(k) for k in ("status", "version", "docker_image"))
    service_route = map_service_route(
        engine, hf_model_id=model.get("hf_repo") or "", raw_model_type=raw_type
    )
    row = {
        "model_name": model["name"],
        "model_type": map_model_type(raw_type, engine),
        "display_model_type": raw_type,
        "device_configurations": [],
        "hf_model_id": model.get("hf_repo"),
        "inference_engine": engine,
        "impl": artifact.get("impl"),
        "status": status,
        "version": version,
        "docker_image": docker_image,
        "service_route": service_route,
        "health_route": map_health_route(engine, service_route),
        "env_vars": artifact.get("env_vars") or {},
        "param_count": model.get("param_count"),
    }
    for field in PARSER_FIELDS:
        # vLLM flags; a multi-engine device's parser belongs to its vLLM spec.
        value = engine.lower() == "vllm" and next((e[field] for e in entries if e.get(field)), None)
        if value:
            row[field] = value
    return row


def apply_model_support(artifact_models: list, spec: dict) -> list:
    """Build the model list from the spec: which models exist, the devices each
    is offered on, what is unsupported, and every field the spec carries."""
    by_identity = {_entry_identity(m): m for m in artifact_models}
    models = []
    for model in spec["models"]:
        by_engine: dict[str, dict] = {}
        for device, entry in (model.get("devices") or {}).items():
            for engine in _effective_engines(model, entry):
                by_engine.setdefault(engine, {})[device] = entry

        for engine, devices in by_engine.items():
            native, unavailable = set(), {}
            for device, entry in devices.items():
                config = DEVICE_TYPE_TO_CONFIG.get(device.upper())
                if not config:
                    continue
                if not entry.get("supported", True):
                    info = entry.get("unsupported") or {}
                    unavailable[config] = {
                        "reason": SPEC_UNSUPPORTED_REASONS.get(info.get("reason"), "known_broken"),
                        "details": info.get("details") or "Marked unsupported by the model support spec.",
                    }
                elif not entry.get("serve_as"):
                    # serve_as devices run another device's spec; the deploy path's
                    # mesh fallback / single-chip routing already offers those.
                    native.add(config)
            if not native and not unavailable:
                continue

            artifact = by_identity.get((model["name"], engine.lower())) or {}
            row = _row_from_spec(model, engine, devices, artifact)
            row["device_configurations"] = sorted(native)
            row["_spec_unavailable"] = unavailable
            row["_spec_devices"] = sorted(
                DEVICE_TYPE_TO_CONFIG[d.upper()] for d in devices if d.upper() in DEVICE_TYPE_TO_CONFIG
            )
            models.append(row)
    return models


def _without_timestamp(catalog: dict) -> dict:
    source = {k: v for k, v in catalog.get("source", {}).items() if k != "generated_at"}
    return {**catalog, "source": source}


def write_catalog(path: Path, catalog: dict) -> bool:
    """Write the catalog unless only source.generated_at would change.

    Keeps a no-op sync from dirtying the committed file, which would make the
    launcher build images instead of pulling them. Returns whether it wrote.
    """
    try:
        with open(path) as f:
            if _without_timestamp(json.load(f)) == _without_timestamp(catalog):
                return False
    except (OSError, json.JSONDecodeError, AttributeError):
        pass
    with open(path, "w") as f:
        json.dump(catalog, f, indent=2)
        f.write("\n")
    return True


def spec_matches(spec: dict, artifact_version: str) -> bool:
    """The spec only describes its own release; any other build gets our own rebuild."""
    return str(spec.get("release_version") or "").lstrip("v") == artifact_version.lstrip("v")


def resolve_artifact_version(source_path: Path | None, existing_source: dict) -> str:
    """The artifact's VERSION, else the configured version/branch, else the last recorded one."""
    version_file = source_path.parent / "VERSION" if source_path else None
    if version_file and version_file.exists():
        version = version_file.read_text().strip()
        if version:
            return version
    return (
        os.environ.get("TT_INFERENCE_ARTIFACT_VERSION")
        or os.environ.get("TT_INFERENCE_ARTIFACT_BRANCH")
        or existing_source.get("artifact_version")
        or "unknown"
    )


def _resolve_artifact_source(override: str | None) -> Path | None:
    try:
        return resolve_source_json(override)
    except FileNotFoundError as e:
        if override:
            raise
        print(f"Note: {e}")
        return None


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Sync the model catalog from the model support spec")
    parser.add_argument("--source", default=None, help="Path to the artifact's release_model_spec.json (overrides auto-detection)")
    parser.add_argument("--model-support", default=None, help=f"Path to model_support.json (default: {MODEL_SUPPORT_JSON.name} beside this script)")
    parser.add_argument("--no-model-support", action="store_true", help="Ignore the model support spec and build from the artifact and model_overrides.toml")
    args = parser.parse_args()

    spec_path = Path(args.model_support) if args.model_support else MODEL_SUPPORT_JSON
    spec = None if args.no_model_support else load_model_support(spec_path)
    if args.model_support and spec is None:
        raise FileNotFoundError(f"--model-support is not a readable model support spec: {spec_path}")

    existing = load_existing_catalog(OUTPUT_JSON.resolve())
    existing_source = {}
    try:
        with open(OUTPUT_JSON) as f:
            existing_source = json.load(f).get("source") or {}
    except (OSError, json.JSONDecodeError):
        pass

    source_path = _resolve_artifact_source(args.source) if spec else resolve_source_json(args.source)
    if source_path:
        print(f"Reading: {source_path}")
    artifact_models = normalize(source_path) if source_path else []
    artifact_version = resolve_artifact_version(source_path, existing_source)

    spec_release = str(spec.get("release_version") or "") if spec else None
    if spec and source_path and not spec_matches(spec, artifact_version):
        print(
            f"Model support spec is for release {spec_release}, the artifact is {artifact_version}; "
            "building from the artifact and model_overrides.toml"
        )
        spec = None
    elif args.no_model_support:
        print("Ignoring the model support spec; building from the artifact and model_overrides.toml")
    elif not spec:
        print(f"No model support spec at {spec_path}; building from the artifact and model_overrides.toml")
    if spec:
        print(f"Model support spec: {spec_path} (release {spec_release})")
        models = apply_model_support(artifact_models, spec)
        additions = table_marks_beyond_spec(models)
    else:
        models, additions = artifact_models, []

    # Fold in hand-curated state before writing. The rebuild above derives every
    # entry from its sources, so without this the write below silently discards
    # anything they can't express (issue #977).
    models, preserved, retained = merge_hand_owned(models, existing)

    # Hand-retained entries bypass normalize() entirely and may carry a stale
    # impl object from an older catalog; reduce every impl to its impl_id string.
    for _m in models:
        if "impl" in _m:
            _m["impl"] = _impl_selector(_m.get("impl"))

    # Add chip-tier device + spec overrides before the availability passes, so
    # a model's device_configurations already reflects them going in.
    chip_tiers = apply_chip_tier_overrides(models)
    if chip_tiers:
        print(f"Applied chip-tier overrides: {', '.join(sorted(chip_tiers))}")
    parser_overrides = apply_parser_overrides(models)
    if parser_overrides:
        print(f"Applied parser overrides: {', '.join(sorted(parser_overrides))}")
    if spec:
        additions += [f"{n} (chip tiers)" for n in chip_tiers]
        additions += [f"{n} (parsers)" for n in parser_overrides]
        hand_owned = {m["model_name"] for m in models if m.get(HAND_OWNED_MARKER)}
        additions += [f"{n} (hand-owned row)" for n in hand_owned]
        additions += [f"{n} (row absent from the spec)" for n in retained if n not in hand_owned]
        if additions:
            print(f"TT-Studio additions to the spec ({len(set(additions))}; upstream to tt-cli):")
            for item in sorted(set(additions)):
                print(f"  {item}")

    # Mark (don't delete) the models TT-Studio won't offer. Keeping the rows means
    # the next resync doesn't silently reintroduce them and the reason travels
    # with the catalog.
    # Order matters: the model-wide pass clears availability fields before
    # re-stamping them, and the per-device pass may set those same fields when it
    # strips a model's last device. Device pass second, so that survives.
    apply_studio_availability(models)
    dropped = apply_device_availability(models)
    if dropped:
        print(f"Blocked {len(dropped)} model/device pair(s):")
        for name, device, reason in sorted(dropped):
            print(f"  {name} on {device}: {reason}")

    # Report the FINAL state, not `hidden` from the model-wide pass: the device
    # pass runs after it and can hide a model outright by taking its last device.
    final_hidden: dict[str, list[str]] = {}
    for m in models:
        if m.get("available_in_studio") is False:
            final_hidden.setdefault(m["unavailable_reason"], []).append(m["model_name"])
    if final_hidden:
        print(f"Hidden from TT-Studio: {sum(len(v) for v in final_hidden.values())} model(s)")
        for reason, names in sorted(final_hidden.items()):
            print(f"  {reason}: {', '.join(sorted(names))}")

    if preserved:
        print(f"Preserved {len(preserved)} hand-set field(s): {', '.join(preserved)}")
    if retained:
        print(f"Retained {len(retained)} model(s) absent from source: {', '.join(retained)}")

    # Re-sort after merging so retained entries land in their proper position
    # rather than appended at the end (same key as normalize()).
    models.sort(key=lambda m: (-STATUS_ORDER.get(m["status"], 0), m["model_name"].lower()))

    spec_release = spec_release if spec else existing_source.get("model_support_release")

    source = {"artifact_version": artifact_version}
    if spec_release:
        source["model_support_release"] = spec_release
    catalog = {
        "source": {
            **source,
            "generated_at": datetime.now(timezone.utc).isoformat(),
        },
        "total_models": len(models),
        "models": models,
    }

    out_path = OUTPUT_JSON.resolve()
    if write_catalog(out_path, catalog):
        print(f"Written {len(models)} models → {out_path}")
    else:
        print(f"Catalog unchanged ({len(models)} models) → {out_path}")

    # Print a summary
    from collections import Counter
    status_counts = Counter(m["status"] for m in models)
    type_counts = Counter(m["model_type"] for m in models)
    display_type_counts = Counter(m["display_model_type"] for m in models)
    print(f"  Shown in TT-Studio:        {sum(1 for m in models if m.get('available_in_studio', True) is not False)} of {len(models)}")
    print(f"  Status distribution:       {dict(status_counts)}")
    print(f"  Type distribution:         {dict(type_counts)}")
    print(f"  Display type distribution: {dict(display_type_counts)}")


if __name__ == "__main__":
    main()
