# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Tests for `run.py plugin …` (tt_setup/plugins.py) and docker-control's plugin
container policy (docker-control-service/plugin_policy.py)."""

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from tt_setup import plugins as cli

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "plugins" / "hello-world"


def _load_policy():
    spec = importlib.util.spec_from_file_location(
        "plugin_policy", ROOT / "docker-control-service" / "plugin_policy.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


policy = _load_policy()


@pytest.fixture
def plugins_home(tmp_path, monkeypatch):
    base = tmp_path / "plugins"
    monkeypatch.setattr(cli, "PLUGINS_DIR", base)
    monkeypatch.setattr(cli, "LOCK_PATH", base / "plugins.lock.json")
    restarts = []
    monkeypatch.setattr(cli, "_restart_backend", lambda: restarts.append(1))
    monkeypatch.setattr(cli, "confirm", lambda *a, **k: True)
    return SimpleNamespace(base=base, restarts=restarts)


needs_example = pytest.mark.skipif(
    not (EXAMPLE / "web" / "dist" / "index.js").exists(),
    reason="example page not built",
)


@needs_example
def test_add_enable_disable_remove(plugins_home, monkeypatch):
    monkeypatch.setattr(cli, "_bundle_installed", lambda repo: "rev")  # the example's model bundle: never pull in tests
    monkeypatch.setattr(
        cli.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="", returncode=0)
    )

    assert cli.add(str(EXAMPLE)) == 0
    assert (plugins_home.base / "hello-world" / "plugin.toml").is_file()
    assert not (plugins_home.base / "hello-world" / "web" / "node_modules").exists()
    assert cli.add(str(EXAMPLE)) == 1  # already installed
    assert cli.add(str(EXAMPLE), force=True) == 0

    assert cli.enable("hello-world") == 0
    entry = json.loads(cli.LOCK_PATH.read_text())["plugins"]["hello-world"]
    assert entry["enabled"] and entry["images"] == ["traefik/whoami:v1.10.1"]
    assert entry["manifest_sha256"] == cli._sha256(plugins_home.base / "hello-world")
    assert plugins_home.restarts == [1]

    assert cli.disable("hello-world") == 0
    assert (
        json.loads(cli.LOCK_PATH.read_text())["plugins"]["hello-world"]["enabled"]
        is False
    )

    assert cli.remove("hello-world") == 0
    assert not (plugins_home.base / "hello-world").exists()
    assert "hello-world" not in json.loads(cli.LOCK_PATH.read_text())["plugins"]


def test_enable_declined_writes_nothing(plugins_home, monkeypatch, tmp_path):
    src = tmp_path / "src" / "demo"
    src.mkdir(parents=True)
    (src / "plugin.toml").write_text(
        'schema_version = 1\n[plugin]\nid = "demo"\nname = "Demo"\nversion = "1"\n'
    )
    assert cli.add(str(src)) == 0
    monkeypatch.setattr(cli, "confirm", lambda *a, **k: False)
    assert cli.enable("demo") == 1
    assert (
        not cli.LOCK_PATH.exists()
        or "demo" not in json.loads(cli.LOCK_PATH.read_text())["plugins"]
    )


def test_add_rejects_invalid_manifest(plugins_home, tmp_path):
    src = tmp_path / "src" / "bad"
    src.mkdir(parents=True)
    (src / "plugin.toml").write_text(
        'schema_version = 1\n[plugin]\nid = "bad"\nname = "Bad"\nversion = "1"\nprivileged = true\n'
    )
    assert cli.add(str(src)) == 1
    assert not (plugins_home.base / "bad").exists()


# --- docker-control policy ------------------------------------------------------


def _request(**overrides):
    base = {
        "name": "tt_plugin_hello-world_echo",
        "image": "traefik/whoami:v1.10.1",
        "privileged": False,
        "devices": [],
        "cap_add": [],
        "ports": {},
        "volumes": {},
        "user": None,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


@pytest.fixture
def lock(tmp_path, monkeypatch):
    monkeypatch.setenv("TT_STUDIO_PLUGINS_DIR", str(tmp_path))
    (tmp_path / "plugins.lock.json").write_text(
        json.dumps(
            {
                "plugins": {
                    "hello-world": {
                        "enabled": True,
                        "images": ["traefik/whoami:v1.10.1"],
                    },
                    "off": {"enabled": False, "images": ["evil/image:1"]},
                }
            }
        )
    )


def test_policy_allows_approved_service(lock):
    policy.validate_plugin_container(_request())
    policy.validate_plugin_container(
        _request(volumes={"tt_plugin_hello-world_data": "/data"})
    )


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"image": "traefik/whoami:v9"}, "not an approved image"),
        (
            {"name": "tt_plugin_off_x", "image": "evil/image:1"},
            "does not belong to an enabled plugin",
        ),
        ({"name": "tt_plugin_unknown_x"}, "does not belong to an enabled plugin"),
        ({"devices": ["/dev/tenstorrent/0:/dev/tenstorrent/0"]}, "devices"),
        ({"privileged": True}, "privileged"),
        ({"cap_add": ["SYS_ADMIN"]}, "added capabilities"),
        ({"ports": {"80/tcp": 8080}}, "host ports"),
        ({"volumes": {"/var/run/docker.sock": "/sock"}}, "volume"),
        ({"volumes": {"tt_plugin_other_data": "/d"}}, "volume"),
    ],
)
def test_policy_rejects(lock, overrides, message):
    with pytest.raises(ValueError, match=message):
        policy.validate_plugin_container(_request(**overrides))


def test_plugin_images_never_widen_core_allowlist(lock):
    ok, _ = policy.image_allowed_for(
        "some_model", "traefik/whoami:v1.10.1", ["ghcr.io/tenstorrent/"]
    )
    assert not ok
    ok, _ = policy.image_allowed_for(
        "some_model", "ghcr.io/tenstorrent/x:1", ["ghcr.io/tenstorrent/"]
    )
    assert ok


# --- model bundles and the local catalog --------------------------------------------------------------


def _write_src(tmp_path, name, extra=""):
    src = tmp_path / "src" / name
    src.mkdir(parents=True)
    (src / "plugin.toml").write_text(
        f'schema_version = 1\n[plugin]\nid = "{name}"\nname = "N"\nversion = "1"\n'
        + extra
    )
    return src


MODELS = """
[[model]]
id = "a"
repo = "acme/a"

[[model]]
id = "b"
repo = "acme/b"
required = false
pull = "manual"
"""


def test_enable_pulls_on_enable_models_and_records(plugins_home, monkeypatch, tmp_path):
    src = _write_src(tmp_path, "mdl", MODELS)
    assert cli.add(str(src)) == 0
    pulled = []
    monkeypatch.setattr(cli, "_bundle_installed", lambda repo: None)
    monkeypatch.setattr(
        cli,
        "_pull_model",
        lambda m: pulled.append(m.repo)
        or {"status": "installed", "detail": "pulled (x)", "at": "t"},
    )
    assert cli.enable("mdl", yes=True) == 0
    assert pulled == ["acme/a"]  # the manual one is not pulled at enable
    models = json.loads(cli.LOCK_PATH.read_text())["plugins"]["mdl"]["models"]
    assert models["acme/a"]["status"] == "installed"
    assert models["acme/b"]["status"] == "skipped"


def test_failed_pull_does_not_undo_enable(plugins_home, monkeypatch, tmp_path):
    src = _write_src(tmp_path, "mdl2", MODELS)
    assert cli.add(str(src)) == 0
    monkeypatch.setattr(cli, "_bundle_installed", lambda repo: None)
    monkeypatch.setattr(
        cli,
        "_pull_model",
        lambda m: {"status": "failed", "detail": "401 gated", "at": "t"},
    )
    assert cli.enable("mdl2", yes=True) == 0
    entry = json.loads(cli.LOCK_PATH.read_text())["plugins"]["mdl2"]
    assert entry["enabled"] and entry["models"]["acme/a"]["status"] == "failed"


def test_skip_models_and_models_command(plugins_home, monkeypatch, tmp_path):
    src = _write_src(tmp_path, "mdl3", MODELS)
    assert cli.add(str(src)) == 0
    monkeypatch.setattr(
        cli, "_pull_model", lambda m: (_ for _ in ()).throw(AssertionError("no pull"))
    )
    assert cli.enable("mdl3", yes=True, skip_models=True) == 0
    monkeypatch.setattr(
        cli, "_bundle_installed", lambda repo: "abc123" if repo == "acme/a" else None
    )
    assert cli.models("mdl3") == 0
    models = json.loads(cli.LOCK_PATH.read_text())["plugins"]["mdl3"]["models"]
    assert (
        models["acme/a"]["status"] == "installed"
        and models["acme/b"]["status"] == "not_installed"
    )
    monkeypatch.setattr(
        cli,
        "_pull_model",
        lambda m: {"status": "installed", "detail": "pulled", "at": "t"},
    )
    assert cli.models("mdl3", pull=True) == 0  # --pull includes the manual one
    models = json.loads(cli.LOCK_PATH.read_text())["plugins"]["mdl3"]["models"]
    assert models["acme/b"]["status"] == "installed"


def test_add_remembers_source_in_local_catalog(plugins_home, tmp_path):
    src = _write_src(tmp_path, "cat1")
    assert cli.add(str(src)) == 0
    items = json.loads((plugins_home.base / "catalog.local.json").read_text())["items"]
    assert items[0]["id"] == "cat1" and items[0]["source"] == {
        "type": "path",
        "location": str(src.resolve()),
    }
