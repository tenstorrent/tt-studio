# SPDX-License-Identifier: Apache-2.0
#
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import threading
import time
from collections import deque
from typing import Optional

import requests
from django.utils import timezone
from shared_config.logger_config import get_logger
from docker_control.models import ModelDeployment
from docker_control.tt_model_client import bare_metal_servers
from docker_control.docker_control_client import (
    ContainerNotFound,
    get_docker_client,
    http_status_of,
    is_service_unreachable,
)

logger = get_logger(__name__)

# Log lines kept as a dead model's failure message: enough to include the fatal error,
# which a backtrace usually follows rather than being the very last line.
_DEATH_LOG_LINES = 15


def _log_tail(path: Optional[str], lines: int = _DEATH_LOG_LINES) -> Optional[str]:
    """The last non-blank lines of a deployment's container log, or None."""
    if not path:
        return None
    try:
        with open(path, "r", errors="replace") as handle:
            recent = [line.rstrip() for line in deque(handle, maxlen=lines * 4) if line.strip()]
    except OSError:
        return None
    return "\n".join(recent[-lines:]) or None


def _record_unexpected_death(deployment, status: str, exit_code: Optional[int] = None) -> None:
    """Mark a deployment dead, with its container's last output as the reason.

    The same for every backend: both record the container's output at
    ``workflow_log_path`` (tt-inference-server's docker log file, or the community
    deploy log), which outlives the container. The exit code is kept too, since the
    container itself is removed.
    """
    from docker_control.deployment_sync import _classify_failure
    from docker_control.notifications import notify_unexpected_stop

    # The user may have pressed Stop since this poll read the record. Their stop
    # wins: leave the record as Stop wrote it rather than saving this stale copy
    # over it, and don't announce it as a crash.
    latest = ModelDeployment.objects.filter(id=deployment.id).first()
    if latest and latest.stopped_by_user:
        logger.info(f"{deployment.container_name} was stopped by the user; not recording a crash")
        return

    deployment.status = status
    deployment.stopped_at = timezone.now()
    if deployment.failure_reason is None:
        reason, message = _classify_failure(_log_tail(deployment.workflow_log_path))
        if exit_code is not None:
            reason = reason or "unknown"
            message = f"Container exited with code {exit_code}." + (f"\n{message}" if message else "")
        deployment.failure_reason = reason
        deployment.failure_message = message
    deployment.save()
    notify_unexpected_stop(deployment)


# Docker states that mean the container is finished. Only these clear it away: any
# other non-running state (paused, created, ...) is still a container someone may want.
_FINISHED_STATES = ("exited", "dead")


def _exit_code(container_info) -> Optional[int]:
    code = ((container_info or {}).get("attrs") or {}).get("State", {}).get("ExitCode")
    return code if isinstance(code, int) else None


def _remove_dead_container_in_background(deployment) -> None:
    """Clear a dead model's container without holding up the health poll.

    The community path goes through tt-model-manager, which is not bounded tightly
    enough to run inline: a slow stop would delay crash detection for every model.
    """
    threading.Thread(
        target=_remove_dead_container,
        args=(deployment,),
        name=f"remove-dead-{deployment.container_id[:12]}",
        daemon=True,
    ).start()


def _remove_dead_container(deployment) -> None:
    """Clear a dead model's container through the backend that started it.

    A community container is removed by tt-model-manager, which also resets its chips
    if the server was killed. Inference-server containers run with --rm and are
    usually gone already; anything left is removed directly.
    """
    from docker_control import launchers

    try:
        launchers.for_model_id(deployment.community_model_id).stop(deployment)
    except Exception as e:
        logger.warning(f"Could not stop dead container {deployment.container_name}: {e}")
    try:
        get_docker_client().remove_container(deployment.container_id, force=True)
    except Exception as e:
        if not (isinstance(e, ContainerNotFound) or http_status_of(e) == 404):
            logger.warning(f"Could not remove dead container {deployment.container_name}: {e}")


def _bare_metal_ids(deployments) -> Optional[set]:
    """Ids of the v6 bundle servers alive on the host; None when they cannot be listed."""
    if not any(d.community_model_id for d in deployments):
        return set()
    try:
        return {server["id"] for server in bare_metal_servers()}
    except requests.RequestException:
        return None


# Global variable to track if monitoring is running
_monitoring_thread = None
_stop_monitoring = False

# Whether the last poll found docker-control-service unreachable. Used purely to
# log the outage once on each transition instead of once per container per poll
# (a 5s poll over an overnight outage produced ~16k identical ERROR lines).
_service_unreachable = False


def _cleanup_stale_starting_records():
    """Remove stale 'starting' records that permanently block chip slots.

    Two categories are handled:

    1. pending_* records (created before the FastAPI /run call is made, e.g.
       when a non-CHAT deployment fails early): cleaned up after 10 minutes.

    2. FastAPI job_id records (CHAT models): the deployment_sync background
       thread normally transitions these to 'running' or 'stopped' within
       seconds.  As a final safety net, any that survive 35 minutes are marked
       'failed' here.  35 minutes gives the sync thread ample time to retry
       and avoids racing with legitimate long-running weight downloads.
    """
    try:
        now = timezone.now()
        pending_cutoff = now - timezone.timedelta(minutes=10)
        jobid_cutoff = now - timezone.timedelta(minutes=35)

        from docker_control.notifications import notify_model_failed

        starting_deployments = ModelDeployment.objects.filter(status="starting")
        for dep in starting_deployments:
            if dep.deployed_at is None:
                continue

            if dep.container_id.startswith("pending_"):
                # Legacy pending placeholder — clean up after 10 minutes
                if dep.deployed_at < pending_cutoff:
                    logger.info(
                        f"Cleaning up stale pending 'starting' record: {dep.model_name} "
                        f"(id={dep.id}, deployed_at={dep.deployed_at})"
                    )
                    dep.status = "failed"
                    dep.stopped_at = now
                    dep.save()
                    notify_model_failed(dep, "Timed out while starting.")
            else:
                # FastAPI job_id record that the sync thread did not resolve —
                # mark failed after 35 minutes and stop the container if it exists.
                if dep.deployed_at < jobid_cutoff:
                    logger.warning(
                        f"Cleaning up long-stale 'starting' record: {dep.model_name} "
                        f"(id={dep.id}, container_id={dep.container_id}, "
                        f"deployed_at={dep.deployed_at})"
                    )
                    try:
                        from docker_control.docker_utils import stop_container
                        stop_container(dep.container_id)
                    except Exception as stop_err:
                        logger.debug(
                            f"Could not stop container {dep.container_id} during timeout cleanup: {stop_err}"
                        )
                    dep.status = "failed"
                    dep.stopped_at = now
                    dep.save()
                    notify_model_failed(dep, "Timed out while starting.")
    except Exception as e:
        logger.error(f"Error cleaning up stale starting records: {e}")


def _service_is_back():
    """Probe docker-control-service — only called while an outage is already known.

    This adds no polling in the healthy case: reachability is learned for free
    from the container lookups the loop already performs, and this probe runs
    only once ``_service_unreachable`` is set. During an outage it replaces one
    failing lookup *per deployment* with a single cheap unauthenticated GET, so
    an outage costs less traffic than it did before, not more.

    Only a transport-level outage keeps us out. Any other failure returns True so
    monitoring resumes: the per-container logic already acts only on definitive
    signals, and reporting a real crash late is worse than tolerating an odd
    health response. Note ``/api/v1/health`` answers 200 even when it reports
    ``unhealthy``/``degraded`` in its body, and that body is deliberately ignored
    — the question is only whether the service answered at all.
    """
    try:
        get_docker_client().health()
    except Exception as e:
        if is_service_unreachable(e):
            return False
        logger.error(f"docker-control-service health check failed: {e}")
        return True
    _note_service_reachable()
    return True


def _note_service_unreachable(exc):
    """Log a docker-control-service outage once per transition into the outage."""
    global _service_unreachable
    if not _service_unreachable:
        _service_unreachable = True
        logger.warning(
            "docker-control-service is unreachable (%s). Container statuses cannot "
            "be determined and will be left untouched until it responds again; "
            "deployment records keep their last known status.",
            exc,
        )


def _note_service_reachable():
    """Log recovery once, the first time the service answers after an outage."""
    global _service_unreachable
    if _service_unreachable:
        _service_unreachable = False
        logger.info(
            "docker-control-service is reachable again; resuming container health checks"
        )


def check_container_health():
    """Check for containers that died unexpectedly and clean up stale records.

    A record is only ever demoted on a definitive signal from a
    docker-control-service that actually answered:

    * it reported a non-running Docker status (``exited``, ``dead``, …), or
    * it answered 404, meaning the container no longer exists (the normal case
      for the ``--rm`` containers TT Inference Server launches).

    Both are detected on the very next poll, so a genuine crash is still
    reported within ``_HEALTH_POLL_INTERVAL_SECONDS``. Anything else — most
    importantly the service being unreachable — carries no information about the
    container and must never change a record's status.
    """
    try:
        # Nothing to conclude about, so don't even probe — keeps an idle system
        # from issuing a health request every poll.
        if not ModelDeployment.objects.filter(status__in=["starting", "running"]).exists():
            return

        # Already known to be down — one cheap probe to see if it's back beats one
        # failing lookup per deployment. In the healthy case this is skipped
        # entirely, so the poll costs exactly what it did before.
        if _service_unreachable and not _service_is_back():
            return

        # Clean up stale pending records that block chip slots. Safe during an
        # outage: both branches decide purely on record age, never on a Docker
        # lookup, and the stop_container attempt is already best-effort.
        _cleanup_stale_starting_records()

        # Get all running deployments from database
        running_deployments = ModelDeployment.objects.filter(status="running")

        if not running_deployments.exists():
            return

        logger.debug(f"Checking health of {running_deployments.count()} running deployments")

        # Check actual Docker container status via docker-control-service
        docker_client = get_docker_client()
        bare_metal = _bare_metal_ids(running_deployments)

        for deployment in running_deployments:
            if deployment.container_id in (bare_metal or ()):
                continue
            try:
                # Get container info from docker-control-service
                container_info = docker_client.get_container(deployment.container_id)
                _note_service_reachable()
                actual_status = container_info.get("status", "unknown")  # running, exited, dead, etc.

                # If container is not running but we didn't mark it as stopped by user
                if actual_status not in ["running", "restarting"] and not deployment.stopped_by_user:
                    # Container died unexpectedly!
                    logger.warning(f"Container {deployment.container_name} died unexpectedly. Status: {actual_status}")

                    _record_unexpected_death(  # exited, dead, etc.
                        deployment, actual_status, _exit_code(container_info)
                    )
                    if actual_status in _FINISHED_STATES:
                        _remove_dead_container_in_background(deployment)

                    logger.info(f"Updated deployment record for unexpected death: {deployment.container_name}")

            except Exception as e:
                # A 404 is the definitive "container is gone" answer, and is the
                # normal outcome for the --rm containers TT Inference Server
                # launches. Accept it either pre-translated by the client or as a
                # raw 404 response, so detecting a real death never hinges on one
                # translation point.
                if isinstance(e, ContainerNotFound) or http_status_of(e) == 404:
                    if bare_metal is None and deployment.community_model_id:
                        continue  # may be a host server that could not be listed
                    _note_service_reachable()
                    if not deployment.stopped_by_user:
                        logger.warning(f"Container {deployment.container_name} not found - marking as dead")
                        _record_unexpected_death(deployment, "dead")

                        logger.info(f"Updated deployment record for missing container: {deployment.container_name}")

                # No definitive answer about this container — leave the record
                # alone. Demoting it here would report a false death for a model
                # that is still happily serving.
                elif is_service_unreachable(e):
                    _note_service_unreachable(e)
                else:
                    logger.error(f"Error checking container {deployment.container_id}: {e}")

    except Exception as e:
        logger.error(f"Error in check_container_health: {e}")


_HEALTH_POLL_INTERVAL_SECONDS = 5


def health_monitoring_loop():
    """Background thread that continuously monitors container health.

    Polls every _HEALTH_POLL_INTERVAL_SECONDS (5 s by default). Read-time
    reconciliation in get_canonical_deployments now catches dead containers on the next status fetch regardless of this loop, so this thread is the persistence layer (writing status="dead" / etc. to the store) rather than the sole detection path. 
    A 5s interval keeps the persistent store roughly current at negligible CPU cost.
    """
    global _stop_monitoring

    logger.info(
        "Starting container health monitoring service (interval=%ss)",
        _HEALTH_POLL_INTERVAL_SECONDS,
    )

    while not _stop_monitoring:
        try:
            check_container_health()
        except Exception as e:
            logger.error(f"Error in health monitoring loop: {e}")

        time.sleep(_HEALTH_POLL_INTERVAL_SECONDS)

    logger.info("Container health monitoring service stopped")


def start_health_monitoring():
    """Start the health monitoring background thread"""
    global _monitoring_thread, _stop_monitoring
    
    if _monitoring_thread is not None and _monitoring_thread.is_alive():
        logger.info("Health monitoring is already running")
        return
    
    _stop_monitoring = False
    _monitoring_thread = threading.Thread(target=health_monitoring_loop, daemon=True)
    _monitoring_thread.start()
    logger.info("Health monitoring thread started")


def stop_health_monitoring():
    """Stop the health monitoring background thread"""
    global _stop_monitoring, _monitoring_thread
    
    _stop_monitoring = True
    if _monitoring_thread:
        _monitoring_thread.join(timeout=5)
    logger.info("Health monitoring stopped")

