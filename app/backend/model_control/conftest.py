# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import sys
from unittest.mock import patch

import pytest


@pytest.fixture(autouse=True)
def _empty_app_key_store(tmp_path):
    """Keep the OpenAI endpoint tests off the real app keys store: each test
    sees an empty store of its own (no keys, so auth behaves as unconfigured).

    Only applies once the module is imported (by views), so tests that never
    touch the views don't pay for its imports."""
    module = sys.modules.get("model_control.app_keys")
    if module is None:
        yield None
        return
    store = module.AppKeyStore(tmp_path / "app_keys_store" / "app_keys.json")
    with patch.object(module, "get_store", return_value=store):
        yield store
