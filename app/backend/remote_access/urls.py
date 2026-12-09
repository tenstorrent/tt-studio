# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

from django.urls import path

from remote_access import views

# Mounted at /remote-access/ (/remote-access-api/ through the UI's port: nginx in production, Vite in dev mode).
urlpatterns = [
    # On/off and settings.
    path("status/", views.status),
    path("enable/", views.enable),
    path("disable/", views.disable),
    path("settings/", views.settings),
    # Pairing codes and paired devices (the owner).
    path("pairings/", views.pairings),
    path("pairings/<str:pairing_id>/", views.pairing),
    path("pairings/<str:pairing_id>/<str:action>/", views.decide),
    path("devices/", views.devices),
    path("devices/<str:device_id>/", views.device),
    # LAN pairing (the desktop apps, on the box's network).
    path("v1/box", views.lan_box),
    path("v1/pair/lan-claim", views.lan_claim),
    path("v1/pair/lan-claim/<str:claim_id>", views.lan_claim_status),
    # Desktop app installers.
    path("downloads/", views.downloads),
    path("downloads/<str:name>", views.download),
]
