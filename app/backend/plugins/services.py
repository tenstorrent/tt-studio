# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Plugin services: hardware-free helper containers declared in ``[[service]]``.

A service is not a model. It gets no ``/dev/tenstorrent`` devices, no chip slot
and no ModelDeployment record, so the chip allocator and the deployments page
never see it. docker-control enforces the same thing independently for any
container named ``tt_plugin_*`` (see docker-control-service/plugin_policy.py).

Lifecycle: on backend start, ``reconcile()`` brings up every enabled plugin's
services and removes ``tt_plugin_*`` containers that no enabled plugin declares
(that is how ``run.py plugin disable`` stops them: it restarts the backend).
Services join ``tt_studio_network`` with no host port; pages reach them through
``/plugins/<id>/svc/<service>/…``.
"""

from __future__ import annotations

import threading
import time

import requests
from shared_config.logger_config import get_logger

from plugins import settings_store
from plugins.manifest import TEMPLATE_RE, Manifest, ServiceSpec
from plugins.registry import Plugin, get_plugins

logger = get_logger(__name__)

CONTAINER_PREFIX = "tt_plugin_"
NETWORK = "tt_studio_network"
PULL_POLL_S = 2.0
HEALTH_POLL_S = 2.0

_status_lock = threading.Lock()
_status: dict[tuple[str, str], dict[str, str | None]] = {}


def container_name(plugin_id: str, service_id: str) -> str:
    return f"{CONTAINER_PREFIX}{plugin_id}_{service_id}"


def service_base_url(plugin_id: str, service: ServiceSpec) -> str:
    # Plain HTTP on purpose: this is the plugin's own container, reached by its container
    # name on tt_studio_network (a private Docker bridge), so the traffic never leaves the
    # host and plugin images aren't expected to serve TLS.
    return f"http://{container_name(plugin_id, service.id)}:{service.container_port}"


def _set_status(
    plugin_id: str, service_id: str, status: str, message: str | None = None
) -> None:
    with _status_lock:
        _status[(plugin_id, service_id)] = {"status": status, "message": message}
    if status == "error":
        logger.error(f"plugin {plugin_id} service {service_id}: {message}")


def service_status(plugin_id: str, service_id: str) -> dict[str, str | None]:
    with _status_lock:
        return dict(
            _status.get((plugin_id, service_id), {"status": "stopped", "message": None})
        )


def render_env(manifest: Manifest, service: ServiceSpec) -> dict[str, str]:
    """Service env with ``{settings.<key>}`` filled from the plugin's settings."""
    values = settings_store.get_values(manifest)

    def fill(match):
        value = values.get(match.group(1))
        if value is None:
            return ""
        return str(value).lower() if isinstance(value, bool) else str(value)

    return {k: TEMPLATE_RE.sub(fill, v) for k, v in service.env.items()}


def _client():
    from docker_control.docker_control_client import get_docker_client

    return get_docker_client()


def _split_image(image: str) -> tuple[str, str]:
    from shared_config.marketplace_config import split_image_ref

    return split_image_ref(image)


def _remove_if_present(client, name: str) -> None:
    from model_control.marketplace_utils import remove_container_if_present

    remove_container_if_present(client, name)


def _list_containers(client) -> list:
    containers = client.list_containers(all=True)
    if isinstance(containers, dict):
        containers = containers.get("containers", [])
    return containers or []


def _existing(client, name: str) -> dict | None:
    """The container called ``name``, if any. Looked up in the list rather than by
    name, so a container that doesn't exist yet isn't logged as a failed request."""
    return next(
        (
            c
            for c in _list_containers(client)
            if (c.get("name") or "").lstrip("/") == name
        ),
        None,
    )


def _pull(client, plugin_id: str, service: ServiceSpec) -> bool:
    name, tag = _split_image(service.image)
    if client.image_exists(name, tag):
        return True
    pull_id = f"plugin-{plugin_id}-{service.id}"
    _set_status(plugin_id, service.id, "starting", f"Pulling {service.image}…")
    client.start_image_pull(name, tag, pull_id)
    while True:
        progress = client.get_image_pull_progress(pull_id)
        if progress is None:
            _set_status(
                plugin_id, service.id, "error", "Lost contact with the image pull."
            )
            return False
        if progress.get("status") == "error":
            _set_status(
                plugin_id,
                service.id,
                "error",
                progress.get("error") or "Image pull failed.",
            )
            return False
        if progress.get("status") == "success":
            return True
        time.sleep(PULL_POLL_S)


def _await_healthy(plugin_id: str, service: ServiceSpec) -> bool:
    url = f"{service_base_url(plugin_id, service)}{service.health_path}"
    _set_status(plugin_id, service.id, "starting", "Waiting for the service to answer…")
    deadline = time.monotonic() + service.ready_timeout_s
    while time.monotonic() < deadline:
        try:
            if requests.get(url, timeout=3).status_code < 500:
                _set_status(plugin_id, service.id, "running")
                return True
        except requests.RequestException:
            pass
        time.sleep(HEALTH_POLL_S)
    _set_status(
        plugin_id,
        service.id,
        "error",
        f"No answer on {service.health_path} after {service.ready_timeout_s}s.",
    )
    return False


def start_service(
    plugin: Plugin, service: ServiceSpec, *, recreate: bool = False
) -> bool:
    """Make sure one service is running its declared image. Blocking."""
    name = container_name(plugin.id, service.id)
    try:
        client = _client()
        current = _existing(client, name)
        if (
            not recreate
            and current
            and current.get("status") == "running"
            and current.get("image") == service.image
        ):
            logger.info(f"plugin {plugin.id}: service {service.id} already running")
            return _await_healthy(plugin.id, service)

        _set_status(plugin.id, service.id, "starting", f"Starting {service.id}…")
        if not _pull(client, plugin.id, service):
            return False
        if current:
            _remove_if_present(client, name)
        client.run_container(
            image=service.image,
            name=name,
            hostname=name,
            command=service.command,
            environment=render_env(plugin.manifest, service),
            volumes=dict(service.volumes),
            network=NETWORK,
        )
    except Exception as e:  # noqa: BLE001 - surfaced as the service's status
        _set_status(plugin.id, service.id, "error", f"Could not start: {e}")
        return False
    return _await_healthy(plugin.id, service)


def stop_service(plugin_id: str, service_id: str) -> None:
    try:
        _remove_if_present(_client(), container_name(plugin_id, service_id))
    except Exception as e:  # noqa: BLE001
        logger.warning(
            f"plugin {plugin_id}: could not remove service {service_id}: {e}"
        )
    _set_status(plugin_id, service_id, "stopped")


def restart_services(plugin: Plugin) -> None:
    """Recreate a plugin's services in the background (e.g. after a settings change)."""
    for service in plugin.manifest.services:
        threading.Thread(
            target=start_service,
            args=(plugin, service),
            kwargs={"recreate": True},
            name=f"plugin-svc-{plugin.id}-{service.id}",
            daemon=True,
        ).start()


def _remove_orphans(wanted: set) -> None:
    try:
        client = _client()
        containers = _list_containers(client)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"plugins: could not list containers to clean up: {e}")
        return
    for c in containers or []:
        name = (c.get("name") or "").lstrip("/")
        if name.startswith(CONTAINER_PREFIX) and name not in wanted:
            logger.info(f"plugins: removing {name} (its plugin is no longer enabled)")
            try:
                _remove_if_present(client, name)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"plugins: could not remove {name}: {e}")


def reconcile() -> None:
    """Start enabled plugins' services and remove the rest. Non-blocking."""
    plugins = [p for p in get_plugins() if p.loaded]
    wanted = {container_name(p.id, s.id) for p in plugins for s in p.manifest.services}

    def run():
        _remove_orphans(wanted)
        for plugin in plugins:
            for service in plugin.manifest.services:
                threading.Thread(
                    target=start_service,
                    args=(plugin, service),
                    name=f"plugin-svc-{plugin.id}-{service.id}",
                    daemon=True,
                ).start()

    threading.Thread(target=run, name="plugin-reconcile", daemon=True).start()
