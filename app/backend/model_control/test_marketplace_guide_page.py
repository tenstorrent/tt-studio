# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""A guide app that serves a page of its own.

Most guide apps are clients the user points at the gateway. One the user
installs as a service on the TT-Studio machine also has a page; the registry
names its port and the catalog passes it on, so the Apps page can offer Open
once the browser reaches it. The backend never probes it.
"""

import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "api.settings")
import django

django.setup()

from shared_config.marketplace_config import (
    APP_PORT_RANGE,
    MARKETPLACE_APPS,
    RESERVED_HOST_PORTS,
    AppKind,
    MarketplaceApp,
)

from model_control.marketplace_utils import serialize_app

GUIDE_ONLY = MarketplaceApp(
    id="a-client",
    name="A Client",
    tagline="Pointed at the gateway.",
    category="Code",
    kind=AppKind.GUIDE,
    docs_url="https://example.com/docs",
)

WITH_PAGE = MarketplaceApp(
    id="a-service",
    name="A Service",
    tagline="Installed on the machine.",
    category="Diagnostics",
    kind=AppKind.GUIDE,
    docs_url="https://example.com/docs",
    default_host_port=8644,
    open_path="/status",
)


class TestGuideAppPage:
    def test_a_guide_app_without_a_port_names_no_page(self):
        payload = serialize_app(GUIDE_ONLY, [])
        assert payload["status"] == "guide"
        assert "host_port" not in payload
        assert "open_path" not in payload

    def test_a_guide_app_with_a_port_says_where_its_page_is(self):
        payload = serialize_app(WITH_PAGE, [])
        assert payload["status"] == "guide"
        assert payload["host_port"] == 8644
        assert payload["open_path"] == "/status"

    def test_it_is_never_given_container_state(self):
        # A container that happens to carry the app's name changes nothing: a
        # guide app is not launched, stopped or blocked from here.
        container = {"name": WITH_PAGE.container_name, "status": "running", "id": "abc"}
        payload = serialize_app(WITH_PAGE, [container])
        assert payload["status"] == "guide"
        assert "container_id" not in payload
        assert "blocked_reason" not in payload


class TestRegistryPorts:
    def test_guide_pages_stay_clear_of_tt_studio_and_of_launched_apps(self):
        for app in MARKETPLACE_APPS:
            if app.kind is AppKind.GUIDE and app.default_host_port:
                assert app.default_host_port not in RESERVED_HOST_PORTS, app.id
                assert app.default_host_port not in APP_PORT_RANGE, app.id
