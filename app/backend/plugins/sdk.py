# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""The supported Python API for plugin backends (``[backend] django_app``).

Import only from here; the rest of the ``plugins`` package and TT-Studio core are
internal and may change between releases.
"""

from __future__ import annotations

from typing import Any

from plugins import settings_store
from plugins.registry import HOST_API_VERSION, get_loaded_plugin
from plugins.services import service_base_url

__all__ = ["HOST_API_VERSION", "deployed_models", "get_settings", "service_url"]


def _manifest(plugin_id: str):
    plugin = get_loaded_plugin(plugin_id)
    if plugin is None:
        raise LookupError(f"plugin '{plugin_id}' is not loaded")
    return plugin.manifest


def get_settings(plugin_id: str) -> dict[str, Any]:
    """The plugin's settings, defaults applied, secrets included (server-side only)."""
    return settings_store.get_values(_manifest(plugin_id))


def service_url(plugin_id: str, service_id: str) -> str:
    """Base URL of one of the plugin's services on the internal network."""
    service = _manifest(plugin_id).service(service_id)
    if service is None:
        raise LookupError(f"plugin '{plugin_id}' has no service '{service_id}'")
    return service_base_url(plugin_id, service)


def deployed_models(model_type: str | None = None) -> list:
    """Running deployments as ``[{deploy_id, model_name, model_type}]``, optionally by type.

    Read-only: plugins use models deployed through TT-Studio; they never deploy them.
    Call them through the generic proxy at ``/models/proxy/<deploy_id>/<path>``.
    """
    from model_control.model_utils import get_deploy_cache

    result = []
    for deploy_id, deploy in get_deploy_cache().items():
        impl = deploy.get("model_impl")
        mtype = getattr(getattr(impl, "model_type", None), "value", None)
        if model_type is None or mtype == model_type:
            result.append(
                {
                    "deploy_id": deploy_id,
                    "model_name": getattr(impl, "model_name", None),
                    "model_type": mtype,
                }
            )
    return result
