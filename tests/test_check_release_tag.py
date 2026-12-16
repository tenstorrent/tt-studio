# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""dev-tools/check_release_tag.py: which tags publish, and from where."""

import importlib.util
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[1] / "dev-tools" / "check_release_tag.py"
_spec = importlib.util.spec_from_file_location("check_release_tag", _SCRIPT)
M = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(M)


class TestReleaseVersion(unittest.TestCase):
    def test_stable_and_beta_tags_are_accepted(self):
        self.assertEqual(M.release_version("v2.14.0"), ("2.14.0", False))
        self.assertEqual(M.release_version("v2.14.0b1"), ("2.14.0b1", True))
        self.assertEqual(M.release_version("v2.14.10b12"), ("2.14.10b12", True))

    def test_everything_else_is_refused(self):
        for tag in (
            "2.14.0",  # no v
            "v2.14.0-rc1",  # the old rc spelling
            "v2.14.0rc1",
            "v2.14.0a1",
            "v2.14.0-b1",  # not normalised
            "v2.14.0.beta1",
            "v2.14.0B1",
            "v02.14.0",
            "v2.14",
            "v2.14.0.1",
            "v2.14.0.dev1",
            "v2.14.0.post1",
            "v2.14.0b1.dev1",
            "v2.14.0+local",
            "v1!2.14.0",
            "v0.0.0-ghcr-test",
            "rc-v2.9.0",
            "",
        ):
            self.assertIsNone(M.release_version(tag), tag)


class TestTaggedCommitBranch(unittest.TestCase):
    """The tagged commit must be on main or on the release's own rc branch."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.origin, self.work = root / "origin.git", root / "work"
        env = {
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        patched = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        self.addCleanup(self._restore_env, patched)
        self._git(root, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self._git(root, "clone", "-q", str(self.origin), str(self.work))
        self._commit("v2.13.0")
        self._git(self.work, "push", "-q", "origin", "HEAD:main")
        cwd = os.getcwd()
        os.chdir(self.work)
        self.addCleanup(os.chdir, cwd)

    @staticmethod
    def _restore_env(saved):
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _git(self, cwd, *argv):
        return subprocess.run(
            ["git", *argv], cwd=cwd, check=True, capture_output=True, text=True
        ).stdout.strip()

    def _commit(self, message):
        self._git(self.work, "commit", "-q", "--allow-empty", "-m", message)

    def test_a_commit_on_main_is_accepted(self):
        self.assertEqual(M.tagged_commit_branch("v2.13.1"), "main")

    def test_the_head_of_the_releases_rc_branch_is_accepted(self):
        self._git(self.work, "switch", "-q", "-c", "rc-v2.14.0b1")
        self._commit("beta fix")
        self._git(self.work, "push", "-q", "origin", "rc-v2.14.0b1")
        self.assertEqual(M.tagged_commit_branch("v2.14.0b1"), "rc-v2.14.0b1")

    def test_another_releases_rc_branch_is_refused(self):
        self._git(self.work, "switch", "-q", "-c", "rc-v2.14.0b1")
        self._commit("beta fix")
        self._git(self.work, "push", "-q", "origin", "rc-v2.14.0b1")
        self.assertIsNone(M.tagged_commit_branch("v2.14.0b2"))

    def test_an_unpushed_commit_is_refused(self):
        self._git(self.work, "switch", "-q", "-c", "dev")
        self._commit("not reviewed")
        self.assertIsNone(M.tagged_commit_branch("v2.14.0"))


if __name__ == "__main__":
    unittest.main()
