# Release branches

Every TT Studio release, stable or beta, ships from a short-lived
`rc-v<version>` branch cut from `main`. Changes are validated on `dev`,
cherry-picked onto the branch, and tested there, so `dev` stays open for
feature work throughout.

| Release | Branch          | Tag         | Where the tag goes                           | After the release |
| ------- | --------------- | ----------- | -------------------------------------------- | ----------------- |
| Stable  | `rc-v2.14.0`    | `v2.14.0`   | the branch's squash-merge commit on `main`   | merged into `main` |
| Patch   | `rc-v2.14.1`    | `v2.14.1`   | the branch's squash-merge commit on `main`   | merged into `main` |
| Beta    | `rc-v2.15.0b1`  | `v2.15.0b1` | the head of `rc-v2.15.0b1`                   | deleted, never merged |

There is no version to bump: hatch-vcs reads the package version from the
tag (`v2.15.0b1` builds as `2.15.0b1`). Betas are covered in
[beta-releases.md](beta-releases.md).

This is tt-cli's release process applied to TT Studio. For the full process,
see tt-cli's
[release-branches.md](https://github.com/tenstorrent/tt-cli/blob/main/docs/release-branches.md)
and
[beta-releases.md](https://github.com/tenstorrent/tt-cli/blob/main/docs/beta-releases.md).

## Stable releases

The release CLI in `run.py` drives a stable release (details in
[run-py-guide.md](run-py-guide.md)):

1. **Cut the branch.** `python run.py --make-rc-branch` cuts `rc-vX.Y.Z`
   from `origin/main` and opens the `Rc vX.Y.Z` PR against `main` with the
   release test plan.
2. **Bring in validated changes.** `python run.py --update-rc-branch`
   cherry-picks commits from `dev`. Bugs found while testing are fixed on `dev`
   through a normal PR first, then cherry-picked onto the branch.
3. **Test** the branch against the test plan in the PR. Testers can check it
   out with `python run.py --switch rc-vX.Y.Z`.
4. **Ship.** Once the PR has two approvals and green checks,
   `python run.py --merge-rc-branch` squash-merges it into `main`, tags the
   merge commit `vX.Y.Z`, pushes the tag and creates the GitHub release.

## What a tag publishes

Pushing the tag starts two workflows:

| Workflow             | Stable `vX.Y.Z`                       | Beta `vX.Y.ZbN`                                  |
| -------------------- | ------------------------------------- | ------------------------------------------------ |
| `publish-pypi.yml`   | `tt-studio` X.Y.Z on PyPI             | `tt-studio` X.Y.ZbN on PyPI, as a pre-release    |
| `publish-images.yml` | images tagged `vX.Y.Z`, `latest`, `sha-<12>` | images tagged `vX.Y.ZbN`, `beta`, `sha-<12>` |

A beta never moves `latest`. Publishing the GitHub release runs
`publish-images.yml` a second time, which rebuilds the same tags.

Both workflows run `dev-tools/check_release_tag.py` before building anything
and stop if:

- the tag is not `vX.Y.Z` or `vX.Y.ZbN`, written in normalised form (so
  `v2.15.0-rc1`, `v2.15.0-b1` and `v2.15.0rc1` are all refused), or
- the tagged commit is not on `main` or on the release's own `rc-<tag>`
  branch (`rc-v2.15.0b1` for `v2.15.0b1`).

`main` and `rc-v*` branches only change through reviewed PRs, so a release
can only ship reviewed code. A PyPI upload cannot be undone; the `pypi`
environment asks a maintainer to approve it.

To rehearse without publishing, run either workflow by hand from the Actions
tab: Publish PyPI package with `target: none` (or `testpypi` for a `.devN`
upload to TestPyPI), and Publish images with `push` off.

## The release train

TT Studio is the top of the release train **tt-model-manager → tt-cli →
tt-studio**: tt-cli installs and drives TT Studio, and pins a tt-model-manager
version. On each train, TT Studio releases last.

- A TT Studio **beta** is tested against the matching tt-cli beta.
- A TT Studio **stable** release is tested only against stable tt-cli.

Write the tt-cli version a release was tested with in its release notes.

## Open questions

These are being discussed in
[#1504](https://github.com/tenstorrent/tt-studio/issues/1504):

- What `dev` becomes. Under tt-cli's model, unfinished work lives on `main`
  behind feature flags, so `dev` could go away or become a staging branch
  into `main`. Until that's settled, work keeps landing on `dev` as it does
  today.
- Branch protection for `rc-v*` branches, matching `main`.
- Whether TT Studio shares version numbers with tt-cli and tt-model-manager.
