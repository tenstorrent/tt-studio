# **Contributing to TT-STUDIO**

Thank you for your interest in this project! We aim to make the contribution process as easy and transparent as possible.

If you’d like to contribute or have suggestions , please familiarize yourself with technical [contribution standards](#contribution-standards) outlined in this guide.

---

## **Contribution Requirements**

- **Issue Tracking:**

  - File a feature request or bug report in the Issues section to notify maintainers.

- **Pull Requests (PRs):**
  - All changes must be submitted via a PR.
  - PRs require approval from the appropriate reviewers before merging.
  - **PR titles must follow [Conventional Commits](https://www.conventionalcommits.org/)** (see [Commit Message Convention](#commit-message-convention) below). CI will reject non-conforming titles.

---

## **Commit Message Convention**

We use **[Conventional Commits](https://www.conventionalcommits.org/)** for all PR titles. Since we **squash-merge** into `dev`, the PR title becomes the final commit message — so getting the title right is all that matters.

### **Format**

```
<type>(<optional scope>): <description>
```

### **Allowed Types**

| Type       | Purpose                                           |
| ---------- | ------------------------------------------------- |
| `feat`     | A new feature                                     |
| `fix`      | A bug fix                                         |
| `docs`     | Documentation-only changes                        |
| `style`    | Code style changes (formatting, missing semicolons, etc.) |
| `refactor` | Code changes that neither fix a bug nor add a feature |
| `perf`     | Performance improvements                          |
| `test`     | Adding or updating tests                          |
| `build`    | Changes to the build system or dependencies       |
| `ci`       | Changes to CI configuration files and scripts     |
| `chore`    | Other changes that don't modify src or test files |
| `revert`   | Reverts a previous commit                         |
| `release`  | Release PR from a `rc-vX.Y.Z` branch into `main`  |

### **Examples**

```
feat: add Wan2.2 video model to deploy list
fix: stop board reset button crashing on reset-all
docs: update CONTRIBUTING with commit convention
ci: add commitlint workflow for PR titles
refactor(api): simplify model-loading endpoint
release: v2.10.0
feat(ui)!: redesign dashboard layout
```

> **Note:** Adding `!` after the type/scope (e.g., `feat!:` or `feat(ui)!:`) signals a **breaking change**.

---

## **Contribution Standards**

### **Code Reviews**

We actively welcome your pull requests! To ensure quality contributions, any code change must meet the following criteria:

- A PR must be opened and approved by:
  - A maintaining team member.
  - Any codeowners whose modules are relevant to the PR.
- Run **pre-commit hooks**.
- Pass all **acceptance criteria** mandated in the original issue.
- Pass the **automated GitHub Actions workflow tests**.
- Pass any **testing requirements** specified by the relevant codeowners.

---

## **Git Branching Strategy Overview**

### **1. Main Branches**

- **`main`** – Holds production-ready tagged code.

  - **Rules:**
    - No force pushes.
    - Requires **rebase and merge** or **squash and merge** from a release cut branch.

- **`dev`** – The central branch where all feature branches are merged and validated before preparing a release branch.
  - **Rules:**
    - No force pushes.
    - Requires **squash merge** from a feature branch.

---

### **2. Feature Development Workflow**

#### **Development Process**

- **Feature Branches:**

  - Created from `dev`.
  - **Naming convention:** `dev-name/feature` or `dev/github-issue-number`.
    - Example: `dev-john/new-feature` or `dev-john/1234`.

- **Merging to `dev`:**
  - Once completed and reviewed, feature branches are **squash merged** into `dev` to maintain a clean history.

---

### **3. Release Process**

#### **Release Preparation**

- **Creating the Release Branch:**

  - When `dev` is stable and ready for release, a **release cut branch** is created from `main`.
  - **Naming convention:** `rc-vx.x.x` (e.g., `rc-v1.2.0`).

- **Release PR title:**

  - Release PRs may be titled `Rc vX.Y.Z` — the **Lint PR title** check is skipped for
    `rc-*` and `tt_qb2_launch_branch` head branches, since that title comes straight from
    `gh pr create --fill`.
  - `release: vX.Y.Z` is also valid if you'd rather keep `main`'s squashed history fully
    conventional.

- **Feature Inclusion:**

  - Developers **cherry-pick** validated features from `dev` into the release branch.
  - Test and resolve any **merge conflicts** as needed.

- **Testing & Fixes:**
  - The release branch undergoes **testing before deployment**.
  - **Bug fixes and PR comments** follow the standard development flow and can be cherry-picked into the same release branch.

- **QB2 launch branch (`tt_qb2_launch_branch`):**

  - This release targets QB2 hardware, so it must **enable the QB2 hardware
    check**. `IS_QB2` is opt-in and defaults to off everywhere else.
  - In the branch's committed `.env.default`, set **`IS_QB2=true`** (uncomment /
    add the line under the `Hardware` section).
  - This turns on the strict startup tt-smi verification (fails fast if a QB2
    board isn't confirmed). Leave `IS_QB2` unset/off on `main`, `dev`, and
    `rc-*` branches so dev laptops and cloud runs aren't blocked.

---

#### **Final Deployment**

- After validation, the **release branch is merged into `main`** for production.
- **At least two approvals** are required for merging to `main` to ensure quality.
- Merging can be done via **rebase and merge** or **squash and merge** if multiple commits were cherry-picked.
- The release is **tagged following semantic versioning** (e.g., `v1.0.0`).

---

### **4. Git Tagging**

- **Tags are created in `main`** to mark production releases. A beta
  (`vX.Y.ZbN`) is tagged at the head of its own `rc-vX.Y.ZbN` branch instead;
  see [Releases](#releases).
- **Semantic versioning** (e.g., `v1.0.0`) is used to track different versions.
- Pushing a `v*` tag (or publishing a GitHub release) triggers the
  **Publish images** workflow, which builds the backend, frontend,
  frontend-dev, and agent images and pushes them to
  `ghcr.io/tenstorrent/tt-studio/*` so `run.py` can pull prebuilt images
  instead of building locally. Nothing is published from `dev` or feature
  branches; ad-hoc publishes go through the workflow's manual dispatch with
  its explicit `push` input.
- The same tag push triggers the **Publish PyPI package** workflow: a
  `vX.Y.Z` tag publishes `tt-studio` X.Y.Z to PyPI, and a `vX.Y.ZbN` beta tag
  publishes it as a pre-release. Any other tag is refused. The package version
  comes from the tag, so there is nothing to bump by hand. See
  [dev-docs/pip-package.md](dev-docs/pip-package.md).

---

## **Releases**

TT Studio has two release channels: **stable** (`X.Y.Z`) and **beta**
(`X.Y.ZbN`, a pre-release that pip, uv and the `latest` image tag skip). Both
ship from short-lived `rc-v<version>` branches, and TT Studio releases last on
the tt-model-manager → tt-cli → tt-studio release train.

- [dev-docs/release-branches.md](dev-docs/release-branches.md): how a release
  is cut, what each tag publishes, and what the workflows check.
- [dev-docs/beta-releases.md](dev-docs/beta-releases.md): cutting a beta and
  installing one to test it.

---

## **Versioning Standards**

To ensure consistency, we follow **semantic versioning** principles:

- **MAJOR**: Increment for **breaking changes** to backend or frontend APIs or functionality.

  - Removing or significantly altering existing features.
  - Changing the networking design.
  - Modifying backend API flows.
  - Redesigning frontend API calls or components.

- **MINOR**: Increment for **new features** or capabilities that are **backward-compatible**.

  - Example: Supporting new models like YOLOv4 or adding additional functionalities.
  - If the current version is `1.2.3` and a new **minor** release is introduced, it becomes **`1.3.0`**.
  - If additional patches are needed after `1.3.0`, the version will increment to **`1.3.1`**, **`1.3.2`**, and so on.

- **PATCH**: Increment for **bug fixes and minor improvements** that are **backward-compatible**.
  - If patches are applied to `1.2.3`, the next versions would be `1.2.4`, `1.2.5`, etc.

---

## **Git Branching Strategy Flowchart**

<img src="dev-docs/developer-git-management.png" alt="Git Branching Strategy" width="600" />
