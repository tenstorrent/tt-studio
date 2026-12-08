# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import time

from rest_framework import status
from rest_framework.views import APIView
from rest_framework.response import Response
from django.http import JsonResponse
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt
from shared_config.logger_config import get_logger
from .services import SystemResourceService
from .history import parse_range
from .history_recorder import get_history
from .models import HardwareSnapshot, DeviceTelemetry, HardwareAlert
from django.utils import timezone

logger = get_logger(__name__)


@method_decorator(csrf_exempt, name='dispatch')
class SystemStatusView(APIView):
    """Get current system resources and device telemetry"""
    
    def get(self, request, *args, **kwargs):
        try:
            logger.info("Fetching system status")
            system_resources = SystemResourceService.get_system_resources()
            
            # Check for alerts
            alerts = SystemResourceService.check_hardware_alerts(system_resources)
            system_resources["alerts"] = alerts
            
            logger.info(f"System status retrieved: {len(system_resources.get('devices', []))} devices, {len(alerts)} alerts")
            return Response(system_resources, status=status.HTTP_200_OK)
            
        except Exception as e:
            logger.error(f"Error fetching system status: {str(e)}")
            return Response(
                {"error": "Failed to fetch system status", "details": str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )


@method_decorator(csrf_exempt, name='dispatch')
class FooterDataView(APIView):
    """Simplified endpoint specifically for Footer component data"""
    
    def get(self, request, *args, **kwargs):
        try:
            logger.info("Fetching footer data")
            system_resources = SystemResourceService.get_system_resources()
            
            # Extract data specifically for Footer component
            footer_data = {
                "cpuUsage": system_resources["host_info"]["cpu_usage"],
                "memoryUsage": system_resources["host_info"]["memory_usage"],
                "memoryTotal": system_resources["host_info"]["memory_total"],
                "boardName": system_resources["board_name"],
                "temperature": 0,  # Will be set from device data
                "devices": []
            }
            
            # Get average temperature and device info
            if system_resources["devices"]:
                temperatures = [device["temperature"] for device in system_resources["devices"] if device["temperature"] > 0]
                if temperatures:
                    footer_data["temperature"] = round(sum(temperatures) / len(temperatures), 1)
                
                # Include device summary
                footer_data["devices"] = [
                    {
                        "index": device["index"],
                        "board_type": device["board_type"],
                        "temperature": device["temperature"],
                        "power": device["power"],
                        "voltage": device["voltage"]
                    }
                    for device in system_resources["devices"]
                ]
            
            logger.info(f"Footer data retrieved for {len(footer_data['devices'])} devices")
            return Response(footer_data, status=status.HTTP_200_OK)
            
        except Exception as e:
            logger.error(f"Error fetching footer data: {str(e)}")
            # Return safe fallback data
            return Response({
                "cpuUsage": 0,
                "memoryUsage": 0,
                "memoryTotal": "0 GB",
                "boardName": "Error",
                "temperature": 0,
                "devices": [],
                "error": str(e)
            }, status=status.HTTP_200_OK)  # Return 200 to avoid breaking UI


@method_decorator(csrf_exempt, name='dispatch')
class DeviceTelemetryView(APIView):
    """Get detailed device telemetry data"""
    
    def get(self, request, *args, **kwargs):
        try:
            logger.info("Fetching device telemetry")
            tt_data = SystemResourceService.get_tt_smi_data()
            
            if not tt_data:
                return Response(
                    {"error": "No telemetry data available"},
                    status=status.HTTP_503_SERVICE_UNAVAILABLE
                )
            
            return Response(tt_data, status=status.HTTP_200_OK)
            
        except Exception as e:
            logger.error(f"Error fetching device telemetry: {str(e)}")
            return Response(
                {"error": "Failed to fetch device telemetry", "details": str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )


@method_decorator(csrf_exempt, name='dispatch')
class HardwareSnapshotView(APIView):
    """Create and retrieve hardware snapshots"""
    
    def post(self, request, *args, **kwargs):
        """Create a new hardware snapshot"""
        try:
            logger.info("Creating hardware snapshot")
            snapshot = SystemResourceService.save_hardware_snapshot()
            
            if snapshot:
                return Response({
                    "status": "success",
                    "snapshot_id": snapshot.id,
                    "timestamp": snapshot.timestamp.isoformat(),
                    "devices_count": snapshot.devices_count
                }, status=status.HTTP_201_CREATED)
            else:
                return Response(
                    {"error": "Failed to create hardware snapshot"},
                    status=status.HTTP_500_INTERNAL_SERVER_ERROR
                )
                
        except Exception as e:
            logger.error(f"Error creating hardware snapshot: {str(e)}")
            return Response(
                {"error": "Failed to create hardware snapshot", "details": str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )
    
    def get(self, request, *args, **kwargs):
        """Get recent hardware snapshots"""
        try:
            snapshots = HardwareSnapshot.objects.all()[:10]  # Get last 10 snapshots
            
            data = []
            for snapshot in snapshots:
                data.append({
                    "id": snapshot.id,
                    "timestamp": snapshot.timestamp.isoformat(),
                    "devices_count": snapshot.devices_count,
                    "host_info": snapshot.host_info
                })
            
            return Response(data, status=status.HTTP_200_OK)
            
        except Exception as e:
            logger.error(f"Error fetching hardware snapshots: {str(e)}")
            return Response(
                {"error": "Failed to fetch hardware snapshots", "details": str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )


@method_decorator(csrf_exempt, name='dispatch')
class HardwareAlertsView(APIView):
    """Get hardware alerts"""
    
    def get(self, request, *args, **kwargs):
        try:
            # Get unresolved alerts
            alerts = HardwareAlert.objects.filter(is_resolved=False).order_by('-created_at')[:50]
            
            data = []
            for alert in alerts:
                data.append({
                    "id": alert.id,
                    "device_index": alert.device_index,
                    "alert_type": alert.alert_type,
                    "severity": alert.severity,
                    "message": alert.message,
                    "created_at": alert.created_at.isoformat(),
                    "is_resolved": alert.is_resolved
                })
            
            return Response(data, status=status.HTTP_200_OK)
            
        except Exception as e:
            logger.error(f"Error fetching hardware alerts: {str(e)}")
            return Response(
                {"error": "Failed to fetch hardware alerts", "details": str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )
    
    def patch(self, request, alert_id, *args, **kwargs):
        """Mark alert as resolved"""
        try:
            alert = HardwareAlert.objects.get(id=alert_id)
            alert.is_resolved = True
            alert.resolved_at = timezone.now()
            alert.save()
            
            return Response({"status": "success"}, status=status.HTTP_200_OK)
            
        except HardwareAlert.DoesNotExist:
            return Response(
                {"error": "Alert not found"},
                status=status.HTTP_404_NOT_FOUND
            )
        except Exception as e:
            logger.error(f"Error resolving alert: {str(e)}")
            return Response(
                {"error": "Failed to resolve alert", "details": str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            ) 


@method_decorator(csrf_exempt, name='dispatch')
class RefreshCacheView(APIView):
    """Manual cache refresh endpoint for debugging and manual triggering"""

    def post(self, request, *args, **kwargs):
        try:
            logger.info("Manual cache refresh requested")
            SystemResourceService.force_refresh_tt_smi_cache()

            return Response({
                "status": "success",
                "message": "tt-smi cache refreshed successfully"
            }, status=status.HTTP_200_OK)

        except Exception as e:
            logger.error(f"Error manually refreshing cache: {str(e)}")
            return Response(
                {"error": "Failed to refresh cache", "details": str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )


@method_decorator(csrf_exempt, name='dispatch')
class DeviceStateView(APIView):
    """
    GET /board-api/device-state/

    Single source of truth for board state.  Replaces the need to call
    /board-api/status/, /board-api/footer-data/, and /docker-api/board-info/
    separately.  All components should poll this endpoint.
    """

    def get(self, request, *args, **kwargs):
        try:
            state = SystemResourceService.get_device_state()
            return Response(state, status=status.HTTP_200_OK)
        except Exception as e:
            logger.error(f"Error getting device state: {e}")
            return Response({
                "state": "UNKNOWN",
                "board_type": "unknown",
                "board_name": "Unknown",
                "devices": [],
                "last_updated": timezone.now().isoformat(),
                "reset_suggested": False,
            }, status=status.HTTP_200_OK)


@method_decorator(csrf_exempt, name='dispatch')
class DeviceResetView(APIView):
    """
    POST /board-api/device-reset/

    Dedicated board reset endpoint, separate from the Docker-coupled streaming
    reset in docker_control. Uses perform_reset() directly.
    """

    def post(self, request, *args, **kwargs):
        from docker_control.docker_utils import perform_reset
        from docker_control.notifications import notify_reset

        try:
            logger.info("Device reset requested via /board-api/device-reset/")
            result = perform_reset()
            http_status_code = result.pop("http_status", 200)

            success = result.get("status") == "success"
            notify_reset(success)
            return Response({
                "success": success,
                "message": result.get("message", ""),
                "attempts_used": result.get("attempts_used", 0),
            }, status=http_status_code)
        except Exception as e:
            logger.error(f"Error in device reset: {e}")
            notify_reset(False)
            return Response({
                "success": False,
                "message": str(e),
                "attempts_used": 0,
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

class HardwareHistoryView(APIView):
    """
    GET /board-api/history/?range=1h|24h

    Recorded chip history: ``{range, now, step_s, points: [{t, chips: [{temp_c,
    power_w, aiclk_mhz}], box_power_w}]}``. ``power_w`` is ASIC power and
    ``box_power_w`` the sum over chips (not wall or board power). Times are unix
    seconds. Empty points when nothing has been recorded (no hardware, or the
    recorder hasn't sampled yet).
    """

    def get(self, request, *args, **kwargs):
        try:
            range_key = parse_range(request.query_params.get("range"))
        except ValueError as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        now = time.time()
        try:
            body = get_history().range(range_key, now)
        except Exception as e:
            logger.error(f"Error reading hardware history: {e}")
            return Response({"error": "Could not read hardware history"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        return Response({"range": range_key, "now": int(now), **body}, status=status.HTTP_200_OK)


class EnergyView(APIView):
    """
    GET /board-api/energy/

    Chip energy in Wh: ``{all_time_wh, hour_s, hours: [{t, wh}], days: [{date,
    wh}]}``. ``hours`` are UTC hour starts (unix seconds) for the last ~32 days,
    so the browser can total "today" and "this month" in its own timezone;
    ``days`` are UTC dates, oldest first.
    """

    def get(self, request, *args, **kwargs):
        try:
            return Response(get_history().energy(time.time()), status=status.HTTP_200_OK)
        except Exception as e:
            logger.error(f"Error reading energy totals: {e}")
            return Response({"error": "Could not read energy totals"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class NewsFeedView(APIView):
    """
    GET /board-api/news/

    What's new in the Tenstorrent ecosystem (tt-awesome's feed), as plain text:
    ``{items, updated, stale, source, current_version, refreshing}``. Answers
    from memory or the disk copy without waiting on the network; a stale copy
    is refreshed in the background (``refreshing: true`` until it lands), and
    ``?refresh=1`` asks for a refresh now (rate-limited). A feed that can't be
    reached falls back to the last good copy (``stale: true``); with no copy at
    all the items are empty and ``error`` says why. Never a 500: the page is
    informational.
    """

    def get(self, request, *args, **kwargs):
        from .news import get_news

        try:
            force = request.query_params.get("refresh") in ("1", "true")
            return Response(get_news(force=force), status=status.HTTP_200_OK)
        except Exception as e:
            logger.error(f"Error building the news feed: {e}")
            return Response(
                {
                    "items": [],
                    "updated": None,
                    "stale": False,
                    "source": None,
                    "refreshing": False,
                    "error": "The news feed is unavailable right now.",
                },
                status=status.HTTP_200_OK,
            )
