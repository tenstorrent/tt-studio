# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""`--switch REF`: move this tt-studio checkout to a branch or release tag.

Fetches origin, then checks out the requested ref — a branch (local or
origin-only, fast-forwarded to origin) or a tag (detached HEAD, how release
candidates are consumed). Always exits afterwards instead of continuing into
startup: the code on disk just changed under the running process, so the next
`python run.py` must re-bootstrap against the new ref.
"""

import json
import os
import shutil
import subprocess
import time

from tt_setup.console import console, notice_panel, step
from tt_setup.constants import LOGS_DIR, TT_STUDIO_ROOT
from tt_setup.image_source import CATALOG_PATH

# Catalog keys the sync script preserves across resyncs because they are curated
# by hand (HAND_OWNED_KEYS in sync_models_from_inference_server.py; a test keeps
# the two in step). A diff carrying one is someone's own work, not regenerated
# content.
HAND_OWNED_KEYS = (
    "requires_dev_catalog",
    "inference_artifact_ref",
    "hand_owned",
    "excluded_boards",
    "requires_iommu_passthrough",
)


def _git(*argv):
    """Run git in the repo root with output captured (surfaced only on failure)."""
    return subprocess.run(
        ["git", "-C", TT_STUDIO_ROOT, *argv],
        capture_output=True, text=True, check=False,
    )


def _ref_exists(full_ref):
    return _git("rev-parse", "--verify", "--quiet", full_ref).returncode == 0


def plan_switch(has_local_branch, has_remote_branch, has_tag):
    """Classify a ref as 'branch', 'tag', or None. A branch of the same name
    wins over a tag — branches are the common case and stay updatable."""
    if has_local_branch or has_remote_branch:
        return "branch"
    if has_tag:
        return "tag"
    return None


def _fail_panel(title, lines):
    console.print(notice_panel(f"[bold]{title}[/bold]", lines, border_style="error"))
    return 1


def _dirty_entries(porcelain):
    """(status, path) per `git status --porcelain` line."""
    entries = []
    for line in porcelain.splitlines():
        if len(line) > 3:
            entries.append((line[:2], line[3:].strip().strip('"')))
    return entries


def _hand_owned(catalog):
    """{(model, engine, key): value} for every hand-owned field in a catalog dict."""
    found = {}
    for row in catalog.get("models") or []:
        if not isinstance(row, dict):
            continue
        for key in HAND_OWNED_KEYS:
            if key in row:
                ident = (row.get("model_name"), row.get("inference_engine"), key)
                found[ident] = json.dumps(row[key], sort_keys=True)
    return found


def _unverified_catalog_reason():
    """Why the modified catalog can't be called launcher-regenerated content, or
    "" when it can.

    The launcher's catalog sync rewrites this tracked file on every start, so a
    plain modification of it is expected and safe to drop (the next start
    regenerates it). Anything the sync wouldn't produce is the user's: a file
    that isn't a catalog, or hand-owned fields/rows (see HAND_OWNED_KEYS) that
    the committed copy doesn't have.
    """
    try:
        with open(os.path.join(TT_STUDIO_ROOT, CATALOG_PATH)) as handle:
            current = json.load(handle)
        if not isinstance(current, dict) or not isinstance(current.get("models"), list):
            return "it is not a model catalog"
    except (OSError, ValueError):
        return "it can't be read as a model catalog"
    committed = _git("show", f"HEAD:{CATALOG_PATH}")
    try:
        baseline = _hand_owned(json.loads(committed.stdout)) if committed.returncode == 0 else {}
    except ValueError:
        baseline = {}
    added = sorted(k[0] or "?" for k, v in _hand_owned(current).items() if baseline.get(k) != v)
    if added:
        return "it carries hand-curated entries (" + ", ".join(dict.fromkeys(added)) + ")"
    return ""


def _set_aside_catalog():
    """Save the modified catalog, then restore the committed one. Returns the
    backup path, or None when it could not be done (nothing is touched then)."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup_dir = os.path.join(LOGS_DIR, "catalog-backups")
    backup = os.path.join(backup_dir, f"models_from_inference_server.{stamp}.json")
    try:
        os.makedirs(backup_dir, exist_ok=True)
        shutil.copyfile(os.path.join(TT_STUDIO_ROOT, CATALOG_PATH), backup)
    except OSError:
        return None
    if _git("checkout", "--", CATALOG_PATH).returncode != 0:
        return None
    return backup


def switch_checkout(ref):
    """Orchestrate `--switch REF`. Returns a process exit code (0 ok, 1 failed)."""
    dirty = _git("status", "--porcelain", "--untracked-files=no")
    if dirty.returncode != 0:
        return _fail_panel(
            "⛔ Couldn't inspect this checkout",
            [
                "[muted]git wasn't able to report the working-tree state:[/muted]",
                (dirty.stderr or dirty.stdout).strip() or "(no output)",
            ],
        )
    entries = _dirty_entries(dirty.stdout)
    # The model catalog is generated by the launcher itself (rewritten at every
    # start) yet tracked, and release candidates change it too — so it is the one
    # file whose local modification must not block a switch. Only a plain,
    # unstaged modification qualifies; staged changes are deliberate.
    regenerated_catalog = (" M", CATALOG_PATH) in entries
    blockers = [(xy, path) for xy, path in entries if (xy, path) != (" M", CATALOG_PATH)]
    unverified = _unverified_catalog_reason() if regenerated_catalog and not blockers else ""
    if blockers or unverified:
        if unverified:
            lines = [
                f"[muted]{CATALOG_PATH} is modified, but {unverified}.[/muted]",
                "",
            ]
        else:
            shown = [path for _, path in blockers[:8]]
            more = len(blockers) - len(shown)
            lines = [
                "Switching branches would clobber uncommitted work in:",
                *[f"  [info]{path}[/info]" for path in shown],
                *([f"  [muted]… and {more} more[/muted]"] if more > 0 else []),
                "",
            ]
        lines += [
            f"[bold]Fix →[/bold]  commit or stash your changes ([info]git status[/info] shows them),",
            f"then re-run  [info]python run.py --switch {ref}[/info]",
        ]
        return _fail_panel("⛔ Your tt-studio checkout has local changes — can't switch", lines)

    fetch_error = ""
    with step("Fetching origin (branches and tags)") as s:
        fetched = _git("fetch", "origin", "--tags")
        if fetched.returncode != 0:
            fetch_error = (fetched.stderr or fetched.stdout).strip()
            s.fail()
    if fetch_error:
        return _fail_panel(
            "⛔ Couldn't reach origin",
            [
                "[muted]Check your network connection / git remote, or switch manually with git.[/muted]",
                "",
                fetch_error,
            ],
        )

    kind = plan_switch(
        _ref_exists(f"refs/heads/{ref}"),
        _ref_exists(f"refs/remotes/origin/{ref}"),
        _ref_exists(f"refs/tags/{ref}"),
    )
    if kind is None:
        return _fail_panel(
            f"⛔ '{ref}' isn't a branch or tag on origin",
            [
                "[muted]List what's available with[/muted] [info]git branch -r[/info]"
                " [muted]and[/muted] [info]git tag[/info][muted], then retry.[/muted]",
            ],
        )

    if regenerated_catalog:
        backup = _set_aside_catalog()
        if backup is None:
            return _fail_panel(
                "⛔ Couldn't reset the generated model catalog",
                [
                    f"[muted]{CATALOG_PATH} is regenerated at every start, but it could "
                    "not be backed up and restored, so nothing was changed.[/muted]",
                    "",
                    f"[bold]Fix →[/bold]  [info]git checkout -- {CATALOG_PATH}[/info], "
                    f"then re-run  [info]python run.py --switch {ref}[/info]",
                ],
            )
        console.print(
            f"[muted]Reset {CATALOG_PATH} (regenerated at every start); "
            f"your copy is saved at {backup}[/muted]"
        )

    checkout_error = ""
    if kind == "branch":
        with step(f"Switching to branch {ref}") as s:
            # `checkout <ref>` also creates the local tracking branch when the
            # ref only exists on origin; the ff-only pull then syncs it without
            # ever merging (a diverged local branch fails instead).
            result = _git("checkout", ref)
            if result.returncode == 0:
                result = _git("pull", "--ff-only", "origin", ref)
            if result.returncode != 0:
                checkout_error = (result.stderr or result.stdout).strip()
                s.fail()
        if checkout_error:
            return _fail_panel(
                f"⛔ Couldn't switch to branch '{ref}'",
                [
                    f"[muted]If your local '{ref}' has diverged from origin, resolve it "
                    "with git, then retry.[/muted]",
                    "",
                    checkout_error,
                ],
            )
        switched_to = f"branch '{ref}'"
    else:
        with step(f"Checking out tag {ref}") as s:
            result = _git("checkout", f"tags/{ref}")
            if result.returncode != 0:
                checkout_error = (result.stderr or result.stdout).strip()
                s.fail()
        if checkout_error:
            return _fail_panel(
                f"⛔ Couldn't check out tag '{ref}'",
                ["", checkout_error],
            )
        sha = _git("rev-parse", "--short", "HEAD").stdout.strip()
        switched_to = f"tag {ref}" + (f" (detached at {sha})" if sha else "")

    console.print(notice_panel(
        f"[bold]✅ Switched to {switched_to}[/bold]",
        [
            f"[bold]Next →[/bold]  re-run [info]python run.py[/info] [muted](or [/muted][info]tt-studio[/info][muted]) to start on this version.[/muted]",
            "[muted]If TT Studio is currently running, restart it:[/muted] "
            "[info]python run.py --stop[/info][muted], then start again.[/muted]",
        ],
        border_style="accent",
    ))
    return 0
