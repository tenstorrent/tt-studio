# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

from django.urls import path
from . import views

urlpatterns = [
    # System resource endpoints
    path("status/", views.SystemStatusView.as_view(), name="system-status"),
    path("footer-data/", views.FooterDataView.as_view(), name="footer-data"),
    path("telemetry/", views.DeviceTelemetryView.as_view(), name="device-telemetry"),
    
    # Hardware snapshot endpoints
    path("snapshots/", views.HardwareSnapshotView.as_view(), name="hardware-snapshots"),
    
    # Alert endpoints
    path("alerts/", views.HardwareAlertsView.as_view(), name="hardware-alerts"),
    path("alerts/<int:alert_id>/resolve/", views.HardwareAlertsView.as_view(), name="resolve-alert"),
    
    # Cache management
    path("refresh-cache/", views.RefreshCacheView.as_view(), name="refresh-cache"),

    # Unified device state & reset (new)
    path("device-state/", views.DeviceStateView.as_view(), name="device-state"),
    path("device-reset/", views.DeviceResetView.as_view(), name="device-reset"),

    # Power/temperature history and energy totals for the Hardware page
    path("history/", views.HardwareHistoryView.as_view(), name="hardware-history"),
    path("energy/", views.EnergyView.as_view(), name="hardware-energy"),
    # What's new: Tenstorrent ecosystem news (tt-awesome feed)
    path("news/", views.NewsFeedView.as_view(), name="news-feed"),
]