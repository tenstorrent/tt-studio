# SPDX-License-Identifier: Apache-2.0
#
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Client for the community-model endpoints on the host inference-api service.

The tt-model-manager path is the sibling of tt_inference_client: the backend runs in a
container and cannot touch /dev/tenstorrent, the docker socket or the host HF cache, so
every operation goes to inference-api on the host, which owns the tt-model-manager
artifact.

An inference-api outage must degrade to "no community models" rather than break the
model list, so reads here never raise into the caller.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import requests

from shared_config.backend_config import backend_config
from shared_config.community_model_config import (
    CommunityModelImpl,
    build_community_model_impl,
    parse_community_model_id,
)

logger = logging.getLogger(__name__)

# Longer than inference-api's own stop timeout (tt-model-manager's 120 s docker stop plus
# its 180 s mesh reset, with margin), so the backend never gives up on a stop still running.
_STOP_TIMEOUT_SECONDS = 420
# A cancel first waits up to a minute for the serve to die, then stops the bundle.
_CANCEL_TIMEOUT_SECONDS = _STOP_TIMEOUT_SECONDS + 60


@dataclass(frozen=True)
class CommunityRunResult:
    """Mirror of TTInferenceRunResult so both launchers report the same shape."""

    status: str  # "success" | "error"
    job_id: Optional[str] = None
    message: str = ""
    api_response: Optional[Dict[str, Any]] = None


def _url(path: str) -> str:
    return f"{backend_config.tt_inference_api_url.rstrip('/')}/community/{path.lstrip('/')}"


def _get(path: str, params: Optional[Dict[str, Any]] = None, timeout: int = 20) -> Any:
    response = requests.get(_url(path), params=params or {}, timeout=timeout)
    response.raise_for_status()
    return response.json()


def community_status() -> Dict[str, Any]:
    """Whether the host can deploy community models. Never raises."""
    try:
        return _get("status", timeout=5) or {}
    except Exception as e:
        logger.warning(f"community status failed: {e}")
        return {"available": False, "python": None, "ref": None}


def community_available() -> bool:
    return bool(community_status().get("available"))


def fetch_catalog(arch: Optional[str] = None) -> List[Dict[str, Any]]:
    """Community bundles published for ``arch``. Empty when unavailable."""
    if not community_available():
        return []
    params: Dict[str, Any] = {"arch": arch} if arch else {}
    return (_get("models", params) or {}).get("bundles") or []


def fetch_bundle(repo_id: str) -> Optional[Dict[str, Any]]:
    """Deployable metadata for one bundle (profiles, mesh, weights, engine)."""
    if not community_available():
        return None
    try:
        return _get(f"models/{repo_id}", timeout=60)
    except Exception as e:
        logger.warning(f"community bundle '{repo_id}' failed: {e}")
        return None


def bare_metal_servers() -> List[Dict[str, Any]]:
    """The v6 bundle servers running on the host.

    Raises ``requests.RequestException`` when inference-api cannot be reached or fails, so
    callers treat that as no evidence rather than as every server gone.
    """
    response = requests.get(_url("servers"), timeout=5)
    if response.status_code == 404:  # an inference-api without the endpoint runs no servers
        return []
    response.raise_for_status()
    return (response.json() or {}).get("servers") or []


def get_community_impl(model_id: str, service_port: int = 7000) -> Optional[CommunityModelImpl]:
    """Resolve a community model_id to an impl, or None when it can't be resolved."""
    try:
        repo_id, profile = parse_community_model_id(model_id)
    except ValueError:
        return None
    bundle = fetch_bundle(repo_id)
    if not bundle or bundle.get("supported") is False:
        return None
    return build_community_model_impl(bundle, profile, service_port=service_port)


def start_community_deployment(
    *,
    repo_id: str,
    profile: Optional[str] = None,
    service_port: Optional[int] = None,
    device_ids: Optional[List[int]] = None,
    allow_unverified: bool = False,
    timeout_seconds: int = 30,
) -> CommunityRunResult:
    """Start a deployment via inference-api ``/community/run``.

    Returns quickly with a job_id; progress is polled through the existing
    ``/run/progress/<job_id>`` API, which community jobs share.
    """
    payload: Dict[str, Any] = {"repo_id": repo_id}
    if profile:
        payload["profile"] = profile
    if service_port is not None:
        payload["service_port"] = service_port
    if device_ids:
        payload["device_ids"] = list(device_ids)
    if allow_unverified:
        payload["allow_unverified"] = True

    # inference-api runs on the host and cannot read the persistent volume the backend
    # writes user_config.env into, so the token travels in the request as it does for
    # the inference-server path.
    from shared_config.user_config import get_hf_token
    hf_token = get_hf_token()
    if hf_token:
        payload["hf_token"] = hf_token

    try:
        response = requests.post(_url("run"), json=payload, timeout=timeout_seconds)
    except requests.exceptions.RequestException as e:
        return CommunityRunResult(
            status="error", message=f"Network error calling tt-model-manager: {e}"
        )

    if response.status_code not in (200, 202):
        return CommunityRunResult(
            status="error",
            message=_error_message(response, f"deployment of {repo_id} failed"),
        )

    try:
        api_result = response.json() if response.content else {}
    except ValueError as e:
        return CommunityRunResult(
            status="error", message=f"Bad response from tt-model-manager: {e}"
        )

    job_id = api_result.get("job_id")
    if not job_id:
        logger.error(f"community /run returned no job_id for {repo_id}: {api_result}")
        return CommunityRunResult(
            status="error",
            message="tt-model-manager did not return a job_id — deployment may not have started",
            api_response=api_result,
        )
    return CommunityRunResult(
        status="success",
        job_id=job_id,
        message=api_result.get("message", "Deployment started"),
        api_response=api_result,
    )


def stop_community_deployment(
    repo_id: str, profile: Optional[str] = None, timeout_seconds: int = _STOP_TIMEOUT_SECONDS
) -> Dict[str, Any]:
    """Stop a bundle through tt-model-manager.

    Not a docker stop: tt-model-manager sends SIGTERM so the server closes the mesh,
    and resets the mesh itself if docker had to SIGKILL. A plain docker stop would
    leave the chips needing a reset before anything else could open them.
    """
    payload: Dict[str, Any] = {"repo_id": repo_id}
    if profile:
        payload["profile"] = profile
    try:
        response = requests.post(_url("stop"), json=payload, timeout=timeout_seconds)
    except requests.exceptions.RequestException as e:
        return {"status": "error", "message": f"Network error stopping {repo_id}: {e}"}
    if response.status_code != 200:
        return {"status": "error", "message": _error_message(response, f"could not stop {repo_id}")}
    try:
        return response.json() or {}
    except ValueError:
        return {"status": "error", "message": f"Bad response stopping {repo_id}"}


def stop_host_server(server: Dict[str, Any]) -> Optional[str]:
    """Stop a v6 bundle's host server, which no deployment record leads to.

    A record's launcher reads the bundle off the record; this one reads it off the
    server. None once it has stopped (tt-model-manager's stop waits for the host to
    exit, and fails if it does not), otherwise why not.
    """
    result = stop_community_deployment(server["repo_id"])
    if result.get("status") == "success":
        return None
    return result.get("message") or f"Could not stop {server['repo_id']}"


def cancel_community_deployment(
    job_id: str, timeout_seconds: int = _CANCEL_TIMEOUT_SECONDS
) -> Dict[str, Any]:
    """Cancel an in-flight deploy job through the inference-server path's cancel.

    ``community`` in the reply says whether a community serve was still running.
    """
    url = f"{backend_config.tt_inference_api_url.rstrip('/')}/run/cancel/{job_id}"
    try:
        response = requests.post(url, timeout=timeout_seconds)
    except requests.exceptions.RequestException as e:
        return {"status": "error", "message": f"Network error cancelling job {job_id}: {e}"}
    if response.status_code != 200:
        return {"status": "error", "message": _error_message(response, f"could not cancel job {job_id}")}
    try:
        return response.json() or {}
    except ValueError:
        return {"status": "error", "message": f"Bad response cancelling job {job_id}"}


def _error_message(response, fallback: str) -> str:
    """The service's own `detail` when present — it carries the actionable wording."""
    try:
        detail = (response.json() or {}).get("detail")
    except ValueError:
        detail = None
    return str(detail) if detail else f"{fallback} (HTTP {response.status_code})"
