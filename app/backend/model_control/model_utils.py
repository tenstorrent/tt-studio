# SPDX-License-Identifier: Apache-2.0
#
# SPDX-FileCopyrightText: © 2024 Tenstorrent AI ULC

import json
import os
import pickle
import threading
import time
import traceback
from typing import Optional

import httpx
import requests
import jwt

from django.core.cache import caches
from django.core.cache.backends.locmem import LocMemCache

from shared_config.backend_config import backend_config
from shared_config.logger_config import get_logger
from shared_config.model_type_config import ModelTypes
from shared_config.user_config import get_tts_api_key
from docker_control.docker_utils import (
    deploy_cache_lock,
    read_locmem_entry,
    update_deploy_cache,
    write_locmem_entry,
)
from model_control.metrics_tracker import InferenceMetricsTracker

logger = get_logger(__name__)
logger.info(f"importing {__name__}")

json_payload = json.loads('{"team_id": "tenstorrent", "token_id":"debug-test"}')
encoded_jwt = jwt.encode(json_payload, backend_config.jwt_secret, algorithm="HS256")
AUTH_TOKEN = os.getenv('CLOUD_CHAT_UI_AUTH_TOKEN', '')


def token_for(jwt_secret: str = None) -> str:
    """Bearer token to authenticate to a model's OpenAI API.

    A registered (externally-launched) container may run with its own JWT_SECRET,
    captured at register time. Sign the token with that secret so the backend
    authenticates to it. Normal deployments share the backend secret, so they get
    the default token (jwt_secret is None).
    """
    if jwt_secret:
        try:
            return jwt.encode(json_payload, jwt_secret, algorithm="HS256")
        except Exception as e:
            logger.warning(f"Could not sign per-model JWT, falling back to default: {e}")
    return encoded_jwt


def auth_headers(deploy: dict = None) -> dict:
    """Authorization header for a deploy-cache entry, signed with the model's own
    JWT_SECRET when it has one (a registered external container), else the backend
    default token (normal deploys share the backend secret)."""
    secret = deploy.get("jwt_secret") if isinstance(deploy, dict) else None
    return {"Authorization": f"Bearer {token_for(secret)}"}


def find_deployed_model_by_type(model_identifier: str, model_type: ModelTypes) -> Optional[dict]:
    """Return the deploy-cache entry for a currently-running model of the given
    type whose hf_model_id or model_name matches `model_identifier`, or None if
    it isn't deployed.

    Deploy/container ids are ephemeral across redeploys, so anything that needs to
    keep working across them (a Chroma collection's stored embedding function, a
    companion app's chosen speech model) has to key on the model's own identity
    instead and re-resolve the live deploy here on every call.
    """
    for deploy in get_deploy_cache().values():
        impl = deploy.get("model_impl")
        if not impl or getattr(impl, "model_type", None) != model_type:
            continue
        if model_identifier in (getattr(impl, "hf_model_id", None), getattr(impl, "model_name", None)):
            return deploy
    return None


def find_deployed_embedding_model(model_identifier: str) -> Optional[dict]:
    """Return the deploy-cache entry for a currently-running EMBEDDING model whose
    hf_model_id or model_name matches `model_identifier`, or None if it isn't deployed.
    """
    return find_deployed_model_by_type(model_identifier, ModelTypes.EMBEDDING)


def find_deployed_speech_model(model_identifier: str) -> Optional[dict]:
    """Return the deploy-cache entry for a currently-running SPEECH_RECOGNITION
    model whose hf_model_id or model_name matches `model_identifier`, or None."""
    return find_deployed_model_by_type(model_identifier, ModelTypes.SPEECH_RECOGNITION)


def find_deployed_tts_model(model_identifier: str) -> Optional[dict]:
    """Return the deploy-cache entry for a currently-running TTS model whose
    hf_model_id or model_name matches `model_identifier`, or None."""
    return find_deployed_model_by_type(model_identifier, ModelTypes.TTS)


def find_deployed_image_model(model_identifier: str) -> Optional[dict]:
    """Return the deploy-cache entry for a currently-running IMAGE_GENERATION
    model whose hf_model_id or model_name matches `model_identifier`, or None."""
    return find_deployed_model_by_type(model_identifier, ModelTypes.IMAGE_GENERATION)


def embed_text(deploy: dict, text: str, dimensions: int = None) -> dict:
    """POST one text to a deployed embedding model's /v1/embeddings route and
    return the raw OpenAI-shaped response ({"data": [{"embedding": [...]}], ...}).
    Shared by EmbeddingInferenceView and the Chroma-backed embedding function
    (vector_db_control.tt_embedding_function) so both build the identical
    request/auth -- see EmbeddingInferenceView for why hf_model_id (not
    model_name) is required in the payload, and why media/forge use a static key.
    Raises requests.exceptions.RequestException on failure; caller decides how to
    surface it.
    """
    internal_url = "http://" + deploy["internal_url"]
    model_impl = deploy.get("model_impl")
    hf_model_id = getattr(model_impl, "hf_model_id", None) if model_impl else None
    model_name = hf_model_id or (getattr(model_impl, "model_name", None) if model_impl else None)
    inference_engine = getattr(model_impl, "inference_engine", None)

    if inference_engine in ("media", "forge"):
        headers = {"Authorization": f"Bearer {get_tts_api_key() or ''}"}
    else:
        headers = auth_headers(deploy)

    payload = {"model": model_name, "input": text}
    if dimensions:
        payload["dimensions"] = dimensions

    resp = requests.post(internal_url, json=payload, headers=headers, timeout=60)
    resp.raise_for_status()
    return resp.json()

# Shared async HTTP clients with connection pooling (one pool per target)
_vllm_client = httpx.AsyncClient(
    timeout=httpx.Timeout(connect=5.0, read=None, write=10.0, pool=5.0),
    limits=httpx.Limits(
        max_connections=50,
        max_keepalive_connections=20,
        keepalive_expiry=3600.0,
    ),
)
_cloud_client = httpx.AsyncClient(
    timeout=httpx.Timeout(connect=5.0, read=None, write=10.0, pool=5.0),
    limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
)

def messages_to_prompt(messages: list) -> str:
    """Convert chat messages list to a plain text prompt for base/completion models."""
    parts = []
    for msg in messages:
        role = msg.get("role", "user")
        content = msg.get("content", "")
        if role == "system":
            parts.append(content)
        elif role == "user":
            parts.append(f"User: {content}")
        elif role == "assistant":
            parts.append(f"Assistant: {content}")
    parts.append("Assistant:")
    return "\n\n".join(parts)


def get_model_name_from_container(internal_url: str, fallback: str, auth_token: str = None) -> str:
    """Query vLLM /v1/models to get the exact model name loaded in the container.

    Args:
        internal_url: Raw internal URL from deploy cache (e.g. "container:7000/v1/chat/completions")
        fallback: Value to return if the query fails (typically hf_model_id)
        auth_token: Bearer token to use (per-model for registered containers)

    Returns:
        The actual model name reported by vLLM, or fallback on any error.
    """
    try:
        # Strip the route path to get just host:port
        # e.g. "container:7000/v1/chat/completions" -> "container:7000"
        base = internal_url.split("/")[0]
        models_url = f"http://{base}/v1/models"
        headers = {"Authorization": f"Bearer {auth_token or encoded_jwt}"}
        response = requests.get(models_url, headers=headers, timeout=3)
        if response.status_code == 200:
            model_id = response.json()["data"][0]["id"]
            logger.info(f"Resolved actual model name from /v1/models: {model_id}")
            return model_id
        else:
            logger.warning(
                f"GET {models_url} returned {response.status_code}, using fallback: {fallback}"
            )
            return fallback
    except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
        # Same warm-up window as _fetch_max_model_len: not yet listening != broken.
        logger.debug(f"/v1/models not available yet ({e}), using fallback: {fallback}")
        return fallback
    except Exception as e:
        logger.warning(f"Failed to query /v1/models ({e}), using fallback: {fallback}")
        return fallback


_last_deploy_cache_update: float = 0.0
_DEPLOY_CACHE_TTL: float = 5.0  # seconds — avoid hitting Docker API on every request

_probe_failures: dict[str, float] = {}
_active_probes: set[str] = set()
_probe_failures_lock = threading.Lock()
_PROBE_FAILURE_COOLDOWN_SECONDS: float = 30.0


def is_probe_in_cooldown(con_id: str) -> bool:
    """Return True if container probe failed recently and is still within cooldown."""
    with _probe_failures_lock:
        last_failed = _probe_failures.get(con_id)
        if last_failed is None:
            return False
        if time.monotonic() - last_failed < _PROBE_FAILURE_COOLDOWN_SECONDS:
            return True
        _probe_failures.pop(con_id, None)
        return False


def is_probe_in_flight(con_id: str) -> bool:
    """Return True if container probe is currently in flight in another thread."""
    with _probe_failures_lock:
        return con_id in _active_probes


def try_start_probe(con_id: str) -> bool:
    """Check cooldown and claim in-flight probe status atomically.

    Returns True if caller claimed the right to probe the container, False if
    the container is in cooldown or already being probed by another thread.
    """
    with _probe_failures_lock:
        last_failed = _probe_failures.get(con_id)
        if last_failed is not None:
            if time.monotonic() - last_failed < _PROBE_FAILURE_COOLDOWN_SECONDS:
                return False
            _probe_failures.pop(con_id, None)

        if con_id in _active_probes:
            return False

        _active_probes.add(con_id)
        return True


def record_probe_failure(con_id: str) -> None:
    """Mark container probe as failed with current timestamp."""
    with _probe_failures_lock:
        _active_probes.discard(con_id)
        _probe_failures[con_id] = time.monotonic()


def clear_probe_failure(con_id: str) -> None:
    """Clear recorded failure for container."""
    with _probe_failures_lock:
        _active_probes.discard(con_id)
        _probe_failures.pop(con_id, None)


def _persist_probe_updates(cache, con_id: str, probed_updates: dict) -> None:
    """Merge probed metadata into the live cached entry without resurrecting deleted entries."""
    if not probed_updates:
        return
    with deploy_cache_lock(cache):
        if isinstance(cache, LocMemCache):
            latest = read_locmem_entry(cache, con_id)
            if isinstance(latest, dict):
                latest.update(probed_updates)
                write_locmem_entry(cache, con_id, latest)
        else:
            latest = cache.get(con_id)
            if isinstance(latest, dict):
                latest.update(probed_updates)
                cache.set(con_id, latest, timeout=None)


def read_deploy_cache():
    """The deploy cache as it stands, without refreshing it from Docker.

    For background readers that must not trigger get_canonical_deployments()
    (and its store reconciliation) on their own schedule.
    """
    cache = caches[backend_config.django_deploy_cache_name]
    with deploy_cache_lock(cache):
        if isinstance(cache, LocMemCache):
            raw_items = [
                (k, v)
                for k, v in cache._cache.items()
                if not cache._has_expired(k)
            ]
        else:
            raw_items = list(cache._cache.items())
    # need to strip out the key version tag; unpickle outside cache._lock
    return {
        k.replace(":version:", ""): pickle.loads(v)
        for k, v in raw_items
    }


def get_deploy_cache(canonical=None):
    """Running deployments keyed by container id.

    Pass ``canonical`` when the caller already holds get_canonical_deployments()
    so the cache is refreshed from it instead of querying Docker again.
    """
    # the cache is initialized when by docker_control is imported
    global _last_deploy_cache_update
    now = time.monotonic()
    if canonical is not None or now - _last_deploy_cache_update > _DEPLOY_CACHE_TTL:
        update_deploy_cache(canonical)
        _last_deploy_cache_update = now
    data = read_deploy_cache()

    # Lazily enrich entries with max_model_len from the running vLLM container.
    # Once fetched it is persisted back into the cache so subsequent calls are free.
    cache = caches[backend_config.django_deploy_cache_name]
    with _probe_failures_lock:
        for failed_cid in list(_probe_failures.keys()):
            if failed_cid not in data:
                _probe_failures.pop(failed_cid, None)
        for active_cid in list(_active_probes):
            if active_cid not in data:
                _active_probes.discard(active_cid)

    for con_id, entry in data.items():
        tok = token_for(entry.get("jwt_secret"))

        needs_len = "max_model_len" not in entry and entry.get("internal_url")
        needs_name = "cached_model_name" not in entry and entry.get("internal_url")

        if (needs_len or needs_name) and try_start_probe(con_id):
            base = entry["internal_url"].split("/")[0]
            models_url = f"http://{base}/v1/models"
            headers = {"Authorization": f"Bearer {tok or encoded_jwt}"}
            try:
                resp = requests.get(models_url, headers=headers, timeout=3)
                if resp.status_code == 200:
                    models_data = resp.json().get("data", [])
                    if models_data:
                        first_model = models_data[0]
                        probed_updates = {}
                        if needs_len:
                            probed_updates["max_model_len"] = first_model.get("max_model_len")
                            logger.info(
                                f"Cached max_model_len={probed_updates['max_model_len']} for container {con_id[:12]}"
                            )
                        if needs_name:
                            probed_updates["cached_model_name"] = first_model.get("id") or getattr(
                                entry.get("model_impl"), "hf_model_id", None
                            )
                            logger.info(
                                f"Cached model_name={probed_updates['cached_model_name']!r} for container {con_id[:12]}"
                            )
                        entry.update(probed_updates)
                        _persist_probe_updates(cache, con_id, probed_updates)
                        clear_probe_failure(con_id)
                    else:
                        record_probe_failure(con_id)
                        logger.debug(
                            f"GET {models_url} returned empty models data for {con_id[:12]}; "
                            f"cooling down for {_PROBE_FAILURE_COOLDOWN_SECONDS}s"
                        )
                else:
                    record_probe_failure(con_id)
                    logger.debug(
                        f"GET {models_url} returned {resp.status_code} for {con_id[:12]}; "
                        f"cooling down for {_PROBE_FAILURE_COOLDOWN_SECONDS}s"
                    )
            except (requests.exceptions.ConnectionError, requests.exceptions.Timeout, Exception) as e:
                record_probe_failure(con_id)
                logger.debug(
                    f"Failed to probe container {con_id[:12]} at {models_url}: {e}; "
                    f"cooling down for {_PROBE_FAILURE_COOLDOWN_SECONDS}s"
                )
            finally:
                with _probe_failures_lock:
                    _active_probes.discard(con_id)

        if "cached_model_name" not in entry and entry.get("internal_url"):
            impl = entry.get("model_impl")
            entry["cached_model_name"] = getattr(impl, "hf_model_id", None) if impl is not None else None

    return data


_NOT_READY_STATUSES = frozenset({"loading", "initializing", "starting"})


def _reports_not_ready(content) -> bool:
    """True for a health body declaring the server up but not yet serving."""
    if not isinstance(content, dict):
        return False
    status_text = str(content.get("status", "")).lower()
    return content.get("ready") is False or status_text in _NOT_READY_STATUSES


def health_check(url, json_data, timeout=5, auth_token: str = None, quiet: bool = False):
    """Probe a model's health route: True (ready), None (starting), False (failed).

    ``quiet`` logs at debug level, for background pollers that would otherwise
    log every probe.
    """
    info = logger.debug if quiet else logger.info
    error = logger.debug if quiet else logger.error
    info(f"calling health_url:= {url}")
    try:
        headers = {"Authorization": f"Bearer {auth_token or encoded_jwt}"}
        response = requests.get(url, json=json_data, headers=headers, timeout=timeout)
    except requests.exceptions.ConnectionError as e:
        # Port not yet listening — container is still starting up
        info(f"Health check: connection refused (starting): {e}")
        return None, str(e)
    except requests.RequestException as e:
        error(f"Health check failed (network error): {str(e)}")
        return False, str(e)

    if response.status_code == 200:
        try:
            content = response.json() if response.content else {}
        except Exception:
            content = {}
        if _reports_not_ready(content):
            # tt-dit apps answer 200 while their pipeline is still warming up.
            info(f"Health check: up but not ready yet: {content}")
            return None, content
        info(f"Health check passed: {response.status_code}")
        return True, content

    # Detect transient "still warming up" responses. The media-server stack
    # raises HTTPException at multiple layers and the same logical state can
    # surface as different status codes:
    #   - scheduler raises HTTPException(405, "Model is not ready") before
    #     warmup completes
    #   - tt_maintenance_api.health() catches that and re-raises as 500
    #     "Health check failed: 405: Model is not ready"
    #   - if the service worker reports model_ready=False at a later stage,
    #     /health raises HTTPException(503, "Model not ready") directly
    # The canonical signal is "not ready" somewhere in the response body, so
    # look for that first and treat it as "starting" regardless of status.
    body_detail = ""
    try:
        body_json = response.json() if response.content else {}
        if isinstance(body_json, dict):
            body_detail = str(body_json.get("detail", "")) or str(body_json.get("message", ""))
    except Exception:
        body_detail = ""
    body_text = (body_detail or response.text or "").lower()

    if "not ready" in body_text or "still loading" in body_text or "starting up" in body_text:
        info(
            f"Health check: model not ready yet (starting): "
            f"{response.status_code} {body_detail or response.text[:200]}"
        )
        return None, body_detail or response.text[:200]

    # Bare 503 from /health (no explicit detail) — only legitimate reason for
    # the inference server to emit this is "service warming up", so treat as
    # starting rather than failed.
    if response.status_code == 503:
        info(f"Health check: 503 from {url} — treating as starting")
        return None, body_detail or response.text[:200]

    error(f"Health check failed: {response.status_code} {response.text[:200]}")
    return False, response.text[:200]

async def stream_response_from_agent_api(url: str, json_data: dict):
    logger.info('[TRACE_FLOW_STEP_3_BACKEND_TO_AGENT] stream_response_from_agent_api called', extra={'url': url})
    new_json_data = {
        "thread_id": json_data["thread_id"],
        "message": json_data["messages"][-1]["content"],
    }
    # Per-request template flags (the Voice Agent turns thinking off) for the
    # agent to forward to its LLM call.
    if json_data.get("chat_template_kwargs"):
        new_json_data["chat_template_kwargs"] = json_data["chat_template_kwargs"]
    logger.info(f"POST {url} data:={new_json_data}")
    try:
        async with _vllm_client.stream("POST", url, json=new_json_data) as response:
            response.raise_for_status()
            async for chunk in response.aiter_text():
                logger.debug(f"stream_response_from_agent_api chunk:={chunk}")
                if chunk.strip() == "[DONE]":
                    yield f"data: [DONE]\n\n"
                elif chunk.strip():
                    stripped = chunk.strip()
                    if stripped.startswith("[STATS]"):
                        yield "data: " + stripped[len("[STATS]"):] + "\n\n"
                    else:
                        import re
                        clean = re.sub(r'[\[<|]*python_tag[\]>|]*', '', chunk, flags=re.IGNORECASE)
                        if not clean.strip():
                            continue
                        json_chunk = {"choices": [{"index": 0, "delta": {"content": clean}}]}
                        yield "data: " + json.dumps(json_chunk) + "\n\n"
        logger.info("stream_response_from_agent_api done")
    except httpx.HTTPStatusError as e:
        logger.error(f"Agent HTTPStatusError {e.response.status_code}: {e.response.text[:200]}")
        yield f"data: {json.dumps({'error': str(e)})}\n\n"
    except httpx.RequestError as e:
        logger.error(f"Agent RequestError: {str(e)}")
        yield f"data: {json.dumps({'error': str(e)})}\n\n"

def get_max_tokens_limit(param_count) -> int:
    """Return max_tokens ceiling based on model parameter count (in billions)."""
    if param_count is None: return 32768
    if param_count <= 8:    return 32768
    if param_count <= 32:   return 65536
    return 131072


def validate_model_params(json_data, max_tokens_limit: int = 32768):
    """Validate and set default values for model parameters."""
    # Default values based on the working curl example
    defaults = {
        'temperature': 0.95,
        'top_p': 0.9,
        'top_k': 40,
        'max_tokens': 1024
    }

    # Parameter ranges
    ranges = {
        'temperature': (0.0, 2.0),
        'top_p': (0.0, 1.0),
        'top_k': (1, 100),
        'max_tokens': (1, max_tokens_limit)  # ceiling is model-size-dependent
    }
    
    validated_params = {}
    
    for param, default in defaults.items():
        value = json_data.get(param)
        
        # If value is None, 0, or not provided, use default
        if value is None or value == 0:
            logger.info(f"Using default value for {param}: {default}")
            validated_params[param] = default
            continue
            
        # Validate range
        min_val, max_val = ranges[param]
        if not (min_val <= value <= max_val):
            logger.warning(f"Invalid {param} value: {value}. Using default: {default}")
            validated_params[param] = default
        else:
            validated_params[param] = value
            
    return validated_params

async def stream_to_cloud_model(url: str, json_data: dict):
    """Stream response from cloud model (async)."""
    # Validate and coerce model parameters
    validated_params = validate_model_params(json_data)
    json_data.update(validated_params)
    temperature = json_data.get("temperature")
    top_k = json_data.get("top_k")
    top_p = json_data.get("top_p")
    max_tokens = json_data.get("max_tokens")
    json_data["temperature"] = float(temperature) if temperature is not None else 1.0
    json_data["top_k"] = int(top_k) if top_k is not None else 20
    json_data["top_p"] = float(top_p) if top_p is not None else 0.9
    json_data["max_tokens"] = int(max_tokens) if max_tokens is not None else 1024
    json_data["stream_options"] = {"include_usage": True}
    logger.info(f"stream_to_cloud_model params: temperature={json_data['temperature']} top_k={json_data['top_k']} top_p={json_data['top_p']} max_tokens={json_data['max_tokens']}")

    headers = {"Authorization": f"Bearer {AUTH_TOKEN}"}
    tracker = InferenceMetricsTracker()

    try:
        async with _cloud_client.stream("POST", url, json=json_data, headers=headers) as response:
            logger.info(f"stream_to_cloud_model response status:={response.status_code}")
            response.raise_for_status()
            te = response.headers.get("transfer-encoding", "")
            if te != "chunked":
                logger.warning(f"Unexpected transfer-encoding from cloud model: {te!r}")

            chunk_count = 0
            found_done = False
            async for chunk in response.aiter_text():
                chunk_count += 1
                logger.debug(f"cloud chunk #{chunk_count}: {repr(chunk)}")

                if "data: [DONE]" in chunk:
                    found_done = True

                if chunk.startswith("data: "):
                    new_chunk = chunk[len("data: "):].strip()
                    if new_chunk and new_chunk != "[DONE]":
                        try:
                            chunk_dict = json.loads(new_chunk)
                            usage = chunk_dict.get("usage") or {}
                            completion_tokens = usage.get("completion_tokens", 0)
                            prompt_tokens = usage.get("prompt_tokens", 0)
                            if completion_tokens > 0:
                                tracker.record_token(
                                    completion_tokens=completion_tokens,
                                    prompt_tokens=prompt_tokens,
                                )
                                logger.debug(f"Recorded token: completion={completion_tokens}, TTFT={tracker.get_ttft():.4f}s, TPOT={tracker.get_tpot():.4f}s")
                        except json.JSONDecodeError as e:
                            logger.error(f"JSON decode error in cloud chunk: {e}")
                    yield chunk
                    if found_done:
                        stats = tracker.get_stats()
                        logger.info(f"Cloud stream final stats: {stats}")
                        yield "data: " + json.dumps(stats) + "\n\n"
                        break
                else:
                    yield chunk

            if not found_done:
                logger.info("Cloud stream ended without [DONE], sending stats")
                yield "data: " + json.dumps(tracker.get_stats()) + "\n\n"

            logger.info(f"Cloud stream completed after {chunk_count} chunks")

    except httpx.HTTPStatusError as e:
        logger.error(f"Cloud HTTPStatusError {e.response.status_code}: {e.response.text[:200]}")
        yield f"data: {json.dumps({'error': str(e)})}\n\n"
    except Exception as e:
        logger.error(f"Cloud stream unexpected error: {e}\n{traceback.format_exc()}")
        yield f"data: {json.dumps({'error': str(e)})}\n\n"

async def stream_response_from_external_api(url: str, json_data: dict, auth_token: str = None):
    """Async SSE streaming from vLLM — non-blocking, connection-pooled."""
    logger.info("=== Starting stream_response_from_external_api ===")

    from model_control.connection_warmer import note_inference_loop
    note_inference_loop()

    # Coerce and forward parameters
    temperature = json_data.get("temperature")
    top_k = json_data.get("top_k")
    top_p = json_data.get("top_p")
    max_tokens = json_data.get("max_tokens")
    json_data["temperature"] = float(temperature) if temperature is not None else 1.0
    json_data["top_k"] = int(top_k) if top_k is not None else 20
    json_data["top_p"] = float(top_p) if top_p is not None else 0.9
    json_data["max_tokens"] = int(max_tokens) if max_tokens is not None else 1024
    json_data["stream_options"] = {"include_usage": True}

    # Forward seed if provided (0 or absent means random)
    seed = json_data.get("seed")
    if seed is not None and int(seed) > 0:
        json_data["seed"] = int(seed)
    else:
        json_data.pop("seed", None)

    logger.info(f"stream_response_from_external_api params: temperature={json_data['temperature']} top_k={json_data['top_k']} top_p={json_data['top_p']} max_tokens={json_data['max_tokens']} seed={json_data.get('seed', 'random')}")

    headers = {"Authorization": f"Bearer {auth_token or encoded_jwt}"}
    tracker = InferenceMetricsTracker()
    logger.info(f"Starting stream request at time: {tracker.start_time}")

    try:
        async with _vllm_client.stream("POST", url, json=json_data, headers=headers) as response:
            # Read the error body inside the stream context; a streaming response
            # must be read before .text is accessible (else httpx.ResponseNotRead).
            if response.status_code >= 400:
                body = (await response.aread()).decode(errors="replace")
                logger.error(
                    f"stream_response_from_external_api upstream {response.status_code}: {body}"
                )
                yield f"data: {json.dumps({'error': {'message': body, 'code': response.status_code}})}\n\n"
                yield "data: [DONE]\n\n"
                return
            te = response.headers.get("transfer-encoding", "")
            if te != "chunked":
                logger.warning(f"Unexpected transfer-encoding from vLLM: {te!r}")

            async for line in response.aiter_lines():
                line = line.strip()
                if not line:
                    continue
                logger.debug(f"stream_response_from_external_api line:={line}")
                if line.startswith("data: "):
                    new_chunk = line[len("data: "):].strip()

                    if new_chunk == "[DONE]":
                        yield "data: [DONE]\n\n"
                        stats = tracker.get_stats()
                        logger.info(f"ttft and tpot stats: {stats}")
                        yield "data: " + json.dumps(stats) + "\n\n"
                        break

                    elif new_chunk != "":
                        try:
                            chunk_dict = json.loads(new_chunk)

                            # Track TTFT/TPOT from content delta chunks
                            choices = chunk_dict.get("choices") or []
                            if choices:
                                delta = choices[0].get("delta", {})
                                delta_reasoning = (
                                    delta.get("reasoning_content")
                                    or delta.get("reasoning")
                                    or delta.get("thinking")
                                )
                                if delta_reasoning:
                                    tracker.record_thinking_token()
                                # chat completions: choices[0].delta.content
                                # base/completions:  choices[0].text
                                delta_content = delta.get("content") or choices[0].get("text") or ""
                                if delta_content:
                                    tracker.record_content_token()
                                    logger.debug(f"Recorded token: count={tracker.num_tokens}, TTFT={tracker.get_ttft():.4f}s, TPOT={tracker.get_tpot():.4f}s")

                            # Capture prompt_tokens and completion_tokens from usage chunk
                            usage = chunk_dict.get("usage") or {}
                            prompt_tokens = usage.get("prompt_tokens", 0)
                            if prompt_tokens > 0:
                                tracker.set_prompt_tokens(prompt_tokens)
                            tracker.completion_tokens = usage.get("completion_tokens") or tracker.completion_tokens
                        except json.JSONDecodeError as e:
                            logger.warning(f"Failed to parse SSE data JSON: {e}, data: {new_chunk[:100]}")

                    yield f"data: {new_chunk}\n\n"

        logger.info("stream_response_from_external_api done")

    except httpx.RequestError as e:
        logger.error(f"stream_response_from_external_api RequestError: {str(e)}")
        yield f"data: {json.dumps({'error': str(e)})}\n\n"


async def stream_openai_passthrough(url: str, json_data: dict, auth_token: str = None):
    """Clean OpenAI SSE passthrough for the coding-agent gateway.

    Forwards the upstream vLLM stream verbatim — no injected
    `stream_options`/`include_usage`, no TT-Studio TTFT/TPOT stats trailer, no
    param coercion. This keeps the bytes spec-compliant OpenAI streaming chunks
    so downstream Anthropic adapters (e.g. LiteLLM's /v1/messages, whose
    streaming iterator does `chunk.choices[0]`) don't choke on the empty-`choices`
    usage/stats chunks that `stream_response_from_external_api` emits for the
    in-app chat UI.
    """
    headers = {"Authorization": f"Bearer {auth_token or encoded_jwt}"}
    try:
        async with _vllm_client.stream(
            "POST", url, json=json_data, headers=headers
        ) as response:
            # Read the error body inside the stream context; a streaming response
            # must be read before .text is accessible (else httpx.ResponseNotRead).
            if response.status_code >= 400:
                body = (await response.aread()).decode(errors="replace")
                logger.error(
                    f"stream_openai_passthrough upstream {response.status_code}: {body}"
                )
                yield f"data: {json.dumps({'error': {'message': body, 'code': response.status_code}})}\n\n"
                yield "data: [DONE]\n\n"
                return
            async for chunk in response.aiter_text():
                if chunk:
                    yield chunk
    except httpx.RequestError as e:
        logger.error(f"stream_openai_passthrough RequestError: {str(e)}")
        yield f"data: {json.dumps({'error': str(e)})}\n\n"

