# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

from django.urls import path

from plugins import views

urlpatterns = [
    path("", views.plugin_list),
    path("catalog/", views.plugin_catalog),
    path("<str:plugin_id>/icon", views.plugin_icon),
    path("<str:plugin_id>/assets/<path:path>", views.plugin_asset),
    path("<str:plugin_id>/settings/", views.plugin_settings),
    path("<str:plugin_id>/svc/<str:service_id>/", views.plugin_service_proxy),
    path(
        "<str:plugin_id>/svc/<str:service_id>/<path:path>", views.plugin_service_proxy
    ),
]
