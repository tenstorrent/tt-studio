# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Check a release tag before anything is built or published.

Run from the repo root, checked out at the tagged commit with full history
(publish-pypi.yml and publish-images.yml do this first on every tag):

    python dev-tools/check_release_tag.py v2.14.0b1

Checks:
  * the tag is a stable release (vX.Y.Z) or a beta (vX.Y.ZbN), written in
    normalised PEP 440 form so the tag, the wheel version and the image tag
    all agree. Anything else (v2.14.0-rc1, v2.14.0rc1, v0.0.0-ghcr-test) is
    refused;
  * the tagged commit (HEAD) is on `main` or on the release's own
    `rc-<tag>` branch (rc-v2.14.0b1 for v2.14.0b1). Both only change through
    reviewed PRs, so a release can only ship reviewed code. Stable releases
    are normally tagged on `main` after the rc branch is squash-merged
    (`python run.py --merge-rc-branch`); betas are tagged at the head of their
    rc branch, which is never merged back. See dev-docs/release-branches.md.

`--skip-branch-check` checks the tag's form only (used by tests and by
check_pypi_dist.py).

Prints `version=` (PEP 440, no `v`) and `prerelease=` (true for a beta), and
appends them to $GITHUB_OUTPUT when set.
"""

import os
import subprocess
import sys

from packaging.version import InvalidVersion, Version


def release_version(tag):
    """(version, is_beta) for a valid release tag, or None.

    Valid: vX.Y.Z and vX.Y.ZbN, exactly as packaging.version normalises them.
    """
    if not tag or not tag.startswith("v"):
        return None
    raw = tag[1:]
    try:
        version = Version(raw)
    except InvalidVersion:
        return None
    if str(version) != raw:  # e.g. v2.14.0-b1, v2.14.0.beta1, v02.14.0
        return None
    if version.epoch or len(version.release) != 3:
        return None
    if version.dev is not None or version.post is not None or version.local:
        return None
    if version.pre is not None and version.pre[0] != "b":
        return None
    return raw, version.pre is not None


def _git(*argv):
    return subprocess.run(["git", *argv], capture_output=True, text=True, check=False)


def tagged_commit_branch(tag):
    """The branch (rc-<tag> or main) HEAD is on, or None."""
    rc = f"rc-{tag}"
    for branch in (rc, "main"):
        # Fetch each branch's history so ancestry can be walked. A missing
        # rc branch is fine: the release may have been tagged on main.
        _git(
            "fetch",
            "--quiet",
            "--no-tags",
            "origin",
            f"+refs/heads/{branch}:refs/remotes/origin/{branch}",
        )
        if _git("rev-parse", "--verify", "--quiet", f"origin/{branch}").returncode != 0:
            continue
        if (
            _git("merge-base", "--is-ancestor", "HEAD", f"origin/{branch}").returncode
            == 0
        ):
            return branch
    return None


def fail(msg, *hints):
    print(f"::error::{msg}")
    for hint in hints:
        print(hint)
    sys.exit(1)


def main(argv):
    skip_branch_check = "--skip-branch-check" in argv
    args = [a for a in argv if a != "--skip-branch-check"]
    if len(args) != 1:
        fail("usage: check_release_tag.py [--skip-branch-check] <tag>")
    tag = args[0]

    parsed = release_version(tag)
    if parsed is None:
        fail(
            f"tag {tag} is not a release tag; not publishing",
            "Release tags are vX.Y.Z (stable) or vX.Y.ZbN (beta), e.g. v2.14.0 or v2.14.0b1.",
        )
    version, prerelease = parsed

    if not skip_branch_check:
        branch = tagged_commit_branch(tag)
        if branch is None:
            head = _git("rev-parse", "HEAD").stdout.strip()
            fail(
                f"tag {tag} points at {head}, which is not on rc-{tag} or main",
                f"Tag the head of the release's rc-{tag} branch, or the release's merge commit on main.",
                "Delete the tag, merge the change through a PR, and retag.",
            )
        print(f"tag {tag} points at a commit on {branch}", file=sys.stderr)

    outputs = f"version={version}\nprerelease={str(prerelease).lower()}\n"
    print(outputs, end="")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(outputs)


if __name__ == "__main__":
    main(sys.argv[1:])
