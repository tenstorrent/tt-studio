# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Tests for finding a model to deploy from a pasted Hugging Face link.

The parsing cases mirror the frontend's (``src/vesper/utils/hf-input.ts``) so the
browser and the server accept and refuse the same input.
"""

import asyncio
import json
import threading
from unittest.mock import MagicMock, patch

import pytest
import requests

from docker_control import hf_lookup
from docker_control.hf_lookup import (
    cached_hf_facts,
    fetch_hf_facts,
    match_catalog,
    parse_model_input,
)

FAKE_TOKEN = "hf_fake_token_for_tests_only"
_REAL_FETCH_BUNDLES = hf_lookup.fetch_community_bundles
_REAL_FETCH_TT_CLI = hf_lookup.fetch_tt_cli_matches


@pytest.fixture(autouse=True)
def _no_other_sources(monkeypatch):
    """No tt-cli and no community bundles unless a test sets them up."""
    monkeypatch.setattr(hf_lookup, "fetch_community_bundles", lambda repo, token: ([], None))
    monkeypatch.setattr(
        hf_lookup, "fetch_tt_cli_matches", lambda repo: {"available": False, "models": []}
    )


@pytest.fixture(autouse=True)
def _fresh_cache():
    hf_lookup.clear_cache()
    yield
    hf_lookup.clear_cache()


# --- parsing -----------------------------------------------------------------


@pytest.mark.parametrize(
    "text, repo",
    [
        # Ported from TT Station's hfInput.test.ts
        ("https://huggingface.co/Qwen/Qwen3-32B", "Qwen/Qwen3-32B"),
        ("huggingface.co/tt-hous/qwen3.8-27b/tree/main", "tt-hous/qwen3.8-27b"),
        (
            "https://hf.co/changh95/qwen3.8-27b-p300x2?library=x",
            "changh95/qwen3.8-27b-p300x2",
        ),
        (" https://huggingface.co/models/a/b/ ", "a/b"),
        ("mando2222/qwen3-32b-blackhole-v51", "mando2222/qwen3-32b-blackhole-v51"),
        # Every URL form this feature accepts
        ("http://huggingface.co/meta-llama/Llama-3.1-8B", "meta-llama/Llama-3.1-8B"),
        ("https://www.huggingface.co/a/b", "a/b"),
        ("HTTPS://HuggingFace.co/a/b", "a/b"),
        ("hf.co/owner/name", "owner/name"),
        ("https://huggingface.co/a/b/", "a/b"),
        ("https://huggingface.co/a/b//", "a/b"),
        ("https://huggingface.co/a/b#model-card", "a/b"),
        ("https://huggingface.co/a/b?x=1#frag", "a/b"),
        ("https://huggingface.co/a/b/blob/main/config.json", "a/b"),
        ("https://huggingface.co/a/b/resolve/main/x.safetensors", "a/b"),
        ("https://huggingface.co/models/a/b/tree/main", "a/b"),
        ("owner/name/", "owner/name"),
        ("  owner/name  ", "owner/name"),
        ("a_b/c.d-e", "a_b/c.d-e"),
    ],
)
def test_reads_a_link_or_an_id(text, repo):
    assert parse_model_input(text) == repo


@pytest.mark.parametrize(
    "text",
    [
        # Ported from TT Station's hfInput.test.ts
        "https://huggingface.co/Qwen",
        "https://github.com/a/b",
        "a b",
        "",
        # A bare catalog name is not a Hugging Face repo here (TT Station also
        # looked names up in its own catalog; this feature only takes repos).
        "Llama-3.1-8B-Instruct",
        # Not model pages
        "https://huggingface.co/datasets/a/b",
        "https://huggingface.co/spaces/a/b",
        "https://huggingface.co/models",
        "https://huggingface.co/",
        "huggingface.co",
        # Three segments are only fine as an HF URL path
        "a/b/c",
        # Traversal and hidden or option-like segments
        "../b",
        "a/..",
        "a/b..c",
        "https://huggingface.co/../etc",
        "https://huggingface.co/a/..",
        "-a/b",
        "a/-b",
        ".a/b",
        "a/.b",
        "https://huggingface.co/-rf/x",
        # Other junk
        "   ",
        "/",
        "a/",
        "/b",
        "a/b c",
        "a/b%2F..",
        "a\\b",
        "évil/repo",
        "https://evil.example/huggingface.co/a/b",
        "https://huggingface.co.evil.example/a/b",
        "https://huggingface.co@evil.example/a/b",
        None,
        123,
        "a" * 97 + "/b",
        "x/" + "a" * 600,
    ],
)
def test_turns_down_anything_else(text):
    assert parse_model_input(text) is None


# --- catalog matching ---------------------------------------------------------


ROWS = [
    {
        "id": "official-8b",
        "hf_model_id": "meta-llama/Llama-3.1-8B-Instruct",
        "source": "inference_server",
    },
    {
        "id": "official-70b",
        "hf_model_id": "meta-llama/Llama-3.3-70B-Instruct",
        "source": "inference_server",
    },
    {
        "id": "community-8b",
        "hf_model_id": "Meta-Llama/llama-3.1-8b-instruct",
        "source": "community",
    },
    {"id": "no-repo", "hf_model_id": None},
    {"id": "missing-key"},
]


def test_matches_catalog_case_insensitively_across_official_and_community():
    found = match_catalog("META-LLAMA/llama-3.1-8B-instruct", ROWS)
    assert [r["id"] for r in found] == ["official-8b", "community-8b"]


def test_no_match_for_an_unknown_repo():
    assert match_catalog("someone/else", ROWS) == []


def test_match_needs_the_whole_id():
    assert match_catalog("meta-llama/Llama-3.1-8B", ROWS) == []


# --- Hugging Face facts (mocked HTTP) -----------------------------------------


class _Resp:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code = status
        self._raw = json.dumps(body).encode() if body is not None else b""
        self.headers = headers or {}
        self.is_redirect = (
            status in (301, 302, 303, 307, 308) and "Location" in self.headers
        )

    def iter_content(self, size):
        for i in range(0, len(self._raw), size):
            yield self._raw[i : i + size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


META = {
    "id": "owner/model",
    "gated": False,
    "pipeline_tag": "text-generation",
    "cardData": {"license": "apache-2.0"},
    "siblings": [
        {"rfilename": "config.json", "size": 1000},
        {"rfilename": "model.safetensors", "size": 2_000_000},
        {"rfilename": "README.md"},
        {"rfilename": "weird", "size": "12"},
        {"rfilename": "flag", "size": True},
    ],
}


def _facts(responses, token=None, access_status="granted"):
    get = MagicMock(side_effect=responses)
    probe = MagicMock(return_value=[{"repo": "owner/model", "status": access_status}])
    with (
        patch.object(hf_lookup.requests, "get", get),
        patch.object(hf_lookup, "check_hf_repos", probe),
    ):
        return fetch_hf_facts("owner/model", token), get, probe


def test_an_open_repo_is_described():
    facts, get, probe = _facts([_Resp(200, META)])
    assert facts["exists"] is True
    assert facts["gated"] is False
    assert facts["has_access"] is True
    assert facts["size_bytes"] == 2_001_000
    assert facts["pipeline_tag"] == "text-generation"
    assert facts["license"] == "apache-2.0"
    assert facts["error"] is None
    url = get.call_args.args[0]
    assert url.endswith("/api/models/owner/model?blobs=true")
    assert get.call_args.kwargs["timeout"] > 0
    probe.assert_not_called()


def test_license_falls_back_to_tags():
    meta = {**META, "cardData": None, "tags": ["text", "license:mit"]}
    facts, _, _ = _facts([_Resp(200, meta)])
    assert facts["license"] == "mit"


def test_a_gated_repo_uses_the_existing_access_check():
    meta = {**META, "gated": "manual"}
    facts, _, probe = _facts(
        [_Resp(200, meta)], token=FAKE_TOKEN, access_status="denied"
    )
    assert facts["gated"] is True
    assert facts["has_access"] is False
    assert facts["access_status"] == "denied"
    probe.assert_called_once_with(FAKE_TOKEN, ["owner/model"])


def test_a_gated_repo_the_token_can_read():
    meta = {**META, "gated": "auto"}
    facts, _, _ = _facts([_Resp(200, meta)], token=FAKE_TOKEN, access_status="granted")
    assert facts["gated"] is True
    assert facts["has_access"] is True


def test_a_gated_repo_without_a_token():
    meta = {**META, "gated": "manual"}
    facts, _, probe = _facts([_Resp(200, meta)], access_status="no_token")
    assert facts["has_access"] is False
    assert facts["access_status"] == "no_token"
    probe.assert_called_once_with("", ["owner/model"])


@pytest.mark.parametrize("code", [401, 404])
def test_a_missing_repo_does_not_exist(code):
    facts, _, _ = _facts([_Resp(code)])
    assert facts["exists"] is False
    assert facts["error"] is None


def test_a_timeout_is_an_error_not_an_exception():
    facts, _, _ = _facts(requests.Timeout("slow"))
    assert facts["exists"] is None
    assert "in time" in facts["error"]


def test_a_connection_failure_is_an_error():
    facts, _, _ = _facts(requests.ConnectionError("down"))
    assert facts["error"]


def test_an_unexpected_status_is_an_error():
    facts, _, _ = _facts([_Resp(500)])
    assert facts["exists"] is None
    assert "500" in facts["error"]


def test_an_oversized_answer_is_refused(monkeypatch):
    monkeypatch.setattr(hf_lookup, "MAX_RESPONSE_BYTES", 100)
    facts, _, _ = _facts([_Resp(200, META)])
    assert facts["exists"] is None
    assert facts["error"]


def test_same_host_redirect_is_followed():
    base = hf_lookup.HF_ENDPOINT
    facts, get, _ = _facts(
        [
            _Resp(307, headers={"Location": "/api/models/owner/renamed?blobs=true"}),
            _Resp(200, META),
        ],
        token=FAKE_TOKEN,
    )
    assert facts["exists"] is True
    assert (
        get.call_args_list[1].args[0] == f"{base}/api/models/owner/renamed?blobs=true"
    )
    for call in get.call_args_list:
        assert call.kwargs["allow_redirects"] is False


def test_cross_host_redirect_is_not_followed():
    facts, get, _ = _facts(
        [_Resp(302, headers={"Location": "https://evil.example/x"})],
        token=FAKE_TOKEN,
    )
    assert get.call_count == 1
    assert facts["exists"] is None
    assert facts["error"]


def test_token_is_sent_as_bearer_but_never_returned():
    facts, get, _ = _facts([_Resp(200, {**META, "gated": "manual"})], token=FAKE_TOKEN)
    assert get.call_args.kwargs["headers"]["Authorization"] == f"Bearer {FAKE_TOKEN}"
    assert FAKE_TOKEN not in json.dumps(facts)


def test_no_auth_header_without_a_token():
    _, get, _ = _facts([_Resp(200, META)])
    assert "Authorization" not in get.call_args.kwargs["headers"]


# --- caching ------------------------------------------------------------------


def test_answers_are_cached_per_repo_and_token():
    fetch = MagicMock(return_value={"exists": True, "error": None})
    with patch.object(hf_lookup, "fetch_hf_facts", fetch):
        cached_hf_facts("Owner/Model", FAKE_TOKEN)
        cached_hf_facts("owner/model", FAKE_TOKEN)
        assert fetch.call_count == 1
        cached_hf_facts("owner/model", None)
        assert fetch.call_count == 2


def test_errors_are_not_cached():
    fetch = MagicMock(return_value={"exists": None, "error": "down"})
    with patch.object(hf_lookup, "fetch_hf_facts", fetch):
        cached_hf_facts("owner/model", None)
        cached_hf_facts("owner/model", None)
    assert fetch.call_count == 2


def test_cache_is_bounded(monkeypatch):
    monkeypatch.setattr(hf_lookup, "CACHE_MAX_ENTRIES", 3)
    fetch = MagicMock(return_value={"exists": True, "error": None})
    with patch.object(hf_lookup, "fetch_hf_facts", fetch):
        for i in range(10):
            cached_hf_facts(f"owner/m{i}", None)
    assert len(hf_lookup._cache) <= 3


def test_cache_never_holds_the_token():
    fetch = MagicMock(return_value={"exists": True, "error": None})
    with patch.object(hf_lookup, "fetch_hf_facts", fetch):
        cached_hf_facts("owner/model", FAKE_TOKEN)
    assert FAKE_TOKEN not in repr(hf_lookup._cache)


# --- the endpoint's answer ----------------------------------------------------


FACTS = {"exists": True, "gated": True, "has_access": False, "error": None}


def _lookup(*args, **kwargs):
    return asyncio.run(hf_lookup.lookup(*args, **kwargs))


def test_lookup_rejects_bad_input_with_a_json_error():
    rows = MagicMock()
    code, body = _lookup("../../etc/passwd", rows, FAKE_TOKEN)
    assert code == 400
    assert body["error"]
    rows.assert_not_called()


def test_lookup_returns_matches_and_facts_without_the_token():
    with patch.object(hf_lookup, "cached_hf_facts", return_value=dict(FACTS)) as facts:
        code, body = _lookup(
            "https://huggingface.co/meta-llama/llama-3.1-8b-instruct/tree/main",
            lambda: ROWS,
            FAKE_TOKEN,
        )
    assert code == 200
    assert body["repo"] == "meta-llama/llama-3.1-8b-instruct"
    assert body["hf_url"] == "https://huggingface.co/meta-llama/llama-3.1-8b-instruct"
    assert [m["id"] for m in body["matches"]] == ["official-8b", "community-8b"]
    assert body["catalog_error"] is None
    assert body["hf"] == FACTS
    facts.assert_called_once_with("meta-llama/llama-3.1-8b-instruct", FAKE_TOKEN)
    assert FAKE_TOKEN not in json.dumps(body)


def test_lookup_survives_a_catalog_failure():
    def broken():
        raise RuntimeError("tt-smi missing")

    with patch.object(hf_lookup, "cached_hf_facts", return_value=dict(FACTS)):
        code, body = _lookup("owner/model", broken, None)
    assert code == 200
    assert body["matches"] == []
    assert body["catalog_error"]


def test_lookup_end_to_end_never_returns_the_token():
    meta = {**META, "gated": "manual"}
    probe = [{"repo": "owner/model", "status": "denied", "http_status": 403}]
    with (
        patch.object(
            hf_lookup.requests, "get", MagicMock(return_value=_Resp(200, meta))
        ),
        patch.object(hf_lookup, "check_hf_repos", MagicMock(return_value=probe)),
    ):
        code, body = _lookup("hf.co/owner/model", lambda: ROWS, FAKE_TOKEN)
    assert code == 200
    assert body["hf"]["has_access"] is False
    assert FAKE_TOKEN not in json.dumps(body)


def test_lookup_has_a_wall_clock_deadline():
    def stuck(*_):
        # Outlives the deadline (asyncio.run then waits for it to finish).
        threading.Event().wait(0.3)
        return ROWS

    with patch.object(hf_lookup, "cached_hf_facts", side_effect=stuck):
        code, body = _lookup("owner/model", stuck, None, deadline_s=0.05)
    assert code == 200
    assert body["matches"] == []
    assert "too long" in body["catalog_error"]
    assert "too long" in body["hf"]["error"]
    assert body["hf"]["exists"] is None


def test_catalog_and_hub_run_side_by_side():
    # Each half waits for the other to start: only concurrent runs finish in time.
    started = threading.Barrier(2, timeout=2)

    def rows():
        started.wait()
        return ROWS

    def facts(*_):
        started.wait()
        return dict(FACTS)

    with patch.object(hf_lookup, "cached_hf_facts", side_effect=facts):
        code, body = _lookup("owner/model", rows, None, deadline_s=3)
    assert code == 200
    assert body["catalog_error"] is None
    assert body["hf"] == FACTS


@pytest.mark.parametrize(
    "value, expected",
    [
        (None, "https://huggingface.co"),
        ("", "https://huggingface.co"),
        ("https://hf-mirror.example/", "https://hf-mirror.example"),
        ("ftp://hf-mirror.example", "https://huggingface.co"),
        ("http://hf-mirror.example", "https://huggingface.co"),
    ],
)
def test_hf_endpoint_honors_the_env_var(monkeypatch, caplog, value, expected):
    from api import hf_access

    if value is None:
        monkeypatch.delenv("HF_ENDPOINT", raising=False)
    else:
        monkeypatch.setenv("HF_ENDPOINT", value)
    assert hf_access._hf_endpoint() == expected
    rejected = bool(value) and expected != value.rstrip("/")
    assert ("Ignoring HF_ENDPOINT" in caplog.text) is rejected


# --- gated-access probe (api.hf_access._check_repo) ----------------------------


def _probe(responses, token=FAKE_TOKEN):
    from api import hf_access

    get = MagicMock(side_effect=responses)
    with patch.object(hf_access.requests, "get", get):
        return hf_access._check_repo(token, "owner/model"), get


def test_probe_follows_a_same_host_redirect_with_the_token():
    from api import hf_access

    code, get = _probe(
        [
            _Resp(307, headers={"Location": "/owner/renamed/resolve/main/config.json"}),
            _Resp(200, {}),
        ]
    )
    assert code == 200
    assert (
        get.call_args_list[1].args[0]
        == f"{hf_access.HF_ENDPOINT}/owner/renamed/resolve/main/config.json"
    )
    for call in get.call_args_list:
        assert call.kwargs["allow_redirects"] is False
        assert call.kwargs["headers"]["Authorization"] == f"Bearer {FAKE_TOKEN}"


def test_probe_never_follows_a_cross_host_redirect():
    # The Hub only redirects to its file storage once the read is authorized.
    code, get = _probe([_Resp(302, headers={"Location": "https://evil.example/x"})])
    assert code == 200
    assert get.call_count == 1


def test_probe_never_downgrades_to_http_on_the_same_host():
    from api import hf_access

    host = hf_access.HF_ENDPOINT.split("://", 1)[1]
    _, get = _probe([_Resp(302, headers={"Location": f"http://{host}/x"})])
    assert get.call_count == 1


def test_probe_gives_up_after_too_many_redirects():
    from api import hf_access

    hops = [
        _Resp(307, headers={"Location": f"/hop{i}"})
        for i in range(hf_access.MAX_REDIRECTS + 1)
    ]
    code, get = _probe(hops)
    assert code is None
    assert get.call_count == hf_access.MAX_REDIRECTS + 1


def test_probe_passes_through_a_denial():
    code, _ = _probe([_Resp(403)])
    assert code == 403


# --- other ways to run it: tt-cli and tt-model-manager bundles -----------------

QWEN4 = "Qwen/Qwen4-35B-A3B"


def _hub_list(by_query):
    """A requests.get stand-in answering the Hub's model search by query string."""
    calls = []

    def get(url, **_):
        calls.append(url)
        for needle, body in by_query.items():
            if needle in url:
                return _Resp(200, body)
        return _Resp(200, [])

    return get, calls


def test_community_bundles_linked_first_then_named_like_it():
    get, calls = _hub_list(
        {
            "base_model%3AQwen%2FQwen4-35B-A3B": [
                {"id": "tt-hous/qwen4-35b-a3b-p150-regen", "tags": ["p150", "thin", "x"]},
                {"id": "moconnor/qwen4-35b-a3b-qb2-regen", "tags": ["p300x2"]},
            ],
            "search=Qwen4-35B-A3B": [
                {"id": "moconnor/qwen4-35b-a3b-qb2-regen", "tags": ["p300x2"]},
                {"id": "sunandbean/qwen4-35b-a3b-p100a", "tags": ["p100a", "ttnn"]},
                {"id": "../bad", "tags": []},
            ],
        }
    )
    with patch.object(hf_lookup.requests, "get", get):
        rows, error = _REAL_FETCH_BUNDLES(QWEN4, FAKE_TOKEN)
    assert error is None
    assert [(r["repo"], r["linked"], r["boards"]) for r in rows] == [
        ("tt-hous/qwen4-35b-a3b-p150-regen", True, ["p150"]),
        ("moconnor/qwen4-35b-a3b-qb2-regen", True, ["p300x2"]),
        ("sunandbean/qwen4-35b-a3b-p100a", False, ["p100a"]),
    ]
    assert rows[0]["url"] == "https://huggingface.co/tt-hous/qwen4-35b-a3b-p150-regen"
    assert all("filter=tt-model-catalog" in url for url in calls)


def test_community_bundles_report_a_hub_failure():
    def get(url, **_):
        raise requests.ConnectionError("offline")

    with patch.object(hf_lookup.requests, "get", get):
        rows, error = _REAL_FETCH_BUNDLES(QWEN4, None)
    assert rows == []
    assert error


def test_tt_cli_matches_degrade_to_unavailable():
    def get(*_, **__):
        raise requests.ConnectionError("inference-api down")

    with patch.object(hf_lookup.requests, "get", get):
        assert _REAL_FETCH_TT_CLI(QWEN4) == {"available": None, "models": []}


def test_tt_cli_matches_report_not_installed():
    resp = MagicMock(status_code=200)
    resp.json.return_value = {"available": False, "models": []}
    with patch.object(hf_lookup.requests, "get", MagicMock(return_value=resp)):
        assert _REAL_FETCH_TT_CLI(QWEN4) == {"available": False, "models": []}


def test_tt_cli_matches_read_inference_api():
    resp = MagicMock(status_code=200)
    resp.json.return_value = {"available": True, "models": [{"name": "X"}, "junk"]}
    with patch.object(hf_lookup.requests, "get", MagicMock(return_value=resp)) as get:
        assert _REAL_FETCH_TT_CLI(QWEN4) == {"available": True, "models": [{"name": "X"}]}
    assert get.call_args.kwargs["params"] == {"repo": QWEN4}
    assert get.call_args.args[0].endswith("/tt-cli/catalog")


def _bundles(*rows):
    return lambda repo, token: (list(rows), None)


BUNDLE = {
    "repo": "moconnor/qwen4-35b-a3b-qb2-regen",
    "url": "https://huggingface.co/moconnor/qwen4-35b-a3b-qb2-regen",
    "boards": ["p300x2"],
    "linked": True,
    "vllm": None,
}


def test_lookup_lists_unverified_bundles_with_how_to_serve_them(monkeypatch):
    monkeypatch.setattr(hf_lookup, "fetch_community_bundles", _bundles(BUNDLE))
    monkeypatch.setattr(hf_lookup, "_verified", lambda repos: {})
    rows = [{"id": "x", "hf_model_id": "a/b", "current_board": "P300x2"}]
    with patch.object(hf_lookup, "cached_hf_facts", return_value=dict(FACTS)):
        code, body = _lookup(
            QWEN4,
            lambda: rows,
            None,
            fits=lambda boards, board, vllm: board == "P300x2",
        )
    assert code == 200
    assert body["matches"] == []
    (bundle,) = body["elsewhere"]["community"]
    assert bundle["repo"] == BUNDLE["repo"]
    assert bundle["verified"] is False
    assert bundle["fits"] is True
    assert bundle["serve_command"] == "tt serve moconnor/qwen4-35b-a3b-qb2-regen"
    assert "vllm" not in bundle


def test_lookup_turns_a_bundle_studio_offers_into_a_deploy_match(monkeypatch):
    monkeypatch.setattr(hf_lookup, "fetch_community_bundles", _bundles(BUNDLE))
    offered = {
        "id": "id_community-moconnor/qwen4-35b-a3b-qb2-regen@p300x2",
        "hf_model_id": "moconnor/Qwen4-35B-A3B-QB2-ttq",
        "source": "community",
    }
    with patch.object(hf_lookup, "cached_hf_facts", return_value=dict(FACTS)):
        _, body = _lookup(QWEN4, lambda: [offered], None)
    assert [m["id"] for m in body["matches"]] == [offered["id"]]
    assert body["elsewhere"]["community"] == []


def test_lookup_lists_tt_cli_models_only_when_studio_lacks_the_model(monkeypatch):
    cli = {
        "available": True,
        "models": [{"name": "Qwen4-35B-A3B", "boards": ["p300x2"], "status": "FUNCTIONAL"}],
    }
    monkeypatch.setattr(hf_lookup, "fetch_tt_cli_matches", lambda repo: cli)
    with patch.object(hf_lookup, "cached_hf_facts", return_value=dict(FACTS)):
        _, body = _lookup(QWEN4, lambda: [], None)
        assert body["elsewhere"]["tt_cli_available"] is True
        (model,) = body["elsewhere"]["tt_cli"]
        assert model["serve_command"] == "tt serve Qwen4-35B-A3B"
        assert model["fits"] is None  # no board known, no fit judge

        studio = [{"id": "q", "hf_model_id": QWEN4, "source": "inference_server"}]
        _, body = _lookup(QWEN4, lambda: studio, None)
    assert [m["id"] for m in body["matches"]] == ["q"]
    assert body["elsewhere"]["tt_cli"] == []


def test_lookup_survives_a_broken_fit_judge(monkeypatch):
    monkeypatch.setattr(hf_lookup, "fetch_community_bundles", _bundles(BUNDLE))
    monkeypatch.setattr(
        hf_lookup, "_verified", lambda repos: {r.lower(): True for r in repos}
    )

    def boom(boards, board, vllm):
        raise RuntimeError("no board map")

    rows = [{"id": "x", "hf_model_id": "a/b", "current_board": "P150"}]
    with patch.object(hf_lookup, "cached_hf_facts", return_value=dict(FACTS)):
        code, body = _lookup(QWEN4, lambda: rows, None, fits=boom)
    assert code == 200
    assert body["elsewhere"]["community"][0]["fits"] is None
    assert body["elsewhere"]["community"][0]["verified"] is True


def test_lookup_searches_bundles_with_the_hubs_spelling(monkeypatch):
    seen = []

    def bundles(repo, token):
        seen.append(repo)
        return [], None

    monkeypatch.setattr(hf_lookup, "fetch_community_bundles", bundles)
    facts = {**FACTS, "canonical_repo": QWEN4}
    with patch.object(hf_lookup, "cached_hf_facts", return_value=facts):
        _, body = _lookup("qwen/qwen4-35b-a3b", lambda: [], None)
    assert seen == [QWEN4]
    assert "canonical_repo" not in body["hf"]
    assert body["repo"] == "qwen/qwen4-35b-a3b"


def test_fetch_hf_facts_records_the_hubs_spelling():
    meta = {**META, "id": "Owner/Model"}
    with patch.object(hf_lookup.requests, "get", MagicMock(return_value=_Resp(200, meta))):
        facts = fetch_hf_facts("owner/model", None)
    assert facts["canonical_repo"] == "Owner/Model"


def test_lookup_keeps_a_bundle_only_named_like_it_out_of_the_matches(monkeypatch):
    named = {**BUNDLE, "linked": False}
    monkeypatch.setattr(hf_lookup, "fetch_community_bundles", _bundles(named))
    monkeypatch.setattr(hf_lookup, "_verified", lambda repos: {})
    offered = {
        "id": "id_community-moconnor/qwen4-35b-a3b-qb2-regen@p300x2",
        "hf_model_id": "moconnor/Qwen4-35B-A3B-QB2-ttq",
        "source": "community",
    }
    with patch.object(hf_lookup, "cached_hf_facts", return_value=dict(FACTS)):
        _, body = _lookup(QWEN4, lambda: [offered], None)
    assert body["matches"] == []
    assert [b["repo"] for b in body["elsewhere"]["community"]] == [BUNDLE["repo"]]
    assert body["elsewhere"]["community"][0]["linked"] is False


def test_verified_follows_tt_clis_rule(monkeypatch):
    from shared_config import community_model_config

    monkeypatch.setattr(
        community_model_config,
        "verified_bundle_repos",
        lambda: frozenset({"someone/curated-bundle"}),
    )
    assert hf_lookup._verified(
        ["Tenstorrent/copy", "Someone/Curated-Bundle", "someone/other"]
    ) == {
        "tenstorrent/copy": True,
        "someone/curated-bundle": True,
        "someone/other": False,
    }


def test_bundle_rows_mark_vllm_only_when_tagged():
    assert hf_lookup._bundle_row({"id": "a/b", "tags": ["vLLM", "p150x4"]}, True)["vllm"] is True
    assert hf_lookup._bundle_row({"id": "a/b", "tags": ["tt-dit-server"]}, True)["vllm"] is None
