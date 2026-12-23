# SPDX-License-Identifier: Apache-2.0
#
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

# Import agent modules directly (matching app/agent/Dockerfile) so tests do not
# trigger app/agent/__init__.py's optional langchain/tavily/fastapi imports.
# Run with: pytest --import-mode=importlib app/agent/test_llm_discovery.py
AGENT_DIR = str(Path(__file__).resolve().parent)
if AGENT_DIR not in sys.path:
    sys.path.insert(0, AGENT_DIR)

from health_monitor import LLMHealthMonitor
from llm_discovery import HealthStatus, LLMDiscoveryService, LLMInfo


_UNSET = object()


def _deployed_entry(
    model_type="chat",
    model_name="Llama-3.1-8B-Instruct",
    internal_url="Llama-3.1-8B-Instruct:8000/v1/chat/completions",
    health_url="Llama-3.1-8B-Instruct:8000/health",
    hf_model_id="meta-llama/Llama-3.1-8B-Instruct",
    top_level_model_type=None,
    model_impl_override=_UNSET,
):
    model_impl = (
        model_impl_override
        if model_impl_override is not _UNSET
        else {
            "model_name": model_name,
            "model_type": model_type,
            "hf_model_id": hf_model_id,
        }
    )
    entry = {
        "name": model_name,
        "internal_url": internal_url,
        "health_url": health_url,
        "model_impl": model_impl,
    }
    if top_level_model_type is not None:
        entry["model_type"] = top_level_model_type
    return entry


def _llm_info(
    deploy_id="d1",
    model_type="chat",
    model_name="Llama-3.1-8B-Instruct",
    status=HealthStatus.HEALTHY,
    internal_url="host:8000/v1/chat/completions",
):
    return LLMInfo(
        deploy_id=deploy_id,
        container_name=model_name,
        internal_url=internal_url,
        health_url="host:8000/health",
        model_name=model_name,
        model_type=model_type,
        status=status,
    )


def _ok_response():
    resp = MagicMock()
    resp.status_code = 200
    return resp


def test_only_training_container_is_skipped_without_health_check():
    service = LLMDiscoveryService()
    deployed = {
        "trainer-1": _deployed_entry(
            model_type="training",
            model_name="Llama-3.1-8B-Instruct",
            internal_url="Llama-3.1-8B-Instruct-training:8000/v1/jobs",
            health_url="Llama-3.1-8B-Instruct-training:8000/health",
        )
    }

    with patch("llm_discovery.requests.get") as mock_get:
        llms = service._filter_healthy_llms(deployed)

    assert llms == []
    mock_get.assert_not_called()
    assert service.select_best_llm(llms) is None


def test_select_best_llm_rejects_unfiltered_training_model():
    service = LLMDiscoveryService()
    trainer = _llm_info(
        deploy_id="trainer-1",
        model_type="training",
        model_name="Llama-3.1-8B-Instruct",
        internal_url="Llama-3.1-8B-Instruct-training:8000/v1/jobs",
    )
    assert service.select_best_llm([trainer]) is None


@pytest.mark.parametrize(
    "bad_type",
    [
        "training",
        "TRAINING",
        "vlm",
        "VLM",
        "embedding",
        "image_generation",
        "video_generation",
        "tts",
        "speech_recognition",
        "cnn",
        "object_detection",
        "face_recognition",
        "unknown",
        "other",
        "",
        None,
    ],
)
def test_non_chat_and_missing_types_excluded_even_with_priority_name(bad_type):
    service = LLMDiscoveryService()
    priority_name = "meta-llama/Llama-3.2-1B-Instruct"
    deployed = {
        "bad-1": _deployed_entry(
            model_type=bad_type,
            model_name=priority_name,
            hf_model_id=priority_name,
        )
    }

    with patch("llm_discovery.requests.get") as mock_get:
        discovered = service._filter_healthy_llms(deployed)

    assert discovered == []
    mock_get.assert_not_called()
    assert service.select_best_llm([_llm_info(model_type=bad_type, model_name=priority_name)]) is None


def test_missing_or_invalid_model_impl_fails_closed():
    service = LLMDiscoveryService()
    deployed = {
        "empty-impl": _deployed_entry(model_impl_override={}),
        "none-impl": _deployed_entry(model_impl_override=None),
        "bad-impl": _deployed_entry(model_impl_override="not-a-dict"),
        "top-level-training": _deployed_entry(
            model_impl_override={"model_name": "Trainer"},
            top_level_model_type="training",
        ),
    }

    with patch("llm_discovery.requests.get") as mock_get:
        discovered = service._filter_healthy_llms(deployed)

    assert discovered == []
    mock_get.assert_not_called()


def test_top_level_chat_model_type_fallback_normalizes_case():
    service = LLMDiscoveryService()
    deployed = {
        "chat-top": _deployed_entry(
            model_impl_override={"model_name": "My-Chat"},
            top_level_model_type="  CHAT  ",
        )
    }

    with patch("llm_discovery.requests.get", return_value=_ok_response()) as mock_get:
        discovered = service._filter_healthy_llms(deployed)

    assert len(discovered) == 1
    assert discovered[0].deploy_id == "chat-top"
    assert discovered[0].model_type == "chat"
    mock_get.assert_called_once()


@pytest.mark.parametrize("allowed_type", ["chat", "CHAT", "mock", "completion"])
def test_eligible_types_are_accepted(allowed_type):
    service = LLMDiscoveryService()
    deployed = {"ok-1": _deployed_entry(model_type=allowed_type, model_name="TestModel")}

    with patch("llm_discovery.requests.get", return_value=_ok_response()):
        discovered = service._filter_healthy_llms(deployed)

    assert len(discovered) == 1
    assert discovered[0].model_type == allowed_type.lower()


def test_mixed_deployment_skips_training_and_selects_chat():
    service = LLMDiscoveryService()
    deployed = {
        "trainer-1": _deployed_entry(
            model_type="training",
            model_name="meta-llama/Llama-3.2-1B-Instruct",
            internal_url="trainer:8000/v1/jobs",
            health_url="trainer:8000/health",
        ),
        "chat-1": _deployed_entry(
            model_type="chat",
            model_name="Qwen3-8B",
            internal_url="qwen:8000/v1/chat/completions",
            health_url="qwen:8000/health",
            hf_model_id="Qwen/Qwen3-8B",
        ),
    }

    with patch("llm_discovery.requests.get", return_value=_ok_response()) as mock_get:
        discovered = service._filter_healthy_llms(deployed)

    assert [llm.deploy_id for llm in discovered] == ["chat-1"]
    mock_get.assert_called_once()
    assert mock_get.call_args.args[0] == "http://qwen:8000/health"

    selected = service.select_best_llm(discovered)
    assert selected is not None
    assert selected.deploy_id == "chat-1"


def test_selection_ordering_among_eligible_models(monkeypatch):
    service = LLMDiscoveryService()

    mock_llm = _llm_info(deploy_id="m1", model_type="mock", model_name="Mock")
    completion_llm = _llm_info(deploy_id="comp-1", model_type="completion", model_name="Base-LLM")
    degraded_chat = _llm_info(
        deploy_id="c-deg",
        model_type="chat",
        model_name="Other-Chat",
        status=HealthStatus.DEGRADED,
    )
    healthy_chat = _llm_info(
        deploy_id="c-ok",
        model_type="chat",
        model_name="Other-Chat-2",
        status=HealthStatus.HEALTHY,
    )
    priority_chat = _llm_info(
        deploy_id="c-prio",
        model_type="chat",
        model_name="meta-llama/Llama-3.2-1B-Instruct",
        status=HealthStatus.HEALTHY,
    )

    assert service.select_best_llm([mock_llm, completion_llm, degraded_chat, healthy_chat]).deploy_id == "c-ok"
    assert service.select_best_llm([mock_llm, completion_llm, degraded_chat]).deploy_id == "c-deg"
    assert service.select_best_llm([healthy_chat, priority_chat]).deploy_id == "c-prio"

    # Env override with disallowed types must not admit embedding or vlm.
    monkeypatch.setenv("AGENT_MODEL_TYPE_PRIORITY", "embedding, vlm, completion, chat")
    embedding_llm = _llm_info(deploy_id="e1", model_type="embedding", model_name="bge-m3")
    vlm_llm = _llm_info(deploy_id="v1", model_type="vlm", model_name="PaddleOCR-VL-1.6")
    assert service.select_best_llm([embedding_llm, vlm_llm, healthy_chat, completion_llm]).deploy_id == "comp-1"


def test_health_monitor_does_not_fail_over_to_training():
    service = LLMDiscoveryService()
    deployed_resp = MagicMock()
    deployed_resp.status_code = 200
    deployed_resp.json.return_value = {
        "trainer-1": _deployed_entry(
            model_type="training",
            model_name="Llama-3.1-8B-Instruct",
            internal_url="trainer:8000/v1/jobs",
            health_url="trainer:8000/health",
        )
    }
    fake_llm = SimpleNamespace(encoded_jwt="tok", llm_info=None, server_url="")
    monitor = LLMHealthMonitor(fake_llm, service)
    callback = MagicMock()
    monitor.set_llm_change_callback(callback)

    with patch("llm_discovery.requests.get", return_value=deployed_resp) as mock_get:
        asyncio.run(monitor._switch_to_fallback())

    callback.assert_not_called()
    assert mock_get.call_count == 1
    assert mock_get.call_args.args[0].endswith("/models/deployed/")
