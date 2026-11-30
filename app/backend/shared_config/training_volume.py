# SPDX-License-Identifier: Apache-2.0
#
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import logging
import os
import stat
from typing import Optional

TRAINING_VOLUME_SUBDIR = "training_volume"

logger = logging.getLogger(__name__)


def ensure_training_volume_dir(
    persistent_storage_volume: str,
    *,
    host_persistent_storage_volume: Optional[str] = None,
    strict: bool = False,
    log: Optional[logging.Logger] = None,
) -> str:
    """Ensure ``<persistent_storage_volume>/training_volume`` exists with ``0o1777`` mode.

    The backend creates this directory as root, while the host user (``run.py``)
    and training container (uid 1000) also write inside it. Sticky world-writable
    ``0o1777`` lets every writer create subdirectories while blocking cross-user
    deletes, regardless of whether ``_custom_datasets_dir`` or a trainer deploy
    creates it first.

    ``os.chmod`` is called only when the current mode differs from ``0o1777`` so
    a non-root caller inspecting an already-prepared directory does not fail with
    ``EPERM``. When ``strict=True``, unfixable permission errors raise
    ``RuntimeError`` with remediation instructions.
    """
    training_root = os.path.join(persistent_storage_volume, TRAINING_VOLUME_SUBDIR)
    active_logger = log or logger
    try:
        os.makedirs(training_root, exist_ok=True)
        if stat.S_IMODE(os.stat(training_root).st_mode) != 0o1777:
            os.chmod(training_root, 0o1777)
    except OSError as e:
        host_root = (
            os.path.join(host_persistent_storage_volume, TRAINING_VOLUME_SUBDIR)
            if host_persistent_storage_volume
            else training_root
        )
        if strict:
            raise RuntimeError(
                f"training_volume ({training_root}) must have 01777 permissions "
                f"({e}); fix with: sudo chmod 1777 {host_root}"
            ) from e
        active_logger.warning(
            "Could not prepare training-volume dir %s: %s", training_root, e
        )
    return training_root
