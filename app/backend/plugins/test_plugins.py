# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Tests for the plugin system: manifest validation, registry/consent, settings,
service env templating and the HTTP views."""

import hashlib
import json
import os
import shutil
from pathlib import Path

import django
import pytest

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "api.settings")
django.setup()

from django.test import RequestFactory  # noqa: E402

from plugins import registry, services, settings_store, views  # noqa: E402
from plugins.manifest import ManifestError, parse_manifest  # noqa: E402

EXAMPLE = Path(__file__).resolve().parents[3] / "examples" / "plugins" / "hello-world"


def write_plugin(
    base: Path, manifest: str, plugin_id: str = "demo", files=("web/index.js",)
) -> Path:
    pdir = base / plugin_id
    pdir.mkdir(parents=True)
    (pdir / "plugin.toml").write_text(manifest)
    for rel in files:
        f = pdir / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("export default function Page() { return null }\n")
    return pdir


MINIMAL = """
schema_version = 1
[plugin]
id = "demo"
name = "Demo"
version = "1.0.0"

[[page]]
id = "main"
route = "/plugins/demo"
title = "Demo"
kind = "module"
entry = "web/index.js"

[[service]]
id = "svc"
image = "example/svc:1.0"
container_port = 8080
volumes = { "tt_plugin_demo_data" = "/data" }
env = { GREETING = "{settings.greeting}", FLAG = "{settings.loud}" }

[[setting]]
key = "greeting"
type = "string"
default = "hi"

[[setting]]
key = "loud"
type = "bool"
default = true

[[setting]]
key = "token"
type = "secret"
"""


def enable(base: Path, pdir: Path) -> None:
    sha = hashlib.sha256((pdir / "plugin.toml").read_bytes()).hexdigest()
    lock_path = base / "plugins.lock.json"
    lock = json.loads(lock_path.read_text()) if lock_path.exists() else {"plugins": {}}
    lock["plugins"][pdir.name] = {"enabled": True, "manifest_sha256": sha, "images": []}
    lock_path.write_text(json.dumps(lock))


@pytest.fixture
def plugins_dir(tmp_path, monkeypatch):
    base = tmp_path / "plugins"
    base.mkdir()
    monkeypatch.setenv("TT_STUDIO_PLUGINS_DIR", str(base))
    monkeypatch.setenv("INTERNAL_PERSISTENT_STORAGE_VOLUME", str(tmp_path / "vol"))
    registry.reset_for_tests()
    yield base
    registry.reset_for_tests()


# --- manifest ---------------------------------------------------------------


class TestManifest:
    def test_example_plugin_is_valid(self, tmp_path):
        if not (EXAMPLE / "web" / "dist" / "index.js").exists():
            pytest.skip("example page not built")
        m = parse_manifest(EXAMPLE)
        assert m.id == "hello-world"
        assert [p.route for p in m.pages] == ["/plugins/hello-world"]
        assert m.backend.django_app == "hello_world"

    def test_minimal(self, tmp_path):
        m = parse_manifest(write_plugin(tmp_path, MINIMAL))
        assert m.images == ["example/svc:1.0"]
        assert m.setting("loud").default is True

    @pytest.mark.parametrize(
        "patch, message",
        [
            # Plugins cannot ask for hardware or define models: unknown keys fail.
            (
                (
                    "container_port = 8080",
                    'container_port = 8080\ndevices = ["/dev/tenstorrent"]',
                ),
                "unknown key(s) devices",
            ),
            (
                ("container_port = 8080", "container_port = 8080\nchips_required = 1"),
                "unknown key(s) chips_required",
            ),
            (
                ("[plugin]", '[[model_type]]\nid = "x"\n[plugin]'),
                "unknown key(s) model_type",
            ),
            (("example/svc:1.0", "example/svc:latest"), "':latest' is not allowed"),
            (("example/svc:1.0", "example/svc"), "pin a tag"),
            (('"tt_plugin_demo_data"', '"/var/run/docker.sock"'), "named volume"),
            (('"tt_plugin_demo_data"', '"tt_plugin_other_data"'), "named volume"),
            (('route = "/plugins/demo"', 'route = "/chat"'), "reserved"),
            (('route = "/plugins/demo"', 'route = "/plugins/:id"'), "static path"),
            (
                ('entry = "web/index.js"', 'entry = "../../etc/passwd"'),
                "relative path inside",
            ),
            (('entry = "web/index.js"', 'entry = "web/missing.js"'), "file not found"),
            (("{settings.greeting}", "{settings.nope}"), "not a declared setting"),
            (('id = "demo"', 'id = "other"'), "must match its directory name"),
            (("schema_version = 1", "schema_version = 2"), "not supported"),
        ],
    )
    def test_rejects(self, tmp_path, patch, message):
        old, new = patch
        assert old in MINIMAL
        with pytest.raises(
            ManifestError, match=message.replace("(", r"\(").replace(")", r"\)")
        ):
            parse_manifest(write_plugin(tmp_path, MINIMAL.replace(old, new, 1)))

    def test_iframe_page_needs_a_declared_service(self, tmp_path):
        bad = MINIMAL.replace(
            'kind = "module"\nentry = "web/index.js"',
            'kind = "iframe"\nentry = "svc:nope/"',
        )
        with pytest.raises(ManifestError, match="unknown service"):
            parse_manifest(write_plugin(tmp_path, bad))
        good = MINIMAL.replace(
            'kind = "module"\nentry = "web/index.js"',
            'kind = "iframe"\nentry = "svc:svc/ui"',
        )
        page = parse_manifest(write_plugin(tmp_path / "ok", good)).pages[0]
        assert page.iframe_target == ("svc", "ui")


# --- registry / consent -------------------------------------------------------


class TestRegistry:
    def test_only_enabled_plugins_load(self, plugins_dir):
        write_plugin(plugins_dir, MINIMAL)
        assert registry.get_plugins() == []

    def test_enabled_plugin_loads(self, plugins_dir):
        enable(plugins_dir, write_plugin(plugins_dir, MINIMAL))
        (plugin,) = registry.get_plugins()
        assert plugin.loaded and plugin.manifest.name == "Demo"

    def test_manifest_changed_after_consent_is_not_loaded(self, plugins_dir):
        pdir = write_plugin(plugins_dir, MINIMAL)
        enable(plugins_dir, pdir)
        (pdir / "plugin.toml").write_text(MINIMAL.replace("1.0.0", "1.0.1"))
        (plugin,) = registry.get_plugins()
        assert not plugin.loaded and "changed since it was enabled" in plugin.error

    def test_incompatible_host_api(self, plugins_dir):
        enable(
            plugins_dir,
            write_plugin(
                plugins_dir,
                MINIMAL.replace(
                    'version = "1.0.0"', 'version = "1.0.0"\nhost_api = "^2"'
                ),
            ),
        )
        (plugin,) = registry.get_plugins()
        assert "host API ^2" in plugin.error

    def test_enabled_but_missing(self, plugins_dir):
        (plugins_dir / "plugins.lock.json").write_text(
            json.dumps({"plugins": {"ghost": {"enabled": True}}})
        )
        (plugin,) = registry.get_plugins()
        assert "not installed" in plugin.error


# --- settings + service env ---------------------------------------------------


class TestSettings:
    def test_defaults_update_and_secret_masking(self, plugins_dir):
        manifest = parse_manifest(write_plugin(plugins_dir, MINIMAL))
        assert settings_store.public_view(manifest) == {
            "values": {"greeting": "hi", "loud": True},
            "secrets_set": [],
        }

        view, errors = settings_store.update(
            manifest, {"greeting": "yo", "token": "s3cret"}
        )
        assert not errors
        assert view == {
            "values": {"greeting": "yo", "loud": True},
            "secrets_set": ["token"],
        }
        assert settings_store.get_values(manifest)["token"] == "s3cret"

    def test_rejects_bad_values_atomically(self, plugins_dir):
        manifest = parse_manifest(write_plugin(plugins_dir, MINIMAL))
        _, errors = settings_store.update(
            manifest, {"greeting": "ok", "loud": "yes", "nope": 1}
        )
        assert set(errors) == {"loud", "nope"}
        assert settings_store.get_values(manifest)["greeting"] == "hi"

    def test_render_env(self, plugins_dir):
        manifest = parse_manifest(write_plugin(plugins_dir, MINIMAL))
        settings_store.update(manifest, {"greeting": "hello there"})
        env = services.render_env(manifest, manifest.service("svc"))
        assert env == {"GREETING": "hello there", "FLAG": "true"}


# --- views ----------------------------------------------------------------------


class TestViews:
    def setup_method(self):
        self.rf = RequestFactory()

    def test_list(self, plugins_dir):
        enable(plugins_dir, write_plugin(plugins_dir, MINIMAL))
        body = json.loads(views.plugin_list(self.rf.get("/plugins/")).content)
        assert body["host_api"] == registry.HOST_API_VERSION
        (p,) = body["plugins"]
        assert p["status"] == "loaded"
        assert p["pages"][0]["entry_url"] == "/plugins-api/demo/assets/web/index.js"
        assert p["services"] == [{"id": "svc", "status": "stopped", "message": None}]
        assert {s["key"] for s in p["settings"]} == {"greeting", "loud", "token"}

    def test_asset_serving_is_confined(self, plugins_dir):
        pdir = write_plugin(
            plugins_dir, MINIMAL, files=("web/index.js", "backend/secret.py", ".env")
        )
        enable(plugins_dir, pdir)
        ok = views.plugin_asset(self.rf.get("/"), "demo", "web/index.js")
        assert ok.status_code == 200 and ok["Content-Type"] == "text/javascript"
        from django.http import Http404

        for path in (
            "plugin.toml",
            "backend/secret.py",
            ".env",
            "../plugins.lock.json",
            "web/../../plugins.lock.json",
        ):
            with pytest.raises(Http404):
                views.plugin_asset(self.rf.get("/"), "demo", path)

    def test_disabled_plugin_assets_404(self, plugins_dir):
        write_plugin(plugins_dir, MINIMAL)
        from django.http import Http404

        with pytest.raises(Http404):
            views.plugin_asset(self.rf.get("/"), "demo", "web/index.js")

    def test_settings_roundtrip(self, plugins_dir, monkeypatch):
        enable(plugins_dir, write_plugin(plugins_dir, MINIMAL))
        restarted = []
        monkeypatch.setattr(
            services, "restart_services", lambda p: restarted.append(p.id)
        )
        req = self.rf.patch(
            "/",
            data=json.dumps({"values": {"greeting": "hey"}}),
            content_type="application/json",
        )
        resp = views.plugin_settings(req, "demo")
        assert resp.status_code == 200
        assert json.loads(resp.content)["values"]["greeting"] == "hey"
        assert restarted == ["demo"]

        bad = self.rf.patch(
            "/",
            data=json.dumps({"values": {"loud": 3}}),
            content_type="application/json",
        )
        assert views.plugin_settings(bad, "demo").status_code == 400


def test_example_backend_mounts(plugins_dir):
    """The example's Django app imports and exposes its route through the SDK."""
    if not (EXAMPLE / "web" / "dist" / "index.js").exists():
        pytest.skip("example page not built")
    shutil.copytree(
        EXAMPLE,
        plugins_dir / "hello-world",
        ignore=shutil.ignore_patterns("node_modules"),
    )
    enable(plugins_dir, plugins_dir / "hello-world")
    from plugins.django_integration import plugin_installed_apps, plugin_urlpatterns

    assert plugin_installed_apps() == ["hello_world"]
    (pattern,) = plugin_urlpatterns()
    assert str(pattern.pattern) == "plugins/hello-world/api/"
    from hello_world import views as hello_views

    body = json.loads(hello_views.hello(RequestFactory().get("/")).content)
    assert body == {
        "plugin": "hello-world",
        "message": "Hello from a TT-Studio plugin",
        "api_token_set": False,
    }


# --- metadata, model requirements, installed list, catalog --------------------------------------------

WITH_MODEL = (
    MINIMAL.replace(
        'version = "1.0.0"',
        'version = "1.0.0"\npublisher = "Acme"\ntags = ["3d"]\nlicense = "MIT"',
    )
    + """
[[model]]
id = "gen"
repo = "acme/gen-blackhole"
model_type = "mesh_generation"
size_hint = "2 GB"
description = "the generator"

[[model]]
id = "extra"
repo = "acme/extra"
required = false
pull = "manual"
"""
)


class TestModelsAndCatalog:
    def test_model_requirements_parse(self, tmp_path):
        m = parse_manifest(write_plugin(tmp_path, WITH_MODEL))
        assert [(x.repo, x.required, x.pull) for x in m.models] == [
            ("acme/gen-blackhole", True, "on_enable"),
            ("acme/extra", False, "manual"),
        ]
        assert m.publisher == "Acme" and m.tags == ("3d",)
        from plugins.manifest import describe_grants

        grants = describe_grants(m)
        assert any(
            "acme/gen-blackhole" in g and "not by the plugin" in g for g in grants
        )

    @pytest.mark.parametrize(
        "patch, message",
        [
            (('repo = "acme/extra"', 'repo = "not a repo"'), "Hugging Face repo id"),
            (('pull = "manual"', 'pull = "always"'), "pull: must be one of"),
            (('id = "extra"', 'id = "gen"'), "duplicate id"),
            (
                ('id = "extra"', 'id = "extra"\nrevision = "abc"'),
                "unknown key(s) revision",
            ),
            (('id = "demo"', 'id = "catalog"'), "reserved"),
            (('tags = ["3d"]', 'tags = "3d"'), "plugin.tags"),
        ],
    )
    def test_model_and_metadata_validation(self, tmp_path, patch, message):
        old, new = patch
        assert old in WITH_MODEL
        name = "catalog" if new.startswith('id = "catalog"') else "demo"
        text = WITH_MODEL.replace(old, new, 1)
        with pytest.raises(
            ManifestError, match=message.replace("(", r"\(").replace(")", r"\)")
        ):
            parse_manifest(write_plugin(tmp_path, text, plugin_id=name))

    def test_installed_list_states(self, plugins_dir):
        enable(plugins_dir, write_plugin(plugins_dir, MINIMAL))  # demo: enabled
        write_plugin(
            plugins_dir, MINIMAL.replace("demo", "off"), plugin_id="off"
        )  # installed only
        changed = write_plugin(plugins_dir, MINIMAL.replace("demo", "chg"), plugin_id="chg")
        enable(plugins_dir, changed)
        (changed / "plugin.toml").write_text(
            MINIMAL.replace("demo", "chg").replace("1.0.0", "1.0.1")
        )
        states = {p.id: p.state for p in registry.list_installed()}
        assert states == {"demo": "loaded", "off": "disabled", "chg": "changed"}
        # disabled and changed plugins never load
        assert [p.id for p in registry.get_plugins() if p.loaded] == ["demo"]

    def test_list_view_reports_model_install_records(self, plugins_dir):
        pdir = write_plugin(plugins_dir, WITH_MODEL)
        enable(plugins_dir, pdir)
        lock = json.loads((plugins_dir / "plugins.lock.json").read_text())
        lock["plugins"]["demo"]["models"] = {
            "acme/gen-blackhole": {
                "status": "installed",
                "detail": "pulled (abc)",
                "at": "2026-12-08T00:00:00+00:00",
            }
        }
        (plugins_dir / "plugins.lock.json").write_text(json.dumps(lock))
        body = json.loads(views.plugin_list(RequestFactory().get("/plugins/")).content)
        (p,) = body["plugins"]
        assert p["publisher"] == "Acme" and p["contributes"]["models"] == 2
        assert [m["install"]["status"] for m in p["models"]] == [
            "installed",
            "not_installed",
        ]
        assert p["commands"]["pull_models"].endswith("plugin models demo --pull")

    def test_catalog_merges_bundled_local_and_installed(self, plugins_dir):
        (plugins_dir / "catalog.local.json").write_text(
            json.dumps(
                {
                    "items": [
                        {
                            "id": "local-one",
                            "name": "Local One",
                            "source": {"type": "path", "location": "/src/local-one"},
                        },
                    ]
                }
            )
        )
        write_plugin(plugins_dir, WITH_MODEL)  # installed, not enabled
        from plugins import catalog

        items = {i["id"]: i for i in catalog.listing()}
        assert items["demo"]["installed"] and not items["demo"]["enabled"]
        assert items["demo"]["install_commands"] == ["python run.py plugin enable demo"]
        assert items["demo"]["models"][0]["repo"] == "acme/gen-blackhole"
        assert items["local-one"]["install_commands"] == [
            "python run.py plugin add /src/local-one",
            "python run.py plugin enable local-one",
        ]
        assert (
            items["hello-world"]["available"]
            and not items["benchmark-runner"]["available"]
        )
        assert items["benchmark-runner"]["install_commands"] == []
        assert list(items)[0] == "demo"  # installed first

    def test_icon_route_serves_disabled_plugins_icon_only(self, plugins_dir):
        text = MINIMAL.replace(
            'version = "1.0.0"', 'version = "1.0.0"\nicon = "web/index.js"'
        )
        write_plugin(plugins_dir, text)
        resp = views.plugin_icon(RequestFactory().get("/"), "demo")
        assert resp.status_code == 200
        from django.http import Http404

        with pytest.raises(Http404):
            views.plugin_icon(RequestFactory().get("/"), "missing")
