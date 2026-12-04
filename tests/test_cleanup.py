# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

# After the refactor the cleanup helpers live in tt_setup.cleanup. Patch targets
# must point at that module so intra-module calls (e.g. cleanup_resources ->
# _cleanup_runtime) are intercepted; patching the run shim would not reach them.
# Pre-refactor (no tt_setup package) this falls back to the monolithic run module.
try:
    import tt_setup.cleanup as run
except ImportError:
    import run

# Post-split, cleanup lives in submodules; intra-module patches must target the
# submodule that actually reads the name (cleanup_resources -> _orchestrate,
# _cleanup_runtime -> _runtime, _write_browser_cleanup_sentinel -> _resource_ops).
try:
    from tt_setup.cleanup import _orchestrate as _cl_orch
    from tt_setup.cleanup import _runtime as _cl_runt
    from tt_setup.cleanup import _resource_ops as _cl_rops
except ImportError:
    _cl_orch = _cl_runt = _cl_rops = run

# Preference helpers (save_preference / is_first_time_setup / PREFS_FILE_PATH) live
# in tt_setup.env_config after the refactor. The terms-acceptance gate must patch
# and call them on that module so save_preference writes to the patched path.
# Pre-refactor they live in the monolithic run module.
try:
    from tt_setup.env_config import _preferences as prefs_mod
except ImportError:
    prefs_mod = run


class CleanupAllTests(unittest.TestCase):
    def _patch_cleanup_paths(self, root, sentinel):
        setup_config = root / ".tt_studio_setup_config.json"
        docker_log = root / "docker-control-service.log"
        docker_pid = root / "docker-control-service.pid"
        return (
            patch.object(_cl_orch, "TT_STUDIO_ROOT", str(root)),
            patch.object(_cl_orch, "ENV_FILE_PATH", str(root / ".env")),
            patch.object(_cl_orch, "LEGACY_ENV_FILE_PATH", str(root / "app" / ".env")),
            patch.object(_cl_orch, "LEGACY_ENV_BACKUP_PATH", str(root / "app" / ".env-old")),
            patch.object(_cl_orch, "STARTUP_LOG_FILE", str(root / "startup.log")),
            patch.object(_cl_orch, "TT_STUDIO_CONFIG_PATH", str(root / ".tt_studio_config.json")),
            patch.object(_cl_orch, "PREFS_FILE_PATH", str(root / ".tt_studio_preferences.json")),
            patch.object(_cl_orch, "SETUP_CONFIG_FILE_PATH", str(setup_config)),
            patch.object(_cl_orch, "LEGACY_SETUP_CONFIG_FILE_PATH", str(root / ".tt_studio_easy_config.json")),
            patch.object(_cl_orch, "MODEL_RUN_LOG_FILE", str(root / "model_run.log")),
            patch.object(_cl_orch, "FASTAPI_PID_FILE", str(root / "fastapi.pid")),
            patch.object(_cl_orch, "DOCKER_CONTROL_LOG_FILE", str(docker_log)),
            patch.object(_cl_orch, "DOCKER_CONTROL_PID_FILE", str(docker_pid)),
            patch.object(_cl_orch, "INFERENCE_API_DIR", str(root / "inference-api")),
            patch.object(_cl_orch, "DOCKER_CONTROL_SERVICE_DIR", str(root / "docker-control-service")),
            patch.object(_cl_rops, "BROWSER_CLEANUP_SENTINEL", str(sentinel)),
        )

    def test_preserved_summary_uses_install_mode_cleanup_command(self):
        for is_pip_install, expected_command in (
            (True, "tt-studio --purge-all"),
            (False, "python run.py --purge-all"),
        ):
            with self.subTest(is_pip_install=is_pip_install):
                with contextlib.ExitStack() as stack:
                    stack.enter_context(patch.object(
                        _cl_orch.install_mode, "is_pip_install", return_value=is_pip_install,
                    ))
                    stack.enter_context(patch.object(
                        _cl_orch, "LAUNCH_CMD", _cl_orch.install_mode.launch_cmd(),
                    ))
                    stack.enter_context(patch.object(_cl_orch, "_docker_daemon_status", return_value="down"))
                    panel = stack.enter_context(patch.object(_cl_orch, "kept_panel", return_value="panel"))
                    stack.enter_context(patch.object(_cl_orch.console, "print"))

                    _cl_orch._print_preserved_summary(has_docker_access=False)

                footer = panel.call_args.args[2]
                self.assertIn(f"[accent]{expected_command}[/accent]", footer[0])

    def test_cleanup_helpers_handle_sizes_and_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            nested = Path(tmp) / "nested"
            nested.mkdir()
            (nested / "a.txt").write_text("abc")
            (nested / "b.txt").write_text("de")

            self.assertEqual(run._format_bytes(0), "0 B")
            self.assertEqual(run._format_bytes(1024), "1.0 KB")
            self.assertEqual(run._path_size(str(nested)), 5)

            self.assertTrue(run._remove_path(str(nested), no_sudo=True))
            self.assertFalse(nested.exists())

    def test_remove_directory_contents_preserves_tracked_bootstrap(self):
        with tempfile.TemporaryDirectory() as tmp:
            workflow_venvs = Path(tmp) / ".workflow_venvs"
            generated = workflow_venvs / "generated_venv"
            generated.mkdir(parents=True)
            (generated / "payload.txt").write_text("generated")
            bootstrap = workflow_venvs / ".venv_bootstrap_uv"
            bootstrap.write_text("tracked")

            self.assertTrue(run._remove_directory_contents(
                str(workflow_venvs),
                preserve_names={".venv_bootstrap_uv"},
                no_sudo=True,
            ))
            self.assertTrue(bootstrap.exists())
            self.assertFalse(generated.exists())

    def test_write_browser_cleanup_sentinel_uses_numeric_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            sentinel = Path(tmp) / "public" / ".cleanup-pending"
            with patch.object(_cl_rops, "BROWSER_CLEANUP_SENTINEL", str(sentinel)):
                token = run._write_browser_cleanup_sentinel()

            self.assertIsNotNone(token)
            self.assertTrue(token.isdigit())
            self.assertEqual(sentinel.read_text(), token)

    def test_cleanup_all_aborts_before_destructive_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sentinel = root / "app" / "frontend" / "public" / ".cleanup-pending"
            called = {"runtime": False, "images": False, "sentinel": False}
            with contextlib.ExitStack() as stack:
                for patcher in self._patch_cleanup_paths(root, sentinel):
                    stack.enter_context(patcher)
                stack.enter_context(patch.object(_cl_orch, "check_docker_access", return_value=True))
                stack.enter_context(patch.object(_cl_orch, "_docker_reclaimable_bytes", return_value={
                    "images": 0, "model_volumes": 0, "app_volumes": 0, "anon_volumes": 0}))
                stack.enter_context(patch.object(_cl_orch, "_docker_shared_inventory", return_value={
                    "model_volumes": 0, "app_volumes": 0, "images": 0, "deployments": 0}))
                stack.enter_context(patch("builtins.input", return_value="n"))
                stack.enter_context(patch.object(_cl_orch,
                    "_cleanup_runtime",
                    side_effect=lambda *args, **kwargs: called.__setitem__("runtime", True),
                ))
                stack.enter_context(patch.object(_cl_orch,
                    "_remove_local_tt_studio_images",
                    side_effect=lambda *args, **kwargs: called.__setitem__("images", True),
                ))
                stack.enter_context(patch.object(_cl_orch,
                    "_write_browser_cleanup_sentinel",
                    side_effect=lambda: called.__setitem__("sentinel", True),
                ))
                args = SimpleNamespace(cleanup_all=True, yes=False, no_sudo=True, dev=False)
                with contextlib.redirect_stdout(io.StringIO()):
                    run.cleanup_resources(args)

            self.assertEqual(called, {"runtime": False, "images": False, "sentinel": False})

    def test_cleanup_all_yes_removes_state_and_arms_browser_wipe(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            persistent = root / "tt_studio_persistent_volume"
            persistent.mkdir()
            (persistent / "user_config.json").write_text('{"hf_token": "hf_test"}')
            env_file = root / ".env"
            env_file.write_text("HF_TOKEN=hf_test\n")
            # Legacy pre-consolidation files must also be scrubbed so --cleanup-all
            # cannot leave a stale HF_TOKEN behind (issue #984).
            legacy_env = root / "app" / ".env"
            legacy_env.parent.mkdir(parents=True, exist_ok=True)
            legacy_env.write_text("HF_TOKEN=hf_stale\n")
            legacy_env_old = root / "app" / ".env-old"
            legacy_env_old.write_text("HF_TOKEN=hf_stale\n")
            startup_log = root / "startup.log"
            startup_log.write_text("log")
            prefs = root / ".tt_studio_preferences.json"
            prefs.write_text("{}")
            config_store_file = root / ".tt_studio_config.json"
            config_store_file.write_text('{"version": 1, "preferences": {}}')
            workflow_venvs = root / ".workflow_venvs"
            workflow_generated = workflow_venvs / "generated_venv"
            workflow_generated.mkdir(parents=True)
            (workflow_generated / "payload.txt").write_text("generated")
            workflow_bootstrap = workflow_venvs / ".venv_bootstrap_uv"
            workflow_bootstrap.write_text("tracked")
            sentinel = root / "app" / "frontend" / "public" / ".cleanup-pending"

            with contextlib.ExitStack() as stack:
                for patcher in self._patch_cleanup_paths(root, sentinel):
                    stack.enter_context(patcher)
                stack.enter_context(patch.object(_cl_orch,
                    "get_env_var",
                    side_effect=lambda name, default="": default,
                ))
                stack.enter_context(patch.object(_cl_orch, "check_docker_access", return_value=True))
                stack.enter_context(patch.object(_cl_orch, "_docker_reclaimable_bytes", return_value={
                    "images": 0, "model_volumes": 0, "app_volumes": 0, "anon_volumes": 0}))
                stack.enter_context(patch.object(_cl_orch, "_docker_shared_inventory", return_value={
                    "model_volumes": 0, "app_volumes": 0, "images": 0, "deployments": 0}))
                stack.enter_context(patch.object(_cl_orch, "_cleanup_runtime"))
                stack.enter_context(patch.object(_cl_orch, "_remove_local_tt_studio_images", return_value=0))
                stack.enter_context(patch.object(_cl_orch, "_remove_tt_studio_model_volumes", return_value=0))
                stack.enter_context(patch.object(_cl_orch, "_remove_marketplace_app_volumes", return_value=0))
                stack.enter_context(patch.object(_cl_orch, "_prune_anonymous_volumes", return_value=0))
                args = SimpleNamespace(cleanup_all=True, yes=True, no_sudo=True, dev=False)
                with contextlib.redirect_stdout(io.StringIO()):
                    run.cleanup_resources(args)

            self.assertFalse(persistent.exists())
            self.assertFalse(env_file.exists())
            self.assertFalse(legacy_env.exists())
            self.assertFalse(legacy_env_old.exists())
            self.assertFalse(startup_log.exists())
            self.assertFalse(prefs.exists())
            self.assertFalse(config_store_file.exists())
            self.assertTrue(workflow_bootstrap.exists())
            self.assertFalse(workflow_generated.exists())
            self.assertTrue(sentinel.exists())
            self.assertTrue(sentinel.read_text().isdigit())

    def test_purge_all_keep_hf_cache_leaves_weights_and_wipes_the_rest(self):
        # --purge-all --keep-hf-cache must not even look at the HF cache, so a
        # user's downloaded weights survive a full reset of everything else.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            persistent = root / "tt_studio_persistent_volume"
            persistent.mkdir()
            env_file = root / ".env"
            env_file.write_text("HF_TOKEN=hf_test\n")
            hf_model = root / "hf" / "models--org--model"
            hf_model.mkdir(parents=True)
            (hf_model / "weights.bin").write_text("w")
            sentinel = root / "app" / "frontend" / "public" / ".cleanup-pending"

            with contextlib.ExitStack() as stack:
                for patcher in self._patch_cleanup_paths(root, sentinel):
                    stack.enter_context(patcher)
                stack.enter_context(patch.object(_cl_orch,
                    "get_env_var", side_effect=lambda name, default="": default))
                stack.enter_context(patch.object(_cl_orch, "check_docker_access", return_value=True))
                stack.enter_context(patch.object(_cl_orch, "_docker_reclaimable_bytes", return_value={
                    "images": 0, "model_volumes": 0, "app_volumes": 0, "anon_volumes": 0}))
                stack.enter_context(patch.object(_cl_orch, "_docker_shared_inventory", return_value={
                    "model_volumes": 0, "app_volumes": 0, "images": 0, "deployments": 0}))
                stack.enter_context(patch.object(_cl_orch, "_cleanup_runtime"))
                stack.enter_context(patch.object(_cl_orch, "_remove_local_tt_studio_images", return_value=0))
                stack.enter_context(patch.object(_cl_orch, "_remove_tt_studio_model_volumes", return_value=0))
                stack.enter_context(patch.object(_cl_orch, "_remove_marketplace_app_volumes", return_value=0))
                stack.enter_context(patch.object(_cl_orch, "_prune_anonymous_volumes", return_value=0))
                listed = stack.enter_context(patch.object(
                    _cl_orch, "_hf_cache_model_dirs",
                    return_value=[("org/model", str(hf_model), 1)]))
                args = SimpleNamespace(cleanup_all=True, yes=True, no_sudo=True, dev=False,
                                       keep_hf_cache=True)
                with contextlib.redirect_stdout(io.StringIO()):
                    run.cleanup_resources(args)

            listed.assert_not_called()
            self.assertTrue(hf_model.exists())
            self.assertFalse(persistent.exists())
            self.assertFalse(env_file.exists())

    def test_plain_stop_preserves_welcome_setup_state(self):
        # A plain --stop must leave user_config.env byte-identical — secrets AND
        # the SETUP_COMPLETE flag — so the Welcome wizard doesn't re-run on the
        # next bring-up. Only --purge-all resets first-run state.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            backend_volume = root / "tt_studio_persistent_volume" / "backend_volume"
            backend_volume.mkdir(parents=True)
            user_config = backend_volume / "user_config.env"
            original = "HF_TOKEN=hf_test\nSETUP_COMPLETE=true\n"
            user_config.write_text(original)

            with contextlib.ExitStack() as stack:
                stack.enter_context(patch.object(_cl_orch, "TT_STUDIO_ROOT", str(root)))
                stack.enter_context(patch.object(_cl_orch,
                    "get_env_var",
                    side_effect=lambda name, default="": default,
                ))
                stack.enter_context(patch.object(_cl_orch, "check_docker_access", return_value=True))
                stack.enter_context(patch.object(_cl_orch, "_cleanup_runtime"))
                stack.enter_context(patch.object(_cl_orch, "_docker_daemon_status", return_value="down"))
                args = SimpleNamespace(cleanup_all=False, yes=False, no_sudo=True, dev=False)
                with contextlib.redirect_stdout(io.StringIO()):
                    run.cleanup_resources(args)

            self.assertEqual(user_config.read_text(), original)


class PurgeAllSharedDockerTests(unittest.TestCase):
    """Docker volumes, images and model containers are machine-wide objects with
    no per-install label: every TT-Studio checkout on the box uses the same
    volume_id_* / tt_studio_*_data names and the same image refs. --purge-all
    therefore has to say it reaches them, and --yes alone must not be enough."""

    _patch_cleanup_paths = CleanupAllTests._patch_cleanup_paths

    SHARED = {"model_volumes": 4, "app_volumes": 2, "images": 7, "deployments": 1}
    NONE = {"model_volumes": 0, "app_volumes": 0, "images": 0, "deployments": 0}
    SIZES = {"images": 60 * 10**9, "model_volumes": 40 * 10**9,
             "app_volumes": 10**9, "anon_volumes": 0}

    def _run(self, *, yes, all_installs=False, inventory=None, answer="n",
             tty=True, sizes=None):
        """cleanup_resources(--purge-all) in a throwaway root. Returns a dict with
        the result, whether the user was prompted, what docker removal ran, the
        panel/console text, and the root."""
        out = {}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            persistent = root / "tt_studio_persistent_volume"
            persistent.mkdir()
            env_file = root / ".env"
            env_file.write_text("HF_TOKEN=x\n")
            sentinel = root / "app" / "frontend" / "public" / ".cleanup-pending"
            asked, removed, text = [], [], []
            with contextlib.ExitStack() as stack:
                for patcher in self._patch_cleanup_paths(root, sentinel):
                    stack.enter_context(patcher)
                stack.enter_context(patch.object(
                    _cl_orch, "get_env_var", side_effect=lambda name, default="": default))
                stack.enter_context(patch.object(_cl_orch, "check_docker_access", return_value=True))
                stack.enter_context(patch.object(
                    _cl_orch, "_docker_reclaimable_bytes", return_value=sizes or self.SIZES))
                stack.enter_context(patch.object(
                    _cl_orch, "_docker_shared_inventory",
                    return_value=inventory if inventory is not None else self.SHARED))
                stack.enter_context(patch.object(
                    _cl_orch, "_cleanup_runtime",
                    side_effect=lambda *a, **k: removed.append("runtime")))
                for name in ("_remove_local_tt_studio_images", "_remove_tt_studio_model_volumes",
                             "_remove_marketplace_app_volumes", "_prune_anonymous_volumes"):
                    stack.enter_context(patch.object(
                        _cl_orch, name, side_effect=lambda *a, _n=name, **k: removed.append(_n) or 0))
                stack.enter_context(patch.object(_cl_orch.sys.stdin, "isatty", return_value=tty))
                stack.enter_context(patch("builtins.input", side_effect=lambda *a: asked.append(a) or answer))
                real_notice = _cl_orch.notice_panel
                stack.enter_context(patch.object(
                    _cl_orch, "notice_panel",
                    side_effect=lambda title, lines, **k: text.append(title + "\n" + "\n".join(lines))
                    or real_notice(title, lines, **k)))
                buffer = io.StringIO()
                with contextlib.redirect_stdout(buffer):
                    out["result"] = run.cleanup_resources(SimpleNamespace(
                        cleanup_all=True, yes=yes, all_installs=all_installs,
                        no_sudo=True, dev=False))
                text.append(buffer.getvalue())
            out.update(asked=asked, removed=removed, text="\n".join(text),
                       state_survived=persistent.exists() and env_file.exists())
        return out

    def test_yes_alone_still_asks_when_docker_objects_are_shared(self):
        out = self._run(yes=True, answer="n")
        self.assertEqual(len(out["asked"]), 1)
        self.assertFalse(out["result"])
        self.assertEqual(out["removed"], [])
        self.assertTrue(out["state_survived"])

    def test_yes_alone_proceeds_once_the_user_confirms(self):
        out = self._run(yes=True, answer="y")
        self.assertEqual(len(out["asked"]), 1)
        self.assertTrue(out["result"])
        self.assertIn("_remove_tt_studio_model_volumes", out["removed"])
        self.assertFalse(out["state_survived"])

    def test_all_installs_with_yes_skips_the_prompt(self):
        out = self._run(yes=True, all_installs=True)
        self.assertEqual(out["asked"], [])
        self.assertTrue(out["result"])
        self.assertIn("_remove_local_tt_studio_images", out["removed"])

    def test_all_installs_without_yes_still_prompts(self):
        out = self._run(yes=False, all_installs=True, answer="n")
        self.assertEqual(len(out["asked"]), 1)
        self.assertFalse(out["result"])
        self.assertEqual(out["removed"], [])

    def test_non_interactive_yes_without_the_flag_refuses_and_names_the_flag(self):
        out = self._run(yes=True, tty=False)
        self.assertEqual(out["asked"], [])
        self.assertFalse(out["result"])
        self.assertEqual(out["removed"], [])
        self.assertTrue(out["state_survived"])
        self.assertIn("--all-installs", out["text"])

    def test_non_interactive_with_the_flag_proceeds(self):
        out = self._run(yes=True, all_installs=True, tty=False)
        self.assertTrue(out["result"])

    def test_yes_is_unchanged_when_no_shared_docker_object_exists(self):
        out = self._run(yes=True, inventory=self.NONE,
                        sizes={"images": 0, "model_volumes": 0, "app_volumes": 0, "anon_volumes": 0})
        self.assertEqual(out["asked"], [])
        self.assertTrue(out["result"])

    def test_danger_panel_says_other_installs_are_affected_with_counts(self):
        out = self._run(yes=False, answer="n")
        text = out["text"]
        self.assertIn("other TT-Studio installs", text)
        self.assertIn("4 model volume", text)
        self.assertIn("2 app volume", text)
        self.assertIn("7 image", text)
        self.assertIn("1 running", text)
        self.assertIn(run._format_bytes(101 * 10**9), text)  # volumes + images

    def test_danger_panel_is_silent_about_other_installs_when_nothing_is_shared(self):
        out = self._run(yes=False, inventory=self.NONE, answer="n")
        self.assertNotIn("other TT-Studio installs", out["text"])


class SharedDockerInventoryTests(unittest.TestCase):
    def test_counts_the_objects_purge_all_removes(self):
        def fake_run(cmd, **kwargs):
            joined = " ".join(cmd)
            if cmd[:3] == ["docker", "volume", "ls"]:
                return SimpleNamespace(returncode=0, stderr="", stdout="\n".join([
                    "volume_id_a", "volume_id_b", "tt_studio_open_webui_data",
                    "tt_studio_data", "unrelated_vol", "app_hf_cache"]))
            if cmd[:3] == ["docker", "image", "ls"]:
                ref = [c for c in cmd if c.startswith("reference=")][0]
                ids = {"reference=ghcr.io/tenstorrent/tt-studio/*": "aaa\nbbb",
                       "reference=chromadb/chroma": "bbb\nccc"}.get(ref, "")
                return SimpleNamespace(returncode=0, stderr="", stdout=ids)
            if cmd[:2] == ["docker", "ps"]:
                return SimpleNamespace(returncode=0, stderr="", stdout=(
                    "tt-inference-server-1\tghcr.io/x/tt-inference-server/vllm:1\t\n"
                    "tt_studio_backend\tghcr.io/x/tt-studio/backend:1\t\n"))
            raise AssertionError(joined)

        with patch("subprocess.run", side_effect=fake_run), \
             patch.object(_cl_rops, "_host_bundle_servers", return_value=[{"repo_id": "ns/host"}]):
            counts = run._docker_shared_inventory(has_docker_access=True)
        self.assertEqual(counts, {"model_volumes": 2, "app_volumes": 1,
                                  "images": 3, "deployments": 1})  # host bundles are this install's own

    def test_zeros_when_docker_is_unavailable(self):
        with patch("subprocess.run", side_effect=FileNotFoundError("docker")), \
             patch.object(_cl_rops, "_host_bundle_servers", return_value=[]):
            self.assertEqual(run._docker_shared_inventory(has_docker_access=True),
                             {"model_volumes": 0, "app_volumes": 0, "images": 0, "deployments": 0})


class CleanupDockerSurfaceTests(unittest.TestCase):
    """Covers the gaps the original cleanup-all missed: deployment containers
    spawned outside compose, and images outside ghcr.io/tenstorrent/tt-studio/*."""

    def test_remove_local_tt_studio_images_covers_all_known_refs(self):
        # Source of truth is the module constant; the test must follow it,
        # not duplicate it.
        ref_to_id = {ref: f"id_{i}" for i, ref in enumerate(run._CLEANUP_IMAGE_REFS)}
        self.assertIn("ghcr.io/tenstorrent/tt-studio/*", ref_to_id)
        self.assertIn("ghcr.io/tenstorrent/tt-inference-server/*", ref_to_id)
        self.assertIn("ghcr.io/tenstorrent/tt-media-inference-server", ref_to_id)
        self.assertIn("chromadb/chroma", ref_to_id)

        queried_refs = []

        def fake_run(cmd, **kwargs):
            if "ls" in cmd:
                ref = cmd[cmd.index("--filter") + 1].split("=", 1)[1]
                queried_refs.append(ref)
                return SimpleNamespace(stdout=ref_to_id.get(ref, "") + "\n", returncode=0)
            self.assertEqual(cmd[:4], ["docker", "image", "rm", "-f"])
            self.assertEqual(sorted(cmd[4:]), sorted(ref_to_id.values()))
            return SimpleNamespace(stdout="", returncode=0)

        with patch("subprocess.run", side_effect=fake_run):
            removed = run._remove_local_tt_studio_images(has_docker_access=True)

        self.assertEqual(removed, len(ref_to_id))
        self.assertEqual(sorted(queried_refs), sorted(ref_to_id))

    def test_remove_tt_studio_model_volumes_prefix_filters_unrelated(self):
        # docker volume ls --filter name=foo is substring match; the helper
        # must add a Python-side prefix guard so we don't blow away an
        # unrelated volume whose name happens to contain "volume_id_".
        listed = (
            "volume_id_tt_transformers-Llama-3.1-8B\n"
            "volume_id_whisper-distil-large-v3\n"
            "not_a_match_volume_id_extra\n"  # contains substring but wrong prefix
            "\n"
        )
        recorded = {}

        def fake_run(cmd, **kwargs):
            if "ls" in cmd:
                self.assertIn(f"name={run._CLEANUP_VOLUME_PREFIX}", cmd)
                return SimpleNamespace(stdout=listed, returncode=0)
            recorded["rm"] = cmd
            return SimpleNamespace(stdout="", returncode=0)

        with patch("subprocess.run", side_effect=fake_run):
            removed = run._remove_tt_studio_model_volumes(has_docker_access=True)

        self.assertEqual(removed, 2)
        self.assertEqual(recorded["rm"][:4], ["docker", "volume", "rm", "-f"])
        self.assertEqual(
            sorted(recorded["rm"][4:]),
            ["volume_id_tt_transformers-Llama-3.1-8B",
             "volume_id_whisper-distil-large-v3"],
        )

    def test_remove_marketplace_app_volumes_matches_prefix_and_suffix(self):
        # Marketplace state volumes are `tt_studio_<app>_data`. Matched by shape
        # so retired apps are cleaned up too, but the persistent volume and
        # model-weight volumes must never be caught by it.
        listed = (
            "tt_studio_open_webui_data\n"
            "tt_studio_vane_data\n"
            "tt_studio_n8n_data\n"          # app since removed from the marketplace
            "tt_studio_persistent_volume\n"  # right prefix, wrong suffix
            "other_tt_studio_data\n"         # substring match, wrong prefix
            "tt_studio_data\n"               # prefix+suffix with no app name
            "\n"
        )
        recorded = {}

        def fake_run(cmd, **kwargs):
            if "ls" in cmd:
                self.assertIn(f"name={run._CLEANUP_APP_VOLUME_PREFIX}", cmd)
                return SimpleNamespace(stdout=listed, returncode=0)
            recorded["rm"] = cmd
            return SimpleNamespace(stdout="", returncode=0)

        with patch("subprocess.run", side_effect=fake_run):
            removed = run._remove_marketplace_app_volumes(has_docker_access=True)

        self.assertEqual(removed, 3)
        self.assertEqual(recorded["rm"][:4], ["docker", "volume", "rm", "-f"])
        self.assertEqual(
            sorted(recorded["rm"][4:]),
            ["tt_studio_n8n_data", "tt_studio_open_webui_data", "tt_studio_vane_data"],
        )

    def test_prune_anonymous_volumes_counts_delta(self):
        # Simulate: ls before sees 5 volumes, prune wipes 2 anonymous ones,
        # ls after sees 3. Helper must return 2.
        ls_responses = iter([
            SimpleNamespace(stdout="a\nb\nc\nanon1\nanon2\n", returncode=0),
            SimpleNamespace(stdout="a\nb\nc\n", returncode=0),
        ])
        prune_calls = []

        def fake_run(cmd, **kwargs):
            if "prune" in cmd:
                prune_calls.append(cmd)
                # `--force` and *without* --all (named volumes must survive).
                self.assertIn("--force", cmd)
                self.assertNotIn("--all", cmd)
                self.assertNotIn("-a", cmd)
                return SimpleNamespace(stdout="", returncode=0)
            self.assertIn("ls", cmd)
            return next(ls_responses)

        with patch("subprocess.run", side_effect=fake_run):
            removed = run._prune_anonymous_volumes(has_docker_access=True)

        self.assertEqual(removed, 2)
        self.assertEqual(len(prune_calls), 1)

    def test_prune_anonymous_volumes_zero_when_nothing_changes(self):
        ls_responses = iter([
            SimpleNamespace(stdout="a\nb\n", returncode=0),
            SimpleNamespace(stdout="a\nb\n", returncode=0),
        ])

        def fake_run(cmd, **kwargs):
            if "prune" in cmd:
                return SimpleNamespace(stdout="", returncode=0)
            return next(ls_responses)

        with patch("subprocess.run", side_effect=fake_run):
            self.assertEqual(run._prune_anonymous_volumes(has_docker_access=True), 0)

    def test_remove_tt_studio_model_volumes_noop_when_empty(self):
        rm_called = {"yes": False}

        def fake_run(cmd, **kwargs):
            if "ls" in cmd:
                return SimpleNamespace(stdout="\n", returncode=0)
            rm_called["yes"] = True
            return SimpleNamespace(stdout="", returncode=0)

        with patch("subprocess.run", side_effect=fake_run):
            removed = run._remove_tt_studio_model_volumes(has_docker_access=True)

        self.assertEqual(removed, 0)
        self.assertFalse(rm_called["yes"], "must not invoke `volume rm` with no volumes")

    def test_remove_tt_studio_network_containers_force_removes_all(self):
        recorded = {}

        def fake_run(cmd, **kwargs):
            if "ps" in cmd:
                # Two enumeration passes: by network membership, and by image
                # ancestor for media containers that miss the post-deploy
                # network connect (see _CLEANUP_IMAGE_REFS).
                filter_arg = cmd[cmd.index("--filter") + 1]
                self.assertTrue(
                    filter_arg == "network=tt_studio_network"
                    or filter_arg.startswith("ancestor="),
                    f"unexpected --filter: {filter_arg}",
                )
                if filter_arg == "network=tt_studio_network":
                    return SimpleNamespace(stdout="abc\ndef\n", returncode=0)
                return SimpleNamespace(stdout="", returncode=0)
            recorded["rm"] = cmd
            return SimpleNamespace(stdout="", returncode=0)

        with patch("subprocess.run", side_effect=fake_run):
            removed = run._remove_tt_studio_network_containers(has_docker_access=True)

        self.assertEqual(removed, 2)
        # -fv (force + volumes) so anonymous volumes attached to the container
        # don't orphan when we remove the container before compose down -v.
        self.assertEqual(recorded["rm"][:3], ["docker", "rm", "-fv"])
        self.assertEqual(sorted(recorded["rm"][3:]), ["abc", "def"])

    def test_bare_metal_servers_are_stopped_through_their_host(self):
        # v6 bundle servers run on the host, so docker's sweep never sees them.
        killed = []
        with tempfile.TemporaryDirectory() as api_dir:
            Path(api_dir, "bare_metal.py").write_text(
                "STOP_GRACE_SECONDS = 0\n"
                "listings = [[{'pid': 41}, {'pid': 42}], [{'pid': 42}]]\n"
                "def running_servers():\n"
                "    return listings.pop(0) if len(listings) > 1 else listings[0]\n"
            )
            with patch.object(_cl_rops, "INFERENCE_API_DIR", api_dir), \
                 patch.object(_cl_rops.os, "kill", side_effect=lambda *a: killed.append(a)), \
                 patch.object(_cl_rops.time, "sleep"):
                stopped = run._stop_bare_metal_servers()

        self.assertEqual([pid for pid, _ in killed], [41, 42])
        self.assertEqual(stopped, 1)  # 42 outlived the stop

    def test_remove_tt_studio_network_containers_uses_sudo_without_access(self):
        seen_prefixes = []

        def fake_run(cmd, **kwargs):
            seen_prefixes.append(cmd[0])
            if "ps" in cmd:
                return SimpleNamespace(stdout="xyz\n", returncode=0)
            return SimpleNamespace(stdout="", returncode=0)

        with patch("subprocess.run", side_effect=fake_run):
            run._remove_tt_studio_network_containers(has_docker_access=False)

        # 1 network-filter ps + N ancestor-filter ps (one per image ref) + 1 rm.
        expected_calls = 2 + len(run._CLEANUP_IMAGE_REFS)
        self.assertEqual(seen_prefixes, ["sudo"] * expected_calls)

    def test_parse_size_to_bytes_handles_docker_si_units(self):
        # Docker reports sizes as SI (base 1000) strings via go-units.
        self.assertEqual(run._parse_size_to_bytes("32B"), 32)
        self.assertEqual(run._parse_size_to_bytes("545kB"), 545_000)
        self.assertEqual(run._parse_size_to_bytes("628.7MB"), 628_700_000)
        self.assertEqual(run._parse_size_to_bytes("39.42GB"), 39_420_000_000)
        # Degrades to 0 on empty / unparseable input.
        self.assertEqual(run._parse_size_to_bytes(""), 0)
        self.assertEqual(run._parse_size_to_bytes("N/A"), 0)

    def test_docker_reclaimable_bytes_sums_only_removed_objects(self):
        # Mirrors `docker system df -v --format json`: only images matching
        # _CLEANUP_IMAGE_REFS, volume_id_* model volumes, tt_studio_*_data app
        # volumes, and anonymous volumes count — unrelated images/volumes and
        # build cache must be ignored.
        payload = {
            "Images": [
                {"Repository": "ghcr.io/tenstorrent/tt-studio/backend-dev", "Size": "11.6GB"},
                {"Repository": "ghcr.io/tenstorrent/tt-inference-server/vllm", "Size": "23.3GB"},
                {"Repository": "chromadb/chroma", "Size": "699MB"},
                {"Repository": "alpine", "Size": "13.1MB"},  # unrelated — excluded
            ],
            "Volumes": [
                {"Name": "volume_id_tt_transformers-Llama-3.1-8B", "Size": "39.42GB",
                 "Labels": ""},
                {"Name": "bc66deadbeef", "Size": "628.7MB",
                 "Labels": "com.docker.volume.anonymous="},  # anonymous — counted
                {"Name": "tt_studio_open_webui_data", "Size": "1.42GB",
                 "Labels": ""},  # marketplace app state — counted
                {"Name": "app_hf_cache", "Size": "91.58MB", "Labels": ""},  # named, unrelated
            ],
            "BuildCache": [{"Size": "35.97GB"}],  # never pruned by cleanup-all — excluded
        }

        def fake_run(cmd, **kwargs):
            self.assertEqual(cmd[:5], ["docker", "system", "df", "-v", "--format"])
            return SimpleNamespace(stdout=json.dumps(payload), returncode=0)

        with patch("subprocess.run", side_effect=fake_run):
            sizes = run._docker_reclaimable_bytes(has_docker_access=True)

        self.assertEqual(sizes["images"],
                         run._parse_size_to_bytes("11.6GB")
                         + run._parse_size_to_bytes("23.3GB")
                         + run._parse_size_to_bytes("699MB"))
        self.assertEqual(sizes["model_volumes"], run._parse_size_to_bytes("39.42GB"))
        self.assertEqual(sizes["app_volumes"], run._parse_size_to_bytes("1.42GB"))
        self.assertEqual(sizes["anon_volumes"], run._parse_size_to_bytes("628.7MB"))

    def test_docker_reclaimable_bytes_zero_when_docker_unavailable(self):
        def fake_run(cmd, **kwargs):
            return SimpleNamespace(stdout="not json", returncode=1)

        with patch("subprocess.run", side_effect=fake_run):
            self.assertEqual(
                run._docker_reclaimable_bytes(has_docker_access=True),
                {"images": 0, "model_volumes": 0, "app_volumes": 0, "anon_volumes": 0},
            )

    def _record_runtime_order(self, args):
        order = []

        def record_deployments(*a, **kwargs):
            order.append("deployments")
            return 2

        def record_apps(*a, **kwargs):
            order.append("apps")
            return 1, []

        def record_run_docker(cmd, **kwargs):
            if "down" in cmd:
                order.append("compose_down")
            elif "network" in cmd and "rm" in cmd:
                order.append("network_rm")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with patch.object(_cl_runt, "_docker_daemon_status", return_value="ok"), \
             patch.object(_cl_runt, "_remove_tt_studio_network_containers", side_effect=record_deployments), \
             patch.object(_cl_runt, "_stop_bare_metal_servers", return_value=0), \
             patch.object(_cl_runt, "_remove_marketplace_app_containers", side_effect=record_apps), \
             patch.object(_cl_runt, "run_docker_command", side_effect=record_run_docker), \
             patch.object(_cl_runt, "cleanup_fastapi_server"), \
             patch.object(_cl_runt, "cleanup_docker_control_service"), \
             contextlib.redirect_stdout(io.StringIO()):
            run._cleanup_runtime(args, has_docker_access=True)
        return order

    def test_cleanup_runtime_preserves_deployments_for_basic_cleanup(self):
        # Plain `--stop` must not touch deployment containers — loaded
        # models stay serving so a TT Studio restart doesn't pay the ~minutes
        # cost of re-loading weights onto the device. The shared docker
        # network also stays since deployments are attached to it.
        args = SimpleNamespace(dev=False, no_sudo=True, cleanup_all=False)
        order = self._record_runtime_order(args)
        self.assertNotIn("deployments", order)
        self.assertNotIn("network_rm", order)
        self.assertIn("compose_down", order)

    def test_cleanup_runtime_stops_deployments_first_for_full_cleanup(self):
        # `--purge-all` is the full reset path; deployments must be torn
        # down before `compose down -v` so the network is empty when we then
        # remove it.
        args = SimpleNamespace(dev=False, no_sudo=True, cleanup_all=True)
        order = self._record_runtime_order(args)
        self.assertEqual(order[:4], ["apps", "deployments", "compose_down", "network_rm"])

    def test_cleanup_runtime_stops_marketplace_apps_on_plain_stop(self):
        # Apps (Open WebUI on :3080, …) are started by the backend, not compose,
        # and cannot reach a model once the backend/gateway are down.
        args = SimpleNamespace(dev=False, no_sudo=True, cleanup_all=False)
        order = self._record_runtime_order(args)
        self.assertEqual(order[:2], ["apps", "compose_down"])

    def test_marketplace_app_removal_keeps_their_volumes(self):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            out = "abc123\ndef456\n" if cmd[:3] == ["docker", "ps", "-aq"] else "abc123\ndef456\n"
            return SimpleNamespace(returncode=0, stdout=out, stderr="")

        with patch.object(_cl_rops.subprocess, "run", side_effect=fake_run):
            removed, left = _cl_rops._remove_marketplace_app_containers(has_docker_access=True)

        self.assertEqual((removed, left), (2, []))
        self.assertEqual(calls[0], ["docker", "ps", "-aq", "--filter", "name=^tt_studio_app_"])
        self.assertEqual(calls[1], ["docker", "rm", "-f", "abc123", "def456"])

    def test_marketplace_app_removal_reports_containers_docker_kept(self):
        def fake_run(cmd, **kwargs):
            if cmd[:3] == ["docker", "ps", "-aq"]:
                return SimpleNamespace(returncode=0, stdout="abc123\ndef456\n", stderr="")
            return SimpleNamespace(returncode=1, stdout="abc123\n", stderr="Error: cannot remove def456")

        with patch.object(_cl_rops.subprocess, "run", side_effect=fake_run):
            removed, left = _cl_rops._remove_marketplace_app_containers(has_docker_access=True)

        self.assertEqual((removed, left), (1, ["def456"]))

    def test_host_service_cleanup_steps_never_hide_sudo_prompts(self):
        """Host cleanup may discover sudo is needed after the preflight probe.

        Keep both service-cleanup steps non-animated so a late sudo prompt is
        always visible, even when lsof cannot identify the owning process or a
        stale PID file points at a root-owned process.
        """
        args = SimpleNamespace(dev=False, no_sudo=False, cleanup_all=False)
        step_calls = []

        @contextlib.contextmanager
        def fake_step(label, spinner=True):
            step_calls.append((label, spinner))
            yield SimpleNamespace()

        with patch.object(_cl_runt, "_docker_daemon_status", return_value="down"), \
             patch.object(_cl_runt, "_port_owned_by_root", return_value=False), \
             patch.object(_cl_runt, "step", side_effect=fake_step), \
             patch.object(_cl_runt, "cleanup_fastapi_server"), \
             patch.object(_cl_runt, "cleanup_docker_control_service"), \
             contextlib.redirect_stdout(io.StringIO()):
            run._cleanup_runtime(args, has_docker_access=True)

        self.assertEqual(step_calls, [
            ("Stopping inference API", False),
            ("Stopping Docker control", False),
        ])

    def test_stop_skip_docker_control_leaves_its_container_and_legacy_process_alone(self):
        args = SimpleNamespace(
            dev=False,
            no_sudo=True,
            cleanup_all=False,
            skip_docker_control=True,
        )
        compose_calls = []

        def build_compose(**kwargs):
            compose_calls.append(kwargs)
            return ["docker", "compose"]

        with patch.object(_cl_runt, "_docker_daemon_status", return_value="ok"), \
             patch.object(_cl_runt, "build_docker_compose_command", side_effect=build_compose), \
             patch.object(_cl_runt, "run_docker_command"), \
             patch.object(_cl_runt, "cleanup_fastapi_server"), \
             patch.object(_cl_runt, "cleanup_docker_control_service") as cleanup_docker_control, \
             contextlib.redirect_stdout(io.StringIO()):
            run._cleanup_runtime(args, has_docker_access=True)

        self.assertEqual(compose_calls, [{
            "dev_mode": False,
            "show_hardware_info": False,
            "quiet": True,
            "include_docker_control": False,
        }])
        cleanup_docker_control.assert_not_called()


class HostBundleDeploymentTests(unittest.TestCase):
    """--stop leaves model deployments running; its Preserved panel has to name
    every one, including a v6 community bundle that runs on the host (not in
    docker) and a v5.1 one whose image is not a tt-inference-server image."""

    SERVER = {"id": "a" * 64, "repo_id": "mando2222/vibethinker-3b-blackhole-v51",
              "name": "tt-model-vibethinker-default", "pid": 4242, "port": 20001}

    def _api_dir(self, tmp, servers):
        """An inference-api dir whose bare_metal lists `servers` as running."""
        Path(tmp, "bare_metal.py").write_text(
            f"def running_servers():\n    return {servers!r}\n")
        return tmp

    def _docker_ps(self, rows, returncode=0):
        def fake_run(cmd, **kwargs):
            return SimpleNamespace(stdout="".join(f"{r}\n" for r in rows),
                                   stderr="", returncode=returncode)
        return patch("subprocess.run", side_effect=fake_run)

    def test_host_run_bundle_is_listed_alongside_docker_deployments(self):
        with tempfile.TemporaryDirectory() as api:
            self._api_dir(api, [self.SERVER])
            with patch.object(_cl_rops, "INFERENCE_API_DIR", api), self._docker_ps(
                    ["tt-inference-server-ab12\tghcr.io/x/tt-inference-server/vllm:1",
                     "tt_studio_backend\tghcr.io/x/tt-studio/backend:1"]):
                names = run._deployed_model_names(True)
        self.assertEqual(sorted(names), sorted([
            "tt-inference-server-ab12", "mando2222/vibethinker-3b-blackhole-v51"]))

    def test_host_run_bundle_is_found_even_though_docker_lists_nothing(self):
        with tempfile.TemporaryDirectory() as api:
            self._api_dir(api, [self.SERVER])
            with patch.object(_cl_rops, "INFERENCE_API_DIR", api), self._docker_ps([]):
                self.assertEqual(run._deployed_model_names(True),
                                 ["mando2222/vibethinker-3b-blackhole-v51"])

    def test_host_run_bundle_is_found_without_docker_access(self):
        # It needs no docker, so docker being off-limits must not hide it
        # behind "left running (not checked)".
        with tempfile.TemporaryDirectory() as api:
            self._api_dir(api, [self.SERVER])
            with patch.object(_cl_rops, "INFERENCE_API_DIR", api):
                self.assertEqual(run._deployed_model_names(False),
                                 ["mando2222/vibethinker-3b-blackhole-v51"])

    def test_without_docker_access_and_no_host_bundle_the_answer_is_unknown(self):
        with tempfile.TemporaryDirectory() as api:
            self._api_dir(api, [])
            with patch.object(_cl_rops, "INFERENCE_API_DIR", api):
                self.assertIsNone(run._deployed_model_names(False))

    def test_nothing_running_is_an_empty_list(self):
        with tempfile.TemporaryDirectory() as api:
            self._api_dir(api, [])
            with patch.object(_cl_rops, "INFERENCE_API_DIR", api), self._docker_ps(
                    ["tt_studio_backend\tghcr.io/x/tt-studio/backend:1"]):
                self.assertEqual(run._deployed_model_names(True), [])

    def test_a_broken_bare_metal_module_degrades_to_the_docker_answer(self):
        with tempfile.TemporaryDirectory() as api:
            Path(api, "bare_metal.py").write_text("raise RuntimeError('boom')\n")
            with patch.object(_cl_rops, "INFERENCE_API_DIR", api), self._docker_ps(
                    ["tt-inference-server-ab12\tghcr.io/x/tt-inference-server/vllm:1"]):
                self.assertEqual(run._deployed_model_names(True),
                                 ["tt-inference-server-ab12"])

    def test_container_bundle_is_found_by_its_tt_model_label(self):
        # v5.1 community containers run an image named after the bundle, so the
        # image globs miss them; tt-model labels every container it starts.
        with tempfile.TemporaryDirectory() as api:
            self._api_dir(api, [])
            with patch.object(_cl_rops, "INFERENCE_API_DIR", api), self._docker_ps(
                    ["tt-model-foo-default\ttt-model/foo:abc\tfoo",
                     "tt_studio_backend\tghcr.io/x/tt-studio/backend:1\t"]):
                self.assertEqual(run._deployed_model_names(True),
                                 ["tt-model-foo-default"])

    def _summary(self, daemon, names, access=True):
        rows = {}

        def kept(title, table_rows, footer):
            rows.update(dict(table_rows))
            return "panel"

        with patch.object(_cl_orch, "_docker_daemon_status", return_value=daemon), \
             patch.object(_cl_orch, "_deployed_model_names", return_value=names), \
             patch.object(_cl_orch, "kept_panel", side_effect=kept), \
             patch.object(_cl_orch.console, "print"):
            _cl_orch._print_preserved_summary(access)
        return rows["Model deployments"]

    def test_summary_counts_a_host_bundle_even_when_docker_is_down(self):
        text = self._summary("down", ["mando2222/vibethinker-3b-blackhole-v51"])
        self.assertIn("1 still running", text)
        self.assertIn("mando2222/vibethinker-3b-blackhole-v51", text)

    def test_summary_still_says_docker_not_running_when_nothing_is_up(self):
        self.assertIn("Docker not running", self._summary("down", []))
        self.assertIn("Docker not running", self._summary("missing", []))

    def test_summary_says_none_running_when_docker_is_up_and_nothing_serves(self):
        self.assertIn("none running", self._summary("ok", []))

    def test_summary_unknown_when_docker_cannot_be_queried(self):
        self.assertIn("not checked", self._summary("sudo", None, access=False))

    def test_summary_lists_the_count_when_several_run(self):
        text = self._summary("ok", ["tt-inference-server-ab12", "org/bundle"])
        self.assertIn("2 still running", text)


class BareMetalLivenessTests(unittest.TestCase):
    """The record is only trusted while its host process is really alive: a stale
    state file (crash, reused pid) must not be reported as a running model."""

    def _bare_metal(self):
        import importlib.util
        path = Path(_cl_rops.INFERENCE_API_DIR) / "bare_metal.py"
        spec = importlib.util.spec_from_file_location("bare_metal_under_test", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_live_dummy_host_is_listed_and_a_stale_record_is_not(self):
        import subprocess as sp
        import sys
        bare_metal = self._bare_metal()
        server_id = "f" * 64
        host = sp.Popen([sys.executable, "-c", "import time; time.sleep(60)", server_id])
        try:
            with tempfile.TemporaryDirectory() as state:
                Path(state, "live.json").write_text(json.dumps(
                    {"id": server_id, "repo_id": "ns/live", "pid": host.pid, "port": 1}))
                # Same pid, different id: a reused pid, not this server's host.
                Path(state, "reused.json").write_text(json.dumps(
                    {"id": "0" * 64, "repo_id": "ns/reused", "pid": host.pid, "port": 2}))
                Path(state, "gone.json").write_text(json.dumps(
                    {"id": "1" * 64, "repo_id": "ns/gone", "pid": 999999999, "port": 3}))
                listed = [s["repo_id"] for s in bare_metal.running_servers(Path(state))]
        finally:
            host.kill()
            host.wait()
        self.assertEqual(listed, ["ns/live"])


class TermsAcceptanceGateTests(unittest.TestCase):
    def test_accepting_terms_persists_prefs_and_gates_off_first_run(self):
        from tt_setup import config_store
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / ".tt_studio_config.json"
            # Point the config store at a throwaway file and stub the legacy
            # migration so the repo's real dotfiles don't seed the test store.
            with patch.dict("os.environ", {"TT_STUDIO_CONFIG_PATH": str(cfg)}), \
                 patch.object(config_store, "_migrate_or_default", config_store._empty_config):
                # No preferences recorded → treated as first run (terms asked).
                self.assertTrue(prefs_mod.is_first_time_setup())

                # Accepting terms records the preference (the fix: in the default
                # quick setup this was previously never persisted, so terms re-fired every run).
                prefs_mod.save_preference("terms_accepted", True)
                self.assertTrue(config_store.get("preferences", "terms_accepted"))

                # Preference now recorded → no longer treated as first run.
                self.assertFalse(prefs_mod.is_first_time_setup())


if __name__ == "__main__":
    unittest.main()
