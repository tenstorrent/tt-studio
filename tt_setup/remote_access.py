# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""``python run.py remote-access …``: reach this box from the TT-Studio desktop app over WireGuard.

The remote-access service (``tt_studio_remote``) always runs with TT-Studio; remote access itself is off until it is
turned on. These commands are one more client of the backend's remote-access API, exactly like Settings → Pair a
device in the web UI, so TT-Studio has to be running. See dev-docs/remote-access.md.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request

from tt_setup.console import console
from tt_setup.constants import LAUNCH_CMD, TT_STUDIO_ROOT



def _env(name: str, default: str = "") -> str:
    from tt_setup.env_config import get_env_var

    return get_env_var(name, default) or default


class ApiError(Exception):
    """The backend answered with an error (its message is user-facing)."""


def _api_url(path: str) -> str:
    from tt_setup.services._ports import get_backend_port

    return f"http://127.0.0.1:{get_backend_port()}/remote-access/{path}"


def _api(method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        _api_url(path),
        data=data,
        method=method,
        headers={"Content-Type": "application/json"} if data is not None else {},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            message = json.loads(e.read() or b"{}").get("error")
        except ValueError:
            message = None
        raise ApiError(message or f"HTTP {e.code}") from e


def _call(method: str, path: str, body: dict | None = None) -> dict | None:
    """_api, printing a calm error instead of a traceback. None on failure."""
    try:
        return _api(method, path, body)
    except ApiError as e:
        console.print(f"[error]⛔ {e}[/error]")
    except (urllib.error.URLError, OSError, ValueError):
        console.print(
            f"[error]⛔ TT-Studio isn't answering. Start it first: [bold]{LAUNCH_CMD}[/bold][/error]"
        )
    return None


def _describe(st: dict) -> None:
    state = "[success]on[/success]" if st.get("running") else "off"
    console.print(f"[bold]{st.get('box_name')}[/bold] (id {st.get('box_id')}): remote access {state}")
    if st.get("error"):
        console.print(f"  [warning]{st['error']}[/warning]")
    if st.get("running"):
        console.print(f"  WireGuard: UDP {st.get('wg_port')}; endpoints {', '.join(st.get('endpoints') or [])}")
        if not st.get("public_endpoint"):
            console.print(
                "  This network only. For use away from home, set a public address "
                f"({LAUNCH_CMD} remote-access enable --endpoint <ddns-name-or-ip>) "
                f"and forward UDP {st.get('wg_port')} on the router to {st.get('lan_address') or 'this box'}."
            )
    console.print(f"  {st.get('devices', 0)} paired device(s), {st.get('online', 0)} online")


def enable(endpoint: str | None, box_name: str | None = None) -> int:
    """The WireGuard port is TT_REMOTE_WG_PORT in .env (default 27343); changing it needs a restart of TT-Studio."""
    change: dict = {}
    if endpoint is not None:
        change["public_endpoint"] = endpoint
    if box_name is not None:
        change["box_name"] = box_name
    st = _call("POST", "enable/", change)
    if st is None:
        return 1
    console.print("[success]✅ Remote access is on.[/success]")
    _describe(st)
    console.print(
        "Pair a device in TT-Studio → Settings → Pair a device, "
        f"or here with: [bold]{LAUNCH_CMD} remote-access pair[/bold]"
    )
    return 0


def disable() -> int:
    if _call("POST", "disable/") is None:
        return 1
    console.print(
        "[success]✅ Remote access is off.[/success] Paired devices are kept and work again when it's back on."
    )
    return 0


def status() -> int:
    st = _call("GET", "status/")
    if st is None:
        return 1
    if not st.get("available", True):
        console.print(f"[error]⛔ {st.get('error')}[/error]")
        return 1
    _describe(st)
    devices = (_call("GET", "devices/") or {}).get("devices", [])
    for d in devices:
        online = "[success]online[/success]" if d["online"] else "offline"
        console.print(f"  • {d['name']} ({d['os']}, {d['address']}) {online}, id {d['id']}")
    return 0


def pair() -> int:
    """Create a pairing and print the short code and the link (headless boxes, testing)."""
    created = _call("POST", "pairings/")
    if created is None:
        return 1
    p = created["pairing"]
    console.print("[bold]Pair a device[/bold] (valid 10 minutes, single use)")
    console.print(f"  On this network, in the desktop app: code [bold]{p['code']}[/bold]")
    console.print("  From anywhere, paste this link in the desktop app (treat it like a password):")
    console.print(created["link"], soft_wrap=True, markup=False, highlight=False)
    console.print("Waiting for a device… (Ctrl-C to stop waiting; the code stays valid)")
    try:
        while True:
            time.sleep(2)
            got = _call("GET", f"pairings/{p['id']}/")
            if got is None:
                return 1
            cur = got["pairing"]
            if cur["state"] == "claimed" and cur.get("claim"):
                c = cur["claim"]
                console.print(
                    f"\n[bold]{c['device_name']}[/bold] ({c['os']}) wants to pair. "
                    f"Confirmation number: [bold]{c['confirmation']}[/bold]"
                )
                answer = input("Does the device show the same number? Approve? [y/N] ").strip().lower()
                action = "approve" if answer in ("y", "yes") else "reject"
                if _call("POST", f"pairings/{p['id']}/{action}/") is None:
                    return 1
                console.print("Approved." if action == "approve" else "Rejected.")
                if action == "reject":
                    return 1
                continue
            if cur["state"] == "completed":
                d = cur.get("device") or {}
                console.print(f"[success]✅ Paired {d.get('name', 'a device')} ({d.get('address', '')}).[/success]")
                return 0
            if cur["state"] in ("expired", "cancelled", "rejected"):
                console.print(f"The pairing {cur['state']}.")
                return 1
    except KeyboardInterrupt:
        console.print("\nStopped waiting.")
        return 0


def revoke(device_id: str) -> int:
    if _call("DELETE", f"devices/{device_id}/") is None:
        return 1
    console.print(f"[success]✅ Revoked {device_id}.[/success] Its tunnel is cut at once.")
    return 0


# --- desktop app downloads ------------------------------------------------------------------------------------------

# Tauri's bundle names → (os, kind). Updater artifacts (.sig, *.app.tar.gz, *.nsis.zip) are not offered.
_INSTALLERS = (
    (".dmg", "mac", "Disk image"),
    ("-setup.exe", "windows", "Installer"),
    (".msi", "windows", "MSI installer"),
    (".AppImage", "linux", "AppImage"),
    (".deb", "linux", "Debian/Ubuntu package"),
    (".rpm", "linux", "Fedora/RHEL package"),
)


def _arch(name: str) -> str:
    lowered = name.lower()
    if any(a in lowered for a in ("aarch64", "arm64")):
        return "arm64"
    if "universal" in lowered:
        return "universal"
    return "x64"


def publish_app(source: str) -> int:
    """Copy desktop-app installers from SOURCE (a folder) to where Settings → Get the app serves them."""
    import hashlib
    import shutil
    from datetime import UTC, datetime

    src = os.path.abspath(source)
    if not os.path.isdir(src):
        console.print(f"[error]⛔ {source} is not a folder.[/error]")
        return 1
    base = _env(
        "HOST_PERSISTENT_STORAGE_VOLUME",
        os.path.join(TT_STUDIO_ROOT, "tt_studio_persistent_volume"),
    )
    dest = os.path.join(base, "desktop_downloads")
    os.makedirs(dest, exist_ok=True)
    files, version = [], None
    for root, dirs, names in os.walk(src):
        dirs[:] = [d for d in dirs if os.path.abspath(os.path.join(root, d)) != os.path.abspath(dest)]
        for name in sorted(names):
            match = next(
                (
                    (suffix, os_name, kind)
                    for suffix, os_name, kind in _INSTALLERS
                    if name.endswith(suffix)
                ),
                None,
            )
            if match is None:
                continue
            path = os.path.join(root, name)
            digest = hashlib.sha256()
            with open(path, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    digest.update(chunk)
            shutil.copyfile(path, os.path.join(dest, name))
            arch = _arch(name)
            # The Electron build is a side-by-side comparison of the Tauri app, so it is never the primary download.
            preview = "electron" in name.lower()
            os_label = {'mac': 'macOS', 'windows': 'Windows', 'linux': 'Linux'}[match[1]]
            files.append(
                {
                    "name": name,
                    "os": match[1],
                    "arch": arch,
                    "kind": match[2],
                    "label": f"{'Electron preview · ' if preview else ''}{os_label} · {match[2]} ({arch})",
                    "preview": preview,
                    "sha256": digest.hexdigest(),
                }
            )
            for part in name.replace("-", "_").split("_"):
                if part[:1].isdigit() and part.count(".") >= 1:
                    version = version or part.split("-")[0]
                    break
    if not files:
        console.print(
            f"[error]⛔ No installers (.dmg, -setup.exe, .msi, .AppImage, .deb, .rpm) under {source}.[/error]"
        )
        return 1
    manifest = {
        "version": version,
        "built_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "files": files,
    }
    with open(os.path.join(dest, "manifest.json"), "w") as fh:
        json.dump(manifest, fh, indent=2)
    console.print(
        f"[success]✅ Published {len(files)} installer(s) for Settings → Pair a device → Get the app:[/success]"
    )
    for f in files:
        console.print(f"  • {f['label']}: {f['name']}")
    return 0
