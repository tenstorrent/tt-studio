# Beta releases

TT Studio has two release channels, **stable** and **beta**. Stable releases
are `X.Y.Z`; betas are `X.Y.ZbN` pre-releases of the next version, such as
`2.15.0b1` while stable is on `2.14.x`. A beta ships from its own
`rc-v<version>` branch, tagged at the branch's head (see
[release-branches.md](release-branches.md)). That branch is never merged
back, so `main` always stays on the stable line.

This is tt-cli's beta process applied to TT Studio. The full process is in
tt-cli's
[beta-releases.md](https://github.com/tenstorrent/tt-cli/blob/main/docs/beta-releases.md).

## Stable users never get a beta

- **PyPI** marks `X.Y.ZbN` as a pre-release, so `pip install tt-studio`,
  `pipx install tt-studio` and uv keep resolving to the newest stable.
- **Images** for a beta are pushed as `vX.Y.ZbN` and `beta`, never `latest`.
  The launcher pulls the image tag that matches its own version, so a stable
  install never pulls a beta image.
- **GitHub** shows a beta as a pre-release, so it never becomes the repo's
  "Latest release".

## Feature flags

tt-cli hides unfinished features behind feature flags (`off`, `beta`,
`stable`) so they can sit on `main` without reaching stable users. TT Studio
will get the same registry, covering the backend and the UI, in a follow-up.
Until then a beta contains exactly what is cherry-picked onto its branch, and
nothing is hidden.

## Cutting a beta

The release CLI only handles stable releases, so a beta is cut by hand.

1. **Pick the version.** Check what's taken with
   `git fetch origin --tags && git tag -l 'v2.15.0b*'`.
2. **Cut the branch from `main`** and push it:

   ```console
   git fetch origin
   git switch -c rc-v2.15.0b1 origin/main
   git push -u origin rc-v2.15.0b1
   ```

3. **Bring in the changes under test** by cherry-picking them from `dev`
   (`git cherry-pick <sha>`), through a PR into the branch. Fixes found while
   testing land on `dev` first through a normal PR, then get cherry-picked
   onto the branch.
4. **Test it against the matching tt-cli beta** (see
   [The release train](release-branches.md#the-release-train)).
5. **Tag the head** and push the tag. Use exactly this spelling, with no
   hyphen; the workflows refuse anything else:

   ```console
   git switch rc-v2.15.0b1 && git pull
   git tag v2.15.0b1
   git push origin v2.15.0b1
   ```

   This publishes `tt-studio` 2.15.0b1 to PyPI (after a maintainer approves
   the `pypi` deployment) and pushes the images. A PyPI upload cannot be
   undone.
6. **Create the GitHub release as a pre-release:**

   ```console
   gh release create v2.15.0b1 --verify-tag --prerelease \
     --title "TT Studio v2.15.0b1" --generate-notes
   ```

   Note the tt-cli beta it was tested with in the release notes.
7. **Delete the branch** once the beta is out. Nothing is merged back. A later
   beta (`v2.15.0b2`) is cut again from `main` the same way.

To pull a beta back, yank it on PyPI so pip stops offering it.

## For testers

Install a specific beta from PyPI:

```console
pip install --pre tt-studio==2.15.0b1      # or: pipx install --pip-args=--pre tt-studio==2.15.0b1
tt-studio --version
```

From a clone, check out the tag: `python run.py --switch v2.15.0b1`.

Either way the launcher pulls the `v2.15.0b1` images. They are also on GHCR as
`ghcr.io/tenstorrent/tt-studio/<service>:v2.15.0b1`, and `:beta` always points
at the newest beta.

Go back to stable with `pip install tt-studio==<stable version>` (or
`python run.py --switch main` from a clone).
