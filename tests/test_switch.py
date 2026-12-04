# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Tests for --switch: ref classification and the git command sequence (mocked)."""
import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from tt_setup import switch as M
except ImportError:
    import run as M


def _proc(returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(args=["git"], returncode=returncode,
                                       stdout=stdout, stderr=stderr)


class TestPlanSwitch(unittest.TestCase):
    def test_plan_switch_prefers_branch_over_tag(self):
        self.assertEqual(M.plan_switch(True, True, True), "branch")
        self.assertEqual(M.plan_switch(True, False, False), "branch")

    def test_plan_switch_remote_branch_counts(self):
        self.assertEqual(M.plan_switch(False, True, False), "branch")

    def test_plan_switch_tag_only(self):
        self.assertEqual(M.plan_switch(False, False, True), "tag")

    def test_plan_switch_unknown_returns_none(self):
        self.assertIsNone(M.plan_switch(False, False, False))


class _GitRecorder:
    """Fake _git: records argv tuples and answers from a script of responses."""

    def __init__(self, responses):
        self.calls = []
        self._responses = responses  # dict: first argv token (or tuple) -> proc

    def __call__(self, *argv):
        self.calls.append(argv)
        for key, proc in self._responses.items():
            if argv[:len(key)] == key:
                return proc
        return _proc()


class TestSwitchCheckout(unittest.TestCase):
    def test_switch_refuses_dirty_worktree(self):
        git = _GitRecorder({("status",): _proc(stdout=" M run.py\n")})
        with patch.object(M, "_git", git):
            self.assertEqual(M.switch_checkout("dev"), 1)
        # Refused before touching the network or the checkout.
        self.assertEqual([c[0] for c in git.calls], ["status"])

    def test_switch_fetch_failure_returns_error(self):
        git = _GitRecorder({("fetch",): _proc(returncode=1, stderr="no route to host")})
        with patch.object(M, "_git", git):
            self.assertEqual(M.switch_checkout("dev"), 1)
        self.assertNotIn("checkout", [c[0] for c in git.calls])

    def test_switch_unknown_ref_returns_error(self):
        git = _GitRecorder({("rev-parse", "--verify"): _proc(returncode=1)})
        with patch.object(M, "_git", git):
            self.assertEqual(M.switch_checkout("nonsense"), 1)
        self.assertNotIn("checkout", [c[0] for c in git.calls])

    def test_switch_branch_checkout_and_ff_pull(self):
        calls = []

        def fake_git(*argv):
            calls.append(argv)
            if argv[:2] == ("rev-parse", "--verify"):
                # Branch exists (locally and on origin); no tag of the same name.
                ok = argv[-1].startswith(("refs/heads/", "refs/remotes/"))
                return _proc(returncode=0 if ok else 1)
            return _proc()

        with patch.object(M, "_git", fake_git):
            self.assertEqual(M.switch_checkout("dev"), 0)
        self.assertIn(("checkout", "dev"), calls)
        self.assertIn(("pull", "--ff-only", "origin", "dev"), calls)

    def test_switch_tag_detached_checkout(self):
        calls = []

        def fake_git(*argv):
            calls.append(argv)
            if argv[:2] == ("rev-parse", "--verify"):
                return _proc(returncode=0 if argv[-1].startswith("refs/tags/") else 1)
            if argv[:2] == ("rev-parse", "--short"):
                return _proc(stdout="abc1234\n")
            return _proc()

        with patch.object(M, "_git", fake_git):
            self.assertEqual(M.switch_checkout("v2.9.0-rc1"), 0)
        self.assertIn(("checkout", "tags/v2.9.0-rc1"), calls)
        self.assertNotIn(("pull", "--ff-only", "origin", "v2.9.0-rc1"), calls)

    def test_switch_diverged_branch_pull_failure_returns_error(self):
        def fake_git(*argv):
            if argv[:2] == ("rev-parse", "--verify"):
                return _proc(returncode=0 if argv[-1].startswith("refs/heads/") else 1)
            if argv[0] == "pull":
                return _proc(returncode=1, stderr="fatal: Not possible to fast-forward")
            return _proc()

        with patch.object(M, "_git", fake_git):
            self.assertEqual(M.switch_checkout("dev"), 1)


# --- generated model catalog (models_from_inference_server.json) -------------
#
# Real git, throwaway repos: the bug is how git itself reacts to a tracked file
# the launcher rewrites, so a mocked `_git` cannot show it.

CATALOG_REL = "app/backend/shared_config/models_from_inference_server.json"


def _catalog(models, generated_at="2026-11-01T00:00:00+00:00", version="0.22.0"):
    return json.dumps({
        "source": {"artifact_version": version, "generated_at": generated_at},
        "total_models": len(models),
        "models": models,
    }, indent=2) + "\n"


class _GitRepoCase(unittest.TestCase):
    """A bare `origin` with v2.13.0 (tag, == main) and rc-v2.13.1 (a newer
    catalog plus a launcher change), and a work clone sitting at the tag."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.origin = root / "origin.git"
        self.work = root / "work"
        self.logs = root / "logs"
        self.env = {
            **os.environ,
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
        }
        self._git(root, "init", "--bare", "-b", "main", str(self.origin))
        self._git(root, "clone", "-q", str(self.origin), str(self.work))
        self.old_catalog = _catalog([{"model_name": "A"}])
        self.rc_catalog = _catalog([{"model_name": "A"}, {"model_name": "B"}],
                                   generated_at="2026-12-01T00:00:00+00:00")
        self._write("run.py", "print('v2.13.0')\n")
        self._write(CATALOG_REL, self.old_catalog)
        self._commit("v2.13.0")
        self._git(self.work, "tag", "v2.13.0")
        self._git(self.work, "push", "-q", "origin", "main", "--tags")
        self._git(self.work, "checkout", "-q", "-b", "rc-v2.13.1")
        self._write("run.py", "print('rc')\n")
        self._write(CATALOG_REL, self.rc_catalog)
        self._commit("rc")
        self._git(self.work, "push", "-q", "origin", "rc-v2.13.1")
        self._git(self.work, "checkout", "-q", "v2.13.0")
        self._git(self.work, "branch", "-D", "rc-v2.13.1")

    def _git(self, cwd, *argv):
        done = subprocess.run(["git", "-C", str(cwd), *argv], env=self.env,
                              capture_output=True, text=True)
        if done.returncode:
            raise AssertionError(f"git {' '.join(argv)}: {done.stderr}")
        return done.stdout

    def _write(self, rel, text):
        path = self.work / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def _commit(self, message):
        self._git(self.work, "add", "-A")
        self._git(self.work, "commit", "-q", "-m", message)

    def _read(self, rel):
        return (self.work / rel).read_text()

    def _switch(self, ref):
        """Run the real switch_checkout, returning (exit code, [panel lines])."""
        panels = []
        real_fail = M._fail_panel

        def record(title, lines):
            panels.append((title, list(lines)))
            return real_fail(title, lines)

        env = patch.dict(os.environ, self.env)
        with env, patch.object(M, "TT_STUDIO_ROOT", str(self.work)), \
                patch.object(M, "LOGS_DIR", str(self.logs)), \
                patch.object(M, "_fail_panel", record), \
                contextlib.redirect_stdout(io.StringIO()):
            return M.switch_checkout(ref), panels

    def _head(self):
        return self._git(self.work, "rev-parse", "--abbrev-ref", "HEAD").strip()


class TestSwitchWithRegeneratedCatalog(_GitRepoCase):
    """v2.13.0 rewrites the tracked catalog on every start; the rc changes it
    too, so git (and --switch) refused to move."""

    def _simulate_startup_sync(self):
        # What the launcher's catalog sync does: same shape, new content.
        regenerated = _catalog([{"model_name": "A"}, {"model_name": "Z"}],
                               generated_at="2026-11-20T00:00:00+00:00")
        self._write(CATALOG_REL, regenerated)
        return regenerated

    def test_plain_git_switch_refuses_so_the_launcher_has_to_handle_it(self):
        # Documents the premise of the bug (and guards the fixture).
        self._simulate_startup_sync()
        with self.assertRaises(AssertionError):
            self._git(self.work, "switch", "rc-v2.13.1")

    def test_switch_discards_a_regenerated_catalog_and_moves(self):
        regenerated = self._simulate_startup_sync()
        code, _ = self._switch("rc-v2.13.1")
        self.assertEqual(code, 0)
        self.assertEqual(self._head(), "rc-v2.13.1")
        self.assertEqual(self._read(CATALOG_REL), self.rc_catalog)
        self.assertEqual(self._git(self.work, "status", "--porcelain",
                                   "--untracked-files=no").strip(), "")
        # Not a silent discard: the discarded copy is kept.
        backups = list(self.logs.rglob("models_from_inference_server*.json"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(), regenerated)

    def test_switch_to_a_tag_also_works(self):
        self._git(self.work, "checkout", "-q", "main")
        self._git(self.work, "tag", "-f", "v2.13.1-rc1", "origin/rc-v2.13.1")
        self._git(self.work, "push", "-q", "origin", "v2.13.1-rc1")
        self._simulate_startup_sync()
        code, _ = self._switch("v2.13.1-rc1")
        self.assertEqual(code, 0)
        self.assertEqual(self._read(CATALOG_REL), self.rc_catalog)

    def test_other_modified_file_still_blocks_and_nothing_is_discarded(self):
        regenerated = self._simulate_startup_sync()
        self._write("run.py", "print('my local edit')\n")
        code, panels = self._switch("rc-v2.13.1")
        self.assertEqual(code, 1)
        self.assertEqual(self._head(), "HEAD")  # never moved
        self.assertEqual(self._read("run.py"), "print('my local edit')\n")
        # The catalog was not touched either: no partial discard on a refusal.
        self.assertEqual(self._read(CATALOG_REL), regenerated)
        self.assertFalse(list(self.logs.rglob("*.json")))
        # And the refusal names the file that needs the user's attention.
        text = "\n".join(line for _, lines in panels for line in lines)
        self.assertIn("run.py", text)
        self.assertNotIn("models_from_inference_server", text)

    def test_hand_curated_catalog_edit_is_not_discarded(self):
        # A hand-owned row/field survives resyncs on purpose (HAND_OWNED_KEYS in
        # the sync script), so a diff carrying one is the user's own work.
        edited = _catalog([{"model_name": "A", "requires_dev_catalog": True}])
        self._write(CATALOG_REL, edited)
        code, _ = self._switch("rc-v2.13.1")
        self.assertEqual(code, 1)
        self.assertEqual(self._head(), "HEAD")
        self.assertEqual(self._read(CATALOG_REL), edited)

    def test_hand_owned_content_already_committed_is_not_a_user_edit(self):
        # The committed catalog carries hand-owned state; a resync that keeps it
        # is still just regenerated content.
        self._git(self.work, "checkout", "-q", "-b", "scratch")
        kept = [{"model_name": "A", "requires_dev_catalog": True}]
        self._write(CATALOG_REL, _catalog(kept))
        self._commit("hand-owned row")
        self._write(CATALOG_REL, _catalog(kept + [{"model_name": "Z"}]))
        code, _ = self._switch("rc-v2.13.1")
        self.assertEqual(code, 0)

    def test_unparseable_catalog_is_not_treated_as_regenerated(self):
        self._write(CATALOG_REL, "{ not json")
        code, _ = self._switch("rc-v2.13.1")
        self.assertEqual(code, 1)
        self.assertEqual(self._read(CATALOG_REL), "{ not json")

    def test_staged_catalog_change_is_the_users_and_blocks(self):
        edited = self._simulate_startup_sync()
        self._git(self.work, "add", CATALOG_REL)
        code, _ = self._switch("rc-v2.13.1")
        self.assertEqual(code, 1)
        self.assertEqual(self._read(CATALOG_REL), edited)

    def test_catalog_survives_a_failed_fetch(self):
        regenerated = self._simulate_startup_sync()
        self._git(self.work, "remote", "set-url", "origin", str(self.origin) + "-gone")
        code, _ = self._switch("rc-v2.13.1")
        self.assertEqual(code, 1)
        self.assertEqual(self._read(CATALOG_REL), regenerated)
        self.assertFalse(list(self.logs.rglob("*.json")))

    def test_clean_checkout_is_unaffected(self):
        code, _ = self._switch("rc-v2.13.1")
        self.assertEqual(code, 0)
        self.assertFalse(list(self.logs.rglob("*.json")))


class TestHandOwnedKeysStayInSync(unittest.TestCase):
    def test_switch_knows_the_same_hand_owned_keys_as_the_sync_script(self):
        import ast
        script = (Path(__file__).resolve().parent.parent / "app" / "backend"
                  / "shared_config" / "sync_models_from_inference_server.py")
        tree = ast.parse(script.read_text())
        keys = next(ast.literal_eval(node.value) for node in tree.body
                    if isinstance(node, ast.Assign)
                    and any(getattr(t, "id", "") == "HAND_OWNED_KEYS" for t in node.targets))
        self.assertEqual(tuple(M.HAND_OWNED_KEYS), tuple(keys))


if __name__ == "__main__":
    unittest.main()
