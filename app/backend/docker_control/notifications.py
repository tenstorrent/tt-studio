# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Notifications: a short, persisted feed of things worth telling the user about.

Events are kept in a ring of the newest ``EVENTS_CAP`` entries, each with a
monotonic ``seq`` so a client can poll ``GET /docker-api/events/?since=N`` and
keep its own read marker. The ring is saved to the backend's persistent volume
after every new event, so it survives backend restarts.

Most events are emitted where TT-Studio already notices the change:

* a deployment failing to start (``notify_model_failed``, called from the
  deploy/sync failure paths),
* a model dying on its own (``notify_unexpected_stop``, called from the health
  monitor's ``_record_unexpected_death``),
* hot chips (``observe_chip_temperatures``, fed by the device-state service
  each time it reads fresh tt-smi telemetry, so it adds no tt-smi calls),
* board resets (``notify_reset``).

Only "a model became ready" has no such hook: readiness is otherwise probed by
whichever page happens to be open. A small background watcher covers it,
probing just the deployments that are still warming up.
"""

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional

from shared_config.logger_config import get_logger

logger = get_logger(__name__)

EVENTS_CAP = 200

# Chip temperature hysteresis: alert once at HOT_C, re-arm below REARM_C.
HOT_C = 90.0
REARM_C = 80.0

KINDS = frozenset(
    {
        "model_ready",
        "model_failed",
        "model_stopped_unexpectedly",
        "chips_hot",
        "board_reset_done",
        "board_reset_failed",
    }
)

# Where the UI sends the user for each kind of event.
DEPLOYMENTS_LINK = "/models-deployed"
HISTORY_LINK = "/deployment-history"

_DEDUPE_SECONDS = 60 * 60
_TITLE_MAX = 120
_BODY_MAX = 240
# In-app paths only: a leading single slash, then a conservative character set.
_LINK_RE = re.compile(r"/(?!/)[A-Za-z0-9/_\-.?=&%]{0,200}")

_STORE_PATH = (
    Path(
        os.getenv("INTERNAL_PERSISTENT_STORAGE_VOLUME", "/tt_studio_persistent_volume")
    )
    / "backend_volume"
    / "notifications.json"
)


def _clip(text: Optional[str], limit: int) -> str:
    """The first non-blank line of ``text``, cut to ``limit`` characters."""
    line = next((ln.strip() for ln in (text or "").splitlines() if ln.strip()), "")
    return line if len(line) <= limit else line[: limit - 1] + "…"


def display_model(name: Optional[str]) -> str:
    """A model id as a short name: ``meta-llama/Llama-3.1-8B`` -> ``Llama-3.1-8B``."""
    parts = [p for p in (name or "").strip().split("/") if p]
    return parts[-1] if parts else "A model"


class EventLog:
    """The ring of recent events, persisted as JSON.

    TT-Studio's backend runs a single uvicorn worker, so an in-process lock is
    enough; the file is written atomically so a crash never leaves it torn.
    """

    def __init__(self, path: Optional[Path] = None, cap: int = EVENTS_CAP):
        self._path = path
        self._cap = cap
        self._lock = threading.Lock()
        self._loaded = False
        self._events: List[dict] = []
        self._seq = 0
        # Identifies this feed: a new one (lost or wiped file) restarts seq at 1,
        # so clients reset their read markers when it changes.
        self._feed_id = ""

    @property
    def path(self) -> Path:
        return self._path or _STORE_PATH

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            with open(self.path, "r") as f:
                data = json.load(f)
            events = [
                e
                for e in data.get("events", [])
                if isinstance(e, dict) and isinstance(e.get("seq"), int)
            ]
            self._events = sorted(events, key=lambda e: e["seq"])[-self._cap :]
            stored = data.get("seq") if isinstance(data.get("seq"), int) else 0
            self._seq = max([stored] + [e["seq"] for e in self._events])
            feed_id = data.get("feed_id")
            if isinstance(feed_id, str) and re.fullmatch(r"[0-9a-f]{32}", feed_id):
                self._feed_id = feed_id
        except FileNotFoundError:
            pass
        except Exception as e:
            logger.warning(f"Could not read notifications, starting fresh: {e}")
        if not self._feed_id:
            self._feed_id = uuid.uuid4().hex

    def _save(self) -> None:
        path = self.path
        tmp = path.with_name(f"notifications.{os.getpid()}.tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(tmp, "w") as f:
                json.dump(
                    {
                        "feed_id": self._feed_id,
                        "seq": self._seq,
                        "events": self._events,
                    },
                    f,
                )
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except Exception as e:
            logger.warning(f"Could not save notifications: {e}")
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass

    def emit(
        self,
        kind: str,
        title: str,
        body: str = "",
        link: Optional[str] = None,
        key: Optional[str] = None,
    ) -> Optional[dict]:
        """Record an event; returns it, or None when it was dropped.

        ``key`` makes the event idempotent: a second event with the same key within
        ``_DEDUPE_SECONDS`` is dropped (e.g. two code paths noticing the same failed
        deploy). The window keeps a reused deployment id from silencing a new event.
        """
        if kind not in KINDS:
            logger.warning(f"Dropping notification of unknown kind {kind!r}")
            return None
        if link is not None and not _LINK_RE.fullmatch(link):
            link = None
        with self._lock:
            self._load()
            now = int(time.time())
            if key and any(
                e.get("key") == key and now - e.get("at", 0) < _DEDUPE_SECONDS
                for e in self._events
            ):
                return None
            self._seq += 1
            event = {
                "seq": self._seq,
                "at": now,
                "kind": kind,
                "title": _clip(title, _TITLE_MAX),
                "body": _clip(body, _BODY_MAX),
                "link": link,
            }
            if key:
                event["key"] = key
            self._events.append(event)
            del self._events[: -self._cap]
            self._save()
        logger.info(f"Notification #{event['seq']} {kind}: {event['title']}")
        return event

    def since(self, seq: int) -> List[dict]:
        """Events newer than ``seq``, oldest first, without internal fields."""
        with self._lock:
            self._load()
            return [
                {k: v for k, v in e.items() if k != "key"}
                for e in self._events
                if e["seq"] > seq
            ]

    def latest(self) -> int:
        with self._lock:
            self._load()
            return self._seq

    def feed_id(self) -> str:
        with self._lock:
            self._load()
            return self._feed_id


event_log = EventLog()


def _emit(*args, **kwargs) -> None:
    """Emit without ever raising into the caller's code path."""
    try:
        event_log.emit(*args, **kwargs)
    except Exception as e:
        logger.warning(f"Could not record notification: {e}")


# ---------------------------------------------------------------------------
# Hooks called where TT-Studio already detects a change
# ---------------------------------------------------------------------------


def notify_model_failed(deployment, detail: Optional[str] = None) -> None:
    """A deployment that was starting will not come up."""
    if getattr(deployment, "stopped_by_user", False):
        return
    name = display_model(getattr(deployment, "model_name", None))
    body = (
        detail
        or getattr(deployment, "failure_message", None)
        or "See Deployment History for details."
    )
    _emit(
        "model_failed",
        f"{name} couldn't start",
        body,
        link=HISTORY_LINK,
        key=f"failed:{getattr(deployment, 'id', None)}",
    )


def notify_unexpected_stop(deployment) -> None:
    """A running model's container died without the user stopping it.

    One that never became ready (still warming up, as far as the readiness watcher
    knows) didn't stop: it failed to start, and is reported that way.
    """
    if _tracker.is_warming(getattr(deployment, "id", None)):
        notify_model_failed(deployment)
        return
    name = display_model(getattr(deployment, "model_name", None))
    body = (
        getattr(deployment, "failure_message", None)
        or "Its container stopped unexpectedly."
    )
    _emit(
        "model_stopped_unexpectedly",
        f"{name} stopped unexpectedly",
        body,
        link=HISTORY_LINK,
        key=f"died:{getattr(deployment, 'id', None)}:{getattr(deployment, 'container_id', '')}",
    )


def notify_reset(
    ok: bool, device_ids: Iterable[int] = (), detail: Optional[str] = None
) -> None:
    """A board or chip reset finished."""
    ids = [str(d) for d in device_ids]
    what = f"Chip{'s' if len(ids) > 1 else ''} {', '.join(ids)}" if ids else "The board"
    if ok:
        _emit(
            "board_reset_done",
            f"{what} reset",
            "The hardware is ready for new deployments.",
            link=DEPLOYMENTS_LINK,
        )
    else:
        _emit(
            "board_reset_failed",
            f"{what} couldn't be reset",
            detail
            or "Manual intervention may be required; try the reset again or power-cycle the host.",
            link=DEPLOYMENTS_LINK,
        )


class ChipHeat:
    """Per-chip hysteresis: one alert when a chip reaches ``hot``, none again until
    it has cooled below ``rearm``."""

    def __init__(self, hot: float = HOT_C, rearm: float = REARM_C):
        self._hot = hot
        self._rearm = rearm
        self._armed: Dict[int, bool] = {}
        self._lock = threading.Lock()

    def observe(self, temps: Dict[int, float]) -> List[tuple]:
        """Feed one reading per chip; returns ``[(chip, temp)]`` newly too hot."""
        alerts = []
        with self._lock:
            for chip, temp in temps.items():
                armed = self._armed.get(chip, True)
                if armed and temp >= self._hot:
                    self._armed[chip] = False
                    alerts.append((chip, temp))
                elif not armed and temp < self._rearm:
                    self._armed[chip] = True
        return alerts


chip_heat = ChipHeat()


def observe_chip_temperatures(devices: Iterable[dict]) -> None:
    """Fed with each fresh tt-smi reading; emits ``chips_hot`` per chip once."""
    try:
        temps = {}
        for d in devices or ():
            temp = d.get("temperature")
            if (
                isinstance(d.get("index"), int)
                and isinstance(temp, (int, float))
                and temp > 0
            ):
                temps[d["index"]] = float(temp)
        for chip, temp in chip_heat.observe(temps):
            _emit(
                "chips_hot",
                f"Chip {chip} is hot: {temp:.0f} °C",
                "Check the host's airflow and cooling.",
                link=DEPLOYMENTS_LINK,
            )
    except Exception as e:
        logger.warning(f"Could not check chip temperatures: {e}")


# ---------------------------------------------------------------------------
# Readiness watcher
# ---------------------------------------------------------------------------

WATCH_INTERVAL_SECONDS = 15
# Probes per tick, so a pile of warming models can't stall the loop.
_MAX_PROBES_PER_TICK = 8
# A model still not ready after this long is left to the deploy UI.
_GIVE_UP_SECONDS = 6 * 60 * 60
# A running model that never reported "starting" (not in the deploy cache, or its
# probe errors) is stopped being probed after this long, silently.
_UNDECIDED_SECONDS = 5 * 60
# A model first seen already healthy is announced only if it was deployed this
# recently (a fast model can go starting -> ready between two ticks); older ones
# were ready before the watcher started and are not news.
_FRESH_SECONDS = 5 * 60


class ReadinessTracker:
    """Announces a deployment once, the first time it turns healthy after being
    seen warming up. Pure bookkeeping: the caller supplies records and a probe.

    Warming means this process saw the record ``starting`` or its probe answer
    "starting". A model first seen running whose probe fails or times out is not
    warming: after a backend restart that is a long-running model having a slow
    moment, and its later recovery is not news.
    """

    def __init__(self):
        self._first_seen: Dict[int, float] = {}  # unsettled deployment id -> first seen
        self._warming: set = set()  # ids seen starting, never yet healthy
        self._settled: set = set()  # ids announced, or not news
        self._lock = threading.Lock()

    def is_warming(self, dep_id) -> bool:
        """Whether this deployment was seen warming up and never became ready.

        Read from the health monitor's thread without the lock: a set membership
        check is atomic, and taking the lock could wait out a tick's probes.
        """
        return dep_id in self._warming

    def tick(
        self, deployments: Iterable, probe: Callable, now: Optional[float] = None
    ) -> List:
        """Returns the deployments that just became ready.

        ``probe(dep)`` returns True (healthy), None (still starting), False
        (unhealthy or unreachable), "skip" (can't tell, e.g. not in the deploy
        cache) or "ignore" (health can't be probed for this model at all).
        """
        now = time.time() if now is None else now
        ready = []
        live_ids = set()
        probes = 0
        with self._lock:
            for dep in deployments:
                dep_id = getattr(dep, "id", None)
                status = getattr(dep, "status", None)
                if dep_id is None or status not in ("starting", "running"):
                    continue
                live_ids.add(dep_id)
                if dep_id in self._settled:
                    continue
                self._first_seen.setdefault(dep_id, now)
                if status == "starting":
                    self._warming.add(dep_id)
                    continue
                age = now - self._first_seen[dep_id]
                if age > _GIVE_UP_SECONDS or (
                    dep_id not in self._warming and age > _UNDECIDED_SECONDS
                ):
                    self._settled.add(dep_id)
                    continue
                if probes >= _MAX_PROBES_PER_TICK:
                    continue
                probes += 1
                result = probe(dep)
                if result is True:
                    deployed_at = getattr(dep, "deployed_at", None)
                    fresh = (
                        deployed_at is not None
                        and now - deployed_at.timestamp() < _FRESH_SECONDS
                    )
                    if dep_id in self._warming or fresh:
                        ready.append(dep)
                    self._settled.add(dep_id)
                elif result == "ignore":
                    self._settled.add(dep_id)
                elif result is None:
                    self._warming.add(dep_id)
            # Forget settled or vanished deployments so the bookkeeping stays bounded.
            self._settled &= live_ids
            self._warming = {
                k for k in self._warming if k in live_ids and k not in self._settled
            }
            self._first_seen = {
                k: v
                for k, v in self._first_seen.items()
                if k in live_ids and k not in self._settled
            }
        return ready


def _cache_entry(cache: dict, container_id: str) -> Optional[dict]:
    cid = container_id or ""
    entry = cache.get(cid) or cache.get(cid[:12])
    if not entry and cid:
        entry = next(
            (
                v
                for k, v in cache.items()
                if k.startswith(cid[:12]) or cid.startswith(k)
            ),
            None,
        )
    return entry


def _make_probe(cache: dict) -> Callable:
    """A probe reading health the way the models page does, against one snapshot
    of the deploy cache. Quiet: it logs at debug level."""
    from model_control.model_utils import health_check, token_for
    from shared_config.model_type_config import ModelTypes

    def probe(dep):
        entry = _cache_entry(cache, getattr(dep, "container_id", ""))
        if not entry or not entry.get("health_url"):
            return "skip"
        if getattr(entry.get("model_impl"), "model_type", None) == ModelTypes.UNKNOWN:
            return "ignore"
        passed, _ = health_check(
            "http://" + entry["health_url"],
            json_data=None,
            timeout=3,
            auth_token=token_for(entry.get("jwt_secret")),
            quiet=True,
        )
        return passed

    return probe


_tracker = ReadinessTracker()


def watch_tick() -> None:
    from docker_control.models import ModelDeployment
    from model_control.model_utils import read_deploy_cache

    deployments = list(
        ModelDeployment.objects.filter(status__in=["starting", "running"])
    )
    # Read the deploy cache as the UI and deploy paths last left it: refreshing
    # it here would list containers and reconcile the store on our own schedule.
    cache = read_deploy_cache() if deployments else {}
    for dep in _tracker.tick(deployments, _make_probe(cache)):
        _emit(
            "model_ready",
            f"{display_model(dep.model_name)} is ready",
            "Deployed and serving requests.",
            link=DEPLOYMENTS_LINK,
            key=f"ready:{dep.id}:{dep.container_id}",
        )


_watcher_thread: Optional[threading.Thread] = None
_watcher_lock = threading.Lock()


def _watch_forever() -> None:
    last_error = None
    while True:
        try:
            watch_tick()
            last_error = None
        except Exception as e:
            # Log each distinct failure once instead of every tick.
            if str(e) != last_error:
                logger.warning(f"Notification watcher tick failed: {e}")
                last_error = str(e)
        time.sleep(WATCH_INTERVAL_SECONDS)


def start_notification_watcher() -> None:
    """Start the readiness watcher once per process.

    Called from the ASGI entrypoint only, so management commands (migrate) and
    the test runner never start it.
    """
    global _watcher_thread
    with _watcher_lock:
        if _watcher_thread is not None and _watcher_thread.is_alive():
            return
        _watcher_thread = threading.Thread(
            target=_watch_forever, name="notification-watcher", daemon=True
        )
        _watcher_thread.start()
    logger.info("Notification watcher started")
