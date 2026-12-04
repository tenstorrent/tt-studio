# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""--purge-model for community bundles (tt-model-manager): resolving their repo ids,
discovering what is installed, and removing it (docker, tt-model and the host
engine mocked; real files under a throwaway HOME)."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import tt_setup.cleanup as run
from tt_setup.cleanup import _community as _cm
from tt_setup.cleanup import _purge_model as _pm

BUNDLE = "mando2222/vibethinker-3b-blackhole-v51"      # v5.1 container bundle
THIN = "changh95/thin-bundle-p150"                      # v6 bundle, runs on the host
IMAGE = "tt-model/vibethinker-3b-blackhole-v51:abc123"
CATALOG = {"models": [
    {"model_name": "Llama-3.1-8B-Instruct", "docker_image": "ghcr.io/x/vllm:1",
     "hf_model_id": "meta-llama/Llama-3.1-8B-Instruct"},
]}
COMMUNITY_CATALOG = [BUNDLE, THIN, "someone/not-installed-p150"]


class _Tree:
    """A HOME with tt-model's index, pulled manifest and install folder, an HF
    cache holding each bundle's weights, and an (empty) TT Studio persistent volume."""

    def __init__(self, root):
        self.root = Path(root)
        self.home = self.root / "home"
        self.cache = self.home / ".cache" / "tt-model"
        self.hf = self.root / "hf"
        self.pv = self.root / "pv"
        for d in (self.cache, self.hf / "hub", self.pv / "backend_volume"):
            d.mkdir(parents=True, exist_ok=True)
        self.catalog = self.root / "catalog.json"
        self.catalog.write_text(json.dumps(CATALOG))
        self.index = {}

    def weights(self, repo):
        d = self.hf / "hub" / ("models--" + repo.replace("/", "--"))
        (d / "snapshots" / "abc").mkdir(parents=True, exist_ok=True)
        (d / "snapshots" / "abc" / "model.safetensors").write_text("w" * 200)
        return d

    def container_bundle(self, repo=BUNDLE, name="vibethinker-3b-blackhole-v51",
                         weights="mando2222/vibethinker-3b", aux=(), image=IMAGE):
        pulled = self.cache / "pulled" / repo.replace("/", "__")
        pulled.mkdir(parents=True, exist_ok=True)
        (pulled / _cm.MANIFEST_NAME).write_text(json.dumps({
            "name": name, "weights": {"repo_id": weights},
            "auxiliary_weights": [{"repo_id": a} for a in aux],
        }))
        self.index[repo] = {"repo_id": repo, "container": True, "image": image,
                            "manifest": str(pulled / _cm.MANIFEST_NAME)}
        self._save()
        return self.weights(weights)

    def thin_bundle(self, repo=THIN, weights="Qwen/Qwen3-4B"):
        install = self.cache / "models" / repo
        install.mkdir(parents=True, exist_ok=True)
        (install / "run.sh").write_text("#!/bin/sh\n")
        (install / _cm.MANIFEST_NAME).write_text(json.dumps({
            "name": "thin", "weights": {"repo_id": weights}, "deps": {}}))
        self.index[repo] = {"repo_id": repo, "self_contained": True, "install_dir": str(install)}
        self._save()
        return install, self.weights(weights)

    def _save(self):
        (self.cache / "installed.json").write_text(json.dumps(self.index))

    def env(self):
        return patch.dict(os.environ, {"HOME": str(self.home), "XDG_CACHE_HOME": ""})


class DiscoveryTests(unittest.TestCase):
    def _discover(self, tree, live=None, hosts=(), catalog=()):
        with tree.env(), patch.object(_cm, "_host_bundle_servers", return_value=list(hosts)):
            return _cm.installed_community_bundles(
                str(tree.hf), _pm._hf_cache_dirs_for_repo, live,
                lambda repo: [], [m.get("hf_model_id") for m in catalog])

    def test_container_bundle_is_found_with_image_and_weights(self):
        with tempfile.TemporaryDirectory() as tmp:
            tree = _Tree(tmp)
            weights = tree.container_bundle(aux=("mando2222/drafter",))
            tree.weights("mando2222/drafter")
            [entry] = self._discover(tree)
            self.assertEqual(entry["name"], BUNDLE)
            self.assertEqual(entry["image"], IMAGE)
            self.assertEqual(entry["community"]["kind"], "container")
            self.assertIsNone(entry["community"]["install_dir"])
            self.assertEqual(entry["hf_model_id"], "mando2222/vibethinker-3b")
            self.assertIn(str(weights), entry["hf_cache_dirs"])
            self.assertEqual(sum("drafter" in d for d in entry["hf_cache_dirs"]), 1)
            self.assertFalse(entry["orphan"])

    def test_thin_bundle_is_found_with_its_install_folder_and_no_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            tree = _Tree(tmp)
            install, weights = tree.thin_bundle()
            [entry] = self._discover(tree)
            self.assertEqual(entry["community"]["kind"], "bundle")
            self.assertEqual(entry["community"]["install_dir"], str(install))
            self.assertIsNone(entry["image"])
            self.assertEqual(entry["hf_cache_dirs"], [str(weights)])

    def test_running_container_and_host_engine_are_both_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            tree = _Tree(tmp)
            tree.container_bundle()
            tree.thin_bundle()
            server = {"id": "f" * 64, "repo_id": THIN.upper(), "name": "tt-model-thin-default",
                      "pid": 1, "port": 20001}
            entries = {e["name"]: e for e in self._discover(
                tree, live=["tt-model-vibethinker-3b-blackhole-v51-default", "unrelated"],
                hosts=[server])}
            self.assertEqual([r["container_name"] for r in entries[BUNDLE]["running"]],
                             ["tt-model-vibethinker-3b-blackhole-v51-default"])
            self.assertEqual(entries[THIN]["running"],
                             [{"container_name": "tt-model-thin-default", "host": True}])
            self.assertEqual(entries[THIN]["community"]["servers"], [server])

    def test_auxiliary_weights_used_elsewhere_are_not_offered(self):
        with tempfile.TemporaryDirectory() as tmp:
            tree = _Tree(tmp)
            tree.container_bundle(aux=("meta-llama/Llama-3.1-8B-Instruct", "x/shared-aux"))
            tree.container_bundle(repo="a/other-p150", name="other", weights="x/other",
                                  aux=("x/shared-aux",), image="tt-model/other:1")
            for repo in ("meta-llama/Llama-3.1-8B-Instruct", "x/shared-aux", "x/other"):
                tree.weights(repo)
            entries = {e["name"]: e for e in self._discover(tree, catalog=CATALOG["models"])}
            joined = " ".join(entries[BUNDLE]["hf_cache_dirs"])
            self.assertNotIn("Llama-3.1-8B-Instruct", joined)  # a catalog model's weights
            self.assertNotIn("shared-aux", joined)             # another bundle's too

    def test_legacy_tt_kernel_dir_and_corrupt_index_are_handled(self):
        with tempfile.TemporaryDirectory() as tmp:
            tree = _Tree(tmp)
            tree.container_bundle()
            legacy = tree.cache.with_name("tt-kernel")
            tree.cache.rename(legacy)
            self.assertEqual([e["name"] for e in self._discover(tree)], [BUNDLE])
            (legacy / "installed.json").write_text("{ nope")
            self.assertEqual(self._discover(tree), [])

    def test_nothing_installed_is_an_empty_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self._discover(_Tree(tmp)), [])

    def test_catalog_repos_prefer_the_enriched_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            shared = Path(tmp) / "app" / "backend" / "shared_config"
            shared.mkdir(parents=True)
            (shared / "community_catalog_bundled.json").write_text(
                json.dumps({"bundles": [{"repo": "a/bundled"}]}))
            with patch("tt_setup.constants.TT_STUDIO_ROOT", tmp):
                self.assertEqual(_cm.community_catalog_repos(), ["a/bundled"])
                (shared / "community_catalog_enriched.json").write_text(
                    json.dumps({"bundles": [{"repo": "a/enriched"}]}))
                self.assertEqual(_cm.community_catalog_repos(), ["a/enriched"])


class StandaloneServerTests(unittest.TestCase):
    """An engine started by `tt-model serve` itself has no TT Studio host record, only
    the pid file inside its install folder — it must still be stopped before the
    install is removed under it."""

    def test_a_live_serve_pid_in_the_install_folder_counts_as_running(self):
        import subprocess as sp
        import sys
        with tempfile.TemporaryDirectory() as tmp:
            tree = _Tree(tmp)
            install, _ = tree.thin_bundle()
            serve = sp.Popen([sys.executable, "-c", "import time; time.sleep(60)", str(install)])
            try:
                (install / _cm.SERVE_PID_FILE).write_text(f"{serve.pid}\n")
                with tree.env(), patch.object(_cm, "_host_bundle_servers", return_value=[]):
                    [entry] = _cm.installed_community_bundles(
                        str(tree.hf), _pm._hf_cache_dirs_for_repo, [], lambda r: [], [])
            finally:
                serve.kill()
                serve.wait()
            self.assertEqual(entry["community"]["standalone_pid"], serve.pid)
            self.assertEqual(len(entry["running"]), 1)
            with tree.env(), patch.object(_cm, "_host_bundle_servers", return_value=[]):
                [gone] = _cm.installed_community_bundles(
                    str(tree.hf), _pm._hf_cache_dirs_for_repo, [], lambda r: [], [])
            self.assertIsNone(gone["community"]["standalone_pid"])  # dead pid: not running
            self.assertEqual(gone["running"], [])

    def test_a_reused_pid_that_is_not_this_install_is_not_a_running_server(self):
        with tempfile.TemporaryDirectory() as tmp:
            tree = _Tree(tmp)
            install, _ = tree.thin_bundle()
            (install / _cm.SERVE_PID_FILE).write_text(f"{os.getpid()}\n")  # alive, but not serving this
            with tree.env(), patch.object(_cm, "_host_bundle_servers", return_value=[]):
                [entry] = _cm.installed_community_bundles(
                    str(tree.hf), _pm._hf_cache_dirs_for_repo, [], lambda r: [], [])
            self.assertIsNone(entry["community"]["standalone_pid"])


class TtModelDelegationTests(unittest.TestCase):
    def _artifact(self, tmp, with_cli=True):
        python = Path(tmp, "venv", "bin", "python")
        python.parent.mkdir(parents=True)
        python.write_text("")
        if with_cli:
            Path(python.parent, "tt-model").write_text("")
        return patch("tt_setup.model_manager.model_manager_python", return_value=str(python))

    def test_remove_install_runs_tt_model_rm_against_the_launchers_hf_home(self):
        seen = {}

        def fake_run(cmd, **kwargs):
            seen.update(cmd=cmd, env=kwargs["env"])
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as tmp, self._artifact(tmp), \
             patch("subprocess.run", side_effect=fake_run):
            self.assertEqual(_cm.remove_install(BUNDLE, "/data/hf"), (True, ""))
        self.assertEqual(seen["cmd"][1:], ["--no-color", "rm", BUNDLE])
        self.assertTrue(seen["cmd"][0].endswith("tt-model"))
        self.assertEqual(seen["env"]["HF_HOME"], "/data/hf")
        self.assertNotIn("--include-weights", seen["cmd"])  # weights are reference-counted by the caller

    def test_remove_install_reports_the_last_line_of_a_failure(self):
        with tempfile.TemporaryDirectory() as tmp, self._artifact(tmp), \
             patch("subprocess.run", return_value=SimpleNamespace(
                 returncode=1, stdout="", stderr="working…\nerror: docker daemon is down\n")):
            ok, detail = _cm.remove_install(BUNDLE, None)
        self.assertFalse(ok)
        self.assertEqual(detail, "error: docker daemon is down")

    def test_remove_install_without_the_artifact_says_so_and_runs_nothing(self):
        with tempfile.TemporaryDirectory() as tmp, self._artifact(tmp, with_cli=False), \
             patch("subprocess.run") as run_:
            ok, detail = _cm.remove_install(BUNDLE, None)
        self.assertFalse(ok)
        self.assertIn("not installed", detail)
        run_.assert_not_called()

    def test_stop_via_runner_uses_the_runner_stop_command(self):
        seen = {}

        def fake_run(cmd, **kwargs):
            seen["cmd"] = cmd
            return SimpleNamespace(returncode=0, stderr="", stdout='{"event": "result", "was_running": true}\n')

        with tempfile.TemporaryDirectory() as tmp, self._artifact(tmp), \
             patch("subprocess.run", side_effect=fake_run):
            self.assertTrue(_cm.stop_via_runner(BUNDLE))
        self.assertEqual(seen["cmd"][2:], ["stop", BUNDLE])
        self.assertTrue(seen["cmd"][1].endswith("tt_model_runner.py"))

    def test_stop_via_runner_is_false_on_an_error_event_or_without_the_artifact(self):
        with tempfile.TemporaryDirectory() as tmp, self._artifact(tmp), \
             patch("subprocess.run", return_value=SimpleNamespace(
                 returncode=0, stderr="", stdout='{"event": "error", "message": "boom"}\n')):
            self.assertFalse(_cm.stop_via_runner(BUNDLE))
        with tempfile.TemporaryDirectory() as tmp, self._artifact(tmp, with_cli=False), \
             patch("subprocess.run") as run_:
            Path(tmp, "venv", "bin", "python").unlink()
            self.assertFalse(_cm.stop_via_runner(BUNDLE))
            run_.assert_not_called()


class ResolveTests(unittest.TestCase):
    def test_fallback_names_are_tried_only_when_the_known_ones_miss(self):
        known = ["Llama-3.1-8B-Instruct", "Qwen3-32B"]
        fallback = [BUNDLE, "someone/llama-bundle"]
        # A catalog substring stays unique: "llama" must not turn ambiguous because
        # a community repo id also contains it.
        resolved, errors = run._resolve_model_names(["llama-3.1"], known, fallback)
        self.assertEqual(resolved, [("llama-3.1", "Llama-3.1-8B-Instruct")])
        self.assertEqual(errors, [])
        # An id only the community catalog knows resolves, case-insensitively.
        resolved, errors = run._resolve_model_names([BUNDLE.upper()], known, fallback)
        self.assertEqual(resolved, [(BUNDLE.upper(), BUNDLE)])
        resolved, _ = run._resolve_model_names(["vibethinker"], known, fallback)
        self.assertEqual([m for _, m in resolved], [BUNDLE])

    def test_unknown_name_still_errors_with_suggestions_from_both(self):
        resolved, errors = run._resolve_model_names(
            ["mando2222/vibethinker-3b-blackhole-v5"], ["Qwen3-32B"], [BUNDLE, "a/b"])
        self.assertEqual([m for _, m in resolved], [BUNDLE])  # unique substring
        resolved, errors = run._resolve_model_names(["totally-unknown"], ["Qwen3-32B"], [BUNDLE])
        self.assertEqual(resolved, [])
        self.assertEqual(errors[0][0], "totally-unknown")


class PurgeCommunityFlowTests(unittest.TestCase):
    """purge_models() end to end with docker, tt-model and the host engine mocked."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tree = _Tree(self._tmp.name)
        self.calls = []

    def _run(self, requested, *, yes=True, answer="y", live=(), hosts=(), docker="ok",
             images_present=True, remove_install=(True, ""), runner_ok=True, picker=None,
             tty=True, stop_count=1):
        tree, calls = self.tree, self.calls
        envvars = {"HOST_HF_HOME": str(tree.hf),
                   "HOST_PERSISTENT_STORAGE_VOLUME": str(tree.pv)}
        with contextlib.ExitStack() as stack:
            stack.enter_context(tree.env())
            stack.enter_context(patch.object(
                _pm, "get_env_var", side_effect=lambda name, default="": envvars.get(name, default)))
            stack.enter_context(patch.object(_pm, "_model_catalog_path", return_value=str(tree.catalog)))
            stack.enter_context(patch.object(_pm, "check_docker_access", return_value=True))
            stack.enter_context(patch.object(_pm, "_docker_daemon_status", return_value=docker))
            stack.enter_context(patch.object(_pm, "_docker_volume_names", return_value=[]))
            stack.enter_context(patch.object(_pm, "_running_container_names", return_value=list(live)))
            stack.enter_context(patch.object(_pm, "_docker_object_sizes", return_value=({}, {IMAGE: 4 * 10**9})))
            stack.enter_context(patch.object(_pm, "_docker_volume_mountpoints", return_value={}))
            stack.enter_context(patch.object(_pm, "_image_present", return_value=images_present))
            stack.enter_context(patch.object(
                _pm, "_remove_image_ref", side_effect=lambda ref, access: calls.append(("image", ref)) or True))
            stack.enter_context(patch.object(
                _pm, "_remove_docker_containers",
                side_effect=lambda ids, access: calls.append(("docker rm", tuple(ids))) or len(ids)))
            stack.enter_context(patch.object(
                _pm, "_stop_bare_metal_servers",
                side_effect=lambda repo_id=None: calls.append(("host stop", repo_id)) or stop_count))
            stack.enter_context(patch.object(_cm, "_host_bundle_servers", return_value=list(hosts)))
            stack.enter_context(patch.object(
                _cm, "stop_via_runner",
                side_effect=lambda repo: calls.append(("runner stop", repo)) or runner_ok))
            stack.enter_context(patch.object(
                _cm, "remove_install",
                side_effect=lambda repo, hf: calls.append(("tt-model rm", repo)) or remove_install))
            stack.enter_context(patch.object(
                _cm, "community_catalog_repos", return_value=list(COMMUNITY_CATALOG)))
            stack.enter_context(patch.object(_pm.sys.stdin, "isatty", return_value=tty))
            stack.enter_context(patch("builtins.input", return_value=answer))
            if picker is not None:
                stack.enter_context(patch.object(_pm, "ask", return_value=picker))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = run.purge_models(SimpleNamespace(
                    purge_model=requested, yes=yes, no_sudo=True))
        return code, " ".join(out.getvalue().split())

    # --- resolution

    def test_community_id_resolves_case_insensitively(self):
        weights = self.tree.container_bundle()
        code, text = self._run([BUNDLE.upper()])
        self.assertEqual(code, 0, text)
        self.assertNotIn("Unknown model", text)
        self.assertIn(f"{BUNDLE.upper()} → {BUNDLE}", text)
        self.assertFalse(weights.exists())

    def test_listed_but_not_installed_bundle_is_nothing_to_remove_not_unknown(self):
        self.tree.container_bundle()
        code, text = self._run(["someone/not-installed-p150"])
        self.assertEqual(code, 0, text)
        self.assertNotIn("Unknown model", text)
        self.assertIn("nothing installed", text)
        self.assertEqual(self.calls, [])

    def test_a_truly_unknown_id_still_exits_1_and_touches_nothing(self):
        weights = self.tree.container_bundle()
        code, text = self._run(["nobody/no-such-bundle"])
        self.assertEqual(code, 1)
        self.assertIn("Unknown model", text)
        self.assertTrue(weights.exists())
        self.assertEqual(self.calls, [])

    # --- what a purge removes

    def test_container_bundle_loses_weights_image_and_install(self):
        weights = self.tree.container_bundle()
        code, text = self._run([BUNDLE])
        self.assertEqual(code, 0, text)
        self.assertFalse(weights.exists())
        self.assertIn(("image", IMAGE), self.calls)
        self.assertIn(("tt-model rm", BUNDLE), self.calls)
        self.assertIn("Reclaims", text)

    def test_the_install_is_removed_before_the_image_step(self):
        self.tree.container_bundle()
        self._run([BUNDLE])
        self.assertLess(self.calls.index(("tt-model rm", BUNDLE)),
                        self.calls.index(("image", IMAGE)))

    def test_image_already_removed_by_tt_model_is_not_reported_as_missed(self):
        self.tree.container_bundle()
        code, text = self._run([BUNDLE], images_present=False)
        self.assertEqual(code, 0, text)
        self.assertNotIn(("image", IMAGE), self.calls)

    def test_image_shared_with_another_installed_bundle_is_kept(self):
        self.tree.container_bundle()
        self.tree.container_bundle(repo="a/sibling-p150", name="sibling",
                                   weights="a/sibling-weights", image=IMAGE)
        code, text = self._run([BUNDLE])
        self.assertEqual(code, 0, text)
        self.assertNotIn(("image", IMAGE), self.calls)
        self.assertIn("a/sibling-p150", text)
        self.assertIn("kept", text)

    def test_weights_shared_with_another_bundle_are_kept(self):
        weights = self.tree.container_bundle(weights="x/shared")
        self.tree.container_bundle(repo="a/sibling-p150", name="sibling", weights="x/shared",
                                   image="tt-model/sibling:1")
        code, text = self._run([BUNDLE])
        self.assertEqual(code, 0, text)
        self.assertTrue(weights.exists())
        self.assertIn("still used by a/sibling-p150", text)

    def test_weights_of_a_catalog_model_are_kept(self):
        weights = self.tree.container_bundle(weights="meta-llama/Llama-3.1-8B-Instruct")
        code, text = self._run([BUNDLE])
        self.assertEqual(code, 0, text)
        self.assertTrue(weights.exists())
        self.assertIn("Llama-3.1-8B-Instruct", text)

    def test_thin_bundle_stops_its_host_engine_first_then_removes_everything(self):
        install, weights = self.tree.thin_bundle()
        server = {"id": "f" * 64, "repo_id": THIN, "name": "tt-model-thin-default",
                  "pid": 4242, "port": 20001}
        code, text = self._run([THIN], hosts=[server])
        self.assertEqual(code, 0, text)
        self.assertEqual(self.calls[0], ("host stop", THIN))
        self.assertLess(self.calls.index(("host stop", THIN)),
                        self.calls.index(("tt-model rm", THIN)))
        self.assertFalse(weights.exists())
        self.assertIn("running on the host", text)

    def test_thin_bundle_needs_no_docker(self):
        install, weights = self.tree.thin_bundle()
        code, text = self._run([THIN], docker="down")
        self.assertEqual(code, 0, text)
        self.assertFalse(weights.exists())
        self.assertIn(("tt-model rm", THIN), self.calls)

    def test_running_container_bundle_is_stopped_through_the_runner(self):
        self.tree.container_bundle()
        code, text = self._run([BUNDLE], live=["tt-model-vibethinker-3b-blackhole-v51-default"])
        self.assertEqual(code, 0, text)
        self.assertEqual(self.calls[0], ("runner stop", BUNDLE))

    def test_runner_failure_falls_back_to_removing_the_container(self):
        self.tree.container_bundle()
        name = "tt-model-vibethinker-3b-blackhole-v51-default"
        code, _ = self._run([BUNDLE], live=[name], runner_ok=False)
        self.assertEqual(code, 0)
        self.assertIn(("docker rm", (name,)), self.calls)

    def test_a_server_that_will_not_stop_blocks_the_removal_of_its_bundle(self):
        install, weights = self.tree.thin_bundle()
        server = {"id": "f" * 64, "repo_id": THIN, "name": "tt-model-thin-default",
                  "pid": 4242, "port": 20001}
        code, text = self._run([THIN], hosts=[server], stop_count=0)
        self.assertEqual(code, 1)
        self.assertTrue(install.exists())
        self.assertTrue(weights.exists())
        self.assertNotIn(("tt-model rm", THIN), self.calls)
        self.assertIn("still running", text)

    def test_only_the_requested_bundle_is_touched(self):
        weights = self.tree.container_bundle()
        install, thin_weights = self.tree.thin_bundle()
        self._run([BUNDLE])
        self.assertTrue(install.exists())
        self.assertTrue(thin_weights.exists())
        self.assertNotIn(("tt-model rm", THIN), self.calls)

    def test_abort_at_the_prompt_deletes_nothing(self):
        weights = self.tree.container_bundle()
        code, text = self._run([BUNDLE], yes=False, answer="n")
        self.assertEqual(code, 0)
        self.assertTrue(weights.exists())
        self.assertEqual(self.calls, [])

    def test_a_failed_tt_model_rm_is_reported_and_exits_nonzero(self):
        weights = self.tree.container_bundle()
        code, text = self._run([BUNDLE], remove_install=(False, "docker daemon is down"))
        self.assertEqual(code, 1)
        self.assertIn("docker daemon is down", text)
        self.assertIn(f"tt-model rm {BUNDLE}", text)
        self.assertFalse(weights.exists())  # the part that could be removed, was

    # --- picker

    def test_picker_lists_community_bundles(self):
        weights = self.tree.container_bundle()
        code, text = self._run([_pm._PURGE_MODEL_PICKER], picker="1")
        self.assertEqual(code, 0, text)
        self.assertIn("community bundle", text)
        self.assertIn(BUNDLE, text)
        self.assertFalse(weights.exists())
        self.assertIn(("tt-model rm", BUNDLE), self.calls)


if __name__ == "__main__":
    unittest.main()
