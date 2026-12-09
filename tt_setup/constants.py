# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Shared constants: ANSI colors, filesystem paths, and cleanup identifiers."""

import os
import platform

# Underscored so `from tt_setup.constants import *` doesn't re-export it.
from tt_setup import install_mode as _install_mode

# --- Color definitions ---
C_RESET = '\033[0m'
C_RED = '\033[0;31m'
C_GREEN = '\033[0;32m'
C_YELLOW = '\033[0;33m'
C_BLUE = '\033[0;34m'
C_MAGENTA = '\033[0;35m'
C_CYAN = '\033[0;36m'
C_WHITE = '\033[0;37m'
C_BOLD = '\033[1m'
C_ORANGE = '\033[38;5;208m'
C_TT_ACCENT = '\033[38;5;74m'  # Tenstorrent teal (nearest 256-colour)

# --- Environment / platform ---
# The checkout's working directory, or ~/.tt-studio for a pip install
# (tt_setup/install_mode.py).
TT_STUDIO_ROOT = _install_mode.resolve_root()
OS_NAME = platform.system()
# How the user runs the launcher, for hints ("python run.py --stop" vs "tt-studio --stop").
LAUNCH_CMD = _install_mode.launch_cmd()

TENSTORRENT_ASCII_ART = r"""   __                  __                             __
  / /____  ____  _____/ /_____  _____________  ____  / /_
 / __/ _ \/ __ \/ ___/ __/ __ \/ ___/ ___/ _ \/ __ \/ __/
/ /_/  __/ / / (__  ) /_/ /_/ / /  / /  /  __/ / / / /_
\__/\___/_/ /_/____/\__/\____/_/  /_/   \___/_/ /_/\__/"""

TT_STUDIO_ASCII_ART = r"""████████╗████████╗    ███████╗████████╗██╗   ██╗██████╗ ██╗ ██████╗
╚══██╔══╝╚══██╔══╝    ██╔════╝╚══██╔══╝██║   ██║██╔══██╗██║██╔═══██╗
   ██║      ██║       ███████╗   ██║   ██║   ██║██║  ██║██║██║   ██║
   ██║      ██║       ╚════██║   ██║   ██║   ██║██║  ██║██║██║   ██║
   ██║      ██║       ███████║   ██║   ╚██████╔╝██████╔╝██║╚██████╔╝
   ╚═╝      ╚═╝       ╚══════╝   ╚═╝    ╚═════╝ ╚═════╝ ╚═╝ ╚═════╝"""

# --- Filesystem paths ---
DOCKER_COMPOSE_FILE = os.path.join(TT_STUDIO_ROOT, "app", "docker-compose.yml")
DOCKER_COMPOSE_DEV_FILE = os.path.join(TT_STUDIO_ROOT, "app", "docker-compose.dev-mode.yml")
DOCKER_COMPOSE_PROD_FILE = os.path.join(TT_STUDIO_ROOT, "app", "docker-compose.prod.yml")
DOCKER_COMPOSE_TT_HARDWARE_FILE = os.path.join(TT_STUDIO_ROOT, "app", "docker-compose.tt-hardware.yml")
DOCKER_COMPOSE_SKIP_DOCKER_CONTROL_FILE = os.path.join(
    TT_STUDIO_ROOT, "app", "docker-compose.skip-docker-control.yml"
)
ENV_FILE_PATH = os.path.join(TT_STUDIO_ROOT, ".env")
ENV_FILE_DEFAULT = os.path.join(TT_STUDIO_ROOT, ".env.default")
# Stock frontend settings baked into CI-published images (.github/workflows/publish-images.yml).
# Drift against these triggers a local frontend image build.
STOCK_APP_TITLE = "TT Studio"
# Legacy location (pre-consolidation). Migrated to the repo-root .env on first run.
LEGACY_ENV_FILE_PATH = os.path.join(TT_STUDIO_ROOT, "app", ".env")
LEGACY_ENV_BACKUP_PATH = os.path.join(TT_STUDIO_ROOT, "app", ".env-old")
INFERENCE_API_DIR = os.path.join(TT_STUDIO_ROOT, "inference-api")


def _external_path(var_name):
    """An absolute path from the process environment, or None when unset."""
    value = os.environ.get(var_name, "").strip()
    return os.path.abspath(os.path.expanduser(value)) if value else None


# Copies of the two artifacts that something else installed and owns.
# When set, the launcher uses that copy as is and never downloads, upgrades, patches, or removes it.
#   TT_INFERENCE_SERVER_DIR  - a tt-inference-server checkout (has workflows/, VERSION)
#   TT_MODEL_MANAGER_PYTHON  - an interpreter that can import tt_kernel (tt-model-manager)
EXTERNAL_INFERENCE_ARTIFACT_DIR = _external_path("TT_INFERENCE_SERVER_DIR")
# One that isn't a checkout is ignored, and TT Studio installs its own instead.
UNUSABLE_INFERENCE_ARTIFACT_DIR = None
if EXTERNAL_INFERENCE_ARTIFACT_DIR and not os.path.isfile(
    os.path.join(EXTERNAL_INFERENCE_ARTIFACT_DIR, "workflows", "utils.py")
):
    UNUSABLE_INFERENCE_ARTIFACT_DIR, EXTERNAL_INFERENCE_ARTIFACT_DIR = EXTERNAL_INFERENCE_ARTIFACT_DIR, None
    os.environ.pop("TT_INFERENCE_SERVER_DIR")
elif EXTERNAL_INFERENCE_ARTIFACT_DIR:
    # docker compose mounts its logs from this variable, so it must be absolute.
    os.environ["TT_INFERENCE_SERVER_DIR"] = EXTERNAL_INFERENCE_ARTIFACT_DIR
EXTERNAL_MODEL_MANAGER_PYTHON = _external_path("TT_MODEL_MANAGER_PYTHON")
INFERENCE_ARTIFACT_DIR = EXTERNAL_INFERENCE_ARTIFACT_DIR or os.path.join(
    TT_STUDIO_ROOT, ".artifacts", "tt-inference-server"
)
MODEL_MANAGER_ARTIFACT_DIR = os.path.join(TT_STUDIO_ROOT, ".artifacts", "tt-model-manager")
MODEL_MANAGER_REPO_URL = "https://github.com/tenstorrent/tt-model-manager"
# Pin used when TT_MODEL_MANAGER_REF is unset. Kept in sync with .env.default.
# An immutable SHA on purpose: the install stamp records the ref verbatim, so a
# floating ref like "main" is only ever fetched once and then never refreshed.
# Must be at or after PR #50 (mounts /weight-cache; bundles pointing a weight cache
# there fail to boot without it) and PR #102, which scopes a serve to the chips its
# profile needs — community device selection depends on it. Matches tt-cli's pin
# so both serve v6 bundles on the host the same way.
MODEL_MANAGER_DEFAULT_REF = "d121c509cc703dc14cbafa7cc18ff4be56de0586"
INFERENCE_ARTIFACT_VERSION = None  # Will be set after get_env_var is defined
INFERENCE_ARTIFACT_URL = None  # Will be set after get_env_var is defined
# All host-side runtime logs and PID files live under a single logs/ directory so
# they don't clutter the repo root. Created eagerly because StartupLogger opens
# startup.log at import time (in tt_setup.logging).
LOGS_DIR = os.path.join(TT_STUDIO_ROOT, "logs")
try:
    os.makedirs(LOGS_DIR, exist_ok=True)
except OSError:
    # Keep the package importable even if logs/ can't be created.
    LOGS_DIR = TT_STUDIO_ROOT

FASTAPI_PID_FILE = os.path.join(LOGS_DIR, "fastapi.pid")
MODEL_RUN_LOG_FILE = os.path.join(LOGS_DIR, "model_run.log")
MODEL_RUN_LOGS_DIR = os.path.join(LOGS_DIR, "model_run_logs")
DOCKER_CONTROL_SERVICE_DIR = os.path.join(TT_STUDIO_ROOT, "docker-control-service")
# Docker Control runs as an internal Compose service.  Keep the explicit
# container name stable so lifecycle/health tooling can inspect it without
# relying on Compose's project-name suffixes.
DOCKER_CONTROL_CONTAINER_NAME = "tt_studio_docker_control"
DOCKER_CONTROL_INTERNAL_URL = "http://docker-control:8002"
DOCKER_CONTROL_PID_FILE = os.path.join(LOGS_DIR, "docker-control-service.pid")
DOCKER_CONTROL_LOG_FILE = os.path.join(LOGS_DIR, "docker-control-service.log")
# Previous instances' logs, archived per restart the same way model_run_logs/
# keeps per-deployment logs: docker-control-service_<YYYY-MM-DD_HH-MM-SS>.log.
DOCKER_CONTROL_LOGS_DIR = os.path.join(LOGS_DIR, "docker_control_logs")
# Consolidated launcher config store (issue #807): one namespaced JSON at the
# repo root. The two dotfiles below are legacy sources, read only by the
# one-time migration and removed by --purge-all.
TT_STUDIO_CONFIG_PATH = os.path.join(TT_STUDIO_ROOT, ".tt_studio_config.json")
PREFS_FILE_PATH = os.path.join(TT_STUDIO_ROOT, ".tt_studio_preferences.json")
SETUP_CONFIG_FILE_PATH = os.path.join(TT_STUDIO_ROOT, ".tt_studio_setup_config.json")
LEGACY_SETUP_CONFIG_FILE_PATH = os.path.join(TT_STUDIO_ROOT, ".tt_studio_easy_config.json")
STARTUP_LOG_FILE = os.path.join(LOGS_DIR, "startup.log")

# Maps a service health-check URL to the Docker container name prefix that serves it.
SERVICE_CONTAINER_PREFIX_MAP = {
    "http://localhost:8000/up/": "tt_studio_backend",
    "http://localhost:3000/": "tt_studio_frontend",
    "http://localhost:8080/": "tt_studio_agent",
    "http://localhost:8111/api/v1/heartbeat": "tt_studio_chroma",
}

# --- Cleanup identifiers ---
_CLEANUP_IMAGE_REFS = (
    "ghcr.io/tenstorrent/tt-studio/*",
    "ghcr.io/tenstorrent/tt-inference-server/*",
    "ghcr.io/tenstorrent/tt-media-inference-server",
    "chromadb/chroma",
)
_CLEANUP_VOLUME_PREFIX = "volume_id_"
# Sentinel injected by the CLI when --purge-model is passed with no model name,
# meaning "open the interactive picker" (typer can't express optional values).
_PURGE_MODEL_PICKER = "__picker__"
# Same trick for a bare --make-rc-branch: "ask which version part to bump".
_RC_BUMP_PICKER = "__bump-picker__"
# Marketplace apps (Open WebUI, AnythingLLM, Vane, …) keep their state in named
# volumes declared in shared_config/marketplace_config.py. Matched by shape
# rather than an app list so volumes left by apps since removed from the
# marketplace are cleaned up too.
_CLEANUP_APP_VOLUME_PREFIX = "tt_studio_"
_CLEANUP_APP_VOLUME_SUFFIX = "_data"
# Marketplace app containers; keep in sync with CONTAINER_NAME_PREFIX in
# app/backend/shared_config/marketplace_config.py.
_APP_CONTAINER_PREFIX = "tt_studio_app_"

# Having this compose label helps identify the containers that belong to the tt_studio stack vs marketplace apps,
# and it is also used to give the containers mode-independent names in the diagnostics.
_COMPOSE_SERVICE_LABEL = "com.docker.compose.service"

BROWSER_CLEANUP_SENTINEL = os.path.join(
    TT_STUDIO_ROOT, "app", "frontend", "public", ".cleanup-pending"
)
