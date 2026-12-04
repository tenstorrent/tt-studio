# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""A cancelled v6 deploy must not leave an engine that Studio cannot see or stop.

The engine runs on the host, so cancelling the deploy marked its record stopped
while the engine kept the chips and the service port. With the record stopped,
nothing listed the server, and every Studio action (stop, redeploy, Reset All)
went by the listing or the record: none of them found it.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from rest_framework.test import APIRequestFactory

from docker_control import community_deploy, deployment_sync, docker_utils, views
from docker_control.models import ModelDeployment
from docker_control.test_bare_metal import SERVER, SERVER_ID
from docker_control.test_deploy_reservation import IsolatedStoreTestCase
from shared_config.community_model_config import community_model_id

JOB_ID = "1a2b3c4d"
MODEL_ID = community_model_id(SERVER["repo_id"], "default")
SERVER_OF_JOB = {**SERVER, "job_id": JOB_ID}


class CancelledDeployTestCase(IsolatedStoreTestCase):
    def _placeholder(self, status="starting", stopped_by_user=False, container_id=JOB_ID,
                     port=SERVER["port"]):
        dep = ModelDeployment.objects.create(
            container_id=container_id,
            container_name=SERVER["repo_id"],
            model_name=SERVER["repo_id"],
            device="blackhole",
            device_id=0,
            device_ids=SERVER["devices"],
            status=status,
            port=port,
            model_type="chat",
            community_model_id=MODEL_ID,
        )
        if stopped_by_user:
            dep.stopped_by_user = True
            dep.save()
        return dep

    def _record(self, container_id):
        return ModelDeployment.objects.get(container_id=container_id)

    def _canonical(self, servers):
        docker = MagicMock()
        docker.list_containers.return_value = {"containers": []}
        with patch.object(docker_utils, "get_docker_client", return_value=docker), \
             patch.object(docker_utils, "bare_metal_servers", lambda: servers), \
             patch.object(docker_utils, "_community_health_route", return_value="/health"):
            return docker_utils.get_canonical_deployments()


class CancelViewTests(CancelledDeployTestCase):
    def _cancel(self, outcome=None, plain=None):
        request = APIRequestFactory().post(f"/docker-api/deploy/cancel/{JOB_ID}/")
        with patch.object(views, "cancel_community_deployment",
                          return_value=outcome or {"status": "cancelled", "community": True}) as cancel, \
             patch.object(views.requests, "post") as post, \
             patch.object(views, "get_pull_job", return_value=None):
            response = views.CancelDeploymentView.as_view()(request, job_id=JOB_ID)
        return response, cancel, post

    def test_a_community_cancel_waits_for_the_server_before_the_record_is_stopped(self):
        self._placeholder()
        response, cancel, post = self._cancel()
        self.assertEqual(response.status_code, 200)
        cancel.assert_called_once_with(JOB_ID)
        post.assert_not_called()  # not the 5 second fire-and-forget of a download cancel
        record = self._record(JOB_ID)
        self.assertEqual((record.status, record.stopped_by_user), ("stopped", True))

    def test_a_cancel_that_failed_does_not_hide_the_deploy(self):
        self._placeholder()
        response, _, _ = self._cancel({"status": "error", "message": "did not stop"})
        self.assertEqual(response.status_code, 502)
        self.assertIn("did not stop", response.data["message"])
        record = self._record(JOB_ID)
        self.assertEqual((record.status, record.stopped_by_user), ("starting", False))

    def test_the_intent_is_recorded_before_the_wait_so_a_deploy_finishing_meanwhile_is_not_adopted(self):
        # The deploy can finish while its server is being stopped. deployment_sync then
        # has to see a cancelled deploy, not a completed one to bring up as running.
        self._placeholder()
        seen = {}

        def cancelling(job_id):
            record = self._record(JOB_ID)
            seen.update(status=record.status, stopped_by_user=record.stopped_by_user)
            with patch("docker_control.tt_model_client.stop_community_deployment",
                       return_value={"status": "success"}), \
                 patch("model_control.model_utils.update_deploy_cache"):
                deployment_sync._do_sync(JOB_ID, CompletionAfterCancelTests.PROGRESS)
            return {"status": "cancelled", "community": True}

        request = APIRequestFactory().post(f"/docker-api/deploy/cancel/{JOB_ID}/")
        with patch.object(views, "cancel_community_deployment", side_effect=cancelling), \
             patch.object(views, "get_pull_job", return_value=None):
            response = views.CancelDeploymentView.as_view()(request, job_id=JOB_ID)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(seen, {"status": "starting", "stopped_by_user": True})
        record = self._record(JOB_ID)  # still the job's record: never swapped to a running server
        self.assertEqual((record.status, record.stopped_by_user), ("stopped", True))

    def test_a_catalog_deploy_is_cancelled_as_before(self):
        dep = self._placeholder()
        dep.community_model_id = None
        dep.save()
        response, cancel, post = self._cancel()
        self.assertEqual(response.status_code, 200)
        cancel.assert_not_called()
        self.assertEqual(post.call_args.kwargs["timeout"], 5)
        self.assertEqual(self._record(JOB_ID).status, "stopped")


class CompletionAfterCancelTests(CancelledDeployTestCase):
    """The job finished anyway: its server must be stopped as the host process it is."""

    PROGRESS = {"status": "completed", "container_id": SERVER_ID,
                "container_name": SERVER["name"]}

    def _complete(self, how, stopped):
        self._placeholder(stopped_by_user=True)
        stop = MagicMock(return_value={"status": "success" if stopped else "error",
                                       "message": "x"})
        with patch("docker_control.tt_model_client.stop_community_deployment", stop), \
             patch.object(docker_utils, "stop_container") as docker_stop, \
             patch.object(docker_utils, "update_deploy_cache"), \
             patch("model_control.model_utils.update_deploy_cache"):
            if how == "sync":
                deployment_sync._do_sync(JOB_ID, self.PROGRESS)
            else:
                views._sync_chat_deployment_record(JOB_ID, self.PROGRESS)
        return stop, docker_stop

    def _check(self, how):
        stop, docker_stop = self._complete(how, stopped=True)
        stop.assert_called_once_with(SERVER["repo_id"], "default")
        docker_stop.assert_not_called()  # docker has never heard of a host server
        self.assertEqual(self._record(JOB_ID).status, "stopped")

    def test_sync_stops_the_server_through_tt_model_manager(self):
        self._check("sync")

    def test_the_progress_view_stops_the_server_through_tt_model_manager(self):
        self._check("view")

    def _check_unstoppable(self, how):
        self._complete(how, stopped=False)
        record = self._record(SERVER_ID)
        # Alive, so shown as deployed where it can be stopped, not hidden as stopped.
        self.assertEqual((record.status, record.stopped_by_user), ("running", False))

    def test_sync_keeps_a_server_it_could_not_stop_as_running(self):
        self._check_unstoppable("sync")

    def test_the_progress_view_keeps_a_server_it_could_not_stop_as_running(self):
        self._check_unstoppable("view")


class VisibleWhileAliveTests(CancelledDeployTestCase):
    """Nothing is deployed in Studio only if no engine is alive."""

    def test_a_cancelled_deploys_server_that_is_still_running_is_listed_as_deployed(self):
        self._placeholder(status="stopped", stopped_by_user=True)
        entry = self._canonical([SERVER_OF_JOB])[SERVER_ID]
        self.assertEqual(entry["status"], "running")
        self.assertEqual(entry["source"], "managed")
        self.assertEqual(entry["model_impl"].repo_id, SERVER["repo_id"])
        record = self._record(SERVER_ID)
        self.assertEqual((record.status, record.stopped_by_user), ("running", False))
        self.assertEqual(record.device_ids, SERVER["devices"])

    def test_a_server_from_before_job_ids_is_matched_by_bundle_and_port(self):
        self._placeholder(status="stopped", stopped_by_user=True)
        self.assertIn(SERVER_ID, self._canonical([SERVER]))
        self.assertEqual(self._record(SERVER_ID).status, "running")

    def test_a_server_on_another_port_is_not_taken_for_it(self):
        self._placeholder(status="stopped", stopped_by_user=True, port=20007)
        entry = self._canonical([SERVER])[SERVER_ID]
        self.assertEqual(entry["source"], "docker_only")  # still listed, so still visible
        self.assertEqual(ModelDeployment.objects.get(container_id=JOB_ID).status, "stopped")

    def test_a_server_no_record_leads_to_is_still_listed(self):
        self._placeholder(status="stopped", stopped_by_user=True, container_id="other-job")
        listing = self._canonical([SERVER_OF_JOB])
        self.assertEqual(listing[SERVER_ID]["source"], "docker_only")

    def test_a_stopped_deploy_whose_server_is_gone_stays_stopped(self):
        self._placeholder(status="stopped", stopped_by_user=True)
        self.assertEqual(self._canonical([]), {})
        self.assertEqual(self._record(JOB_ID).status, "stopped")

    def test_a_server_that_a_running_record_owns_is_not_taken_by_a_stopped_one(self):
        self._placeholder(status="stopped", stopped_by_user=True)
        ModelDeployment.objects.create(
            container_id=SERVER_ID, container_name=SERVER["name"], model_name=SERVER["repo_id"],
            device="blackhole", device_ids=SERVER["devices"], status="running",
            port=SERVER["port"], model_type="chat", community_model_id=MODEL_ID,
        )
        self._canonical([SERVER_OF_JOB])
        self.assertEqual(ModelDeployment.objects.get(container_id=JOB_ID).status, "stopped")

    def test_inference_api_is_asked_when_only_stopped_community_records_remain(self):
        self._placeholder(status="stopped", stopped_by_user=True)
        servers = MagicMock(return_value=[])
        self._canonical_with(servers)
        servers.assert_called_once()

    def _canonical_with(self, servers):
        docker = MagicMock()
        docker.list_containers.return_value = {"containers": []}
        with patch.object(docker_utils, "get_docker_client", return_value=docker), \
             patch.object(docker_utils, "bare_metal_servers", servers):
            return docker_utils.get_canonical_deployments()

    def test_an_unreachable_inference_api_does_not_break_a_listing_of_stopped_records(self):
        import requests

        self._placeholder(status="stopped", stopped_by_user=True)

        def unreachable():
            raise requests.ConnectionError()

        self.assertEqual(self._canonical_with(unreachable), {})


class StopOrphanTests(CancelledDeployTestCase):
    """Stop (and so --stop-model and Reset All Devices) reaches a server with no record."""

    def _stop(self, servers, stop_result=None):
        self._placeholder(status="stopped", stopped_by_user=True, container_id="other-job")
        outcome = {"status": "success"} if stop_result is None else stop_result
        docker = MagicMock()
        stop = MagicMock(return_value=outcome)

        async def consume():
            lines = []
            try:
                async for line in views._astream_stop_remove_container(SERVER_ID, SERVER_ID[:12]):
                    lines.append(line)
            except views._StopFailed as e:
                return lines, e
            return lines, None

        with patch.object(views, "bare_metal_servers", lambda: servers), \
             patch("docker_control.tt_model_client.stop_community_deployment", stop), \
             patch.object(views, "get_docker_client", return_value=docker), \
             patch.object(views, "update_deploy_cache"):
            lines, failure = asyncio.run(consume())
        return lines, failure, stop, docker

    def test_the_server_is_stopped_by_its_bundle_not_by_docker(self):
        lines, failure, stop, docker = self._stop([SERVER])
        self.assertIsNone(failure)
        stop.assert_called_once_with(SERVER["repo_id"])
        docker.stop_container.assert_not_called()  # docker would call it "already stopped"
        self.assertIn("stopped and removed successfully", lines[-1])

    def test_a_server_that_will_not_stop_fails_the_stop(self):
        _, failure, _, _ = self._stop([SERVER], {"status": "error", "message": "did not stop"})
        self.assertIn("did not stop", str(failure))
        self.assertIn("still running", str(failure))

    def test_a_container_costs_no_call_to_inference_api(self):
        ModelDeployment.objects.create(
            container_id="d" * 64, model_name="Llama", status="running", model_type="chat",
        )  # no community record anywhere: a plain docker stop
        with patch.object(views, "bare_metal_servers") as servers:
            self.assertIsNone(views._host_server_for("d" * 64))
        servers.assert_not_called()


class ResetAllTests(CancelledDeployTestCase):
    def test_reset_all_stops_a_server_left_running_by_a_cancelled_deploy(self):
        self._placeholder(status="stopped", stopped_by_user=True, container_id="other-job")
        stopped = []

        async def fake_stop(cid, truncated):
            stopped.append(cid)
            yield "stopped"

        listings = [{SERVER_ID: {"name": SERVER["name"]}}, {}]
        reset = SimpleNamespace(done=False)

        async def fake_reset(*args, **kwargs):
            reset.done = True
            yield ("ok", True)

        with patch.object(views, "get_container_status", side_effect=lambda: listings.pop(0)), \
             patch.object(views, "_astream_stop_remove_container", fake_stop), \
             patch.object(views, "_astream_tt_smi_reset", fake_reset), \
             patch.object(views, "_reset_all_write_state"):
            asyncio.run(views._run_reset_all_job())
        self.assertEqual(stopped, [SERVER_ID])
        self.assertTrue(reset.done)  # and only then is the board reset


class RedeployTests(CancelledDeployTestCase):
    IMPL = SimpleNamespace(repo_id=SERVER["repo_id"])

    def _redeploy(self, servers, stop_error=None, impl=None, device_ids=(0, 1, 2, 3)):
        with patch.object(community_deploy, "bare_metal_servers", lambda: servers), \
             patch.object(community_deploy, "stop_host_server", return_value=stop_error) as stop:
            refusal = community_deploy._stop_unowned_servers(impl or self.IMPL, list(device_ids))
        return refusal, stop

    def test_a_server_no_record_accounts_for_is_stopped_before_the_deploy(self):
        refusal, stop = self._redeploy([SERVER])
        self.assertIsNone(refusal)
        stop.assert_called_once_with(SERVER)

    def test_another_bundle_sharing_a_chip_is_in_the_way_too(self):
        other = {**SERVER, "id": "d" * 64, "repo_id": "ns/other", "devices": [3]}
        _, stop = self._redeploy([other])
        stop.assert_called_once_with(other)

    def test_another_bundle_on_other_chips_is_left_alone(self):
        other = {**SERVER, "id": "d" * 64, "repo_id": "ns/other", "devices": [4, 5]}
        _, stop = self._redeploy([other])
        stop.assert_not_called()

    def test_a_server_a_record_accounts_for_is_never_stopped(self):
        self._placeholder()  # the deploy that started it is still in flight
        _, stop = self._redeploy([SERVER_OF_JOB])
        stop.assert_not_called()

    def test_a_server_that_will_not_stop_refuses_the_deploy(self):
        refusal, _ = self._redeploy([SERVER], stop_error="did not stop")
        body, code = refusal
        self.assertEqual((code, body["error_type"]), (409, "orphaned_server"))
        self.assertIn("did not stop", body["message"])

    def test_an_unreachable_inference_api_does_not_block_the_deploy(self):
        import requests

        def unreachable():
            raise requests.ConnectionError()

        with patch.object(community_deploy, "bare_metal_servers", unreachable):
            self.assertIsNone(community_deploy._stop_unowned_servers(self.IMPL, [0]))
