# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Tests for reading tt-cli's released catalog on the host."""

import json
import os
import stat
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import tt_cli_catalog  # noqa: E402
from tt_cli_catalog import catalog_matches, load_catalog, lookup  # noqa: E402

QWEN = {
    "name": "Qwen3-32B",
    "engines": ["vLLM"],
    "hf_repo": "Qwen/Qwen3-32B",
    "devices": {
        "p300x2": {"supported": True, "status": "FUNCTIONAL"},
        "p150x4": {"supported": True, "status": "COMPLETE"},
        "n150": {"supported": False, "status": "EXPERIMENTAL"},
    },
}
LLAMA = {"name": "Llama-3.1-8B", "hf_repo": "meta-llama/Llama-3.1-8B", "hardware": ["n150"]}


@pytest.fixture(autouse=True)
def _fresh_cache():
    tt_cli_catalog.clear_cache()
    yield
    tt_cli_catalog.clear_cache()


def test_matches_by_repo_case_insensitively():
    rows = catalog_matches("qwen/QWEN3-32b", [QWEN, LLAMA])
    assert [r["name"] for r in rows] == ["Qwen3-32B"]


def test_boards_skip_unsupported_devices_and_status_is_the_best():
    (row,) = catalog_matches("Qwen/Qwen3-32B", [QWEN])
    assert row["boards"] == ["p300x2", "p150x4"]
    assert row["status"] == "COMPLETE"
    assert row["vllm"] is True


def test_status_ignores_unsupported_devices():
    model = {
        "name": "M",
        "hf_repo": "a/b",
        "devices": {
            "n150": {"supported": False, "status": "COMPLETE"},
            "p150": {"supported": True, "status": "EXPERIMENTAL"},
        },
    }
    (row,) = catalog_matches("a/b", [model])
    assert row["status"] == "EXPERIMENTAL"


def test_boards_fall_back_to_hardware_list():
    (row,) = catalog_matches("meta-llama/Llama-3.1-8B", [LLAMA])
    assert row["boards"] == ["n150"]
    assert row["status"] is None
    assert row["vllm"] is False


def test_rows_without_a_repo_or_name_are_ignored():
    assert catalog_matches("a/b", [{"name": "x"}, {"hf_repo": "a/b"}, "junk"]) == []


def test_lookup_reports_unavailable_without_tt_cli():
    body = lookup("Qwen/Qwen3-32B", load=lambda: [QWEN], find=lambda: None)
    assert body == {"available": False, "models": []}


def test_lookup_reports_unknown_when_tt_cli_fails():
    body = lookup("Qwen/Qwen3-32B", load=lambda: None, find=lambda: "/bin/tt")
    assert body == {"available": None, "models": []}


def test_lookup_returns_matches():
    body = lookup("Qwen/Qwen3-32B", load=lambda: [QWEN], find=lambda: "/bin/tt")
    assert body["available"] is True
    assert [m["name"] for m in body["models"]] == ["Qwen3-32B"]


@pytest.mark.parametrize("repo", ["", "nope", "../etc/passwd", "a/b/c", "a/..", "x" * 200 + "/y"])
def test_lookup_rejects_bad_repo_ids(repo):
    with pytest.raises(ValueError):
        lookup(repo, load=lambda: [QWEN])


def test_load_catalog_caches_by_path_and_time():
    calls = []
    clock = [0.0]

    def run(tt):
        calls.append(tt)
        return [QWEN]

    def load():
        return load_catalog(find=lambda: "/bin/tt", run=run, now=lambda: clock[0])

    assert load() == [QWEN]
    assert load() == [QWEN]
    assert len(calls) == 1
    clock[0] += tt_cli_catalog.CACHE_TTL_S + 1
    load()
    assert len(calls) == 2


def test_load_catalog_retries_a_failure_only_after_a_while():
    calls = []
    clock = [0.0]

    def run(tt):
        calls.append(tt)
        return None

    def load():
        return load_catalog(find=lambda: "/bin/tt", run=run, now=lambda: clock[0])

    assert load() is None
    assert load() is None
    assert len(calls) == 1
    clock[0] += tt_cli_catalog.FAILURE_TTL_S + 1
    load()
    assert len(calls) == 2


def test_load_catalog_without_tt_cli():
    assert load_catalog(find=lambda: None, run=lambda tt: [QWEN]) is None


def _script(tmp_path, body):
    path = tmp_path / "tt"
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


def test_run_list_reads_tt_cli_json(tmp_path):
    payload = json.dumps({"models": [QWEN, "junk"]})
    tt = _script(tmp_path, f"cat <<'EOF'\n{payload}\nEOF\n")
    assert tt_cli_catalog._run_list(tt) == [QWEN]


def test_run_list_rejects_another_programs_output(tmp_path):
    assert tt_cli_catalog._run_list(_script(tmp_path, "echo hello\n")) is None


def test_run_list_rejects_a_failing_command(tmp_path):
    assert tt_cli_catalog._run_list(_script(tmp_path, "exit 3\n")) is None


def test_find_tt_cli_honours_the_override(tmp_path, monkeypatch):
    tt = _script(tmp_path, "exit 0\n")
    monkeypatch.setenv(tt_cli_catalog.TT_CLI_ENV, tt)
    assert tt_cli_catalog.find_tt_cli() == tt
    monkeypatch.setenv(tt_cli_catalog.TT_CLI_ENV, os.path.join(tmp_path, "missing"))
    assert tt_cli_catalog.find_tt_cli() is None


def test_endpoint(monkeypatch):
    pytest.importorskip("fastapi.testclient")
    api = pytest.importorskip("api")
    from fastapi.testclient import TestClient

    monkeypatch.setattr(
        tt_cli_catalog.lookup, "__defaults__", (lambda: [QWEN], lambda: "/bin/tt")
    )
    client = TestClient(api.app)
    ok = client.get("/tt-cli/catalog", params={"repo": "Qwen/Qwen3-32B"})
    assert ok.status_code == 200
    assert ok.json()["models"][0]["name"] == "Qwen3-32B"
    assert client.get("/tt-cli/catalog", params={"repo": "../x"}).status_code == 400
