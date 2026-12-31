# SPDX-License-Identifier: Apache-2.0
#
# SPDX-FileCopyrightText: © 2024 Tenstorrent AI ULC

# model_control/views.py
import os
from pathlib import Path
from typing import Optional
import asyncio
import base64
import math
import threading
import requests
from PIL import Image, ImageOps
import io
import time
import datetime
import json
import jwt
from collections import deque

from .ocr_tiling import find_content_box, merge_tile_texts, plan_tiles

from rest_framework import status
from rest_framework.views import APIView
from rest_framework.response import Response
from django.http import StreamingHttpResponse, HttpResponse, JsonResponse
from django.views import View
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt
from rest_framework.renderers import JSONRenderer
from rest_framework.parsers import JSONParser
from rest_framework.negotiation import DefaultContentNegotiation
from django.views import View

# Add this renderer class for SSE support
class PlainTextRenderer(JSONRenderer):
    media_type = 'text/plain'
    format = 'txt'

class EventStreamRenderer(JSONRenderer):
    media_type = 'text/event-stream'
    format = 'txt'

# Add this negotiation class to bypass content type checks
class IgnoreClientContentNegotiation(DefaultContentNegotiation):
    def select_renderer(self, request, renderers, format_suffix):
        # Force the first renderer without checking Accept headers
        return (renderers[0], renderers[0].media_type)

from .serializers import InferenceSerializer, ModelWeightsSerializer
from .log_classifier import classify_startup_phase
from .image_dialects import split_route
from .image_generation import ImageGenerationError, generate_image
from . import app_keys


# Module-level latch: tracks the highest phase + cached state we've ever seen
# for each deploy_id. Without this, the classifier can briefly regress (e.g.
# Llama hits `device_init` then the tail rotates and only `container_starting`
# markers remain → bar jumps back to 2%). Also catches the "weights cached"
# flag during the brief window when the cached log line is in the tail, and
# remembers it across later polls when that line has scrolled out.
_phase_latch_lock = threading.Lock()
_phase_latch: dict[str, dict] = {}


def _apply_phase_latch(deploy_id: str, phase_dict: dict) -> dict:
    """Merge in the highest phase + sticky fields seen for this deploy.

    Phase ordering comes from `phase_dict["phases"]`. Three independent
    monotonic guarantees:
      1. `phase` can only advance forward (or stay).
      2. `progress` (numeric percent) can never regress, even within the same
         phase. This protects against substep-counter drops when an earlier
         marker scrolls out of the 200-line tail.
      3. `weights_cached` / `weights_repo` are sticky once seen.
    """
    phases = phase_dict.get("phases") or []
    current = phase_dict.get("phase")
    with _phase_latch_lock:
        prev = _phase_latch.get(deploy_id) or {}
        prev_phase = prev.get("phase")
        prev_max_progress = int(prev.get("max_progress", 0))

        # Resolve max phase by index in the (stable) phases list. If categories
        # changed mid-deploy we play it safe and skip the comparison.
        new_phase = current
        if prev_phase and current and prev_phase in phases and current in phases:
            if phases.index(prev_phase) > phases.index(current):
                new_phase = prev_phase
                labels = phase_dict.get("phase_labels") or {}
                base_pct = phase_dict.get("phase_base_pct") or {}
                phase_dict["phase"] = prev_phase
                phase_dict["phase_label"] = labels.get(prev_phase, prev_phase)
                phase_dict["progress"] = max(
                    phase_dict.get("progress", 0), base_pct.get(prev_phase, 0)
                )

        # Floor progress at the maximum ever recorded for this deploy so the
        # bar can never visually go backwards.
        cur_progress = int(phase_dict.get("progress", 0) or 0)
        if cur_progress < prev_max_progress:
            phase_dict["progress"] = prev_max_progress
        new_max_progress = max(prev_max_progress, int(phase_dict.get("progress", 0) or 0))

        # Sticky cached/repo so the badge persists across tail rotations.
        if prev.get("weights_cached") and not phase_dict.get("weights_cached"):
            phase_dict["weights_cached"] = True
        if prev.get("weights_repo") and not phase_dict.get("weights_repo"):
            phase_dict["weights_repo"] = prev["weights_repo"]
        # Sticky once we've seen a real in-container download (docker-volume path).
        if prev.get("download_in_container") and not phase_dict.get("download_in_container"):
            phase_dict["download_in_container"] = True
        # Sticky: the failure line scrolls out of the tail as /health polls pile up.
        if prev.get("worker_init_failure") and not phase_dict.get("worker_init_failure"):
            phase_dict["worker_init_failure"] = prev["worker_init_failure"]

        _phase_latch[deploy_id] = {
            "phase": new_phase,
            "max_progress": new_max_progress,
            "weights_cached": bool(phase_dict.get("weights_cached") or prev.get("weights_cached")),
            "weights_repo": phase_dict.get("weights_repo") or prev.get("weights_repo"),
            "download_in_container": bool(
                phase_dict.get("download_in_container") or prev.get("download_in_container")
            ),
            "worker_init_failure": phase_dict.get("worker_init_failure"),
        }
    return phase_dict


def _drop_phase_latch(deploy_id: str) -> None:
    """Forget latched state for a deploy (e.g. when it becomes healthy or is removed)."""
    with _phase_latch_lock:
        _phase_latch.pop(deploy_id, None)
from model_control.model_utils import (
    encoded_jwt,
    token_for,
    auth_headers,
    get_model_name_from_container,
    _vllm_client,
    get_deploy_cache,
    get_max_tokens_limit,
    messages_to_prompt,
    stream_response_from_external_api,
    stream_openai_passthrough,
    stream_response_from_agent_api,
    health_check,
    stream_to_cloud_model,
    embed_text,
    find_deployed_embedding_model,
    find_deployed_image_model,
    find_deployed_speech_model,
    find_deployed_tts_model,
)
from shared_config.model_config import model_implmentations
from shared_config.model_type_config import ModelTypes
from shared_config.logger_config import get_logger
from shared_config.backend_config import backend_config
from shared_config.user_config import get_tts_api_key, get_tavily_api_key

logger = get_logger(__name__)
logger.info(f"importing {__name__}")




# TTS_API_KEY is resolved at request time via get_tts_api_key() so UI changes apply without restart.
CLOUD_CHAT_UI_URL =os.environ.get("CLOUD_CHAT_UI_URL")
CLOUD_YOLOV4_API_URL = os.environ.get("CLOUD_YOLOV4_API_URL")
CLOUD_YOLOV4_API_AUTH_TOKEN = os.environ.get("CLOUD_YOLOV4_API_AUTH_TOKEN")
CLOUD_SPEECH_RECOGNITION_URL = os.environ.get("CLOUD_SPEECH_RECOGNITION_URL")
CLOUD_SPEECH_RECOGNITION_AUTH_TOKEN = os.environ.get("CLOUD_SPEECH_RECOGNITION_AUTH_TOKEN")
CLOUD_STABLE_DIFFUSION_URL = os.environ.get("CLOUD_STABLE_DIFFUSION_URL")
CLOUD_STABLE_DIFFUSION_AUTH_TOKEN = os.environ.get("CLOUD_STABLE_DIFFUSION_AUTH_TOKEN")
# An external OCR endpoint, used when a request carries no deploy_id. It must be a
# full chat/completions URL, e.g. http://host:8100/v1/chat/completions.
CLOUD_OCR_URL = os.environ.get("CLOUD_OCR_URL")
CLOUD_OCR_AUTH_TOKEN = os.environ.get("CLOUD_OCR_AUTH_TOKEN")

@method_decorator(csrf_exempt, name="dispatch")
class InferenceCloudView(View):
    async def post(self, request, *args, **kwargs):
        data = json.loads(request.body)
        logger.info(f"InferenceCloudView data:={data}")

        async def generate():
            async for chunk in stream_to_cloud_model(CLOUD_CHAT_UI_URL, data):
                yield chunk

        response = StreamingHttpResponse(generate(), content_type="text/event-stream")
        response["Cache-Control"] = "no-cache"
        response["X-Accel-Buffering"] = "no"
        return response

@method_decorator(csrf_exempt, name="dispatch")
class InferenceView(View):
    async def post(self, request, *args, **kwargs):
        data = json.loads(request.body)
        logger.info(f"InferenceView data:={data}")
        deploy_cache = await asyncio.to_thread(get_deploy_cache)
        serializer = InferenceSerializer(data=data, context={"deploy_cache": deploy_cache})
        if not serializer.is_valid():
            return JsonResponse(serializer.errors, status=400)

        deploy_id = data.pop("deploy_id")
        deploy = deploy_cache[deploy_id]
        # A registered container whose model we could not identify has no known
        # request shape — never guess one at it.
        if getattr(deploy.get("model_impl"), "model_type", None) == ModelTypes.UNKNOWN:
            return JsonResponse(
                {"error": "This container's model was not identified, so TT Studio cannot run inference against it."},
                status=400,
            )
        internal_url = "http://" + deploy["internal_url"]
        auth_token = token_for(deploy.get("jwt_secret"))
        logger.info(f"internal_url:= {internal_url}")
        logger.info(f"using vllm model:= {deploy['model_impl'].model_name}")
        impl = deploy.get("model_impl")
        fallback_model = getattr(impl, "hf_model_id", None) or getattr(impl, "model_name", None)
        data["model"] = deploy.get("cached_model_name") or fallback_model

        # Clamp max_tokens to 75% of the model's context window so there is
        # always headroom for input tokens (conversation history, system prompt, etc).
        # Falls back to a param_count-based estimate when max_model_len is not yet cached.
        raw_limit = deploy.get("max_model_len") or get_max_tokens_limit(deploy["model_impl"].param_count)
        max_tokens_limit = max(1, raw_limit * 3 // 4)
        if data.get("max_tokens"):
            data["max_tokens"] = min(int(data["max_tokens"]), max_tokens_limit)

        # Route base/completion models to /v1/completions with a plain prompt
        service_route = deploy["model_impl"].service_route
        logger.info(f"service_route:= {service_route}")
        if "prompt" in data:
            # Raw completion mode: the client authored the exact prompt string
            # (e.g. fine-tuned model template testing). Keyed on the presence of
            # the "prompt" key (not its truthiness) so an intentional empty
            # prompt still routes here instead of falling back to chat.
            # Send it straight to the container's /v1/completions endpoint instead
            # of chat-completions, bypassing any chat-template wrapping. The
            # container's URL has the chat route baked in, so swap just the
            # trailing path.
            internal_url = internal_url.replace(
                "/v1/chat/completions", "/v1/completions"
            )
            data.pop("messages", None)
            data.pop("stream_options", None)
        elif service_route == "/v1/completions":
            messages = data.pop("messages", [])
            data["prompt"] = messages_to_prompt(messages)
            data.pop("stream_options", None)

        async def generate():
            try:
                async for chunk in stream_response_from_external_api(internal_url, data, auth_token=auth_token):
                    yield chunk
            except Exception as e:
                logger.error(f"Error in stream: {str(e)}")
                yield f"data: {json.dumps({'error': str(e)})}\n\n"

        response = StreamingHttpResponse(generate(), content_type="text/event-stream")
        response["Cache-Control"] = "no-cache"
        response["X-Accel-Buffering"] = "no"
        return response

@method_decorator(csrf_exempt, name="dispatch")
class AgentView(View):
    async def post(self, request, *args, **kwargs):
        logger.info('[TRACE_FLOW_STEP_2_BACKEND_AGENT_ENTRY] AgentView.post called')
        data = json.loads(request.body)
        logger.info(f"AgentView data:={data}")

        deploy_id = data.get("deploy_id", "")
        logger.info(f"Deploy ID: {deploy_id}")

        deploy_cache = await asyncio.to_thread(get_deploy_cache)
        if deploy_id and deploy_id in deploy_cache:
            deploy = deploy_cache[deploy_id]
            logger.info(f"using vllm model:= {deploy['model_impl'].model_name}")
            impl = deploy.get("model_impl")
            fallback_model = getattr(impl, "hf_model_id", None) or getattr(impl, "model_name", None)
            data["model"] = deploy.get("cached_model_name") or fallback_model
        else:
            logger.info("No valid deployment found, proceeding with agent-only mode (cloud LLM)")
            data.pop("deploy_id", None)

        agent_url = "http://tt_studio_agent:8080/poll_requests"
        logger.info(f"agent_url:= {agent_url}")

        if not deploy_id:
            data["use_agent_discovery"] = True
            logger.info("Enabling agent auto-discovery mode")

        async def generate():
            async for chunk in stream_response_from_agent_api(agent_url, data):
                yield chunk

        response = StreamingHttpResponse(generate(), content_type="text/event-stream")
        response["Cache-Control"] = "no-cache"
        response["X-Accel-Buffering"] = "no"
        return response


class AgentAuthTokenView(APIView):
    """Mint the bearer token the agent uses to call a deployed model's OpenAI API.

    The agent cannot resolve the JWT secret itself: when JWT_SECRET is unset in .env
    the backend keeps it in the UI-managed config, which is root-owned and 0600 while
    the agent runs non-root. Handing over a signed token keeps one source of truth.

    No new exposure: GET /models/api-info/ already returns jwt_secret and jwt_token
    over the same proxies, so this is strictly less sensitive. Returns the shared
    backend token; a registered external container running its own secret still needs
    the per-model token from auth_headers().
    """

    def get(self, request, *args, **kwargs):
        return Response({"token": token_for()}, status=status.HTTP_200_OK)


class AgentStatusView(APIView):
    def get(self, request, *args, **kwargs):
        """Get agent status and discovery information"""
        import time

        # Read via user_config so a key saved from the Settings dialog takes
        # effect without restarting the backend container.
        tavily_raw = get_tavily_api_key() or ""
        tavily_configured = bool(tavily_raw) and tavily_raw != "tavily-api-key-not-configured"

        try:
            # Get agent status directly from the agent service
            agent_status_url = "http://tt_studio_agent:8080/status"
            response = requests.get(agent_status_url, timeout=10)
            
            if response.status_code == 200:
                agent_status = response.json()
                
                backend_info = {
                    "backend_status": "running",
                    "deployed_models_count": len(get_deploy_cache()),
                    "agent_integration": "enhanced",
                    "discovery_enabled": True,
                    "tavily_configured": tavily_configured,
                }
                
                full_status = {
                    "agent": agent_status,
                    "backend": backend_info,
                    "timestamp": time.time()
                }
                
                return Response(full_status, status=status.HTTP_200_OK)
            else:
                return Response(
                    {
                        "error": "Agent service unavailable",
                        "status_code": response.status_code,
                        "backend": {"tavily_configured": tavily_configured},
                    },
                    status=status.HTTP_503_SERVICE_UNAVAILABLE
                )
                
        except requests.exceptions.RequestException as e:
            logger.error(f"Failed to get agent status: {e}")
            return Response(
                {
                    "error": "Failed to connect to agent service",
                    "details": str(e),
                    "backend": {"tavily_configured": tavily_configured},
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE
            )
        except Exception as e:
            logger.error(f"Unexpected error in AgentStatusView: {e}")
            return Response(
                {"error": "Internal server error", "details": str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )


class ModelHealthView(APIView):
    def get(self, request, *args, **kwargs):
        data = request.query_params
        logger.info(f"HealthView data:={data}")
        serializer = InferenceSerializer(data=data)
        if serializer.is_valid():
            deploy_id = data.get("deploy_id")
            deploy = get_deploy_cache()[deploy_id]
            # An externally-registered container whose model we could not identify
            # has no known health route, so report health as unknown (the client
            # treats any other status that way) rather than probing a guess and
            # rendering a running container as unavailable.
            model_impl = deploy.get("model_impl")
            if getattr(model_impl, "model_type", None) == ModelTypes.UNKNOWN:
                return Response(
                    {"message": "Unknown", "details": "No TT Studio page drives this model, so its health is not probed."},
                    status=status.HTTP_501_NOT_IMPLEMENTED,
                )
            health_url = "http://" + deploy["health_url"]
            check_passed, health_content = health_check(health_url, json_data=None, auth_token=token_for(deploy.get('jwt_secret')))
            if check_passed is True:
                ret_status = status.HTTP_200_OK
                content = {"message": "Healthy", "details": health_content}
                # Container is healthy — release the latched startup state.
                _drop_phase_latch(deploy_id)
            elif check_passed is None:
                ret_status = status.HTTP_202_ACCEPTED
                content = {"message": "Starting", "details": health_content}
                # Enrich the "starting" response with real phase info parsed from
                # the container's stdout. Best-effort: if anything fails we still
                # return the basic 202 so the badge logic is unaffected.
                content["phase"] = _get_startup_phase(deploy_id)
                failure = (content["phase"] or {}).get("worker_init_failure")
                if failure:
                    # The media server's worker died during startup and won't be
                    # restarted, so this deploy will never become healthy.
                    return Response(
                        {"message": "Unavailable", "details": f"Model worker failed to start: {failure}"},
                        status=status.HTTP_503_SERVICE_UNAVAILABLE,
                    )
                # Anchor the frontend's warmup clock to the deploy start time so
                # it survives page refreshes. Server-computed to avoid client
                # clock skew; omitted if deployed_at is missing/unparseable.
                if content["phase"] is not None:
                    deployed_at = deploy.get("deployed_at")
                    if deployed_at:
                        try:
                            started = datetime.datetime.fromisoformat(deployed_at)
                            if started.tzinfo is None:
                                started = started.replace(tzinfo=datetime.timezone.utc)
                            now = datetime.datetime.now(datetime.timezone.utc)
                            content["phase"]["elapsed_seconds"] = max(
                                0.0, (now - started).total_seconds()
                            )
                        except (ValueError, TypeError):
                            pass
                # Bound the per-deploy progress state to currently-tracked deploys so it can't accumulate.
                from .download_progress import prune_state
                prune_state(set(get_deploy_cache().keys()))
            else:
                ret_status = status.HTTP_503_SERVICE_UNAVAILABLE
                content = {"message": "Unavailable", "details": health_content}
                # Permanently unavailable — release the latch so a fresh deploy
                # with the same id doesn't inherit stale phase state.
                _drop_phase_latch(deploy_id)
            return Response(content, status=ret_status)
        else:
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


def _resolve_model_identity(deploy_id: str) -> tuple[Optional[str], Optional[str]]:
    """Look up (model_type, model_name) for a deploy_id from the deploy cache.

    Used by `_get_startup_phase` so the classifier can pick the right phase
    template (LLM vs MEDIA). Returns (None, None) if the cache miss — the
    classifier then falls back to name-regex routing or defaults to LLM.
    """
    try:
        cache = get_deploy_cache() or {}
        entry = cache.get(deploy_id) or {}
        model_impl = entry.get("model_impl")
        if model_impl is None:
            return (None, None)
        mtype = getattr(getattr(model_impl, "model_type", None), "value", None)
        mname = getattr(model_impl, "model_name", None)
        return (mtype, mname)
    except Exception as e:
        logger.debug(f"_resolve_model_identity({deploy_id[:12]}) failed: {e}")
        return (None, None)


def _refine_download_progress(phase_dict: dict, dl: dict) -> None:
    """Mutate phase_dict in-place: layer byte-ratio refinement on top of the
    coarse base_pct, using whichever phase template is in effect."""
    base_pct = phase_dict.get("phase_base_pct") or {}
    phases = phase_dict.get("phases") or []
    dl_start = base_pct.get("downloading_weights")
    if dl_start is None:
        return
    # Find the next phase to bound the download band. Leave a 2-pct gap so
    # the boundary nudges visibly when phase advances.
    try:
        idx = phases.index("downloading_weights")
        next_key = phases[idx + 1] if idx + 1 < len(phases) else None
    except ValueError:
        next_key = None
    next_pct = base_pct.get(next_key) if next_key else None
    band_end = (next_pct - 2) if next_pct is not None else (dl_start + 20)
    band_end = max(band_end, dl_start)

    total = dl.get("total_bytes")
    downloaded = dl.get("downloaded_bytes")
    if total and downloaded is not None and total > 0:
        ratio = min(1.0, max(0.0, downloaded / total))
        phase_dict["progress"] = int(round(dl_start + ratio * (band_end - dl_start)))
    elif dl.get("weights_cached"):
        # No total_bytes available but we know it's cached — pin to the top
        # of the band so the bar doesn't read as "starting from scratch".
        phase_dict["progress"] = max(phase_dict.get("progress", 0), band_end)


def _get_startup_phase(deploy_id: str) -> dict | None:
    """Tail the container's recent logs and run the phase classifier.

    Picks the LLM, MEDIA or TRAINING phase template based on the deploy's model_type.
    When the classifier reports `downloading_weights`, also reads byte counts
    from the container via the docker-control-service dir-size endpoint and
    merges byte / speed / ETA fields into the response so the Preparing banner
    can render a live progress bar — see download_progress.py.

    Returns None if the tail fails — callers should treat None as "no phase
    info available", not as an error.
    """
    model_type, model_name = _resolve_model_identity(deploy_id)

    try:
        from docker_control.docker_control_client import get_docker_client
        client = get_docker_client()
        lines = client.tail_logs(deploy_id, tail=200, timeout=3.0)
        # Even if `lines` is empty (container hasn't logged yet, or the tail
        # was all noise upstream), still run the classifier — it'll default to
        # phases[0], and `_apply_phase_latch` promotes that to the previously
        # latched maximum so the bar never reports null mid-warmup.
        phase_dict = classify_startup_phase(
            lines or [], model_type=model_type, model_name=model_name,
        )
        phase_dict = _apply_phase_latch(deploy_id, phase_dict)
    except Exception as e:
        logger.warning(f"startup phase classify failed for {deploy_id[:12]}: {e}")
        return None

    try:
        if phase_dict.get("phase") == "downloading_weights":
            from .download_progress import compute_download_progress
            dl = compute_download_progress(
                deploy_id=deploy_id,
                repo=phase_dict.get("weights_repo"),
                container_path=phase_dict.get("weights_target_path"),
                cached=bool(phase_dict.get("weights_cached")),
            )
            phase_dict.update(dl)
            _refine_download_progress(phase_dict, dl)
            # Surface a richer message when we have a repo to name.
            repo = dl.get("weights_repo")
            downloaded = dl.get("downloaded_bytes")
            total = dl.get("total_bytes")
            if dl.get("weights_cached"):
                phase_dict["message"] = (
                    f"Weights cached — skipping download ({repo})" if repo
                    else "Weights cached — skipping download"
                )
            elif repo:
                from_b = _format_bytes(downloaded) if downloaded is not None else "—"
                to_b = _format_bytes(total) if total else "?"
                phase_dict["message"] = f"Downloading {repo}: {from_b} / {to_b}"
    except Exception as e:
        logger.debug(f"download_progress merge failed for {deploy_id[:12]}: {e}")

    return phase_dict


def _format_bytes(n: int | float | None) -> str:
    """Compact human-readable byte size (matches the frontend formatter)."""
    if n is None or n < 0:
        return "—"
    if n == 0:
        return "0 B"
    # Decimal (1000-based) units to match HuggingFace's reported sizes.
    units = ("B", "KB", "MB", "GB", "TB", "PB")
    v = float(n)
    u = 0
    while v >= 1000 and u < len(units) - 1:
        v /= 1000
        u += 1
    if v >= 100 or u == 0:
        return f"{int(v)} {units[u]}"
    if v >= 10:
        return f"{v:.1f} {units[u]}"
    return f"{v:.2f} {units[u]}"


class DeployedModelsView(APIView):
    """Thin shim over get_canonical_deployments() preserving the existing
    response shape: dict keyed by container_id, every entry has a serialized
    model_impl (asdict, enums rendered as .value), env_vars and docker_config stripped for security.

    Filters to fully-deployed managed containers only (source="managed" and not is_pending) — matches the historical behaviour where this endpoint only surfaced models that had reached the running state.
    """

    def get(self, request, *args, **kwargs):
        from docker_control.docker_utils import (
            get_canonical_deployments,
            serialize_canonical_entry_for_http,
        )

        canonical = get_canonical_deployments()
        context_windows = {
            con_id: cached.get("max_model_len")
            for con_id, cached in get_deploy_cache(canonical).items()
        }
        deployed_data = {}
        for con_id, entry in canonical.items():
            if entry.get("source") != "managed":
                continue
            if entry.get("is_pending"):
                continue
            if entry.get("model_impl") is None:
                continue
            serialized = serialize_canonical_entry_for_http(entry)
            serialized["max_model_len"] = context_windows.get(con_id)
            # Existing consumers don't expect these internal markers.
            serialized.pop("source", None)
            serialized.pop("is_pending", None)
            serialized.pop("deployment_id", None)
            serialized.pop("deployment_model_name", None)
            deployed_data[con_id] = serialized

        logger.info(f"deployed_data:={deployed_data}")
        return Response(deployed_data, status=status.HTTP_200_OK)


class ModelWeightsView(APIView):
    def get(self, request, *args, **kwargs):
        data = request.query_params
        logger.info(f"request.query_params:={data}")
        serializer = ModelWeightsSerializer(data=data)
        if serializer.is_valid():
            model_id = data.get("model_id")
            impl = model_implmentations[model_id]
            weights_dir = impl.backend_weights_dir
            assert weights_dir.exists(), f"weights_dir:={weights_dir} does not exist. Check models API initiliazation."
            weights = [
                {"weights_id": f"id_{w.name}", "name": w.name}
                for w in weights_dir.iterdir()
            ]
            return Response(weights, status=status.HTTP_200_OK)
        else:
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class ObjectDetectionInferenceView(APIView):
    def post(self, request, *args, **kwargs):
        """special inference view that performs special handling"""
        data = request.data
        logger.info(f"{self.__class__.__name__} data:={data}")
        serializer = InferenceSerializer(data=data)
        if serializer.is_valid():
            deploy_id = data.get("deploy_id")
            image = data.get("image").file  # we should only receive 1 file
            deploy = get_deploy_cache()[deploy_id]
            internal_url = "http://" + deploy["internal_url"]
            # construct file to send
            pil_image = Image.open(image)
            pil_image = pil_image.resize((320, 320))  # Resize to target dimensions
            buf = io.BytesIO()
            pil_image.save(
                buf,
                format="JPEG",
            )
            byte_im = buf.getvalue()
            file = {"file": byte_im}
            try:
                headers = auth_headers(deploy)
                inference_data = requests.post(internal_url, files=file, headers=headers, timeout=5)
                inference_data.raise_for_status()
            except requests.exceptions.HTTPError as http_err:
                if inference_data.status_code == status.HTTP_401_UNAUTHORIZED:
                    return Response(status=status.HTTP_401_UNAUTHORIZED)
                else:
                    return Response(status=status.HTTP_500_INTERNAL_SERVER_ERROR)

            return Response(inference_data.json(), status=status.HTTP_200_OK)
        else:
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class ObjectDetectionInferenceCloudView(APIView):
    def post(self, request, *args, **kwargs):
        """special inference view that performs special handling"""
        data = request.data
        logger.info(f"{self.__class__.__name__} data:={data}")
        
        # Get image directly instead of using serializer
        image = data.get("image")
        if not image:
            return Response({"error": "image is required"}, status=status.HTTP_400_BAD_REQUEST)
            
        image = image.file  # we should only receive 1 file
        
        # Get deploy_id and handle the case where it's the string "null" or empty
        deploy_id = data.get("deploy_id")
        if deploy_id == "null" or not deploy_id:
            # Use cloud URL when deploy_id is "null" or empty
            internal_url = CLOUD_YOLOV4_API_URL
            logger.info(f"Using cloud URL: {internal_url}")
            headers = {"Authorization": f"Bearer {CLOUD_YOLOV4_API_AUTH_TOKEN}"}
            logger.info(f"Using cloud auth token: {CLOUD_YOLOV4_API_AUTH_TOKEN}")
        else:
            deploy = get_deploy_cache()[deploy_id]
            internal_url = "http://" + deploy["internal_url"]
            headers = {"Authorization": f"Bearer {CLOUD_YOLOV4_API_AUTH_TOKEN}"}
            
        # construct file to send
        pil_image = Image.open(image)
        pil_image = pil_image.resize((320, 320))  # Resize to target dimensions
        buf = io.BytesIO()
        pil_image.save(
            buf,
            format="JPEG",
        )
        byte_im = buf.getvalue()
        file = {"file": byte_im}
        
        try:
            # log request
            logger.info(f"internal_url:={internal_url}")
            logger.info(f"headers:={headers}")
            # logger.info(f"file:={file}")
            inference_data = requests.post(internal_url, files=file, headers=headers, timeout=5)
            inference_data.raise_for_status()
        except requests.exceptions.HTTPError as http_err:
            if inference_data.status_code == status.HTTP_401_UNAUTHORIZED:
                return Response(status=status.HTTP_401_UNAUTHORIZED)
            else:
                return Response(status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        return Response(inference_data.json(), status=status.HTTP_200_OK)


class ImageGenerationInferenceView(APIView):
    def post(self, request, *args, **kwargs):
        """special image generation inference view that performs special file handling"""
        data = request.data
        logger.info(f"{self.__class__.__name__} data:={data}")
        serializer = InferenceSerializer(data=data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        deploy = get_deploy_cache()[data.get("deploy_id")]
        try:
            image, content_type = generate_image(deploy, data.get("prompt"), data)
        except ImageGenerationError as e:
            return Response(
                {"error": e.message} if e.message else None, status=e.status_code
            )
        response = HttpResponse(image, content_type=content_type)
        extension = "jpg" if content_type == "image/jpeg" else "png"
        response["Content-Disposition"] = f"attachment; filename=image.{extension}"
        return response


class VideoGenerationInferenceView(APIView):
    def post(self, request, *args, **kwargs):
        """Video generation inference view for tt-media-server T2V API."""
        data = request.data
        logger.info(f"{self.__class__.__name__} data:={data}")
        serializer = InferenceSerializer(data=data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        deploy_id = data.get("deploy_id")
        prompt = data.get("prompt")
        if not prompt:
            return Response({"error": "prompt is required"}, status=status.HTTP_400_BAD_REQUEST)

        deploy = get_deploy_cache()[deploy_id]
        internal_url = "http://" + deploy["internal_url"]
        headers = {"Authorization": f"Bearer {get_tts_api_key() or ''}"}

        payload = {"prompt": prompt}
        if data.get("seed") is not None:
            try:
                payload["seed"] = int(data["seed"])
            except (TypeError, ValueError):
                pass
        if data.get("num_inference_steps") is not None:
            try:
                payload["num_inference_steps"] = int(data["num_inference_steps"])
            except (TypeError, ValueError):
                pass

        try:
            init_resp = requests.post(internal_url, json=payload, headers=headers, timeout=30)
            init_resp.raise_for_status()

            # Sync mode: server returned video bytes directly (use_async_video=False)
            if init_resp.status_code == status.HTTP_200_OK:
                content_type = init_resp.headers.get("Content-Type", "video/mp4")
                django_response = HttpResponse(init_resp.content, content_type=content_type)
                django_response["Content-Disposition"] = "attachment; filename=video.mp4"
                return django_response

            # Async mode: server returned 202 with job_id — return it immediately so the
            # frontend can poll status (see VideoGenerationStatusView) and then download
            # (VideoGenerationDownloadView). The blocking poll loop used to live here.
            job_data = init_resp.json()
            job_id = job_data.get("job_id") or job_data.get("id")
            if not job_id:
                logger.error(f"No job_id in async response: {job_data}")
                return Response({"error": "No job_id in response"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

            return Response({"job_id": job_id}, status=status.HTTP_202_ACCEPTED)

        except requests.exceptions.HTTPError as http_err:
            logger.error(f"VideoGenerationInferenceView HTTP error: {http_err}")
            try:
                err_status = http_err.response.status_code
            except AttributeError:
                err_status = 0
            if err_status == status.HTTP_401_UNAUTHORIZED:
                return Response(status=status.HTTP_401_UNAUTHORIZED)
            elif err_status == status.HTTP_503_SERVICE_UNAVAILABLE:
                return Response(status=status.HTTP_503_SERVICE_UNAVAILABLE)
            return Response(status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        except Exception as exc:
            logger.error(f"VideoGenerationInferenceView unexpected error: {exc}")
            return Response({"error": str(exc)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


def _video_base_url(deploy_id):
    """Resolve the tt-media-server base URL for a deployed video model."""
    deploy = get_deploy_cache()[deploy_id]
    internal_url = "http://" + deploy["internal_url"]
    # I2V routes carry a subpath (/v1/videos/generations/i2v), so strip from
    # the route prefix onward rather than using replace() which leaves /i2v.
    if "/v1/videos/generations" in internal_url:
        return internal_url.rsplit("/v1/videos/generations", 1)[0].rstrip("/")
    base_url, _ = split_route(internal_url)
    return base_url.rstrip("/")


def _normalize_video_phase(raw_status):
    """Map the tt-media-server status string to a coarse phase for the frontend."""
    s = (raw_status or "").lower()
    if s in ("completed", "complete", "done", "success"):
        return "completed"
    if s in ("failed", "error"):
        return "failed"
    if s in ("cancelled", "canceled", "cancelling", "canceling"):
        return "cancelled"
    if s in ("in_progress", "running", "processing"):
        return "in_progress"
    return "queued"


class VideoGenerationStatusView(APIView):
    """Proxy the tt-media-server video job status so the frontend can poll progress."""

    def get(self, request, job_id, *args, **kwargs):
        deploy_id = request.query_params.get("deploy_id")
        if not deploy_id:
            return Response({"error": "deploy_id is required"}, status=status.HTTP_400_BAD_REQUEST)

        try:
            base_url = _video_base_url(deploy_id)
            headers = {"Authorization": f"Bearer {get_tts_api_key() or ''}"}
            poll_url = f"{base_url}/v1/videos/generations/{job_id}"
            poll_resp = requests.get(poll_url, headers=headers, timeout=30)
            poll_resp.raise_for_status()

            phase = _normalize_video_phase(poll_resp.json().get("status"))
            return Response({"phase": phase}, status=status.HTTP_200_OK)

        except requests.exceptions.HTTPError as http_err:
            logger.error(f"VideoGenerationStatusView HTTP error: {http_err}")
            try:
                err_status = http_err.response.status_code
            except AttributeError:
                err_status = status.HTTP_500_INTERNAL_SERVER_ERROR
            return Response(status=err_status or status.HTTP_500_INTERNAL_SERVER_ERROR)
        except Exception as exc:
            logger.error(f"VideoGenerationStatusView unexpected error: {exc}")
            return Response({"error": str(exc)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class VideoGenerationDownloadView(APIView):
    """Proxy the finished video file from the tt-media-server."""

    def get(self, request, job_id, *args, **kwargs):
        deploy_id = request.query_params.get("deploy_id")
        if not deploy_id:
            return Response({"error": "deploy_id is required"}, status=status.HTTP_400_BAD_REQUEST)

        try:
            base_url = _video_base_url(deploy_id)
            headers = {"Authorization": f"Bearer {get_tts_api_key() or ''}"}
            download_url = f"{base_url}/v1/videos/generations/{job_id}/download"
            dl_resp = requests.get(download_url, headers=headers, timeout=60)
            dl_resp.raise_for_status()

            content_type = dl_resp.headers.get("Content-Type", "video/mp4")
            django_response = HttpResponse(dl_resp.content, content_type=content_type)
            django_response["Content-Disposition"] = "attachment; filename=video.mp4"
            return django_response

        except requests.exceptions.HTTPError as http_err:
            logger.error(f"VideoGenerationDownloadView HTTP error: {http_err}")
            try:
                err_status = http_err.response.status_code
            except AttributeError:
                err_status = status.HTTP_500_INTERNAL_SERVER_ERROR
            return Response(status=err_status or status.HTTP_500_INTERNAL_SERVER_ERROR)
        except Exception as exc:
            logger.error(f"VideoGenerationDownloadView unexpected error: {exc}")
            return Response({"error": str(exc)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class FaceRecognitionRecognizeView(APIView):
    """Proxy view for face recognition - recognize faces in an image"""
    def post(self, request, *args, **kwargs):
        data = request.data
        logger.info(f"{self.__class__.__name__} data:={data}")

        deploy_id = data.get("deploy_id")
        image = data.get("image")
        if not image:
            return Response({"error": "image is required"}, status=status.HTTP_400_BAD_REQUEST)
        if not deploy_id or deploy_id == "null":
            return Response({"error": "deploy_id is required"}, status=status.HTTP_400_BAD_REQUEST)

        try:
            deploy = get_deploy_cache()[deploy_id]
            base_url = "http://" + deploy["internal_url"].rsplit('/', 1)[0]
            internal_url = f"{base_url}/recognize-face"
        except KeyError:
            return Response({"error": f"No deployment found for {deploy_id}"}, status=status.HTTP_404_NOT_FOUND)

        try:
            headers = auth_headers(deploy)
            files = {"image": (image.name, image.file, image.content_type)}
            inference_data = requests.post(internal_url, files=files, headers=headers, timeout=30)
            inference_data.raise_for_status()
        except requests.exceptions.Timeout:
            return Response({"error": "Request timeout"}, status=status.HTTP_504_GATEWAY_TIMEOUT)
        except requests.exceptions.HTTPError:
            if inference_data.status_code == status.HTTP_401_UNAUTHORIZED:
                return Response(status=status.HTTP_401_UNAUTHORIZED)
            elif inference_data.status_code == status.HTTP_503_SERVICE_UNAVAILABLE:
                return Response({"error": "Models not loaded"}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
            else:
                return Response(status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        except Exception as e:
            logger.error(f"Face recognition error: {e}")
            return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        return Response(inference_data.json(), status=status.HTTP_200_OK)


class FaceRecognitionRegisterView(APIView):
    """Proxy view for face recognition - register a new face"""
    def post(self, request, *args, **kwargs):
        data = request.data
        logger.info(f"{self.__class__.__name__} data:={data}")

        deploy_id = data.get("deploy_id")
        image = data.get("image")
        name = data.get("name")

        if not image:
            return Response({"error": "image is required"}, status=status.HTTP_400_BAD_REQUEST)
        if not name:
            return Response({"error": "name is required"}, status=status.HTTP_400_BAD_REQUEST)
        if not deploy_id or deploy_id == "null":
            return Response({"error": "deploy_id is required"}, status=status.HTTP_400_BAD_REQUEST)

        try:
            deploy = get_deploy_cache()[deploy_id]
            base_url = "http://" + deploy["internal_url"].rsplit('/', 1)[0]
            internal_url = f"{base_url}/register-face"
        except KeyError:
            return Response({"error": f"No deployment found for {deploy_id}"}, status=status.HTTP_404_NOT_FOUND)

        try:
            headers = auth_headers(deploy)
            files = {"image": (image.name, image.file, image.content_type)}
            form_data = {"name": name}
            inference_data = requests.post(internal_url, files=files, data=form_data, headers=headers, timeout=30)
            inference_data.raise_for_status()
        except requests.exceptions.Timeout:
            return Response({"error": "Request timeout"}, status=status.HTTP_504_GATEWAY_TIMEOUT)
        except requests.exceptions.HTTPError:
            if inference_data.status_code == status.HTTP_401_UNAUTHORIZED:
                return Response(status=status.HTTP_401_UNAUTHORIZED)
            elif inference_data.status_code == status.HTTP_409_CONFLICT:
                return Response({"error": "Identity already exists"}, status=status.HTTP_409_CONFLICT)
            elif inference_data.status_code == status.HTTP_503_SERVICE_UNAVAILABLE:
                return Response({"error": "Models not loaded"}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
            else:
                return Response(status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        except Exception as e:
            logger.error(f"Face registration error: {e}")
            return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        return Response(inference_data.json(), status=status.HTTP_200_OK)


class FaceRecognitionListView(APIView):
    """Proxy view for face recognition - list registered faces"""
    def get(self, request, *args, **kwargs):
        deploy_id = request.query_params.get("deploy_id")
        logger.info(f"{self.__class__.__name__} deploy_id:={deploy_id}")

        if not deploy_id or deploy_id == "null":
            return Response({"error": "deploy_id is required"}, status=status.HTTP_400_BAD_REQUEST)

        try:
            deploy = get_deploy_cache()[deploy_id]
            base_url = "http://" + deploy["internal_url"].rsplit('/', 1)[0]
            internal_url = f"{base_url}/registered-faces"
        except KeyError:
            return Response({"error": f"No deployment found for {deploy_id}"}, status=status.HTTP_404_NOT_FOUND)

        try:
            headers = auth_headers(deploy)
            response = requests.get(internal_url, headers=headers, timeout=10)
            response.raise_for_status()
        except requests.exceptions.Timeout:
            return Response({"error": "Request timeout"}, status=status.HTTP_504_GATEWAY_TIMEOUT)
        except requests.exceptions.HTTPError:
            return Response(status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        except Exception as e:
            logger.error(f"Face list error: {e}")
            return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        return Response(response.json(), status=status.HTTP_200_OK)


class FaceRecognitionDeleteView(APIView):
    """Proxy view for face recognition - delete a registered face"""
    def delete(self, request, name, *args, **kwargs):
        deploy_id = request.query_params.get("deploy_id")
        logger.info(f"{self.__class__.__name__} deploy_id:={deploy_id} name:={name}")

        if not deploy_id or deploy_id == "null":
            return Response({"error": "deploy_id is required"}, status=status.HTTP_400_BAD_REQUEST)
        if not name:
            return Response({"error": "name is required"}, status=status.HTTP_400_BAD_REQUEST)

        try:
            deploy = get_deploy_cache()[deploy_id]
            base_url = "http://" + deploy["internal_url"].rsplit('/', 1)[0]
            internal_url = f"{base_url}/registered-faces/{name}"
        except KeyError:
            return Response({"error": f"No deployment found for {deploy_id}"}, status=status.HTTP_404_NOT_FOUND)

        try:
            headers = auth_headers(deploy)
            response = requests.delete(internal_url, headers=headers, timeout=10)
            response.raise_for_status()
        except requests.exceptions.Timeout:
            return Response({"error": "Request timeout"}, status=status.HTTP_504_GATEWAY_TIMEOUT)
        except requests.exceptions.HTTPError:
            if response.status_code == status.HTTP_404_NOT_FOUND:
                return Response({"error": f"Identity '{name}' not found"}, status=status.HTTP_404_NOT_FOUND)
            return Response(status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        except Exception as e:
            logger.error(f"Face delete error: {e}")
            return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        return Response(response.json(), status=status.HTTP_200_OK)


class ImageGenerationInferenceCloudView(APIView):
    def post(self, request, *args, **kwargs):
        """special image generation inference view that performs special file handling"""
        data = request.data
        logger.info(f"{self.__class__.__name__} received request data: {data}")
        
        # Get prompt directly since we don't need deploy_id validation for cloud
        prompt = data.get("prompt")
        if not prompt:
            logger.error("No prompt provided in request")
            return Response({"error": "prompt is required"}, status=status.HTTP_400_BAD_REQUEST)
            
        logger.info(f"Processing prompt: {prompt}")
        base_url = CLOUD_STABLE_DIFFUSION_URL
        if not base_url:
            logger.error("Cloud stable diffusion URL not configured")
            return Response(
                {"error": "Cloud stable diffusion URL not configured"}, 
                status=status.HTTP_503_SERVICE_UNAVAILABLE
            )
        try:
            headers = {"Authorization": f"Bearer {CLOUD_STABLE_DIFFUSION_AUTH_TOKEN}"}
            data = {"prompt": prompt}
            
            # Use /enqueue endpoint for initial request
            enqueue_url = f"{base_url}/enqueue"
            logger.info(f"Making request to cloud endpoint: {enqueue_url}")
            logger.info(f"Request headers: {headers}")
            logger.info(f"Request data: {data}")
            
            inference_data = requests.post(enqueue_url, json=data, headers=headers, timeout=5)
            inference_data.raise_for_status()
            logger.info(f"Initial request successful, response: {inference_data.json()}")

            # begin fetch status loop
            ready_latest = False
            task_id = inference_data.json().get("task_id")
            logger.info(f"Got task_id: {task_id}")
            status_url = f"{base_url}/status/{task_id}"
            logger.info(f"Status check URL: {status_url}")
            
            while (not ready_latest):
                logger.info(f"Checking status for task {task_id}")
                latest_prompt = requests.get(status_url, headers=headers)
                if latest_prompt.status_code != status.HTTP_404_NOT_FOUND:
                    latest_prompt.raise_for_status()
                    status_data = latest_prompt.json()
                    logger.info(f"Status response: {status_data}")
                    if status_data["status"] == "Completed":
                        ready_latest = True
                        logger.info("Task completed successfully")
                time.sleep(1)

            # call get_image to get image
            image_url = f"{base_url}/fetch_image/{task_id}"
            logger.info(f"Fetching image from: {image_url}")
            latest_image = requests.get(image_url, headers=headers, stream=True)
            latest_image.raise_for_status()
            logger.info("Successfully retrieved image")
            
            content_type = latest_image.headers.get('Content-Type', 'application/octet-stream')
            content_disposition = f'attachment; filename=image.png'
            
            # Create a Django HttpResponse with the content of the file from Flask
            django_response = HttpResponse(latest_image.content, content_type=content_type)
            django_response['Content-Disposition'] = content_disposition
            logger.info("Returning image response")
            return django_response

        except requests.exceptions.HTTPError as http_err:
            logger.error(f"HTTP Error occurred: {str(http_err)}")
            if inference_data.status_code == status.HTTP_401_UNAUTHORIZED:
                logger.error("Unauthorized access to cloud endpoint")
                return Response(status=status.HTTP_401_UNAUTHORIZED)
            elif inference_data.status_code == status.HTTP_503_SERVICE_UNAVAILABLE:
                logger.error("Cloud service unavailable")
                return Response(status=status.HTTP_503_SERVICE_UNAVAILABLE)
            else:
                logger.error(f"Unexpected error: {str(http_err)}")
                return Response(status=status.HTTP_500_INTERNAL_SERVER_ERROR)



# Transcription options the frontend may pass through to the model server.
# Whitelisted so arbitrary form fields aren't proxied along with the audio.
SPEECH_RECOGNITION_PASSTHROUGH_FIELDS = (
    "prompt",
    "temperatures",
    "compression_ratio_threshold",
    "logprob_threshold",
    "no_speech_threshold",
    "return_timestamps",
    "stream",
    "language",
    "is_preprocessing_enabled",
    "perform_diarization",
)


def speech_recognition_options(data):
    """Collect the transcription options to forward alongside the audio file."""
    return {
        key: data[key]
        for key in SPEECH_RECOGNITION_PASSTHROUGH_FIELDS
        if data.get(key) not in (None, "")
    }


def _ensure_multipart_content_length(request) -> None:
    """Work around a Django/DRF gap with chunked-encoded multipart uploads.

    A client streaming a file with `Transfer-Encoding: chunked` correctly
    sends no Content-Length -- the body's length isn't known ahead of time --
    and ASGI still buffers the whole body regardless. But DRF's
    Request._load_stream reads META['CONTENT_LENGTH'] before ever looking at
    that buffered body: missing/zero makes it set the parse stream to None,
    so request.data silently comes back empty (no error) for every such
    request. Reading .body forces the already-buffered bytes to be measured
    and cached, so the real length lands in META before DRF's parser runs.
    Companion apps (e.g. Open WebUI) stream audio chunks exactly this way.
    """
    django_request = getattr(request, "_request", request)
    if not django_request.META.get("CONTENT_LENGTH"):
        django_request.META["CONTENT_LENGTH"] = str(len(django_request.body))


def post_audio_for_transcription(internal_url, file, headers, options, view_name):
    """Proxy audio to a model server, turning transport failures into real errors.

    Long audio takes far longer than a request/response round trip, and a bare
    500 with no body tells the caller nothing, so each failure mode gets its own
    status and message.
    """
    try:
        # Read timeout stays inside nginx's proxy_read_timeout (1200s) so the
        # JSON error below is what reaches the client rather than nginx's page.
        inference_data = requests.post(
            internal_url, files=file, data=options, headers=headers, timeout=(10, 900)
        )
        inference_data.raise_for_status()
    except requests.exceptions.Timeout:
        logger.error(f"{view_name} timed out talking to {internal_url}")
        return Response(
            {"error": "Transcription timed out. Try a shorter audio clip."},
            status=status.HTTP_504_GATEWAY_TIMEOUT,
        )
    except requests.exceptions.HTTPError:
        if inference_data.status_code == status.HTTP_401_UNAUTHORIZED:
            return Response(status=status.HTTP_401_UNAUTHORIZED)
        detail = (inference_data.text or "")[:500]
        logger.error(
            f"{view_name} upstream error {inference_data.status_code}: {detail}"
        )
        return Response(
            {"error": detail or f"Model server returned {inference_data.status_code}"},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
    except requests.exceptions.RequestException as exc:
        logger.error(f"{view_name} could not reach {internal_url}: {exc}")
        return Response(
            {"error": f"Could not reach the speech model: {exc}"},
            status=status.HTTP_502_BAD_GATEWAY,
        )

    return Response(inference_data.json(), status=status.HTTP_200_OK)


class SpeechRecognitionInferenceView(APIView):
    def post(self, request, *args, **kwargs):
        """special automatic speec recognition inference view"""
        data = request.data
        logger.info(f"{self.__class__.__name__} data:={data}")
        serializer = InferenceSerializer(data=data)
        if serializer.is_valid():
            deploy_id = data.get("deploy_id")
            audio_file = data.get("file")  # we should only receive 1 file
            deploy = get_deploy_cache()[deploy_id]
            internal_url = "http://" + deploy["internal_url"]
            model_impl = deploy.get("model_impl")
            inference_engine = getattr(model_impl, "inference_engine", None)
            if inference_engine == "media":
                headers = {"Authorization": f"Bearer {get_tts_api_key() or ''}"}
            else:
                headers = auth_headers(deploy)
            file = {"file": (audio_file.name, audio_file, audio_file.content_type)}
            return post_audio_for_transcription(
                internal_url,
                file,
                headers,
                speech_recognition_options(data),
                self.__class__.__name__,
            )
        else:
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

class SpeechRecognitionInferenceCloudView(APIView):
    def post(self, request, *args, **kwargs):
        """special inference view that performs special handling for cloud speech recognition"""
        data = request.data
        logger.info(f"{self.__class__.__name__} data:={data}")
        
        # Get audio file directly instead of using serializer
        audio_file = data.get("file")
        if not audio_file:
            return Response({"error": "file is required"}, status=status.HTTP_400_BAD_REQUEST)
            
        # Get deploy_id and handle the case where it's the string "null"
        deploy_id = data.get("deploy_id")
        if deploy_id == "null" or not deploy_id:
            # Use cloud URL when deploy_id is "null" or empty
            internal_url = CLOUD_SPEECH_RECOGNITION_URL
            if not internal_url:
                return Response(
                    {"error": "Cloud speech recognition URL not configured"}, 
                    status=status.HTTP_503_SERVICE_UNAVAILABLE
                )
            logger.info(f"Using cloud URL: {internal_url}")
            headers = {"Authorization": f"Bearer {CLOUD_SPEECH_RECOGNITION_AUTH_TOKEN}"}
        else:
            deploy = get_deploy_cache()[deploy_id]
            internal_url = "http://" + deploy["internal_url"]
            model_impl = deploy.get("model_impl")
            inference_engine = getattr(model_impl, "inference_engine", None)
            if inference_engine == "media":
                headers = {"Authorization": f"Bearer {get_tts_api_key() or ''}"}
            else:
                headers = auth_headers(deploy)
            
        file = {"file": (audio_file.name, audio_file, audio_file.content_type)}

        # log request
        logger.info(f"internal_url:={internal_url}")
        return post_audio_for_transcription(
            internal_url,
            file,
            headers,
            speech_recognition_options(data),
            self.__class__.__name__,
        )


# OCR reads pages through a vision-language model, so it speaks
# /v1/chat/completions with an image content part rather than having an endpoint
# of its own. The work this view does is turning uploaded files into that
# request: orienting and bounding each image, building the data URL, and running
# the pages in order.
OCR_DEFAULT_PROMPT = "OCR:"
OCR_DEFAULT_MAX_TOKENS = 4096
# The deployment serves PaddleOCR-VL with max_pixels raised to 1536 merged
# tokens (28*28 pixels each) from the checkpoint's own 1280, which is worth
# about 4.9 points of character error on a dense page of small print.
# Downscaling to that same bound here means the model sees the pixels it would
# anyway, while the upload and the base64 body shrink, and the vision tower
# stays inside its largest compiled bucket.
#
# This has to track the deployment's max_pixels. Sending more just wastes
# bandwidth, since the processor would shrink it again. Do not raise it on its
# own: above this the model starts transcribing a page and then transcribing it
# a second time.
OCR_MAX_PIXELS = 1536 * 28 * 28
OCR_PAGE_SEPARATOR = "\n\n---\n\n"


def _load_ocr_image(upload) -> Image.Image:
    """Decode one upload and trim it to the part that has writing on it.

    EXIF orientation is applied rather than ignored: phone photos routinely
    carry a rotation flag, and a sideways page reads as gibberish.

    The crop is what makes a photo usable. Blank paper costs the same pixels as
    text, so on a 9 MP photo whose writing filled a third of the frame, cropping
    was worth 1.7x linear resolution at the same budget and was enough on its own
    to fix a miscounted repeated line. find_content_box declines when there is no
    clear margin to remove, which is the right answer for a screenshot or an
    already-cropped scan.
    """
    img = Image.open(upload)
    img = ImageOps.exif_transpose(img)
    img = img.convert("RGB")

    box = find_content_box(img)
    if box is not None:
        img = img.crop(box)
    return img


def _ocr_image_to_data_url(img: Image.Image, source_type: str = "") -> str:
    """Encode one image, or one tile of one, as a data URL within the pixel cap.

    Line art and screenshots keep PNG so text edges stay crisp; photographs go
    to JPEG, where the size saving is large and the artefacts are below what the
    vision tower resolves.
    """
    w, h = img.size
    if w * h > OCR_MAX_PIXELS:
        scale = math.sqrt(OCR_MAX_PIXELS / (w * h))
        img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)

    source_type = (source_type or "").lower()
    fmt = "JPEG" if "jpeg" in source_type or "jpg" in source_type else "PNG"
    buf = io.BytesIO()
    img.save(buf, format=fmt, **({"quality": 92} if fmt == "JPEG" else {}))
    mime = "image/jpeg" if fmt == "JPEG" else "image/png"
    return f"data:{mime};base64," + base64.b64encode(buf.getvalue()).decode()


class OcrInferenceView(APIView):
    """Read text off one or more uploaded images.

    Multipart rather than JSON on purpose. ``DATA_UPLOAD_MAX_MEMORY_SIZE``
    defaults to 2.5 MB and applies to a JSON body, which a single phone photo
    exceeds once base64-encoded; file parts are exempt. It also keeps the
    base64 encoding server-side, where the MIME type is known.

    ``deploy_id`` targets a deployed model. Omitted (or "null"), the request
    goes to ``CLOUD_OCR_URL``, matching how the other cloud-capable views
    behave, which is what allows an external OCR endpoint to be used with no
    local deployment.
    """

    def post(self, request, *args, **kwargs):
        images = request.data.getlist("images") if hasattr(request.data, "getlist") else []
        if not images:
            return Response(
                {"error": "at least one image is required (field name: images)"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        prompt = (request.data.get("prompt") or OCR_DEFAULT_PROMPT).strip() or OCR_DEFAULT_PROMPT
        try:
            max_tokens = int(request.data.get("max_tokens") or OCR_DEFAULT_MAX_TOKENS)
        except (TypeError, ValueError):
            max_tokens = OCR_DEFAULT_MAX_TOKENS

        deploy_id = request.data.get("deploy_id")
        if deploy_id in (None, "", "null"):
            internal_url = CLOUD_OCR_URL
            if not internal_url:
                return Response(
                    {"error": "No deploy_id given and CLOUD_OCR_URL is not configured"},
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                )
            headers = {"Authorization": f"Bearer {CLOUD_OCR_AUTH_TOKEN}"} if CLOUD_OCR_AUTH_TOKEN else {}
            model_name = os.environ.get("CLOUD_OCR_MODEL_NAME", "")
        else:
            cache = get_deploy_cache()
            deploy = cache.get(deploy_id)
            if not deploy:
                return Response(
                    {"error": f"no deployed model with deploy_id {deploy_id}"},
                    status=status.HTTP_404_NOT_FOUND,
                )
            internal_url = "http://" + deploy["internal_url"]
            headers = auth_headers(deploy)
            model_impl = deploy.get("model_impl")
            model_name = deploy.get("cached_model_name") or get_model_name_from_container(
                deploy["internal_url"],
                fallback=getattr(model_impl, "hf_model_id", "") or "",
                auth_token=token_for(deploy.get("jwt_secret")),
            )
            # Keep the request inside what the server will accept.
            max_model_len = deploy.get("max_model_len")
            if max_model_len:
                max_tokens = min(max_tokens, int(max_model_len * 0.75))

        logger.info(
            f"{self.__class__.__name__}: {len(images)} image(s) -> {internal_url} "
            f"(model={model_name or 'unset'}, prompt={prompt!r}, max_tokens={max_tokens})"
        )

        pages = []
        for index, upload in enumerate(images):
            filename = getattr(upload, "name", f"image-{index}")
            source_type = getattr(upload, "content_type", "") or ""
            try:
                img = _load_ocr_image(upload)
            except Exception as exc:  # noqa: BLE001 - a bad upload should not fail the batch
                logger.warning(f"{self.__class__.__name__}: cannot decode {filename}: {exc}")
                pages.append({"index": index, "filename": filename, "error": f"unreadable image: {exc}"})
                continue

            # A page too large for one pass is read in overlapping strips, each
            # of which fits the model at native resolution. On a handwritten
            # photo this moved 4 of 8 tracked words to 6 of 8; see ocr_tiling.
            boxes = plan_tiles(img.size[0], img.size[1], OCR_MAX_PIXELS)
            # The whole upload keeps one read budget however many strips it
            # needs, so tiling cannot push a request past nginx's 1200s ceiling.
            per_tile_read = max(60, 900 // len(boxes))

            tile_texts: list[str] = []
            finish_reasons: list[str] = []
            usage_total: dict[str, int] = {}

            for box in boxes:
                tile = img.crop(box) if len(boxes) > 1 else img
                try:
                    data_url = _ocr_image_to_data_url(tile, source_type)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(f"{self.__class__.__name__}: cannot encode {filename}: {exc}")
                    pages.append(
                        {"index": index, "filename": filename, "error": f"unreadable image: {exc}"}
                    )
                    tile_texts = []
                    break

                body = {
                    "temperature": 0,
                    "max_tokens": max_tokens,
                    "stream": False,
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {"type": "image_url", "image_url": {"url": data_url}},
                                {"type": "text", "text": prompt},
                            ],
                        }
                    ],
                }
                if model_name:
                    body["model"] = model_name

                try:
                    # Read timeout sits inside nginx's proxy_read_timeout (1200s); a
                    # dense page can take a while on the largest vision bucket.
                    upstream = requests.post(
                        internal_url, json=body, headers=headers, timeout=(10, per_tile_read)
                    )
                    upstream.raise_for_status()
                except requests.exceptions.Timeout:
                    return Response(
                        {"error": "OCR model timed out", "pages": pages},
                        status=status.HTTP_504_GATEWAY_TIMEOUT,
                    )
                except requests.exceptions.HTTPError as exc:
                    detail = (getattr(exc.response, "text", "") or str(exc))[:500]
                    code = getattr(exc.response, "status_code", status.HTTP_500_INTERNAL_SERVER_ERROR)
                    # Prefer the upstream body: a 400 here is usually
                    # limit-mm-per-prompt or a pixel bound, and the message says which.
                    return Response({"error": detail, "pages": pages}, status=code)
                except requests.exceptions.RequestException as exc:
                    return Response(
                        {"error": f"cannot reach OCR model: {exc}", "pages": pages},
                        status=status.HTTP_502_BAD_GATEWAY,
                    )

                try:
                    payload = upstream.json()
                    choice = (payload.get("choices") or [{}])[0]
                    text = (choice.get("message") or {}).get("content", "") or ""
                    if not isinstance(text, str):
                        raise TypeError(f"content is {type(text).__name__}")
                except (ValueError, AttributeError, IndexError, TypeError) as exc:
                    logger.warning(f"{self.__class__.__name__}: unreadable model response: {exc}")
                    return Response(
                        {"error": f"OCR model returned an unreadable response: {exc}", "pages": pages},
                        status=status.HTTP_502_BAD_GATEWAY,
                    )
                tile_texts.append(text)
                if choice.get("finish_reason"):
                    finish_reasons.append(choice["finish_reason"])
                for key, value in (payload.get("usage") or {}).items():
                    if isinstance(value, int):
                        usage_total[key] = usage_total.get(key, 0) + value

            if not tile_texts:
                # Either the encode failed above (already recorded) or the image
                # produced no strips at all.
                continue

            pages.append(
                {
                    "index": index,
                    "filename": filename,
                    "text": merge_tile_texts(tile_texts),
                    # Truncation anywhere truncates the page.
                    "finish_reason": "length" if "length" in finish_reasons else (
                        finish_reasons[0] if finish_reasons else None
                    ),
                    "usage": usage_total or None,
                    "tiles": len(boxes),
                }
            )

        return Response(
            {
                "pages": pages,
                "text": OCR_PAGE_SEPARATOR.join(p["text"] for p in pages if p.get("text")),
            },
            status=status.HTTP_200_OK,
        )


class TtsInferenceView(APIView):
    """Text-to-speech inference: supports both OpenAI-style and enqueue-style endpoints."""
    def post(self, request, *args, **kwargs):
        data = request.data
        logger.info(f"{self.__class__.__name__} data:={data}")
        serializer = InferenceSerializer(data=data)
        if serializer.is_valid():
            deploy_id = data.get("deploy_id")
            text = data.get("text") or data.get("prompt")
            if not text:
                return Response({"error": "text is required"}, status=status.HTTP_400_BAD_REQUEST)
            deploy = get_deploy_cache()[deploy_id]
            internal_url = "http://" + deploy["internal_url"]
            try:
                model_impl = deploy.get("model_impl")
                model_name = getattr(model_impl, "model_name", None) if model_impl else None
                inference_engine = getattr(model_impl, "inference_engine", None)
                
                if inference_engine == "media":
                    headers = {"Authorization": f"Bearer {get_tts_api_key() or ''}"}
                    payload = {"model": model_name, "text": text, "voice": "default"}
                else:
                    headers = auth_headers(deploy)
                    payload = {"model": model_name, "input": text, "voice": "default"}
                
                audio_resp = requests.post(internal_url, json=payload, headers=headers, timeout=120)
                
                # If 404 on /enqueue for TTS media model, retry with /v1/audio/speech
                if audio_resp.status_code == 404 and inference_engine == "media" and "/enqueue" in internal_url:
                    logger.info(f"TTS 404 on {internal_url}, retrying with /v1/audio/speech")
                    fallback_url = internal_url.replace("/enqueue", "/v1/audio/speech")
                    audio_resp = requests.post(fallback_url, json=payload, headers=headers, timeout=120)
                
                audio_resp.raise_for_status()

                content_type = audio_resp.headers.get("Content-Type", "audio/wav")
                django_response = HttpResponse(audio_resp.content, content_type=content_type)
                django_response["Content-Disposition"] = "attachment; filename=tts_output.wav"
                django_response["Cache-Control"] = "no-cache, no-store, must-revalidate"
                return django_response

            except requests.exceptions.HTTPError as http_err:
                logger.error(f"TTS HTTP error: {http_err}")
                return Response(status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        else:
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class EmbeddingInferenceView(APIView):
    """Text embedding inference: proxies to tt-media-server's OpenAI-compatible /v1/embeddings."""
    def post(self, request, *args, **kwargs):
        data = request.data
        logger.info(f"{self.__class__.__name__} data:={data}")
        serializer = InferenceSerializer(data=data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        deploy_id = data.get("deploy_id")
        text = data.get("input") or data.get("text")
        if not text:
            return Response({"error": "input is required"}, status=status.HTTP_400_BAD_REQUEST)

        deploy = get_deploy_cache()[deploy_id]
        dimensions = data.get("dimensions")

        try:
            result = embed_text(deploy, text, dimensions=dimensions)
        except requests.exceptions.HTTPError as http_err:
            logger.error(f"Embedding HTTP error: {http_err}")
            return Response(status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        except requests.exceptions.RequestException as exc:
            logger.error(f"Could not reach the embedding model: {exc}")
            return Response(
                {"error": f"Could not reach the embedding model: {exc}"},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        return Response(result, status=status.HTTP_200_OK)


class OpenAIAudioSpeechView(APIView):
    """OpenAI-compatible POST /v1/audio/speech for companion apps (e.g.
    AnythingLLM, Open WebUI) using a deployed TTS model.

    Resolves the OpenAI `model` field to a running TTS deployment by name or
    hf_model_id -- the same lookup OpenAIEmbeddingsView uses for embeddings.
    """
    def post(self, request, *args, **kwargs):
        denied = _gateway_auth_error(request)
        if denied is not None:
            return denied

        data = request.data
        model_name = data.get("model")
        text = data.get("input") or data.get("text")
        if not model_name:
            return Response({"error": "model is required"}, status=status.HTTP_400_BAD_REQUEST)
        if not text:
            return Response({"error": "input is required"}, status=status.HTTP_400_BAD_REQUEST)

        deploy = find_deployed_tts_model(model_name)
        if deploy is None:
            return Response(
                {"error": f"No running TTS model named '{model_name}'."},
                status=status.HTTP_404_NOT_FOUND,
            )

        internal_url = "http://" + deploy["internal_url"]
        try:
            model_impl = deploy.get("model_impl")
            inference_engine = getattr(model_impl, "inference_engine", None)

            if inference_engine == "media":
                headers = {"Authorization": f"Bearer {get_tts_api_key() or ''}"}
                payload = {"model": model_name, "text": text, "voice": data.get("voice", "default")}
            else:
                headers = auth_headers(deploy)
                payload = {"model": model_name, "input": text, "voice": data.get("voice", "default")}

            audio_resp = requests.post(internal_url, json=payload, headers=headers, timeout=120)

            # If 404 on /enqueue for TTS media model, retry with /v1/audio/speech
            if audio_resp.status_code == 404 and inference_engine == "media" and "/enqueue" in internal_url:
                logger.info(f"OpenAI audio/speech 404 on {internal_url}, retrying with /v1/audio/speech")
                fallback_url = internal_url.replace("/enqueue", "/v1/audio/speech")
                audio_resp = requests.post(fallback_url, json=payload, headers=headers, timeout=120)

            audio_resp.raise_for_status()

            content_type = audio_resp.headers.get("Content-Type", "audio/wav")
            django_response = HttpResponse(audio_resp.content, content_type=content_type)
            django_response["Cache-Control"] = "no-cache, no-store, must-revalidate"
            return django_response

        except requests.exceptions.HTTPError as http_err:
            logger.error(f"OpenAI audio/speech HTTP error: {http_err}")
            return Response(status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        except requests.exceptions.RequestException as exc:
            logger.error(f"OpenAI audio/speech error: {exc}")
            return Response(
                {"error": {"message": f"Could not reach the TTS model: {exc}"}},
                status=status.HTTP_502_BAD_GATEWAY,
            )


class OpenAIAudioTranscriptionsView(APIView):
    """OpenAI-compatible POST /v1/audio/transcriptions for companion apps (e.g.
    AnythingLLM, Open WebUI) using a deployed speech-recognition model.

    Resolves the OpenAI `model` field to a running speech deployment and
    proxies to it via post_audio_for_transcription, same lookup pattern
    OpenAIEmbeddingsView uses but for audio.
    """
    def post(self, request, *args, **kwargs):
        denied = _gateway_auth_error(request)
        if denied is not None:
            return denied

        _ensure_multipart_content_length(request)
        data = request.data
        model_name = data.get("model")
        audio_file = data.get("file")
        if not model_name:
            return Response({"error": "model is required"}, status=status.HTTP_400_BAD_REQUEST)
        if not audio_file:
            return Response({"error": "file is required"}, status=status.HTTP_400_BAD_REQUEST)

        deploy = find_deployed_speech_model(model_name)
        if deploy is None:
            return Response(
                {"error": f"No running speech-recognition model named '{model_name}'."},
                status=status.HTTP_404_NOT_FOUND,
            )

        internal_url = "http://" + deploy["internal_url"]
        model_impl = deploy.get("model_impl")
        inference_engine = getattr(model_impl, "inference_engine", None)
        if inference_engine == "media":
            headers = {"Authorization": f"Bearer {get_tts_api_key() or ''}"}
        else:
            headers = auth_headers(deploy)

        file = {"file": (audio_file.name, audio_file, audio_file.content_type)}
        return post_audio_for_transcription(
            internal_url, file, headers, speech_recognition_options(data), self.__class__.__name__
        )


def _bare_metal_log_path(container_id):
    """The deploy log a v6 bundle's host server writes to; None for a container."""
    from docker_control.models import ModelDeployment
    from docker_control.tt_model_client import bare_metal_servers

    deployment = ModelDeployment.objects.filter(container_id=container_id).first()
    if not (deployment and deployment.community_model_id and deployment.workflow_log_path
            and os.path.isfile(deployment.workflow_log_path)):
        return None
    try:
        servers = bare_metal_servers()
    except requests.RequestException:
        return None
    if not any(server["id"] == container_id for server in servers):
        return None
    return deployment.workflow_log_path


def _log_line_type(line):
    """docker-control-service's classification of a container log line."""
    upper = line.upper()
    for kind, words in (("error", ("ERROR", "EXCEPTION", "FAILED", "FATAL")),
                        ("warning", ("WARNING", "WARN")),
                        ("event", ("INFO", "STARTED", "LISTENING", "READY"))):
        if any(word in upper for word in words):
            return kind
    return "log"


async def _follow_log(container_id, path, tail=100):
    """The docker log stream's SSE events for a host server's log, until it exits."""
    from model_control.log_classifier import _is_noise_line

    yield "retry: 1000\n\n"
    partial, polls = "", 0
    with open(path, errors="replace") as handle:
        lines = list(deque(handle, maxlen=tail))
        while True:
            for line in lines:
                if not line.endswith("\n"):
                    partial += line
                    continue
                line, partial = (partial + line).rstrip("\r\n"), ""
                if line and not _is_noise_line(line):
                    event = {
                        "type": _log_line_type(line),
                        "message": line,
                        "timestamp": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "raw": True,
                    }
                    yield f"data: {json.dumps(event)}\n\n"
            await asyncio.sleep(0.5)
            lines, polls = handle.readlines(), polls + 1
            if not lines and polls % 10 == 0 and not await asyncio.to_thread(
                _bare_metal_log_path, container_id
            ):
                return


class ContainerLogsView(View):
    # Define event detection configuration before the get method
    SIMPLE_EVENT_KEYWORDS = [
        '[ERROR]', '[FATAL]', '[CRITICAL]',
        '[WARN]', '[WARNING]',
        'RESPONSE_Q OUT OF SYNC',
        'ABORTED', 'CORE DUMPED',
        'TERMINATED', 'EXCEPTION',
        'DESTINATION UNREACHABLE',
        'CLUSTER GENERATION FAILED',
        'APPLICATION STARTUP COMPLETE',
        'UVICORN RUNNING ON',
        'STARTED SERVER PROCESS',
        'WAITING FOR APPLICATION STARTUP',
        'WH_ARCH_YAML:',
        'PLATFORM LINUX',
        'PYTEST-',
        'ROOTDIR:',
        'PLUGINS:'
    ]
    
    @staticmethod
    def _is_complex_event(line_upper):
        """
        Check for event patterns that require multiple keyword combinations.
        
        Args:
            line_upper: Uppercase version of the log line
            
        Returns:
            bool: True if line matches a complex event pattern
        """
        if 'DEVICE |' in line_upper and 'OPENING USER MODE DEVICE DRIVER' in line_upper:
            return True

        if 'SILICONDRIVER' in line_upper and ('OPENED PCI DEVICE' in line_upper or 'DETECTED PCI' in line_upper):
            return True
        
        if 'SOFTWARE VERSION' in line_upper and 'ETHERNET FW VERSION' in line_upper:
            return True
        
        if 'COLLECTED' in line_upper and 'ITEM' in line_upper:
            return True
        
        return False
    
    @classmethod
    def _determine_message_type(cls, line):
        """
        Determine if a log line should be classified as an event or regular log.
        
        Args:
            line: The log line to classify
            
        Returns:
            str: Either "event" or "log"
        """
        line_upper = line.upper()
        
        # Check simple keyword patterns
        if any(keyword in line_upper for keyword in cls.SIMPLE_EVENT_KEYWORDS):
            return "event"
        
        # Check complex multi-keyword patterns
        if cls._is_complex_event(line_upper):
            return "event"
        
        return "log"
    
    async def get(self, request, container_id, *args, **kwargs):
        """Stream logs from a Docker container using Server-Sent Events via docker-control-service"""
        logger.info(f"ContainerLogsView received request for container_id: {container_id}")

        log_path = await asyncio.to_thread(_bare_metal_log_path, container_id)
        if log_path:
            response = StreamingHttpResponse(
                _follow_log(container_id, log_path),
                content_type="text/event-stream",
            )
            response["Cache-Control"] = "no-cache, no-transform"
            response["X-Accel-Buffering"] = "no"
            return response

        try:
            logger.info("Getting docker-control-service client")
            from docker_control.docker_control_client import get_docker_client
            client = get_docker_client()

            logger.info(f"Setting up log stream for container: {container_id}")

            async def generate_container_data():
                queue: asyncio.Queue = asyncio.Queue()
                loop = asyncio.get_running_loop()

                def sync_stream():
                    try:
                        for log_line in client.get_logs_stream(container_id, follow=True, tail=100):
                            loop.call_soon_threadsafe(queue.put_nowait, log_line)

                    except requests.exceptions.ConnectionError as e:
                        logger.error(f"docker-control-service unreachable: {str(e)}")
                        error_data = {
                            "type": "service_unavailable",
                            "message": "Cannot reach the docker-control-service. Make sure the Docker Control container is healthy and retry.",
                            "timestamp": datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                        }
                        loop.call_soon_threadsafe(
                            queue.put_nowait,
                            f"data: {json.dumps(error_data)}\n\n".encode('utf-8')
                        )

                    except Exception as e:
                        logger.error(f"Error in data stream: {str(e)}")
                        error_data = {
                            "type": "error",
                            "message": f"Error streaming data: {str(e)}",
                            "timestamp": datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                        }
                        loop.call_soon_threadsafe(
                            queue.put_nowait,
                            f"data: {json.dumps(error_data)}\n\n".encode('utf-8')
                        )

                    finally:
                        loop.call_soon_threadsafe(queue.put_nowait, None)

                thread = threading.Thread(target=sync_stream, daemon=True)
                thread.start()

                while True:
                    chunk = await queue.get()
                    if chunk is None:
                        break
                    yield chunk

            response = StreamingHttpResponse(
                generate_container_data(),
                content_type='text/event-stream'
            )

            # Set required headers for SSE
            response['Cache-Control'] = 'no-cache, no-transform'
            response['X-Accel-Buffering'] = 'no'

            return response

        except Exception as e:
            logger.error(f"Error streaming container data: {str(e)}")

            async def error_stream():
                error_data = {
                    "type": "service_unavailable",
                    "message": f"Failed to initialize log stream: {str(e)}",
                    "timestamp": datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                }
                yield f"data: {json.dumps(error_data)}\n\n".encode('utf-8')

            response = StreamingHttpResponse(error_stream(), content_type='text/event-stream')
            response['Cache-Control'] = 'no-cache, no-transform'
            response['X-Accel-Buffering'] = 'no'
            return response


class ModelAPIInfoView(APIView):
    """Get API endpoint information for deployed models"""
    def get(self, request, *args, **kwargs):
        """Return API endpoint details for all deployed models"""
        try:
            deployed_data = get_deploy_cache()
            api_info = {}
            
            for deploy_id, deploy_info in deployed_data.items():
                # Get the base URL from the request
                base_url = request.build_absolute_uri('/').rstrip('/')
                
                # Extract model information
                model_impl = deploy_info.get("model_impl", {})
                model_name = getattr(model_impl, "model_name", "Unknown") if model_impl else "Unknown"
                model_type_obj = getattr(model_impl, "model_type", None) if model_impl else None
                model_type = getattr(model_type_obj, "value", "ChatModel") if model_type_obj else "ChatModel"
                
                # Get internal URL and port bindings for external URL construction
                internal_url = deploy_info.get("internal_url", "")
                health_url = deploy_info.get("health_url", "")
                port_bindings = deploy_info.get("port_bindings", {})
                
                # Construct external URLs using port bindings
                chat_completions_url = ""
                completions_url = ""
                health_endpoint_url = ""
                
                if internal_url and port_bindings:
                    # Extract the service port from internal_url (e.g., "container_name:7000/v1/chat/completions" -> "7000")
                    service_port = None
                    if ":" in internal_url:
                        service_port = internal_url.split(":")[1].split("/")[0]
                    
                    # Find the external port mapping for this service port
                    external_host = "localhost"  # Default to localhost for external access
                    external_port = None
                    
                    # Look for the port binding that matches the service port
                    for container_port, host_bindings in port_bindings.items():
                        if container_port and host_bindings:
                            # container_port format: "7000/tcp"
                            container_port_num = container_port.split("/")[0]
                            if container_port_num == service_port:
                                # host_bindings format: [{"HostIp": "0.0.0.0", "HostPort": "8013"}]
                                if host_bindings and len(host_bindings) > 0:
                                    external_port = host_bindings[0].get("HostPort")
                                    host_ip = host_bindings[0].get("HostIp", "0.0.0.0")
                                    # Use localhost for external access instead of 0.0.0.0
                                    if host_ip == "0.0.0.0":
                                        external_host = "localhost"
                                    else:
                                        external_host = host_ip
                                break
                    
                    # Construct external URLs if we found the port mapping
                    if external_port:
                        base_external_url = f"http://{external_host}:{external_port}"
                        chat_completions_url = f"{base_external_url}/v1/chat/completions"
                        completions_url = f"{base_external_url}/v1/completions"
                        health_endpoint_url = f"{base_external_url}/health"
                    else:
                        # Fallback to internal URL if no port mapping found
                        logger.warning(f"No port mapping found for service port {service_port} in {deploy_id}")
                        if internal_url:
                            # Extract hostname:port from internal_url
                            if "/v1/chat/completions" in internal_url:
                                base_internal_url = internal_url.replace("/v1/chat/completions", "")
                            elif "/v1/completions" in internal_url:
                                base_internal_url = internal_url.replace("/v1/completions", "")
                            else:
                                base_internal_url = internal_url
                            
                            chat_completions_url = f"http://{base_internal_url}/v1/chat/completions"
                            completions_url = f"http://{base_internal_url}/v1/completions"
                            health_endpoint_url = f"http://{health_url}" if health_url else f"http://{base_internal_url}/health"
                
                # Generate JWT token for this model
                team_id = os.getenv("TEAM_ID", "tenstorrent")
                token_id = os.getenv("TOKEN_ID", "debug-test")
                json_payload = {"team_id": team_id, "token_id": token_id}
                jwt_secret = backend_config.jwt_secret
                encoded_jwt = jwt.encode(json_payload, jwt_secret, algorithm="HS256")
                
                # Create example payload based on model type
                example_payload = self._get_example_payload(model_type, deploy_info)
                
                # Create curl examples for both chat completions and completions APIs
                chat_curl_example = self._get_chat_curl_example(chat_completions_url, encoded_jwt, deploy_info)
                completions_curl_example = self._get_completions_curl_example(completions_url, encoded_jwt, deploy_info)

                # For non-LLM models the container does not serve /v1/chat/completions,
                # so expose the matching TT-Studio backend proxy route instead. The route
                # is relative (the frontend prepends its own origin) because behind the
                # proxy the backend cannot resolve a host-reachable absolute URL.
                proxy_path = self._get_endpoint_path(model_type)
                inference_route = f"/models-api{proxy_path}" if proxy_path else None

                api_info[deploy_id] = {
                    "model_name": model_name,
                    "model_type": model_type,
                    "hf_model_id": getattr(model_impl, "hf_model_id", None) if model_impl else None,
                    "jwt_secret": jwt_secret,
                    "jwt_token": encoded_jwt,
                    "example_payload": example_payload,
                    "chat_curl_example": chat_curl_example,
                    "completions_curl_example": completions_curl_example,
                    "internal_url": internal_url,
                    "health_url": health_url,
                    "endpoints": {
                        "chat_completions": chat_completions_url,
                        "completions": completions_url,
                        "health": health_endpoint_url,
                        "tt_studio_backend": f"{base_url}/models-api/inference/"
                    },
                    "inference_route": inference_route,
                    "deploy_info": {
                        "model_impl": {
                            "model_name": getattr(model_impl, "model_name", None) if model_impl else None,
                            "hf_model_id": getattr(model_impl, "hf_model_id", None) if model_impl else None,
                            "model_type": model_type,  # Use the string value instead of the enum object
                        } if model_impl else {},
                        "internal_url": internal_url,
                        "health_url": health_url
                    }
                }
            
            return Response(api_info, status=status.HTTP_200_OK)
            
        except Exception as e:
            logger.error(f"Error getting API info: {str(e)}")
            return Response(
                {"error": "Failed to get API information", "details": str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )
    
    def _get_endpoint_path(self, model_type):
        """Get the backend proxy route for a non-LLM model type.

        Keys are ModelTypes enum values. Returns None for chat-like models
        (chat/vlm/mock), which keep the direct-container chat/completions flow.
        """
        endpoint_map = {
            "image_generation": "/image-generation/",
            "object_detection": "/object-detection/",
            "speech_recognition": "/speech-recognition/",
            "tts": "/tts/",
            "embedding": "/embedding/",
        }
        return endpoint_map.get(model_type)

    def _get_example_payload(self, model_type, deploy_info):
        """Get example payload based on model type"""
        # Get the actual deploy_id for this specific model
        deploy_id = None
        current_model_impl = deploy_info.get("model_impl", {})
        current_model_name = getattr(current_model_impl, "model_name", None) if current_model_impl else None
        
        for did, dinfo in get_deploy_cache().items():
            dinfo_model_impl = dinfo.get("model_impl", {})
            dinfo_model_name = getattr(dinfo_model_impl, "model_name", None) if dinfo_model_impl else None
            if dinfo_model_name == current_model_name:
                deploy_id = did
                break
        
        # Get the HF model ID for the model
        hf_model_id = getattr(current_model_impl, "hf_model_id", "meta-llama/Llama-3.2-1B-Instruct") if current_model_impl else "meta-llama/Llama-3.2-1B-Instruct"
        
        if model_type == "ChatModel":
            # Return OpenAI-compatible format for direct model testing
            return {
                "model": hf_model_id,
                "messages": [
                    {
                        "role": "user",
                        "content": "What is Tenstorrent?"
                    }
                ],
                "temperature": 0.7,
                "max_tokens": 100,
                "stream": False
            }
        elif model_type == "ImageGeneration":
            return {
                "deploy_id": deploy_id or "your_deploy_id",
                "prompt": "A beautiful sunset over mountains"
            }
        elif model_type == "ObjectDetectionModel":
            return {
                "deploy_id": deploy_id or "your_deploy_id",
                "image": "base64_encoded_image_or_file_upload"
            }
        elif model_type == "SpeechRecognitionModel":
            return {
                "deploy_id": deploy_id or "your_deploy_id",
                "file": "audio_file_upload"
            }
        
        # Fallback for unknown model types
        return {
            "deploy_id": deploy_id or "your_deploy_id",
            "prompt": "What is Tenstorrent?",
            "temperature": 1.0,
            "top_k": 20,
            "top_p": 0.9,
            "max_tokens": 128,
            "stream": True,
            "stop": ["<|eot_id|>"]
        }
    
    def _get_chat_curl_example(self, chat_url, jwt_token, deploy_info):
        """Generate curl example for chat completions API"""
        if not chat_url:
            return "# Chat completions endpoint not available"
        
        model_impl = deploy_info.get("model_impl", {})
        hf_model_id = getattr(model_impl, "hf_model_id", "your-model-name") if model_impl else "your-model-name"
        
        return f"""curl -X POST "{chat_url}" \\
  -H "Content-Type: application/json" \\
  -H "Authorization: Bearer {jwt_token}" \\
  -d '{{
    "model": "{hf_model_id}",
    "messages": [
      {{
        "role": "user",
        "content": "What is Tenstorrent?"
      }}
    ],
    "temperature": 0.7,
    "max_tokens": 100,
    "stream": false
  }}'"""
    
    def _get_completions_curl_example(self, completions_url, jwt_token, deploy_info):
        """Generate curl example for completions API"""
        if not completions_url:
            return "# Completions endpoint not available"
        
        model_impl = deploy_info.get("model_impl", {})
        hf_model_id = getattr(model_impl, "hf_model_id", "your-model-name") if model_impl else "your-model-name"
        
        return f"""curl -X POST "{completions_url}" \\
  -H "Content-Type: application/json" \\
  -H "Authorization: Bearer {jwt_token}" \\
  -d '{{
    "model": "{hf_model_id}",
    "prompt": "What is Tenstorrent?",
    "temperature": 0.9,
    "top_k": 20,
    "top_p": 0.9,
    "max_tokens": 128,
    "stream": false,
    "stop": ["<|eot_id|>"]
  }}'"""
    
    def _get_curl_example(self, api_url, jwt_token, payload, model_type):
        """Generate curl example for the API endpoint (legacy method)"""
        if model_type == "ObjectDetectionModel":
            return f"""curl -X POST "{api_url}" \\
  -H "Authorization: Bearer {jwt_token}" \\
  -H "Content-Type: multipart/form-data" \\
  -F "deploy_id=your_deploy_id" \\
  -F "image=@your_image.jpg"
"""
        elif model_type == "SpeechRecognitionModel":
            return f"""curl -X POST "{api_url}" \\
  -H "Authorization: Bearer {jwt_token}" \\
  -H "Content-Type: multipart/form-data" \\
  -F "deploy_id=your_deploy_id" \\
  -F "file=@your_audio.wav"
"""
        else:
            # For JSON payloads (Chat models)
            json_payload = json.dumps(payload, indent=2)
            return f"""curl -X POST "{api_url}" \\
  -H "Authorization: Bearer {jwt_token}" \\
  -H "Content-Type: application/json" \\
  -d '{json_payload}'
"""


# Coding-agent gateway support (LiteLLM). Eligibility (the model allowlist + rule)
# is the SSOT in shared_config.coding_agent_config.
from shared_config.coding_agent_config import (  # noqa: E402
    CODING_AGENT_MODEL_TYPES,
    is_coding_agent_eligible,
    get_gateway_model_names,
    resolve_thinking_variant,
)

LITELLM_UPSTREAM_KEY = os.environ.get("LITELLM_UPSTREAM_KEY", "")
LITELLM_MASTER_KEY = os.environ.get("LITELLM_MASTER_KEY", "")
LITELLM_PORT = int(os.environ.get("LITELLM_PORT", "4000"))
LITELLM_INTERNAL_URL = os.environ.get("LITELLM_INTERNAL_URL", "http://tt-studio-litellm:4000")

# Round-robin cursor per model_name for multi-chip / duplicate deployments
_rr_lock = threading.Lock()
_rr_counters: dict[str, int] = {}


def _running_coding_agent_deploys(
    require_tool_calling: bool = True, require_vetted: bool = True
) -> list[tuple[str, dict]]:
    """Return [(deploy_id, entry), ...] for running, coding-agent-eligible deployments.

    Eligibility is decided by is_coding_agent_eligible (shared_config SSOT). By
    default only tool-calling-capable deployments are returned, since coding/
    workflow agents send tool_choice:"auto" and a container launched without vLLM
    tool-calling support would silently fail. Pass require_tool_calling=False to
    also get eligible-but-incapable deploys (e.g. to explain why they're unusable).

    require_vetted=False widens it once more, to any running chat/VLM deployment.
    The allowlist answers "have we verified this against coding agents", which is
    not the same question as "is a chat model deployed" — a caller that reports
    deployment state to the user has to ask the second one or it ends up claiming
    nothing is deployed while a model is serving.

    Resilient to deploy-cache failures (e.g. docker-control-service down): logs
    and returns an empty list so callers degrade gracefully instead of 500ing.
    """
    out = []
    try:
        cache = get_deploy_cache()
    except Exception as e:
        logger.warning(f"coding-agents: deploy cache unavailable: {e}")
        return out
    for deploy_id, entry in cache.items():
        impl = entry.get("model_impl")
        if not entry.get("internal_url"):
            continue
        if require_vetted:
            if not is_coding_agent_eligible(impl):
                continue
        elif getattr(impl, "model_type", None) not in CODING_AGENT_MODEL_TYPES:
            continue
        if require_tool_calling and not entry.get("tool_calling_enabled"):
            continue
        out.append((deploy_id, entry))
    return out


def _resolve_deploy_by_model_name(model_name: str):
    """Find a running CHAT/VLM deployment whose friendly model_name matches.

    Matches the catalog `model_impl.model_name` (what the UI shows and the user
    types), falling back to `cached_model_name`/`hf_model_id`. Round-robins
    across duplicates (e.g. the same model deployed on multiple chips).
    """
    matches = [
        entry
        for _, entry in _running_coding_agent_deploys()
        if model_name
        in (
            getattr(entry.get("model_impl"), "model_name", None),
            entry.get("cached_model_name"),
            getattr(entry.get("model_impl"), "hf_model_id", None),
        )
    ]
    if not matches:
        return None
    if len(matches) == 1:
        return matches[0]
    with _rr_lock:
        idx = _rr_counters.get(model_name, 0)
        _rr_counters[model_name] = (idx + 1) % len(matches)
    return matches[idx % len(matches)]


def _gateway_auth_error(request) -> Optional[JsonResponse]:
    """Authorize a request to the OpenAI-compatible endpoint.

    Accepts the LiteLLM -> backend shared secret or a per-app API key (see
    model_control.app_keys for the policy). Returns None when authorized,
    otherwise the OpenAI-shaped 401/403/429 response to send back.
    """
    denied = app_keys.authorize(
        app_keys.presented_key(request.headers),
        LITELLM_UPSTREAM_KEY,
        app_keys.get_store(),
    )
    if denied is None:
        return None
    response = JsonResponse(denied.body(), status=denied.status)
    if denied.retry_after is not None:
        response["Retry-After"] = str(denied.retry_after)
    return response


@method_decorator(csrf_exempt, name="dispatch")
class OpenAIChatCompletionsView(View):
    """OpenAI-compatible /v1/chat/completions upstream for the LiteLLM gateway.

    Resolves the OpenAI `model` field (a friendly catalog name) to a running
    deployment and proxies to its vLLM container, reusing the same streaming
    machinery as the in-app chat (`stream_response_from_external_api`).
    """

    async def post(self, request, *args, **kwargs):
        # Off the event loop: admitting a key may flush usage to disk.
        denied = await asyncio.to_thread(_gateway_auth_error, request)
        if denied is not None:
            return denied

        try:
            data = json.loads(request.body)
        except json.JSONDecodeError:
            return JsonResponse({"error": {"message": "Invalid JSON"}}, status=400)

        # Reasoning models are exposed as both "<name>" and "<name>-thinking";
        # both resolve to the same deployment but flip vLLM's enable_thinking flag.
        requested_model = data.get("model")
        deploy, enable_thinking = await asyncio.to_thread(
            resolve_thinking_variant, requested_model, _resolve_deploy_by_model_name
        )
        if deploy is None:
            return JsonResponse(
                {"error": {"message": f"No running model named '{requested_model}'.",
                           "type": "model_not_found"}},
                status=404,
            )
        if enable_thinking is not None:
            ctk_raw = data.get("chat_template_kwargs")
            ctk = ctk_raw if isinstance(ctk_raw, dict) else {}
            ctk["enable_thinking"] = enable_thinking
            data["chat_template_kwargs"] = ctk

        internal_url = "http://" + deploy["internal_url"]
        auth_token = token_for(deploy.get("jwt_secret"))
        impl = deploy.get("model_impl")
        fallback_model = getattr(impl, "hf_model_id", None) or getattr(impl, "model_name", None)
        data["model"] = deploy.get("cached_model_name") or fallback_model

        # Clamp max_tokens to 75% of the context window (same policy as InferenceView).
        raw_limit = deploy.get("max_model_len") or get_max_tokens_limit(
            deploy["model_impl"].param_count
        )
        max_tokens_limit = max(1, raw_limit * 3 // 4)
        if data.get("max_tokens"):
            data["max_tokens"] = min(int(data["max_tokens"]), max_tokens_limit)

        # Base/completion models: convert messages -> prompt and route accordingly.
        service_route = deploy["model_impl"].service_route
        if service_route == "/v1/completions":
            messages = data.pop("messages", [])
            data["prompt"] = messages_to_prompt(messages)
            data.pop("stream_options", None)

        stream = bool(data.get("stream", False))

        if stream:
            async def generate():
                try:
                    # Clean OpenAI SSE passthrough (no injected stream_options /
                    # stats trailer) so the gateway emits spec-compliant chunks.
                    async for chunk in stream_openai_passthrough(internal_url, data, auth_token=auth_token):
                        yield chunk
                except Exception as e:
                    logger.error(f"OpenAIChatCompletionsView stream error: {e}")
                    yield f"data: {json.dumps({'error': str(e)})}\n\n"

            response = StreamingHttpResponse(generate(), content_type="text/event-stream")
            response["Cache-Control"] = "no-cache"
            response["X-Accel-Buffering"] = "no"
            return response

        # Non-streaming: proxy the JSON response from vLLM verbatim via the shared
        # pooled client (avoids a fresh connection pool per request).
        headers = {"Authorization": f"Bearer {auth_token}"}
        try:
            upstream = await _vllm_client.post(internal_url, json=data, headers=headers)
            return JsonResponse(upstream.json(), status=upstream.status_code, safe=False)
        except Exception as e:
            logger.error(f"OpenAIChatCompletionsView non-stream error: {e}")
            return JsonResponse({"error": {"message": str(e)}}, status=502)


class OpenAIModelsView(APIView):
    """OpenAI-compatible /v1/models listing of deployed chat models.

    Powers LiteLLM `check_provider_endpoint` discovery (and therefore Claude
    Code's `/model` picker via CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY).
    """

    def get(self, request, *args, **kwargs):
        denied = _gateway_auth_error(request)
        if denied is not None:
            return denied
        seen = set()
        data = []
        for _, entry in _running_coding_agent_deploys():
            impl = entry.get("model_impl")
            if not getattr(impl, "model_name", None):
                continue
            for exposed in get_gateway_model_names(impl):
                if exposed in seen:
                    continue
                seen.add(exposed)
                data.append({"id": exposed, "object": "model", "owned_by": "tt-studio"})
        return Response({"object": "list", "data": data}, status=status.HTTP_200_OK)


class OpenAIEmbeddingsView(APIView):
    """OpenAI-compatible POST /v1/embeddings for companion apps (e.g. AnythingLLM,
    Open WebUI).

    Resolves the OpenAI `model` field to a running embedding deployment and
    proxies to it via embed_text, same lookup EmbeddingInferenceView uses but
    by model name instead of deploy_id -- the shape a generic OpenAI-compatible
    client expects. The OpenAI API lets `input` be a batch (a list of strings),
    which RAG apps use when embedding a document's chunks in one call, but the
    TT inference server's /v1/embeddings takes one string per request -- so a
    batch is fanned out into one call per item and stitched back together.
    """

    def post(self, request, *args, **kwargs):
        denied = _gateway_auth_error(request)
        if denied is not None:
            return denied

        data = request.data
        model_name = data.get("model")
        raw_input = data.get("input")
        if not model_name or not raw_input:
            return Response(
                {"error": {"message": "model and input are required",
                           "type": "invalid_request_error"}},
                status=status.HTTP_400_BAD_REQUEST,
            )

        inputs = raw_input if isinstance(raw_input, list) else [raw_input]
        if not inputs or not all(isinstance(item, str) for item in inputs):
            return Response(
                {"error": {"message": "input must be a string or a list of strings",
                           "type": "invalid_request_error"}},
                status=status.HTTP_400_BAD_REQUEST,
            )

        deploy = find_deployed_embedding_model(model_name)
        if deploy is None:
            return Response(
                {"error": {"message": f"No running embedding model named '{model_name}'.",
                           "type": "model_not_found"}},
                status=status.HTTP_404_NOT_FOUND,
            )

        try:
            embeddings = [
                embed_text(deploy, item, dimensions=data.get("dimensions"))["data"][0]["embedding"]
                for item in inputs
            ]
        except requests.exceptions.RequestException as exc:
            logger.error(f"OpenAIEmbeddingsView error: {exc}")
            return Response(
                {"error": {"message": f"Could not reach the embedding model: {exc}"}},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        return Response(
            {
                "object": "list",
                "data": [
                    {"object": "embedding", "index": i, "embedding": embedding}
                    for i, embedding in enumerate(embeddings)
                ],
                "model": model_name,
            },
            status=status.HTTP_200_OK,
        )


# Each image is seconds to minutes of accelerator time, so a batch is kept small.
MAX_IMAGES_PER_REQUEST = 4


class OpenAIImagesGenerationsView(APIView):
    """OpenAI-compatible POST /v1/images/generations for companion apps (Open WebUI).

    Resolves the OpenAI `model` field to a running image deployment and generates
    through the same dialect handling as the image page. `size` is ignored: a
    diffusion server is warmed and traced for one resolution, and FLUX.2 rejects
    any other, so honouring a client's default size would fail every request.
    Images are always returned as `b64_json`; there is nowhere to host a `url`.
    """

    def post(self, request, *args, **kwargs):
        denied = _gateway_auth_error(request)
        if denied is not None:
            return denied

        data = request.data
        model_name = data.get("model")
        prompt = data.get("prompt")
        if not model_name or not prompt:
            return Response(
                {"error": {"message": "model and prompt are required",
                           "type": "invalid_request_error"}},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            count = int(data.get("n") or 1)
        except (TypeError, ValueError):
            count = 0
        if not 1 <= count <= MAX_IMAGES_PER_REQUEST:
            message = f"n must be between 1 and {MAX_IMAGES_PER_REQUEST}"
            return Response(
                {"error": {"message": message, "type": "invalid_request_error"}},
                status=status.HTTP_400_BAD_REQUEST,
            )

        deploy = find_deployed_image_model(model_name)
        if deploy is None:
            return Response(
                {"error": {"message": f"No running image model named '{model_name}'.",
                           "type": "model_not_found"}},
                status=status.HTTP_404_NOT_FOUND,
            )

        images = []
        try:
            for _ in range(count):
                image, _content_type = generate_image(deploy, prompt)
                images.append({"b64_json": base64.b64encode(image).decode()})
        except ImageGenerationError as e:
            return Response(
                {"error": {"message": e.message or "Image generation failed."}},
                status=e.status_code,
            )
        except requests.exceptions.RequestException as e:
            logger.error(f"OpenAIImagesGenerationsView error: {e}")
            return Response(
                {"error": {"message": f"Could not reach the image model: {e}"}},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        return Response({"created": int(time.time()), "data": images},
                        status=status.HTTP_200_OK)


class CodingAgentsView(APIView):
    """Info for the frontend 'Coding Agents' page: gateway health, key, models.

    Returns host-relative info only; the frontend builds absolute URLs from
    window.location.hostname so remote / port-forwarded access works.
    """

    def get(self, request, *args, **kwargs):
        from docker_control.tt_inference_client import tool_calling_launch_flags

        health = "disabled"
        if LITELLM_MASTER_KEY:
            try:
                resp = requests.get(f"{LITELLM_INTERNAL_URL}/health/liveliness", timeout=2)
                health = "healthy" if resp.status_code == 200 else "unreachable"
            except requests.RequestException:
                health = "unreachable"

        # Every deployed chat model, split into usable (vetted and tool-calling
        # capable) and unavailable, so the UI can explain the latter instead of
        # either advertising models that would silently fail or -- worse --
        # reporting nothing deployed while one is serving.
        models = []
        unavailable = []
        seen = set()
        for _, entry in _running_coding_agent_deploys(
            require_tool_calling=False, require_vetted=False
        ):
            impl = entry.get("model_impl")
            name = getattr(impl, "model_name", None)
            if not name:
                continue
            mtype = getattr(getattr(impl, "model_type", None), "value", "chat")
            capable = bool(entry.get("tool_calling_enabled")) and is_coding_agent_eligible(impl)
            # Context window + max_tokens ceiling, same policy the gateway and InferenceView enforce
            context_window = entry.get("max_model_len") or get_max_tokens_limit(
                getattr(impl, "param_count", None)
            )
            max_tokens = max(1, context_window * 3 // 4)
            for exposed in get_gateway_model_names(impl):
                if exposed in seen:
                    continue
                seen.add(exposed)
                if capable:
                    models.append({
                        "name": exposed,
                        "type": mtype,
                        "context_window": context_window,
                        "max_tokens": max_tokens,
                    })
                elif not entry.get("tool_calling_enabled"):
                    unavailable.append({
                        "name": exposed,
                        "type": mtype,
                        "reason": "tool_calling_disabled",
                        "relaunch_with": tool_calling_launch_flags(
                            name, getattr(impl, "hf_model_id", "") or ""
                        ),
                    })
                else:
                    # Can answer tool calls, just not one we have verified against
                    # coding agents -- so no relaunch flags would help.
                    unavailable.append({
                        "name": exposed,
                        "type": mtype,
                        "reason": "not_verified",
                        "relaunch_with": None,
                    })

        return Response(
            {
                "litellm_enabled": bool(LITELLM_MASTER_KEY),
                "health": health,
                "gateway_port": LITELLM_PORT,
                "openai_base_path": "/v1",
                "master_key": LITELLM_MASTER_KEY,
                "models": models,
                "unavailable": unavailable,
            },
            status=status.HTTP_200_OK,
        )


_APP_KEY_CREATE_FIELDS = {"name", "expires_in_days", "rpm_limit"}
_APP_KEY_UPDATE_FIELDS = {"name", "paused", "rpm_limit"}


def _app_key_bad_request(message: str) -> Response:
    return Response({"error": message}, status=status.HTTP_400_BAD_REQUEST)


def _app_key_body(request, allowed: set) -> tuple[Optional[dict], Optional[Response]]:
    data = request.data
    if not isinstance(data, dict):
        return None, _app_key_bad_request("Request body must be a JSON object")
    unknown = sorted(set(data) - allowed)
    if unknown:
        return None, _app_key_bad_request(f"Unknown field(s): {', '.join(unknown)}")
    return dict(data), None


class AppKeysView(APIView):
    """List (GET) and create (POST) per-app API keys for the OpenAI endpoint.

    Listing never includes secrets; creating returns the new key once.
    """

    parser_classes = [JSONParser]

    def get(self, request, *args, **kwargs):
        store = app_keys.get_store()
        return Response(
            {
                "keys": store.list(),
                "auth_mode": app_keys.auth_mode(LITELLM_UPSTREAM_KEY, store),
                # The LiteLLM gateway is a separate entry point (its own master
                # key); app keys don't govern it. Never return the key itself.
                "litellm_enabled": bool(LITELLM_MASTER_KEY),
                "gateway_port": LITELLM_PORT,
            },
            status=status.HTTP_200_OK,
        )

    def post(self, request, *args, **kwargs):
        data, error = _app_key_body(request, _APP_KEY_CREATE_FIELDS)
        if error is not None:
            return error
        try:
            summary, secret = app_keys.get_store().create(
                data.get("name"),
                expires_in_days=data.get("expires_in_days"),
                rpm_limit=data.get("rpm_limit"),
            )
        except ValueError as exc:
            return _app_key_bad_request(str(exc))
        except OSError as exc:
            logger.error(f"Couldn't save app key: {exc}")
            return Response({"error": "Couldn't save the key"},
                            status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        response = Response({"key": summary, "secret": secret}, status=status.HTTP_201_CREATED)
        response["Cache-Control"] = "no-store"
        return response


class AppKeyDetailView(APIView):
    """Pause/resume, rename or re-limit (PATCH) and revoke (DELETE) one key."""

    parser_classes = [JSONParser]

    def patch(self, request, key_id, *args, **kwargs):
        if not app_keys.KEY_ID_RE.match(key_id):
            return Response({"error": "Not found"}, status=status.HTTP_404_NOT_FOUND)
        data, error = _app_key_body(request, _APP_KEY_UPDATE_FIELDS)
        if error is not None:
            return error
        if not data:
            return _app_key_bad_request("Nothing to change")
        try:
            summary = app_keys.get_store().update(key_id, data)
        except ValueError as exc:
            return _app_key_bad_request(str(exc))
        except OSError as exc:
            logger.error(f"Couldn't save app key change: {exc}")
            return Response({"error": "Couldn't save the change"},
                            status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        if summary is None:
            return Response({"error": "Not found"}, status=status.HTTP_404_NOT_FOUND)
        return Response({"key": summary}, status=status.HTTP_200_OK)

    def delete(self, request, key_id, *args, **kwargs):
        if not app_keys.KEY_ID_RE.match(key_id):
            return Response({"error": "Not found"}, status=status.HTTP_404_NOT_FOUND)
        try:
            removed = app_keys.get_store().revoke(key_id)
        except OSError as exc:
            logger.error(f"Couldn't save app key revocation: {exc}")
            return Response({"error": "Couldn't save the change"},
                            status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        if not removed:
            return Response({"error": "Not found"}, status=status.HTTP_404_NOT_FOUND)
        return Response(status=status.HTTP_204_NO_CONTENT)


# App marketplace. Sits beside the coding-agent gateway views because every app
# here — launched or self-installed — talks to the same model endpoint. Launch
# mechanics live in marketplace_utils; the catalog in shared_config.
from model_control import marketplace_utils as marketplace  # noqa: E402
from shared_config.marketplace_config import (  # noqa: E402
    MARKETPLACE_APPS,
    AppKind,
    get_app,
)


def _launchable_app(app_id: str):
    """The catalog entry for a launchable app, or None if it isn't one."""
    app = get_app(app_id)
    return app if app and app.kind is AppKind.CONTAINER else None


class MarketplaceAppsView(APIView):
    """Catalog of marketplace apps with the current state of each."""

    def get(self, request, *args, **kwargs):
        containers = marketplace.list_containers()
        return Response(
            {
                "gateway_configured": marketplace.gateway_configured(),
                "apps": [
                    marketplace.serialize_app(app, containers)
                    for app in MARKETPLACE_APPS
                ],
            },
            status=status.HTTP_200_OK,
        )


class MarketplaceLaunchView(APIView):
    """Start a launch job for one app. Returns immediately; poll the list endpoint."""

    def post(self, request, app_id, *args, **kwargs):
        app = _launchable_app(app_id)
        if app is None:
            return Response(
                {"error": f"No launchable app named '{app_id}'."},
                status=status.HTTP_404_NOT_FOUND,
            )
        blocked = marketplace.launch_blocked_reason(app)
        if blocked:
            return Response({"error": blocked}, status=status.HTTP_409_CONFLICT)

        job = marketplace.get_job(app.id)
        if marketplace.is_job_active(job):
            return Response({"status": job["state"], "message": job["message"]})

        containers = marketplace.list_containers()
        container = marketplace.find_container(containers, app)
        if marketplace.is_running(container):
            return Response(
                {
                    "status": "running",
                    "host_port": marketplace.published_host_port(
                        container, app.container_port
                    ),
                }
            )

        # Apps that offer an embedding/STT/TTS/image picker (app.embedding_choice,
        # app.stt_choice, app.tts_choice, app.image_choice) may be told which
        # deployed model to wire up instead of the app's own native/cloud one.
        payload = request.data or {}
        embedding_model = payload.get("embedding_model") or None
        stt_model = payload.get("stt_model") or None
        tts_model = payload.get("tts_model") or None
        image_model = payload.get("image_model") or None
        for label, model, finder in (
            ("embedding", embedding_model, find_deployed_embedding_model),
            ("speech-recognition", stt_model, find_deployed_speech_model),
            ("TTS", tts_model, find_deployed_tts_model),
            ("image", image_model, find_deployed_image_model),
        ):
            if model and finder(model) is None:
                return Response(
                    {"error": f"No running {label} model named '{model}'."},
                    status=status.HTTP_409_CONFLICT,
                )

        host_port = marketplace.claim_host_port(app, containers)
        if host_port is None:
            return Response(
                {"error": "No free host port available for apps."},
                status=status.HTTP_409_CONFLICT,
            )

        marketplace.start_launch(
            app,
            host_port,
            embedding_model=embedding_model,
            stt_model=stt_model,
            tts_model=tts_model,
            image_model=image_model,
        )
        return Response(
            {"status": "starting", "host_port": host_port},
            status=status.HTTP_202_ACCEPTED,
        )


class MarketplaceStopView(APIView):
    """Stop and remove an app's container. Its named volume, and so its data, is kept."""

    def post(self, request, app_id, *args, **kwargs):
        app = _launchable_app(app_id)
        if app is None:
            return Response(
                {"error": f"No launchable app named '{app_id}'."},
                status=status.HTTP_404_NOT_FOUND,
            )

        try:
            marketplace.stop_app(app)
        except requests.exceptions.HTTPError as e:
            # Already gone — report the state the caller asked for.
            if e.response is not None and e.response.status_code == 404:
                marketplace.clear_job(app.id)
                return Response({"status": "not_installed"})
            logger.error(f"marketplace: {app.id} failed to stop: {e}")
            return Response(
                {"error": f"Could not stop {app.name}: {e}"},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        except Exception as e:
            logger.error(f"marketplace: {app.id} failed to stop: {e}")
            return Response(
                {"error": f"Could not stop {app.name}: {e}"},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        return Response({"status": "not_installed"})
