# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

from django.urls import path

from hello_world import views

# Mounted by TT-Studio at /plugins/hello-world/api/ (/plugins-api/hello-world/api/ in the browser).
urlpatterns = [
    path("hello/", views.hello),
]
