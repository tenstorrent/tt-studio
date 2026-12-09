# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Remote access, server side: the API every client uses (the web UI's Settings → Pair a device, ``run.py
remote-access``, and the desktop apps' LAN pairing).

The remote-access service (tt_studio_remote) does the work: WireGuard, pairing, devices. It always runs with TT-Studio
and serves its management API on a Unix socket in its folder on the persistent volume, which only it and this
backend mount; these views forward to it.

Rules added here:

* A request that came through the tunnel (the service stamps ``X-TT-Remote: 1`` on everything it relays) may read the
  status and the device list, but can't turn remote access on or off, change settings, create or decide pairings,
  revoke devices, or pair (a paired device has no business minting new pairings).
* LAN pairing (``v1/...``) passes the caller's address so the service can refuse anyone outside the local network.

There is no login yet; anyone who can open TT-Studio on the LAN can turn remote access on and pair a device. Codes are
single use, expire after 10 minutes, and a LAN claim needs the owner to approve a confirmation number.
"""

import http.client
import json
import os
import socket
from pathlib import Path

from django.http import FileResponse, Http404, HttpRequest, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

TIMEOUT = 10


class ServiceDown(Exception):
    """The remote-access service isn't answering on its socket."""


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float):
        super().__init__("tt-studio-remote", timeout=timeout)
        self._path = path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._path)
        self.sock = sock


def _socket_path() -> str:
    """The service keeps its socket in its state folder on the persistent volume, which this backend mounts too."""
    default = os.path.join(
        os.environ.get("INTERNAL_PERSISTENT_STORAGE_VOLUME", "/tt_studio_persistent_volume"), "remote_access", "admin.sock"
    )
    return os.environ.get("TT_REMOTE_SOCKET", default)


def service(method: str, path: str, body=None, headers=None) -> tuple[int, dict]:
    """One request to the remote-access service. Raises ServiceDown if it isn't there."""
    conn = _UnixHTTPConnection(_socket_path(), TIMEOUT)
    payload = json.dumps(body).encode() if body is not None else None
    hdrs = {"Content-Type": "application/json"} if payload is not None else {}
    hdrs.update(headers or {})
    try:
        conn.request(method, path, body=payload, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read()
    except OSError as e:
        raise ServiceDown(str(e)) from e
    finally:
        conn.close()
    try:
        data = json.loads(raw or b"{}")
    except ValueError:
        data = {"error": raw[:200].decode(errors="replace")}
    return resp.status, data


def _remote(request: HttpRequest) -> bool:
    return request.headers.get("X-TT-Remote") == "1"


def _forbid_remote():
    return JsonResponse(
        {"error": "Remote access and pairing are managed on the box's own network, not through the tunnel."},
        status=403,
    )


def _down():
    return JsonResponse(
        {"error": "The remote-access service isn't running. Restart TT-Studio (python run.py) to start it."},
        status=503,
    )


def _body(request: HttpRequest):
    """The JSON body, None if there is none (or it isn't JSON-typed), False if it's malformed."""
    if not request.body or request.content_type != "application/json":
        return None
    try:
        return json.loads(request.body)
    except ValueError:
        return False


def _forward(request: HttpRequest, method: str, path: str, body=None, *, remote_ok: bool = False, headers=None):
    if not remote_ok and _remote(request):
        return _forbid_remote()
    try:
        status, data = service(method, path, body, headers)
    except ServiceDown:
        return _down()
    return JsonResponse(data, status=status, safe=False)


def _forward_json(request: HttpRequest, method: str, path: str):
    body = _body(request)
    if body is False or (body is not None and not isinstance(body, dict)):
        return JsonResponse({"error": "Body must be a JSON object."}, status=400)
    return _forward(request, method, path, body)


# --- remote access on/off and settings ------------------------------------------------------------------------------


@require_http_methods(["GET"])
def status(request: HttpRequest) -> JsonResponse:
    try:
        code, data = service("GET", "/admin/status")
    except ServiceDown:
        return JsonResponse({"available": False, "enabled": False, "error": _down_message()}, status=200)
    data["available"] = True
    data["remote_request"] = _remote(request)
    return JsonResponse(data, status=code)


def _down_message() -> str:
    return json.loads(_down().content)["error"]


@csrf_exempt
@require_http_methods(["POST"])
def enable(request: HttpRequest) -> JsonResponse:
    return _forward_json(request, "POST", "/admin/enable")


@csrf_exempt
@require_http_methods(["POST"])
def disable(request: HttpRequest) -> JsonResponse:
    return _forward(request, "POST", "/admin/disable")


@csrf_exempt
@require_http_methods(["PATCH"])
def settings(request: HttpRequest) -> JsonResponse:
    return _forward_json(request, "PATCH", "/admin/settings")


# --- pairing codes and devices (the owner) --------------------------------------------------------------------------


@csrf_exempt
@require_http_methods(["GET", "POST"])
def pairings(request: HttpRequest) -> JsonResponse:
    return _forward(request, request.method, "/admin/pairings")


@csrf_exempt
@require_http_methods(["GET", "DELETE"])
def pairing(request: HttpRequest, pairing_id: str) -> JsonResponse:
    return _forward(request, request.method, f"/admin/pairings/{pairing_id}")


@csrf_exempt
@require_http_methods(["POST"])
def decide(request: HttpRequest, pairing_id: str, action: str) -> JsonResponse:
    if action not in ("approve", "reject"):
        return JsonResponse({"error": "unknown action"}, status=404)
    return _forward(request, "POST", f"/admin/pairings/{pairing_id}/{action}")


@require_http_methods(["GET"])
def devices(request: HttpRequest) -> JsonResponse:
    return _forward(request, "GET", "/admin/devices", remote_ok=True)


@csrf_exempt
@require_http_methods(["PATCH", "DELETE"])
def device(request: HttpRequest, device_id: str) -> JsonResponse:
    if request.method == "DELETE":
        return _forward(request, "DELETE", f"/admin/devices/{device_id}")
    body = _body(request)
    if not isinstance(body, dict):
        return JsonResponse({"error": "Body must be a JSON object."}, status=400)
    return _forward(request, "PATCH", f"/admin/devices/{device_id}", {"name": body.get("name", "")})


# --- LAN pairing (a desktop app on the box's network) ---------------------------------------------------------------


def client_ip(request: HttpRequest) -> str:
    """The caller's address: nginx (and the Vite dev proxy) set X-Real-IP from the connection, replacing anything the
    client sent; without a proxy in front, the connection's own address."""
    return (request.headers.get("X-Real-IP") or request.META.get("REMOTE_ADDR") or "").strip()


def _lan(request: HttpRequest, method: str, path: str, body=None):
    return _forward(request, method, path, body, headers={"X-TT-Client-IP": client_ip(request)})


@require_http_methods(["GET"])
def lan_box(request: HttpRequest) -> JsonResponse:
    return _lan(request, "GET", "/v1/box")


@csrf_exempt
@require_http_methods(["POST"])
def lan_claim(request: HttpRequest) -> JsonResponse:
    body = _body(request)
    if not isinstance(body, dict):
        return JsonResponse({"error": "Body must be a JSON object."}, status=400)
    return _lan(request, "POST", "/v1/pair/lan-claim", body)


@require_http_methods(["GET"])
def lan_claim_status(request: HttpRequest, claim_id: str) -> JsonResponse:
    return _lan(request, "GET", f"/v1/pair/lan-claim/{claim_id}")


# --- desktop app downloads (Settings → Pair a device → Get the app) ------------------------------------------------
# Installers are put on the box with `python run.py remote-access publish-app <dir>` (from a local build or a CI/
# release download). They are served to any computer that can open TT-Studio, so a device can be set up without
# internet access to GitHub.

RELEASES_URL = "https://github.com/tenstorrent/tt-studio/releases"


def downloads_dir() -> Path:
    base = os.environ.get(
        "INTERNAL_PERSISTENT_STORAGE_VOLUME", "/tt_studio_persistent_volume"
    )
    return Path(os.environ.get("TT_DESKTOP_DOWNLOADS_DIR", f"{base}/desktop_downloads"))


def _manifest() -> dict:
    try:
        data = json.loads((downloads_dir() / "manifest.json").read_text())
    except (OSError, ValueError):
        return {"version": None, "files": []}
    files = []
    for f in data.get("files", []):
        name = str(f.get("name", ""))
        path = downloads_dir() / name
        if "/" in name or name.startswith(".") or not path.is_file():
            continue
        files.append(
            {
                "name": name,
                "os": f.get("os"),
                "arch": f.get("arch"),
                "kind": f.get("kind"),
                "label": f.get("label") or name,
                "preview": bool(f.get("preview")),
                "size": path.stat().st_size,
                "sha256": f.get("sha256"),
                "url": f"/remote-access-api/downloads/{name}",
            }
        )
    return {
        "version": data.get("version"),
        "built_at": data.get("built_at"),
        "files": files,
    }


@require_http_methods(["GET"])
def downloads(request: HttpRequest) -> JsonResponse:
    manifest = _manifest()
    manifest["releases_url"] = RELEASES_URL
    return JsonResponse(manifest)


@require_http_methods(["GET"])
def download(request: HttpRequest, name: str):
    listed = {f["name"] for f in _manifest()["files"]}
    if name not in listed:
        raise Http404("No such download")
    path = (downloads_dir() / name).resolve()
    if not path.is_relative_to(downloads_dir().resolve()):
        raise Http404("No such download")
    return FileResponse(path.open("rb"), as_attachment=True, filename=name)
