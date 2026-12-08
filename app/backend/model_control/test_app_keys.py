# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Tests for per-app API keys on the OpenAI-compatible endpoint."""

import asyncio
import json
import os
import stat
from unittest.mock import patch

import pytest

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "api.settings")
import django

django.setup()

from rest_framework.test import APIRequestFactory  # noqa: E402

from model_control import app_keys  # noqa: E402
from model_control.app_keys import AppKeyStore, authorize  # noqa: E402
from model_control.views import (  # noqa: E402
    AppKeyDetailView,
    AppKeysView,
    OpenAIChatCompletionsView,
    OpenAIModelsView,
)

FAKE_UPSTREAM = "fake-upstream-key-for-tests"


class Clock:
    def __init__(self, now=1_800_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(tmp_path, clock):
    return AppKeyStore(tmp_path / "backend_volume" / "app_keys.json", clock=clock)


def _on_disk(store):
    return json.loads(store._path.read_text())


# ── minting & storage ───────────────────────────────────────────────────────


def test_minted_key_shape_and_store_holds_only_a_digest(store):
    summary, secret = store.create("my script")
    assert secret.startswith("tts-")
    assert len(secret) >= len("tts-") + 43  # token_urlsafe(32) -> 256 bits
    raw = store._path.read_text()
    assert secret not in raw
    assert secret[len("tts-") :] not in raw
    record = _on_disk(store)["keys"][0]
    assert record["hint"] == secret[: len("tts-") + 8]
    assert len(record["digest"]) == 64
    assert "secret" not in summary and "digest" not in summary


def test_store_file_is_private(store):
    store.create("a")
    mode = stat.S_IMODE(os.stat(store._path).st_mode)
    assert mode == 0o600


def test_keys_are_unique_and_capped(store):
    secrets_seen = {store.create(f"k{i}")[1] for i in range(app_keys.MAX_KEYS)}
    assert len(secrets_seen) == app_keys.MAX_KEYS
    with pytest.raises(ValueError):
        store.create("one too many")


def test_store_survives_reload(store, clock):
    _, secret = store.create("a")
    reloaded = AppKeyStore(store._path, clock=clock)
    assert reloaded.admit(secret)[1] is None


def test_unreadable_store_fails_closed(tmp_path, clock):
    path = tmp_path / "app_keys.json"
    path.write_text("{not json")
    broken = AppKeyStore(path, clock=clock)
    assert broken.has_keys()
    assert authorize("", "", broken) is app_keys.MISSING


def test_corrupt_store_is_set_aside_on_first_save(tmp_path, clock):
    path = tmp_path / "app_keys.json"
    path.write_text("{not json")
    broken = AppKeyStore(path, clock=clock)
    assert broken.fail_closed
    assert broken.list() == []
    _, secret = broken.create("fresh")
    aside = list(tmp_path.glob("app_keys.json.corrupt-*"))
    assert len(aside) == 1 and aside[0].read_text() == "{not json"
    assert not broken.fail_closed
    assert broken.admit(secret)[1] is None


def test_failed_save_keeps_corrupt_store_and_stays_closed(tmp_path, clock):
    path = tmp_path / "app_keys.json"
    path.write_text("{not json")
    broken = AppKeyStore(path, clock=clock)
    assert broken.fail_closed
    real_replace = os.replace

    def failing_swap(src, dst):
        if str(src).endswith(".tmp"):
            raise OSError("disk full")
        return real_replace(src, dst)

    with patch.object(app_keys.os, "replace", side_effect=failing_swap):
        with pytest.raises(OSError):
            broken.create("fresh")
    assert path.read_text() == "{not json"
    assert not list(tmp_path.glob("app_keys.json.corrupt-*"))
    assert not list(tmp_path.glob("*.tmp"))
    assert broken.fail_closed
    assert broken.list() == []


def test_read_error_is_retried_and_never_overwritten(store, clock):
    store.create("a")
    reloaded = AppKeyStore(store._path, clock=clock)
    real_read = type(store._path).read_text
    with patch.object(
        type(store._path), "read_text", side_effect=PermissionError("denied")
    ):
        assert reloaded.fail_closed
        assert authorize("", "", reloaded) is app_keys.MISSING
        with pytest.raises(OSError):
            reloaded.create("b")
    assert real_read(store._path)  # untouched
    assert not reloaded.fail_closed  # retried once readable
    assert len(reloaded.list()) == 1


def test_update_and_revoke_restore_on_save_failure(store):
    summary, secret = store.create("a")
    with patch.object(store, "_save", side_effect=OSError("disk full")):
        with pytest.raises(OSError):
            store.update(summary["id"], {"paused": True})
        with pytest.raises(OSError):
            store.revoke(summary["id"])
        with pytest.raises(OSError):
            store.create("b")
    assert [k["name"] for k in store.list()] == ["a"]
    assert store.list()[0]["paused"] is False
    assert store.admit(secret)[1] is None


def test_malformed_records_are_dropped(tmp_path, clock):
    good = {
        "id": "0123456789abcdef",
        "name": "ok",
        "digest": "a" * 64,
        "hint": "tts-abcdefgh",
        "created": 1,
        "expires": None,
        "paused": False,
        "last_used": None,
        "rpm_limit": None,
        "usage": {},
    }
    bad = [
        {**good, "id": "fedcba9876543210", "expires": "soon"},
        {**good, "id": "fedcba9876543211", "rpm_limit": 0},
        {**good, "id": "fedcba9876543212", "paused": "no"},
        {**good, "id": "fedcba9876543213", "usage": {"2026-01-01": "x"}},
        {**good, "id": "../etc"},
    ]
    path = tmp_path / "app_keys.json"
    path.write_text(json.dumps({"keys": [good, *bad]}))
    loaded = AppKeyStore(path, clock=clock)
    assert [k["id"] for k in loaded.list()] == [good["id"]]
    assert not loaded.fail_closed


def test_flush_writes_pending_usage(store, clock):
    _, secret = store.create("a")
    store.admit(secret)  # within the save interval: not yet on disk
    assert not _on_disk(store)["keys"][0]["usage"]
    store.flush()
    assert _on_disk(store)["keys"][0]["usage"]


# ── admission ───────────────────────────────────────────────────────────────


def test_unknown_key_is_rejected(store):
    store.create("a")
    assert store.admit("tts-not-a-real-key")[1] is app_keys.UNKNOWN


def test_lookup_uses_constant_time_compare(store):
    _, secret = store.create("a")
    store.create("b")
    with patch(
        "model_control.app_keys.hmac.compare_digest", wraps=app_keys.hmac.compare_digest
    ) as cmp:
        key_id, denied = store.admit(secret)
    assert denied is None and key_id
    # every stored digest is compared, not just up to the first match
    assert cmp.call_count == 2


def test_upstream_key_compare_is_constant_time(store):
    with patch("model_control.app_keys.hmac.compare_digest", return_value=True) as cmp:
        assert authorize("anything", FAKE_UPSTREAM, store) is None
    cmp.assert_called_once()


def test_expired_key(store, clock):
    _, secret = store.create("a", expires_in_days=1)
    assert store.admit(secret)[1] is None
    clock.now += 86400 + 1
    assert store.admit(secret)[1] is app_keys.EXPIRED
    assert store.list()[0]["expired"] is True


def test_paused_key_checked_after_expiry(store, clock):
    summary, secret = store.create("a", expires_in_days=1)
    store.update(summary["id"], {"paused": True})
    assert store.admit(secret)[1] is app_keys.PAUSED
    clock.now += 2 * 86400
    assert store.admit(secret)[1] is app_keys.EXPIRED
    clock.now -= 2 * 86400
    store.update(summary["id"], {"paused": False})
    assert store.admit(secret)[1] is None


def test_rate_limit_sliding_window(store, clock):
    _, secret = store.create("a", rpm_limit=2)
    assert store.admit(secret)[1] is None
    clock.now += 10
    assert store.admit(secret)[1] is None
    clock.now += 5
    _, denied = store.admit(secret)
    assert denied.status == 429
    assert denied.retry_after == 45  # first request leaves the window at +60
    clock.now += 45
    assert store.admit(secret)[1] is None


def test_counts_requests_and_last_used(store, clock):
    _, secret = store.create("a")
    store.admit(secret)
    store.admit(secret)
    summary = store.list()[0]
    assert summary["requests_today"] == 2
    assert summary["last_used"] == int(clock.now)


def test_usage_keeps_31_days(store, clock):
    _, secret = store.create("a")
    for _ in range(40):
        store.admit(secret)
        clock.now += 86400
    assert len(store._keys[0]["usage"]) == app_keys.USAGE_DAYS


def test_usage_persistence_is_throttled(store, clock):
    _, secret = store.create("a")
    clock.now += app_keys.SAVE_INTERVAL_S  # first use after creation is due
    store.admit(secret)
    assert _on_disk(store)["keys"][0]["usage"]
    with patch.object(store, "_save", wraps=store._save) as save:
        for _ in range(5):
            clock.now += 1
            store.admit(secret)
        assert save.call_count == 0
        clock.now += app_keys.SAVE_INTERVAL_S
        store.admit(secret)
        assert save.call_count == 1


# ── auth policy ─────────────────────────────────────────────────────────────


def test_open_when_nothing_is_configured(store):
    assert authorize("", "", store) is None
    assert authorize("whatever", "", store) is None


def test_upstream_only_requires_the_upstream_key(store):
    assert authorize(FAKE_UPSTREAM, FAKE_UPSTREAM, store) is None
    assert authorize("", FAKE_UPSTREAM, store) is app_keys.MISSING
    assert authorize("wrong", FAKE_UPSTREAM, store) is app_keys.UNKNOWN


def test_keys_required_once_any_exists(store):
    _, secret = store.create("a")
    assert authorize("", "", store) is app_keys.MISSING
    assert authorize("wrong", "", store) is app_keys.UNKNOWN
    assert authorize(secret, "", store) is None


def test_upstream_key_still_accepted_with_app_keys(store):
    _, secret = store.create("a")
    assert authorize(FAKE_UPSTREAM, FAKE_UPSTREAM, store) is None
    assert authorize(secret, FAKE_UPSTREAM, store) is None


def test_revoking_last_key_reopens_unconfigured_endpoint(store):
    summary, secret = store.create("a")
    store.revoke(summary["id"])
    assert authorize(secret, "", store) is None  # back to "nothing configured"


def test_placeholder_upstream_key_is_ignored(store):
    assert authorize("change-me-internal", "change-me-internal", store) is None
    store.create("a")
    assert authorize("change-me-internal", "change-me-internal", store) is (
        app_keys.UNKNOWN
    )


def test_auth_mode(store, tmp_path, clock):
    assert app_keys.auth_mode("", store) == "open"
    assert app_keys.auth_mode("change-me-internal", store) == "open"
    assert app_keys.auth_mode(FAKE_UPSTREAM, store) == "upstream_only"
    store.create("a")
    assert app_keys.auth_mode("", store) == "keys"
    path = tmp_path / "broken.json"
    path.write_text("[]")
    assert app_keys.auth_mode("", AppKeyStore(path, clock=clock)) == "fail_closed"


def test_presented_key_headers():
    assert app_keys.presented_key({"Authorization": "Bearer abc "}) == "abc"
    assert app_keys.presented_key({"x-api-key": "xyz"}) == "xyz"
    assert app_keys.presented_key({"Authorization": "Basic abc"}) == ""
    assert app_keys.presented_key({}) == ""


# ── views ───────────────────────────────────────────────────────────────────

factory = APIRequestFactory()


@pytest.fixture
def view_store(store):
    with patch("model_control.app_keys.get_store", return_value=store):
        yield store


@patch("model_control.views._running_coding_agent_deploys", return_value=[])
class TestGatewayEnforcement:
    @patch("model_control.views.LITELLM_UPSTREAM_KEY", "")
    def test_open_without_keys(self, _deploys, view_store):
        resp = OpenAIModelsView.as_view()(factory.get("/models/openai/v1/models"))
        assert resp.status_code == 200

    @patch("model_control.views.LITELLM_UPSTREAM_KEY", "")
    def test_openai_shaped_401(self, _deploys, view_store):
        view_store.create("a")
        resp = OpenAIModelsView.as_view()(factory.get("/models/openai/v1/models"))
        assert resp.status_code == 401
        body = json.loads(resp.content)
        assert set(body["error"]) == {"message", "type", "code"}

    @patch("model_control.views.LITELLM_UPSTREAM_KEY", "")
    def test_bearer_and_x_api_key(self, _deploys, view_store):
        _, secret = view_store.create("a")
        view = OpenAIModelsView.as_view()
        resp = view(factory.get("/m", HTTP_AUTHORIZATION=f"Bearer {secret}"))
        assert resp.status_code == 200
        resp = view(factory.get("/m", HTTP_X_API_KEY=secret))
        assert resp.status_code == 200

    @patch("model_control.views.LITELLM_UPSTREAM_KEY", FAKE_UPSTREAM)
    def test_litellm_upstream_key_still_works(self, _deploys, view_store):
        view_store.create("a")
        resp = OpenAIModelsView.as_view()(
            factory.get("/m", HTTP_AUTHORIZATION=f"Bearer {FAKE_UPSTREAM}")
        )
        assert resp.status_code == 200

    @patch("model_control.views.LITELLM_UPSTREAM_KEY", "")
    def test_rate_limit_sets_retry_after(self, _deploys, view_store):
        _, secret = view_store.create("a", rpm_limit=1)
        view = OpenAIModelsView.as_view()
        assert (
            view(factory.get("/m", HTTP_AUTHORIZATION=f"Bearer {secret}")).status_code
            == 200
        )
        resp = view(factory.get("/m", HTTP_AUTHORIZATION=f"Bearer {secret}"))
        assert resp.status_code == 429
        assert resp["Retry-After"] == "60"
        assert json.loads(resp.content)["error"]["code"] == "rate_limit_exceeded"


@patch("model_control.views.LITELLM_UPSTREAM_KEY", "")
def test_async_chat_completions_is_guarded(view_store):
    view_store.create("a")
    request = factory.post(
        "/models/openai/v1/chat/completions",
        {"model": "m", "messages": []},
        format="json",
        HTTP_AUTHORIZATION="Bearer tts-wrong",
    )
    resp = asyncio.run(OpenAIChatCompletionsView.as_view()(request))
    assert resp.status_code == 401
    assert json.loads(resp.content)["error"]["code"] == "invalid_api_key"


class TestManagementAPI:
    def _post(self, body):
        return AppKeysView.as_view()(
            factory.post("/models/app-keys/", body, format="json")
        )

    def test_create_returns_secret_once_and_list_hides_it(self, view_store):
        resp = self._post(
            {"name": "Open WebUI", "rpm_limit": 60, "expires_in_days": 30}
        )
        assert resp.status_code == 201
        secret = resp.data["secret"]
        assert resp["Cache-Control"] == "no-store"
        listed = AppKeysView.as_view()(factory.get("/models/app-keys/"))
        assert listed.status_code == 200
        assert secret not in json.dumps(listed.data)
        assert listed.data["auth_mode"] == "keys"
        assert listed.data["keys"][0]["name"] == "Open WebUI"

    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"name": ""},
            {"name": "   "},
            {"name": "x" * 65},
            {"name": "bad\nname"},
            {"name": 5},
            {"name": "ok", "rpm_limit": 0},
            {"name": "ok", "rpm_limit": app_keys.MAX_RPM_LIMIT + 1},
            {"name": "ok", "rpm_limit": "10"},
            {"name": "ok", "rpm_limit": True},
            {"name": "ok", "expires_in_days": 0},
            {"name": "ok", "expires_in_days": app_keys.MAX_EXPIRES_IN_DAYS + 1},
            {"name": "ok", "scopes": ["admin"]},
        ],
    )
    def test_create_validation(self, view_store, body):
        resp = self._post(body)
        assert resp.status_code == 400
        assert isinstance(resp.data["error"], str)
        assert view_store.list() == []

    def test_non_object_body(self, view_store):
        assert self._post(["name"]).status_code == 400

    def test_patch_and_delete(self, view_store):
        key_id = self._post({"name": "a"}).data["key"]["id"]
        detail = AppKeyDetailView.as_view()
        resp = detail(
            factory.patch(
                f"/models/app-keys/{key_id}/", {"paused": True}, format="json"
            ),
            key_id=key_id,
        )
        assert resp.status_code == 200 and resp.data["key"]["paused"] is True
        resp = detail(
            factory.patch(
                f"/models/app-keys/{key_id}/", {"paused": "yes"}, format="json"
            ),
            key_id=key_id,
        )
        assert resp.status_code == 400
        resp = detail(
            factory.patch(
                f"/models/app-keys/{key_id}/", {"rpm_limit": None}, format="json"
            ),
            key_id=key_id,
        )
        assert resp.status_code == 200 and resp.data["key"]["rpm_limit"] is None
        resp = detail(factory.delete(f"/models/app-keys/{key_id}/"), key_id=key_id)
        assert resp.status_code == 204
        resp = detail(factory.delete(f"/models/app-keys/{key_id}/"), key_id=key_id)
        assert resp.status_code == 404

    def test_bad_key_id_is_404(self, view_store):
        detail = AppKeyDetailView.as_view()
        resp = detail(factory.delete("/models/app-keys/x/"), key_id="../../etc")
        assert resp.status_code == 404
