# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Which catalog models already have their weights downloaded on this host.

Deploys download weights into the host Hugging Face cache, which this container
can't read; the inference-api on the host can, so it is asked
(``GET /weights-status``). The catalog uses the answer to mark models that
deploy without a download.

Best-effort: when the inference-api can't be reached the catalog just shows no
marks, so nothing here raises.
"""

import logging

import requests

from shared_config.backend_config import backend_config
from shared_config.model_config import model_implmentations
from shared_config.model_type_config import ModelTypes

logger = logging.getLogger(__name__)

# These load their weights inside their own container rather than from the host
# cache, so the cache says nothing about them; training jobs download nothing.
NOT_IN_HOST_CACHE = {ModelTypes.SPEECH_RECOGNITION, ModelTypes.TTS, ModelTypes.TRAINING}

STATES = {"complete", "partial", "missing"}


def catalog_repos() -> dict:
    """Catalog id -> Hugging Face repo, for the models whose weights land in the host cache."""
    return {
        impl_id: impl.hf_model_id
        for impl_id, impl in model_implmentations.items()
        if impl.hf_model_id
        and "/" in impl.hf_model_id
        and impl.model_type not in NOT_IN_HOST_CACHE
    }


def weights_by_model(timeout_seconds: float = 5) -> dict:
    """``{"models": {catalog_id: {"state", "bytes"}}, "error": str | None}``."""
    repos = catalog_repos()
    if not repos:
        return {"models": {}, "error": None}
    base = backend_config.tt_inference_api_url.rstrip("/")
    try:
        resp = requests.get(
            f"{base}/weights-status",
            params=[("repo", repo) for repo in sorted(set(repos.values()))],
            timeout=timeout_seconds,
        )
        resp.raise_for_status()
        by_repo = resp.json().get("weights") or {}
    except (requests.RequestException, ValueError, AttributeError) as e:
        logger.warning(f"weights-status from the inference-api failed: {e}")
        return {"models": {}, "error": "Couldn't check which models are already downloaded."}

    models = {}
    for impl_id, repo in repos.items():
        entry = by_repo.get(repo)
        if not isinstance(entry, dict) or entry.get("state") not in STATES:
            continue
        size = entry.get("bytes")
        models[impl_id] = {
            "state": entry["state"],
            "bytes": size if isinstance(size, int) and size >= 0 else 0,
        }
    return {"models": models, "error": None}
