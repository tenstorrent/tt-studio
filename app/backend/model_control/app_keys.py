# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Per-app API keys for the OpenAI-compatible endpoint (`/models/openai/v1/*`).

Each app (a script, Open WebUI, an IDE plugin...) gets its own key, so one can
be paused, rate limited or revoked without touching the others. Only a SHA-256
digest of each key is stored; the plaintext is shown to the user once, when
the key is created.

Auth policy (see `authorize`):
  * The LiteLLM upstream key (`LITELLM_UPSTREAM_KEY`) is always accepted, so
    the LiteLLM gateway and marketplace apps keep working unchanged.
  * Once any app key exists, every other request needs a valid app key.
  * With no app keys, the endpoint behaves exactly as before app keys existed:
    the upstream key is required when one is set (the default, since setup
    generates it) and the endpoint is open when it isn't. Known placeholder
    upstream values count as unset.
  * If the store file can't be read or parsed, app keys are required (fail
    closed) and the UI says so; a corrupt file is moved aside on the next save.

App keys identify apps, set per-app quotas and let a well-behaved app be cut
off. They are not access control against people who can reach TT-Studio's UI:
like the rest of the UI, the management API is unauthenticated.

Admission order for an app key: unknown -> expired -> paused -> per-minute
rate limit -> count the request.
"""

from __future__ import annotations

import atexit
import copy
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from shared_config.logger_config import get_logger

logger = get_logger(__name__)

KEY_PREFIX = "tts-"
HINT_CHARS = 8
MAX_KEYS = 32
USAGE_DAYS = 31
SAVE_INTERVAL_S = 60
RATE_WINDOW_S = 60
NAME_MAX_LEN = 64
MAX_EXPIRES_IN_DAYS = 3650
MAX_RPM_LIMIT = 10_000
# Longest credential worth hashing; anything longer can't be one of ours.
MAX_PRESENTED_LEN = 512

KEY_ID_RE = re.compile(r"^[0-9a-f]{16}$")


def _default_store_path() -> Path:
    base = os.getenv(
        "INTERNAL_PERSISTENT_STORAGE_VOLUME", "/tt_studio_persistent_volume"
    )
    return Path(base) / "backend_volume" / "app_keys.json"


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _day(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")


def secrets_equal(a: str, b: str) -> bool:
    """Constant-time string comparison (safe for non-ASCII input)."""
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


# ── input validation ────────────────────────────────────────────────────────


def validate_name(value) -> str:
    if not isinstance(value, str):
        raise ValueError("name must be a string")
    name = value.strip()
    if not 1 <= len(name) <= NAME_MAX_LEN:
        raise ValueError(f"name must be 1-{NAME_MAX_LEN} characters")
    if not name.isprintable():
        raise ValueError("name must contain printable characters only")
    return name


def validate_optional_int(value, field: str, low: int, high: int) -> Optional[int]:
    """None stays None; otherwise an int in [low, high] (bools refused)."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field} must be an integer or null")
    if not low <= value <= high:
        raise ValueError(f"{field} must be between {low} and {high}")
    return value


# ── admission results ───────────────────────────────────────────────────────


@dataclass(frozen=True)
class Denied:
    """Why a request was refused, already shaped as an OpenAI-style error."""

    status: int
    message: str
    type: str
    code: str
    retry_after: Optional[int] = None

    def body(self) -> dict:
        return {
            "error": {"message": self.message, "type": self.type, "code": self.code}
        }


MISSING = Denied(
    401,
    "Missing API key. Create one in TT-Studio under Settings > API keys.",
    "invalid_request_error",
    "missing_api_key",
)
UNKNOWN = Denied(
    401,
    "Invalid API key. Create one in TT-Studio under Settings > API keys.",
    "invalid_request_error",
    "invalid_api_key",
)
EXPIRED = Denied(
    401,
    "This API key has expired. Create a new one in TT-Studio under Settings > API keys.",
    "invalid_request_error",
    "expired_api_key",
)
PAUSED = Denied(
    403,
    "This API key is paused. It can be resumed in TT-Studio under Settings > API keys.",
    "permission_error",
    "api_key_paused",
)


def _rate_limited(wait: int) -> Denied:
    return Denied(
        429,
        f"Rate limit reached for this API key. Try again in {wait} s.",
        "rate_limit_error",
        "rate_limit_exceeded",
        retry_after=wait,
    )


# ── the store ───────────────────────────────────────────────────────────────


class AppKeyStore:
    """App keys persisted as JSON (digests only), guarded by one lock.

    The backend runs a single uvicorn worker, so in-memory state (rate-limit
    windows, usage not yet flushed) is authoritative for the process.
    """

    def __init__(self, path: Path, clock: Callable[[], float] = time.time):
        self._path = Path(path)
        self._clock = clock
        self._lock = threading.RLock()
        self._keys: list[dict] = []
        self._recent: dict[str, deque] = {}
        self._last_saved = 0.0
        # Usage counted since the last save (written by flush at shutdown).
        self._dirty = False
        self._loaded = False
        # A store file we couldn't use: fail closed (require keys) rather than
        # silently opening the endpoint. `_corrupt` means it was read but
        # didn't parse (moved aside on the next save); `_read_error` means it
        # couldn't be read at all (retried, and never overwritten).
        self._corrupt = False
        self._read_error = False

    # persistence

    def _ensure_loaded(self) -> None:
        """Load the file once it can be parsed; until then, fail closed."""
        if self._loaded:
            return
        try:
            raw = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            self._loaded = True
            self._read_error = False
            return
        except OSError as exc:
            if not self._read_error:
                logger.error(f"Couldn't read app keys store; requiring keys: {exc}")
            self._read_error = True
            return
        self._read_error = False
        try:
            data = json.loads(raw)
            keys = data["keys"] if isinstance(data, dict) else None
            if not isinstance(keys, list):
                raise ValueError("missing 'keys' list")
        except (ValueError, KeyError, TypeError) as exc:
            if not self._corrupt:
                logger.error(
                    f"App keys store is unreadable; requiring keys until a "
                    f"new key is created (the file is then set aside): {exc}"
                )
            self._corrupt = True
            return
        self._keys = [k for k in keys if isinstance(k, dict) and _valid_record(k)]
        if len(self._keys) != len(keys):
            logger.warning(
                f"Ignored {len(keys) - len(self._keys)} malformed app key record(s)"
            )
        self._corrupt = False
        self._loaded = True

    @property
    def fail_closed(self) -> bool:
        with self._lock:
            self._ensure_loaded()
            return self._corrupt or self._read_error

    def _check_writable(self) -> None:
        if self._read_error:
            raise OSError("The app keys store can't be read; refusing to overwrite it")

    def _set_corrupt_file_aside(self) -> Path:
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(self._clock()))
        aside = self._path.with_name(f"{self._path.name}.corrupt-{stamp}")
        os.replace(self._path, aside)
        return aside

    def _save(self) -> None:
        """Atomically write the store, readable by this user only.

        An unreadable store is only moved aside once its replacement is fully
        written, and is put back if the swap fails, so a failed save never
        loses it or reopens the endpoint.
        """
        self._check_writable()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_name(self._path.name + ".tmp")
        payload = json.dumps({"version": 1, "keys": self._keys}, indent=2)
        aside = None
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                os.fchmod(f.fileno(), 0o600)
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
            if self._corrupt:
                aside = self._set_corrupt_file_aside()
            os.replace(tmp, self._path)
        except OSError:
            if aside is not None:
                try:
                    os.replace(aside, self._path)
                except OSError:
                    pass
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        if aside is not None:
            logger.warning(f"Moved the unreadable app keys store aside to {aside.name}")
            self._corrupt = False
            self._loaded = True
        self._last_saved = self._clock()
        self._dirty = False

    def _save_or_restore(self, snapshot: list[dict]) -> None:
        """Save, or put the keys back as they were and re-raise."""
        try:
            self._save()
        except OSError:
            self._keys = snapshot
            raise

    def flush(self) -> None:
        """Write usage counted since the last save (called at shutdown)."""
        with self._lock:
            if self._dirty and self._loaded:
                self._save()

    # management

    def has_keys(self) -> bool:
        with self._lock:
            self._ensure_loaded()
            return self._corrupt or self._read_error or bool(self._keys)

    def list(self) -> list[dict]:
        with self._lock:
            self._ensure_loaded()
            now = self._clock()
            return [self._summary(k, now) for k in self._keys]

    def create(
        self,
        name: str,
        expires_in_days: Optional[int] = None,
        rpm_limit: Optional[int] = None,
    ) -> tuple[dict, str]:
        """Mint a key. Returns (summary, plaintext secret); the secret is
        never stored and can't be recovered later."""
        name = validate_name(name)
        expires_in_days = validate_optional_int(
            expires_in_days, "expires_in_days", 1, MAX_EXPIRES_IN_DAYS
        )
        rpm_limit = validate_optional_int(rpm_limit, "rpm_limit", 1, MAX_RPM_LIMIT)
        with self._lock:
            self._ensure_loaded()
            self._check_writable()
            if len(self._keys) >= MAX_KEYS:
                raise ValueError(f"At most {MAX_KEYS} API keys; revoke one first")
            now = self._clock()
            body = secrets.token_urlsafe(32)
            secret = KEY_PREFIX + body
            ids = {k["id"] for k in self._keys}
            key_id = secrets.token_hex(8)
            while key_id in ids:
                key_id = secrets.token_hex(8)
            record = {
                "id": key_id,
                "name": name,
                "digest": _digest(secret),
                "hint": KEY_PREFIX + body[:HINT_CHARS],
                "created": int(now),
                "expires": int(now + expires_in_days * 86400)
                if expires_in_days
                else None,
                "paused": False,
                "last_used": None,
                "rpm_limit": rpm_limit,
                "usage": {},
            }
            snapshot = copy.deepcopy(self._keys)
            self._keys.append(record)
            self._save_or_restore(snapshot)
            return self._summary(record, now), secret

    def update(self, key_id: str, changes: dict) -> Optional[dict]:
        """Apply validated changes (name / paused / rpm_limit). None if no such key."""
        clean: dict = {}
        if "name" in changes:
            clean["name"] = validate_name(changes["name"])
        if "paused" in changes:
            if not isinstance(changes["paused"], bool):
                raise ValueError("paused must be true or false")
            clean["paused"] = changes["paused"]
        if "rpm_limit" in changes:
            clean["rpm_limit"] = validate_optional_int(
                changes["rpm_limit"], "rpm_limit", 1, MAX_RPM_LIMIT
            )
        with self._lock:
            self._ensure_loaded()
            record = self._find(key_id)
            if record is None:
                return None
            snapshot = copy.deepcopy(self._keys)
            record.update(clean)
            self._save_or_restore(snapshot)
            if "rpm_limit" in clean:
                self._recent.pop(key_id, None)
            return self._summary(self._find(key_id), self._clock())

    def revoke(self, key_id: str) -> bool:
        with self._lock:
            self._ensure_loaded()
            record = self._find(key_id)
            if record is None:
                return False
            snapshot = copy.deepcopy(self._keys)
            self._keys.remove(record)
            self._save_or_restore(snapshot)
            self._recent.pop(key_id, None)
            return True

    # admission

    def admit(self, presented: str) -> tuple[Optional[str], Optional[Denied]]:
        """Let a request with `presented` through or say why not.

        Returns (key_id, None) when admitted (and counts the request), or
        (None, Denied) otherwise.
        """
        if not presented or len(presented) > MAX_PRESENTED_LEN:
            return None, UNKNOWN
        digest = _digest(presented)
        with self._lock:
            self._ensure_loaded()
            match = None
            # Compare against every digest, constant time each, no early exit.
            for record in self._keys:
                if hmac.compare_digest(record["digest"], digest):
                    match = record
            if match is None:
                return None, UNKNOWN
            now = self._clock()
            if match.get("expires") is not None and now > match["expires"]:
                return None, EXPIRED
            if match.get("paused"):
                return None, PAUSED
            rpm = match.get("rpm_limit")
            if rpm:
                window = self._recent.setdefault(match["id"], deque())
                while window and now - window[0] >= RATE_WINDOW_S:
                    window.popleft()
                if len(window) >= rpm:
                    wait = max(1, math.ceil(RATE_WINDOW_S - (now - window[0])))
                    return None, _rate_limited(wait)
                window.append(now)
            match["last_used"] = int(now)
            usage = match.setdefault("usage", {})
            today = _day(now)
            usage[today] = int(usage.get(today, 0)) + 1
            for day in sorted(usage)[:-USAGE_DAYS]:
                del usage[day]
            self._dirty = True
            # Usage is worth keeping, not worth a disk write per request.
            if now - self._last_saved >= SAVE_INTERVAL_S:
                try:
                    self._save()
                except OSError as exc:
                    logger.error(f"Couldn't save app key usage: {exc}")
            return match["id"], None

    # helpers

    def _find(self, key_id: str) -> Optional[dict]:
        return next((k for k in self._keys if k["id"] == key_id), None)

    @staticmethod
    def _summary(record: dict, now: float) -> dict:
        expires = record.get("expires")
        return {
            "id": record["id"],
            "name": record["name"],
            "hint": record["hint"],
            "created": record["created"],
            "expires": expires,
            "expired": expires is not None and now > expires,
            "paused": bool(record.get("paused")),
            "last_used": record.get("last_used"),
            "rpm_limit": record.get("rpm_limit"),
            "requests_today": int(record.get("usage", {}).get(_day(now), 0)),
        }


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _valid_record(record: dict) -> bool:
    """Whether a stored record has every field in the shape admit() relies on."""
    expires = record.get("expires")
    last_used = record.get("last_used")
    rpm = record.get("rpm_limit")
    usage = record.get("usage", {})
    return (
        isinstance(record.get("id"), str)
        and KEY_ID_RE.match(record["id"]) is not None
        and isinstance(record.get("digest"), str)
        and re.fullmatch(r"[0-9a-f]{64}", record["digest"]) is not None
        and isinstance(record.get("name"), str)
        and isinstance(record.get("hint"), str)
        and _is_int(record.get("created"))
        and (expires is None or _is_int(expires))
        and (last_used is None or _is_int(last_used))
        and isinstance(record.get("paused", False), bool)
        and (rpm is None or (_is_int(rpm) and 1 <= rpm <= MAX_RPM_LIMIT))
        and isinstance(usage, dict)
        and all(isinstance(k, str) and _is_int(v) for k, v in usage.items())
    )


# ── request auth ────────────────────────────────────────────────────────────


def presented_key(headers) -> str:
    """The credential from `Authorization: Bearer <key>` or `x-api-key: <key>`."""
    auth = headers.get("Authorization", "") or ""
    if auth[:7].lower() == "bearer ":
        return auth[7:].strip()
    return (headers.get("x-api-key", "") or "").strip()


# Values shipped in .env.default; never accepted as a real upstream key.
PLACEHOLDER_UPSTREAM_KEYS = frozenset({"change-me-internal"})
_warned_placeholder = False


def effective_upstream_key(upstream_key: Optional[str]) -> str:
    """The upstream key, or "" when it's unset or still a known placeholder."""
    global _warned_placeholder
    key = (upstream_key or "").strip()
    if key in PLACEHOLDER_UPSTREAM_KEYS:
        if not _warned_placeholder:
            _warned_placeholder = True
            logger.warning(
                "LITELLM_UPSTREAM_KEY is a placeholder value; treating it as unset"
            )
        return ""
    return key


def auth_mode(upstream_key: Optional[str], store: AppKeyStore) -> str:
    """How the endpoint authorizes requests right now:

    open          no upstream key and no app keys: anyone may call it
    upstream_only no app keys; only the internal upstream key works, so
                  external clients need an app key
    keys          app keys exist; a valid one (or the upstream key) is required
    fail_closed   the store can't be read; only the upstream key works
    """
    if store.fail_closed:
        return "fail_closed"
    if store.has_keys():
        return "keys"
    return "upstream_only" if effective_upstream_key(upstream_key) else "open"


def authorize(
    presented: str, upstream_key: str, store: AppKeyStore
) -> Optional[Denied]:
    """None if the request may use the OpenAI-compatible endpoint, else why not."""
    upstream_key = effective_upstream_key(upstream_key)
    if upstream_key and presented and secrets_equal(presented, upstream_key):
        return None
    if store.has_keys():
        if not presented:
            return MISSING
        _key_id, denied = store.admit(presented)
        return denied
    if upstream_key:
        return MISSING if not presented else UNKNOWN
    # Nothing configured: open, as before app keys existed.
    return None


_store: Optional[AppKeyStore] = None
_store_lock = threading.Lock()


def get_store() -> AppKeyStore:
    global _store
    with _store_lock:
        if _store is None:
            _store = AppKeyStore(_default_store_path())
            atexit.register(_flush_at_exit, _store)
        return _store


def _flush_at_exit(store: AppKeyStore) -> None:
    try:
        store.flush()
    except Exception as exc:  # noqa: BLE001 - never fail interpreter shutdown
        logger.error(f"Couldn't save app key usage at shutdown: {exc}")
