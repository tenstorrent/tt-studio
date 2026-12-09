# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""``plugin.toml`` schema and validation.

Pure Python (stdlib only) on purpose: ``api/settings.py`` reads manifests before
Django is configured, to decide which plugin Django apps to install.

Validation is strict. Unknown keys are errors at every level, so a manifest cannot
smuggle in something the schema doesn't grant (``devices``, ``chips_required``,
``privileged``, a model type). Plugins do not define or serve models: see
dev-docs/plugin-system-design.md.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

SCHEMA_VERSION = 1
MANIFEST_NAME = "plugin.toml"

PLUGIN_ID_RE = re.compile(r"^[a-z][a-z0-9-]{1,40}$")
SUB_ID_RE = re.compile(r"^[a-z][a-z0-9-]{0,40}$")
SETTING_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,40}$")
PY_MODULE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
HF_REPO_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}/[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$"
)
MODEL_PULL = ("on_enable", "manual")
# Plugin ids that would collide with the plugin API's own routes (/plugins/catalog/, …).
RESERVED_IDS = frozenset({"catalog", "icon", "assets", "settings", "svc", "api"})
TEMPLATE_RE = re.compile(r"\{settings\.([a-z][a-z0-9_]*)\}")

PAGE_KINDS = ("module", "iframe")
NAV_KINDS = ("sidebar", "demo", "none")
SETTING_TYPES = ("string", "int", "float", "bool", "secret")

# Core frontend routes a plugin page may not take over. Plugin pages normally live
# under /plugins/<id>/…, but any free route is accepted.
RESERVED_ROUTE_PREFIXES = (
    "/chat",
    "/models-deployed",
    "/deployments",
    "/register-model",
    "/rag-management",
    "/rag-admin",
    "/logs",
    "/object-detection",
    "/face-recognition",
    "/deployed-home",
    "/image-generation",
    "/voice-agent",
    "/voice-pipeline",
    "/speech-to-text",
    "/api-info",
    "/deployment-history",
    "/tts",
    "/embedding",
    "/workflows",
    "/canvas",
    "/video-generation",
    "/training",
    "/apps",
    "/welcome",
    "/settings",
    "/host",
    "/plugins-api",
    "/models-api",
    "/docker-api",
    "/board-api",
    "/logs-api",
    "/settings-api",
    "/ws-api",
    "/up",
)


class ManifestError(ValueError):
    """A manifest that can't be loaded. The message is shown to the user."""


@dataclass(frozen=True)
class PageSpec:
    id: str
    route: str
    title: str
    kind: str
    entry: str
    nav: str = "sidebar"
    icon: str | None = None
    model_types: tuple[str, ...] = ()

    @property
    def iframe_target(self) -> tuple[str, str]:
        """(service id, path) for an iframe page's ``svc:<service>/<path>`` entry."""
        service, _, rest = self.entry.removeprefix("svc:").partition("/")
        return service, rest


@dataclass(frozen=True)
class ServiceSpec:
    id: str
    image: str
    container_port: int
    health_path: str = "/"
    volumes: dict[str, str] = field(default_factory=dict)
    env: dict[str, str] = field(default_factory=dict)
    command: str | None = None
    ready_timeout_s: int = 180


@dataclass(frozen=True)
class SettingSpec:
    key: str
    type: str
    label: str
    default: Any = None
    description: str | None = None

    @property
    def secret(self) -> bool:
        return self.type == "secret"


@dataclass(frozen=True)
class BackendSpec:
    django_app: str


@dataclass(frozen=True)
class ModelSpec:
    """A model the plugin needs, as a tt-model-manager bundle on the Hugging Face Hub.

    Plugins don't serve or define models: TT-Studio's model path deploys them. This only lets a plugin say which
    bundle it works with, so `run.py plugin enable` can pull it as an install step and the UI can show its state.
    """

    id: str
    repo: str
    description: str = ""
    model_type: str | None = None
    required: bool = True
    with_weights: bool = False
    pull: str = "on_enable"
    size_hint: str | None = None


@dataclass(frozen=True)
class Manifest:
    id: str
    name: str
    version: str
    description: str = ""
    homepage: str | None = None
    tt_studio: str | None = None
    host_api: str = "^1"
    pages: tuple[PageSpec, ...] = ()
    services: tuple[ServiceSpec, ...] = ()
    settings: tuple[SettingSpec, ...] = ()
    backend: BackendSpec | None = None
    models: tuple[ModelSpec, ...] = ()
    publisher: str | None = None
    icon: str | None = None
    tags: tuple[str, ...] = ()
    license: str | None = None

    def service(self, service_id: str) -> ServiceSpec | None:
        return next((s for s in self.services if s.id == service_id), None)

    def setting(self, key: str) -> SettingSpec | None:
        return next((s for s in self.settings if s.key == key), None)

    @property
    def images(self) -> list[str]:
        return sorted({s.image for s in self.services})


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _check_keys(
    where: str, table: dict[str, Any], allowed: set, required: set = frozenset()
) -> None:
    if not isinstance(table, dict):
        raise ManifestError(f"{where}: expected a table")
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise ManifestError(f"{where}: unknown key(s) {', '.join(unknown)}")
    missing = sorted(required - set(table))
    if missing:
        raise ManifestError(f"{where}: missing required key(s) {', '.join(missing)}")


def _str(where: str, value: Any, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise ManifestError(f"{where}: expected a non-empty string")
    return value


def _rel_file(where: str, plugin_dir: Path, rel: str) -> str:
    """A path inside the plugin dir that exists. Returns it normalised."""
    p = PurePosixPath(_str(where, rel))
    if p.is_absolute() or ".." in p.parts:
        raise ManifestError(f"{where}: must be a relative path inside the plugin")
    target = (plugin_dir / p).resolve()
    if not target.is_relative_to(plugin_dir.resolve()):
        raise ManifestError(f"{where}: escapes the plugin directory")
    if not target.is_file():
        raise ManifestError(f"{where}: file not found: {p}")
    return str(p)


def _list_of(where: str, value: Any) -> list:
    if not isinstance(value, list):
        raise ManifestError(f"{where}: expected an array of tables")
    return value


def _str_map(where: str, value: Any) -> dict[str, str]:
    if not isinstance(value, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in value.items()
    ):
        raise ManifestError(f"{where}: expected a table of strings")
    return dict(value)


def _unique(where: str, ids: list[str]) -> None:
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        raise ManifestError(f"{where}: duplicate id(s) {', '.join(dupes)}")


def volume_prefix(plugin_id: str) -> str:
    return f"tt_plugin_{plugin_id}_"


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def _parse_setting(i: int, raw: dict[str, Any]) -> SettingSpec:
    where = f"setting[{i}]"
    _check_keys(
        where, raw, {"key", "type", "label", "default", "description"}, {"key", "type"}
    )
    key = _str(f"{where}.key", raw["key"])
    if not SETTING_KEY_RE.match(key):
        raise ManifestError(f"{where}.key: must match {SETTING_KEY_RE.pattern}")
    stype = raw["type"]
    if stype not in SETTING_TYPES:
        raise ManifestError(f"{where}.type: must be one of {', '.join(SETTING_TYPES)}")
    default = raw.get("default")
    if default is not None:
        try:
            default = coerce_setting(stype, default)
        except ValueError as e:
            raise ManifestError(f"{where}.default: {e}") from None
        if stype == "secret":
            raise ManifestError(f"{where}.default: secrets cannot have a default")
    return SettingSpec(
        key=key,
        type=stype,
        label=raw.get("label") or key,
        default=default,
        description=raw.get("description"),
    )


def _parse_service(
    i: int, raw: dict[str, Any], plugin_id: str, setting_keys: set
) -> ServiceSpec:
    where = f"service[{i}]"
    _check_keys(
        where,
        raw,
        {
            "id",
            "image",
            "container_port",
            "health_path",
            "volumes",
            "env",
            "command",
            "ready_timeout_s",
        },
        {"id", "image", "container_port"},
    )
    sid = _str(f"{where}.id", raw["id"])
    if not SUB_ID_RE.match(sid):
        raise ManifestError(f"{where}.id: must match {SUB_ID_RE.pattern}")
    image = _str(f"{where}.image", raw["image"])
    last = image.rsplit("/", 1)[-1]
    if "@" not in image and ":" not in last:
        raise ManifestError(f"{where}.image: pin a tag or digest (e.g. name:1.0)")
    if last.endswith(":latest"):
        raise ManifestError(f"{where}.image: ':latest' is not allowed; pin a version")
    port = raw["container_port"]
    if not isinstance(port, int) or not 1 <= port <= 65535:
        raise ManifestError(f"{where}.container_port: expected a port number")
    health = raw.get("health_path", "/")
    if not isinstance(health, str) or not health.startswith("/"):
        raise ManifestError(f"{where}.health_path: must start with /")
    volumes = _str_map(f"{where}.volumes", raw.get("volumes", {}))
    prefix = volume_prefix(plugin_id)
    for name, mount in volumes.items():
        if not name.startswith(prefix) or "/" in name:
            raise ManifestError(
                f"{where}.volumes: '{name}' must be a named volume starting with '{prefix}'"
            )
        if not mount.startswith("/"):
            raise ManifestError(
                f"{where}.volumes: mount point '{mount}' must be absolute"
            )
    env = _str_map(f"{where}.env", raw.get("env", {}))
    for value in env.values():
        for key in TEMPLATE_RE.findall(value):
            if key not in setting_keys:
                raise ManifestError(
                    f"{where}.env: '{{settings.{key}}}' is not a declared setting"
                )
    command = raw.get("command")
    if command is not None:
        _str(f"{where}.command", command)
    timeout = raw.get("ready_timeout_s", 180)
    if not isinstance(timeout, int) or not 5 <= timeout <= 3600:
        raise ManifestError(f"{where}.ready_timeout_s: expected 5..3600")
    return ServiceSpec(
        id=sid,
        image=image,
        container_port=port,
        health_path=health,
        volumes=volumes,
        env=env,
        command=command,
        ready_timeout_s=timeout,
    )


def _parse_page(
    i: int, raw: dict[str, Any], plugin_dir: Path, service_ids: set
) -> PageSpec:
    where = f"page[{i}]"
    _check_keys(
        where,
        raw,
        {"id", "route", "title", "kind", "entry", "nav", "icon", "model_types"},
        {"id", "route", "title", "kind", "entry"},
    )
    pid = _str(f"{where}.id", raw["id"])
    if not SUB_ID_RE.match(pid):
        raise ManifestError(f"{where}.id: must match {SUB_ID_RE.pattern}")
    route = _str(f"{where}.route", raw["route"])
    if not route.startswith("/") or route == "/" or any(c in route for c in "*:?#"):
        raise ManifestError(
            f"{where}.route: must be a static path starting with / (not /)"
        )
    if route == "/plugins" or any(
        route == p or route.startswith(p + "/") for p in RESERVED_ROUTE_PREFIXES
    ):
        raise ManifestError(f"{where}.route: '{route}' is reserved by TT-Studio")
    kind = raw["kind"]
    if kind not in PAGE_KINDS:
        raise ManifestError(f"{where}.kind: must be one of {', '.join(PAGE_KINDS)}")
    entry = _str(f"{where}.entry", raw["entry"])
    if kind == "module":
        entry = _rel_file(f"{where}.entry", plugin_dir, entry)
    else:
        if not entry.startswith("svc:"):
            raise ManifestError(
                f"{where}.entry: an iframe page's entry is 'svc:<service>/<path>'"
            )
        service = entry.removeprefix("svc:").partition("/")[0]
        if service not in service_ids:
            raise ManifestError(f"{where}.entry: unknown service '{service}'")
    nav = raw.get("nav", "sidebar")
    if nav not in NAV_KINDS:
        raise ManifestError(f"{where}.nav: must be one of {', '.join(NAV_KINDS)}")
    icon = raw.get("icon")
    if icon is not None:
        icon = _rel_file(f"{where}.icon", plugin_dir, icon)
    model_types = raw.get("model_types", [])
    if not isinstance(model_types, list) or not all(
        isinstance(t, str) and t for t in model_types
    ):
        raise ManifestError(f"{where}.model_types: expected an array of strings")
    if nav == "demo" and not model_types:
        raise ManifestError(f'{where}: nav = "demo" needs model_types')
    return PageSpec(
        id=pid,
        route=route,
        title=_str(f"{where}.title", raw["title"]),
        kind=kind,
        entry=entry,
        nav=nav,
        icon=icon,
        model_types=tuple(model_types),
    )


def parse_manifest(plugin_dir: Path) -> Manifest:
    """Load and validate ``<plugin_dir>/plugin.toml``. Raises ManifestError."""
    path = plugin_dir / MANIFEST_NAME
    try:
        data = tomllib.loads(path.read_text())
    except FileNotFoundError:
        raise ManifestError(f"{MANIFEST_NAME} not found") from None
    except tomllib.TOMLDecodeError as e:
        raise ManifestError(f"{MANIFEST_NAME}: {e}") from None

    _check_keys(
        "manifest",
        data,
        {"schema_version", "plugin", "page", "service", "setting", "backend", "model"},
        {"schema_version", "plugin"},
    )
    if data["schema_version"] != SCHEMA_VERSION:
        raise ManifestError(
            f"schema_version {data['schema_version']!r} is not supported (expected {SCHEMA_VERSION})"
        )

    meta = data["plugin"]
    _check_keys(
        "plugin",
        meta,
        {
            "id",
            "name",
            "version",
            "description",
            "homepage",
            "tt_studio",
            "host_api",
            "publisher",
            "icon",
            "tags",
            "license",
        },
        {"id", "name", "version"},
    )
    plugin_id = _str("plugin.id", meta["id"])
    if not PLUGIN_ID_RE.match(plugin_id):
        raise ManifestError(f"plugin.id: must match {PLUGIN_ID_RE.pattern}")
    if plugin_id in RESERVED_IDS:
        raise ManifestError(f"plugin.id '{plugin_id}' is reserved")
    if plugin_id != plugin_dir.name:
        raise ManifestError(
            f"plugin.id '{plugin_id}' must match its directory name '{plugin_dir.name}'"
        )
    host_api = meta.get("host_api", "^1")
    if not isinstance(host_api, str) or not re.match(r"^\^\d+(\.\d+){0,2}$", host_api):
        raise ManifestError('plugin.host_api: expected a caret range such as "^1"')

    tags = meta.get("tags", [])
    if (
        not isinstance(tags, list)
        or len(tags) > 8
        or not all(isinstance(t, str) and 0 < len(t) <= 24 for t in tags)
    ):
        raise ManifestError("plugin.tags: up to 8 short strings")
    icon = meta.get("icon")
    if icon is not None:
        icon = _rel_file("plugin.icon", plugin_dir, icon)
    for key in ("publisher", "license", "homepage"):
        if key in meta:
            _str(f"plugin.{key}", meta[key])

    models = tuple(
        _parse_model(i, m)
        for i, m in enumerate(_list_of("model", data.get("model", [])))
    )
    _unique("model", [m.id for m in models])
    _unique("model repos", [m.repo for m in models])

    settings = tuple(
        _parse_setting(i, s)
        for i, s in enumerate(_list_of("setting", data.get("setting", [])))
    )
    _unique("setting", [s.key for s in settings])
    setting_keys = {s.key for s in settings}

    services = tuple(
        _parse_service(i, s, plugin_id, setting_keys)
        for i, s in enumerate(_list_of("service", data.get("service", [])))
    )
    _unique("service", [s.id for s in services])

    pages = tuple(
        _parse_page(i, p, plugin_dir, {s.id for s in services})
        for i, p in enumerate(_list_of("page", data.get("page", [])))
    )
    _unique("page", [p.id for p in pages])
    _unique("page routes", [p.route for p in pages])

    backend = None
    if "backend" in data:
        _check_keys("backend", data["backend"], {"django_app"}, {"django_app"})
        app = _str("backend.django_app", data["backend"]["django_app"])
        if not PY_MODULE_RE.match(app):
            raise ManifestError(
                "backend.django_app: must be a top-level Python package name"
            )
        if not (plugin_dir / "backend" / app / "__init__.py").is_file():
            raise ManifestError(
                f"backend.django_app: backend/{app}/__init__.py not found"
            )
        backend = BackendSpec(django_app=app)

    return Manifest(
        id=plugin_id,
        name=_str("plugin.name", meta["name"]),
        version=_str("plugin.version", meta["version"]),
        description=meta.get("description", ""),
        homepage=meta.get("homepage"),
        tt_studio=meta.get("tt_studio"),
        host_api=host_api,
        pages=pages,
        services=services,
        settings=settings,
        backend=backend,
        models=models,
        publisher=meta.get("publisher"),
        icon=icon,
        tags=tuple(tags),
        license=meta.get("license"),
    )


def _parse_model(i: int, raw: dict[str, Any]) -> ModelSpec:
    where = f"model[{i}]"
    _check_keys(
        where,
        raw,
        {
            "id",
            "repo",
            "model_type",
            "required",
            "pull",
            "with_weights",
            "description",
            "size_hint",
        },
        {"id", "repo"},
    )
    mid = _str(f"{where}.id", raw["id"])
    if not SUB_ID_RE.match(mid):
        raise ManifestError(f"{where}.id: must match {SUB_ID_RE.pattern}")
    repo = _str(f"{where}.repo", raw["repo"])
    if not HF_REPO_RE.match(repo):
        raise ManifestError(
            f"{where}.repo: expected a Hugging Face repo id, owner/name"
        )
    required = raw.get("required", True)
    if not isinstance(required, bool):
        raise ManifestError(f"{where}.required: expected true or false")
    pull = raw.get("pull", "on_enable")
    if pull not in MODEL_PULL:
        raise ManifestError(f"{where}.pull: must be one of {', '.join(MODEL_PULL)}")
    with_weights = raw.get("with_weights", False)
    if not isinstance(with_weights, bool):
        raise ManifestError(f"{where}.with_weights: expected true or false")
    for key in ("model_type", "description", "size_hint"):
        if key in raw:
            _str(f"{where}.{key}", raw[key])
    return ModelSpec(
        id=mid,
        repo=repo,
        description=raw.get("description", ""),
        model_type=raw.get("model_type"),
        required=required,
        with_weights=with_weights,
        pull=pull,
        size_hint=raw.get("size_hint"),
    )


def describe_grants(manifest: Manifest) -> list[str]:
    """What enabling the plugin grants, in plain words. Shown at consent (run.py) and in the UI."""
    lines = []
    if manifest.backend:
        lines.append(
            f"Runs Python code inside the TT-Studio backend (package '{manifest.backend.django_app}'), with the "
            "backend's access to Docker control, settings and secrets, and the persistent volume."
        )
    for s in manifest.services:
        vols = f", data volume {', '.join(s.volumes)}" if s.volumes else ""
        lines.append(
            f"Pulls and runs container {s.image} (service '{s.id}'{vols}); no Tenstorrent devices, no host ports."
        )
    for p in manifest.pages:
        lines.append(
            f"Adds the page '{p.title}' at {p.route}, running inside the TT-Studio web app."
        )
    for m in manifest.models:
        when = (
            "pulled when the plugin is enabled"
            if m.pull == "on_enable"
            else "pulled on request"
        )
        need = "required" if m.required else "optional"
        size = f", {m.size_hint}" if m.size_hint else ""
        lines.append(
            f"Uses the model bundle {m.repo} ({need}, {when}{size}); it is deployed through TT-Studio, not by the plugin."
        )
    if manifest.settings:
        secrets = [s.key for s in manifest.settings if s.secret]
        extra = f", including secrets ({', '.join(secrets)})" if secrets else ""
        lines.append(f"Stores {len(manifest.settings)} setting(s){extra}.")
    if not manifest.backend:
        lines.append("No backend code (lower risk).")
    return lines


def coerce_setting(stype: str, value: Any) -> Any:
    """Validate/convert a setting value to its declared type. Raises ValueError."""
    if stype in ("string", "secret"):
        if not isinstance(value, str):
            raise ValueError("expected a string")
        return value
    if stype == "bool":
        if not isinstance(value, bool):
            raise ValueError("expected true or false")
        return value
    if stype == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("expected an integer")
        return value
    if stype == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("expected a number")
        return float(value)
    raise ValueError(f"unknown setting type {stype}")
