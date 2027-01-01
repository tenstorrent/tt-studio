# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2027 Tenstorrent AI ULC

"""The chat stats report the server's token count, not the number of chunks."""

import asyncio
import json
import os
from unittest.mock import patch

import httpx
import pytest

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "api.settings")
import django

django.setup()

from model_control import model_utils


@pytest.mark.parametrize(
    "deltas, completion_tokens",
    [
        # three chunks of 256 tokens each
        ([{"content": "a block of text "}] * 3, 768),
        # one token per chunk, 100 of them thinking
        ([{"reasoning": "hm "}] * 100 + [{"content": "ok "}] * 50, 150),
    ],
    ids=["several-tokens-per-chunk", "thinking-tokens"],
)
def test_stats_use_the_servers_token_count(deltas, completion_tokens):
    events = [{"choices": [{"index": 0, "delta": delta}]} for delta in deltas]
    usage = {"prompt_tokens": 40, "completion_tokens": completion_tokens}
    events.append({"choices": [], "usage": usage})
    body = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"
    fake_vllm = httpx.MockTransport(lambda request: httpx.Response(200, text=body))

    async def read_stream():
        with patch.object(
            model_utils, "_vllm_client", httpx.AsyncClient(transport=fake_vllm)
        ):
            stream = model_utils.stream_response_from_external_api("http://vllm", {})
            return [event async for event in stream]

    # the stats are the last event, after [DONE]
    stats = json.loads(asyncio.run(read_stream())[-1].removeprefix("data: "))
    assert stats["tokens_decoded"] == completion_tokens
    assert stats["context_length"] == 40 + completion_tokens
