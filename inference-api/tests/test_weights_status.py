# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Reading which models' weights are already in the host Hugging Face cache."""

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from weights_status import MAX_REPOS, repo_weights_state, valid_repo_id, weights_status  # noqa: E402

REPO = "owner/model"


def _repo(hf_home: Path, repo=REPO, legacy=False) -> Path:
    leaf = "models--" + repo.replace("/", "--")
    root = (hf_home / leaf) if legacy else (hf_home / "hub" / leaf)
    (root / "blobs").mkdir(parents=True)
    (root / "snapshots" / "abc123").mkdir(parents=True)
    return root


def _file(root: Path, name: str, size: int = 10, blob: str | None = None):
    """A snapshot file that links to its blob, as huggingface_hub lays them out."""
    blob_path = root / "blobs" / (blob or name.replace("/", "_"))
    blob_path.write_bytes(b"x" * size)
    target = root / "snapshots" / "abc123" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(os.path.relpath(blob_path, target.parent), target)
    return blob_path


def test_no_cache_entry_is_missing(tmp_path):
    assert repo_weights_state(tmp_path, REPO) == {"state": "missing", "bytes": 0}


def test_complete_download(tmp_path):
    root = _repo(tmp_path)
    _file(root, "config.json")
    _file(root, "model.safetensors", size=100)
    assert repo_weights_state(tmp_path, REPO) == {"state": "complete", "bytes": 110}


def test_legacy_layout_is_found(tmp_path):
    root = _repo(tmp_path, legacy=True)
    _file(root, "pytorch_model.bin")
    assert repo_weights_state(tmp_path, REPO)["state"] == "complete"


def test_config_only_is_missing(tmp_path):
    # a tokenizer or config fetched by something else isn't a download of the model
    root = _repo(tmp_path)
    _file(root, "config.json")
    _file(root, "tokenizer.json")
    assert repo_weights_state(tmp_path, REPO)["state"] == "missing"


def test_blob_still_being_written_is_partial(tmp_path):
    root = _repo(tmp_path)
    _file(root, "config.json")
    (root / "blobs" / "deadbeef.incomplete").write_bytes(b"x" * 50)
    assert repo_weights_state(tmp_path, REPO) == {"state": "partial", "bytes": 60}


def test_new_revision_downloading_over_a_complete_one_is_partial(tmp_path):
    root = _repo(tmp_path)
    _file(root, "model.safetensors")
    (root / "blobs" / "next.incomplete").write_bytes(b"x")
    assert repo_weights_state(tmp_path, REPO)["state"] == "partial"


def test_dangling_link_is_partial(tmp_path):
    root = _repo(tmp_path)
    _file(root, "model.safetensors").unlink()
    _file(root, "other.safetensors")
    assert repo_weights_state(tmp_path, REPO)["state"] == "partial"


def test_missing_shard_is_partial(tmp_path):
    root = _repo(tmp_path)
    _file(root, "model-00001-of-00002.safetensors")
    index = {"weight_map": {"a": "model-00001-of-00002.safetensors", "b": "model-00002-of-00002.safetensors"}}
    blob = root / "blobs" / "index"
    blob.write_text(json.dumps(index))
    os.symlink("../../blobs/index", root / "snapshots" / "abc123" / "model.safetensors.index.json")
    assert repo_weights_state(tmp_path, REPO)["state"] == "partial"
    _file(root, "model-00002-of-00002.safetensors")
    assert repo_weights_state(tmp_path, REPO)["state"] == "complete"


def test_diffusers_shards_in_subfolders(tmp_path):
    root = _repo(tmp_path)
    _file(root, "transformer/diffusion_pytorch_model-00001-of-00001.safetensors")
    blob = root / "blobs" / "index"
    blob.write_text(json.dumps({"weight_map": {"a": "diffusion_pytorch_model-00001-of-00001.safetensors"}}))
    os.symlink(
        "../../../blobs/index",
        root / "snapshots" / "abc123" / "transformer" / "diffusion_pytorch_model.safetensors.index.json",
    )
    assert repo_weights_state(tmp_path, REPO)["state"] == "complete"


def test_symlinks_into_a_shared_store_count(tmp_path):
    # huggingface_hub's shared Xet store leaves symlinks in the repo's blobs/
    root = _repo(tmp_path)
    shared = tmp_path / "hub" / "blobs" / "ab"
    shared.mkdir(parents=True)
    (shared / "hash").write_bytes(b"x" * 70)
    os.symlink(shared / "hash", root / "blobs" / "sha")
    os.symlink("../../blobs/sha", root / "snapshots" / "abc123" / "model.safetensors")
    assert repo_weights_state(tmp_path, REPO) == {"state": "complete", "bytes": 70}


@pytest.mark.parametrize(
    "repo_id",
    ["../etc", "owner/../x", "/abs/path", "a/b/c", "owner", "", "own er/x", "owner/.hidden", "-x/y"],
)
def test_bad_repo_ids_are_rejected(repo_id):
    assert not valid_repo_id(repo_id)


def test_status_skips_bad_ids_and_duplicates_and_caps(tmp_path):
    root = _repo(tmp_path)
    _file(root, "model.safetensors")
    result = weights_status(tmp_path, [REPO, REPO, "../etc", "other/repo"])
    assert result == {
        REPO: {"state": "complete", "bytes": 10},
        "other/repo": {"state": "missing", "bytes": 0},
    }
    many = [f"o/m{i}" for i in range(MAX_REPOS + 5)]
    assert len(weights_status(tmp_path, many)) == MAX_REPOS


def test_endpoint_reads_the_host_cache(tmp_path, monkeypatch):
    api = pytest.importorskip("api", reason="requires the tt-inference-server artifact on sys.path")
    from fastapi.testclient import TestClient

    root = _repo(tmp_path)
    _file(root, "model.safetensors")
    monkeypatch.setenv("HOST_HF_HOME", str(tmp_path))
    resp = TestClient(api.app).get("/weights-status", params=[("repo", REPO), ("repo", "../etc")])
    assert resp.status_code == 200
    assert resp.json() == {"weights": {REPO: {"state": "complete", "bytes": 10}}}
