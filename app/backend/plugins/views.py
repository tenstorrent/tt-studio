# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""HTTP API of the plugin system (mounted at /plugins/, /plugins-api/ in the browser).

GET   /plugins/                          enabled plugins, for the frontend at boot
GET   /plugins/<id>/assets/<path>        a plugin's static files (page modules, icons)
GET   /plugins/<id>/settings/            settings (secrets omitted)
PATCH /plugins/<id>/settings/            update settings
ANY   /plugins/<id>/svc/<service>/<path> proxy to one of the plugin's services
"""

from __future__ import annotations

import json
import mimetypes
from pathlib import PurePosixPath

from django.http import FileResponse, Http404, HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods
from model_control.deploy_proxy import forward

from plugins import catalog, services, settings_store
from plugins.catalog import LAUNCH, contributes
from plugins.manifest import describe_grants
from plugins.registry import HOST_API_VERSION, Plugin, get_loaded_plugin, list_installed

ASSETS_BASE = "/plugins-api"

# Never served as assets: the manifest is metadata, backend/ is server code.
_PRIVATE_TOP_LEVEL = {"plugin.toml", "backend"}

mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/javascript", ".mjs")
mimetypes.add_type("image/svg+xml", ".svg")


def _asset_url(plugin_id: str, rel: str) -> str:
    return f"{ASSETS_BASE}/{plugin_id}/assets/{rel}"


def _model_status(plugin: Plugin, deployments: dict) -> list:
    """Each declared model with what run.py recorded when pulling it, and its running deployments."""
    pulled = ((plugin.lock or {}).get("models") or {}) if plugin.lock else {}
    out = []
    for m in plugin.manifest.models:
        record = pulled.get(m.repo) or {}
        out.append(
            {
                "id": m.id,
                "repo": m.repo,
                "model_type": m.model_type,
                "required": m.required,
                "description": m.description,
                "size_hint": m.size_hint,
                "pull": m.pull,
                "install": {
                    "status": record.get("status", "not_installed"),
                    "detail": record.get("detail"),
                    "at": record.get("at"),
                },
                "deployments": deployments.get(m.repo, []),
            }
        )
    return out


def _deployments_by_repo() -> dict:
    """Running deployments keyed by their Hugging Face repo (community bundles carry repo_id)."""
    try:
        from model_control.model_utils import get_deploy_cache

        cache = get_deploy_cache()
    except Exception:  # noqa: BLE001 - status is best effort; the list must still render
        return {}
    result: dict = {}
    for deploy_id, deploy in cache.items():
        impl = deploy.get("model_impl")
        repo = getattr(impl, "repo_id", None) or getattr(impl, "hf_model_id", None)
        if repo:
            result.setdefault(repo, []).append(
                {
                    "deploy_id": deploy_id,
                    "model_name": getattr(impl, "model_name", None),
                    "status": deploy.get("status") or "running",
                }
            )
    return result


def _commands(plugin_id: str) -> dict:
    return {
        "enable": f"{LAUNCH} plugin enable {plugin_id}",
        "disable": f"{LAUNCH} plugin disable {plugin_id}",
        "remove": f"{LAUNCH} plugin remove {plugin_id}",
        "pull_models": f"{LAUNCH} plugin models {plugin_id} --pull",
    }


def _serialize(plugin: Plugin, deployments: dict) -> dict:
    m = plugin.manifest
    base = {
        "id": plugin.id,
        "status": plugin.state,
        "error": plugin.error,
        "enabled": plugin.enabled,
        "enabled_at": (plugin.lock or {}).get("enabled_at") if plugin.enabled else None,
        "commands": _commands(plugin.id),
    }
    if m is None:
        return {
            **base,
            "name": plugin.id,
            "version": None,
            "description": "",
            "homepage": None,
            "host_api": None,
            "publisher": None,
            "tags": [],
            "license": None,
            "icon_url": None,
            "has_backend": False,
            "contributes": {
                "pages": 0,
                "services": 0,
                "backend": False,
                "settings": 0,
                "models": 0,
            },
            "permissions": [],
            "pages": [],
            "settings": [],
            "services": [],
            "models": [],
        }

    pages = []
    if plugin.loaded:
        for p in m.pages:
            if p.kind == "module":
                entry_url = _asset_url(plugin.id, p.entry)
            else:
                service, rest = p.iframe_target
                entry_url = f"{ASSETS_BASE}/{plugin.id}/svc/{service}/{rest}"
            pages.append(
                {
                    "id": p.id,
                    "route": p.route,
                    "title": p.title,
                    "icon_url": _asset_url(plugin.id, p.icon) if p.icon else None,
                    "kind": p.kind,
                    "entry_url": entry_url,
                    "nav": p.nav,
                    "model_types": list(p.model_types),
                }
            )

    return {
        **base,
        "name": m.name,
        "version": m.version,
        "description": m.description,
        "homepage": m.homepage,
        "host_api": m.host_api,
        "publisher": m.publisher,
        "tags": list(m.tags),
        "license": m.license,
        "icon_url": f"{ASSETS_BASE}/{plugin.id}/icon" if m.icon else None,
        "has_backend": m.backend is not None,
        "contributes": contributes(m),
        "permissions": describe_grants(m),
        "pages": pages,
        "settings": [
            {
                "key": s.key,
                "type": s.type,
                "label": s.label,
                "default": s.default,
                "description": s.description,
            }
            for s in m.settings
        ],
        "services": [
            {
                "id": s.id,
                **(
                    services.service_status(plugin.id, s.id)
                    if plugin.loaded
                    else {"status": "stopped", "message": None}
                ),
            }
            for s in m.services
        ],
        "models": _model_status(plugin, deployments),
    }


@require_GET
def plugin_list(request: HttpRequest) -> JsonResponse:
    plugins = list_installed()
    deployments = (
        _deployments_by_repo()
        if any(p.manifest and p.manifest.models for p in plugins)
        else {}
    )
    return JsonResponse(
        {
            "host_api": HOST_API_VERSION,
            "plugins": [_serialize(p, deployments) for p in plugins],
        }
    )


@require_GET
def plugin_catalog(request: HttpRequest) -> JsonResponse:
    return JsonResponse({"items": catalog.listing()})


@require_GET
def plugin_icon(request: HttpRequest, plugin_id: str) -> HttpResponse:
    """The plugin-level icon, for any installed plugin (enabled or not): the Installed tab shows them all."""
    plugin = next((p for p in list_installed() if p.id == plugin_id), None)
    if plugin is None or plugin.manifest is None or not plugin.manifest.icon:
        raise Http404("No icon")
    target = (plugin.path / plugin.manifest.icon).resolve()
    if not target.is_relative_to(plugin.path.resolve()) or not target.is_file():
        raise Http404("No icon")
    content_type, _ = mimetypes.guess_type(target.name)
    response = FileResponse(
        target.open("rb"), content_type=content_type or "application/octet-stream"
    )
    response["Cache-Control"] = "no-cache"
    response["X-Content-Type-Options"] = "nosniff"
    if target.suffix == ".svg":
        response["Content-Security-Policy"] = (
            "default-src 'none'; style-src 'unsafe-inline'"
        )
    return response


def _plugin_or_404(plugin_id: str) -> Plugin:
    plugin = get_loaded_plugin(plugin_id)
    if plugin is None:
        raise Http404(f"No loaded plugin '{plugin_id}'")
    return plugin


@require_GET
def plugin_asset(request: HttpRequest, plugin_id: str, path: str) -> HttpResponse:
    plugin = _plugin_or_404(plugin_id)
    rel = PurePosixPath(path)
    if (
        rel.is_absolute()
        or ".." in rel.parts
        or not rel.parts
        or rel.parts[0] in _PRIVATE_TOP_LEVEL
        or any(part.startswith(".") for part in rel.parts)
    ):
        raise Http404("Not found")
    root = plugin.path.resolve()
    target = (root / rel).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        raise Http404("Not found")

    content_type, _ = mimetypes.guess_type(target.name)
    response = FileResponse(
        target.open("rb"), content_type=content_type or "application/octet-stream"
    )
    # Revalidate every time: plugins change on enable/upgrade and are small.
    response["Cache-Control"] = "no-cache"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@csrf_exempt
@require_http_methods(["GET", "PATCH"])
def plugin_settings(request: HttpRequest, plugin_id: str) -> JsonResponse:
    plugin = _plugin_or_404(plugin_id)
    if request.method == "GET":
        return JsonResponse(settings_store.public_view(plugin.manifest))

    try:
        body = json.loads(request.body or b"{}")
    except ValueError:
        return JsonResponse({"error": "Body must be JSON."}, status=400)
    updates = body.get("values") if isinstance(body, dict) else None
    if not isinstance(updates, dict):
        return JsonResponse({"error": 'Expected {"values": {...}}.'}, status=400)

    view, errors = settings_store.update(plugin.manifest, updates)
    if errors:
        return JsonResponse({**view, "errors": errors}, status=400)
    # Services read settings through env templates, so they restart to pick them up.
    if any(s.env for s in plugin.manifest.services):
        services.restart_services(plugin)
    return JsonResponse(view)


@csrf_exempt
async def plugin_service_proxy(
    request: HttpRequest, plugin_id: str, service_id: str, path: str = ""
) -> HttpResponse:
    plugin = get_loaded_plugin(plugin_id)
    service = plugin.manifest.service(service_id) if plugin else None
    if service is None:
        return JsonResponse(
            {"error": f"No service '{service_id}' in plugin '{plugin_id}'."}, status=404
        )
    # The plugin's own service may expect the browser's Authorization header;
    # TT-Studio's cookies are never forwarded.
    return await forward(
        request,
        services.service_base_url(plugin_id, service),
        path,
        drop_headers=("cookie",),
    )
