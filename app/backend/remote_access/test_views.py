# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

"""Tests for the remote-access API views (the service on the other end of the socket is faked)."""

import json
import os
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import django
import pytest

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "api.settings")
django.setup()

from django.test import RequestFactory  # noqa: E402

from remote_access import views  # noqa: E402

rf = RequestFactory()


class FakeService:
    """Records what the views send and answers like tt-studio-remote."""

    def __init__(self):
        self.calls = []
        self.answer = (200, {"ok": True})

    def __call__(self, method, path, body=None, headers=None):
        self.calls.append((method, path, body, headers or {}))
        return self.answer


@pytest.fixture
def svc(monkeypatch):
    fake = FakeService()
    monkeypatch.setattr(views, "service", fake)
    return fake


def body(resp):
    return json.loads(resp.content)


def test_status_reports_a_missing_service(monkeypatch, tmp_path):
    monkeypatch.setenv("TT_REMOTE_SOCKET", str(tmp_path / "nothing.sock"))
    resp = views.status(rf.get("/"))
    assert resp.status_code == 200
    assert body(resp)["available"] is False and body(resp)["enabled"] is False


def test_status_forwards_and_marks_tunnelled_requests(svc):
    svc.answer = (200, {"enabled": True, "running": True})
    out = body(views.status(rf.get("/", HTTP_X_TT_REMOTE="1")))
    assert out == {"enabled": True, "running": True, "available": True, "remote_request": True}


def test_enable_passes_the_settings(svc):
    req = rf.post("/", data=json.dumps({"public_endpoint": "box.example.com"}), content_type="application/json")
    assert views.enable(req).status_code == 200
    assert svc.calls == [("POST", "/admin/enable", {"public_endpoint": "box.example.com"}, {})]


def test_enable_without_a_body(svc):
    assert views.enable(rf.post("/")).status_code == 200
    assert svc.calls[0][:3] == ("POST", "/admin/enable", None)


def test_bad_bodies_are_400(svc):
    for raw in ("not json", "[1, 2]"):
        req = rf.post("/", data=raw, content_type="application/json")
        assert views.enable(req).status_code == 400
    assert svc.calls == []


@pytest.mark.parametrize(
    "call",
    [
        lambda: views.enable(rf.post("/", HTTP_X_TT_REMOTE="1")),
        lambda: views.disable(rf.post("/", HTTP_X_TT_REMOTE="1")),
        lambda: views.settings(rf.patch("/", data="{}", content_type="application/json", HTTP_X_TT_REMOTE="1")),
        lambda: views.pairings(rf.post("/", HTTP_X_TT_REMOTE="1")),
        lambda: views.pairings(rf.get("/", HTTP_X_TT_REMOTE="1")),
        lambda: views.pairing(rf.get("/", HTTP_X_TT_REMOTE="1"), "abc"),
        lambda: views.decide(rf.post("/", HTTP_X_TT_REMOTE="1"), "abc", "approve"),
        lambda: views.device(rf.delete("/", HTTP_X_TT_REMOTE="1"), "abc"),
        lambda: views.lan_claim(rf.post("/", data="{}", content_type="application/json", HTTP_X_TT_REMOTE="1")),
    ],
)
def test_tunnelled_requests_cannot_manage_or_pair(svc, call):
    assert call().status_code == 403
    assert svc.calls == []


def test_tunnelled_requests_can_list_devices(svc):
    assert views.devices(rf.get("/", HTTP_X_TT_REMOTE="1")).status_code == 200


def test_lan_pairing_passes_the_caller_address(svc):
    req = rf.post("/", data=json.dumps({"code": "ABCD-EFGH"}), content_type="application/json",
                  HTTP_X_REAL_IP="192.168.50.20", REMOTE_ADDR="172.18.0.9")
    views.lan_claim(req)
    views.lan_claim_status(rf.get("/", REMOTE_ADDR="10.0.0.5"), "c1")
    assert svc.calls[0] == ("POST", "/v1/pair/lan-claim", {"code": "ABCD-EFGH"}, {"X-TT-Client-IP": "192.168.50.20"})
    assert svc.calls[1] == ("GET", "/v1/pair/lan-claim/c1", None, {"X-TT-Client-IP": "10.0.0.5"})


def test_service_errors_pass_through(svc):
    svc.answer = (409, {"error": "remote access is off"})
    resp = views.pairings(rf.post("/"))
    assert resp.status_code == 409 and body(resp)["error"] == "remote access is off"


def test_unknown_decision_is_404(svc):
    assert views.decide(rf.post("/"), "abc", "maybe").status_code == 404
    assert svc.calls == []


def test_a_missing_service_is_503(monkeypatch, tmp_path):
    monkeypatch.setenv("TT_REMOTE_SOCKET", str(tmp_path / "nothing.sock"))
    assert views.pairings(rf.post("/")).status_code == 503


def test_the_socket_client_talks_http(monkeypatch, tmp_path):
    """views.service against a real HTTP server on a Unix socket."""
    path = str(tmp_path / "admin.sock")
    seen = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen["path"] = self.path
            seen["client_ip"] = self.headers.get("X-TT-Client-IP")
            seen["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            out = json.dumps({"claim_id": "c1"}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *args):
            pass

    class UnixServer(HTTPServer):
        address_family = socket.AF_UNIX

        def server_bind(self):
            self.socket.bind(self.server_address)
            self.server_name, self.server_port = "localhost", 0

    server = UnixServer(path, Handler)
    thread = threading.Thread(target=server.handle_request, daemon=True)
    thread.start()
    monkeypatch.setenv("TT_REMOTE_SOCKET", path)
    status, data = views.service("POST", "/v1/pair/lan-claim", {"code": "x"}, {"X-TT-Client-IP": "192.168.1.2"})
    thread.join(5)
    server.server_close()
    assert (status, data) == (200, {"claim_id": "c1"})
    assert seen == {"path": "/v1/pair/lan-claim", "client_ip": "192.168.1.2", "body": {"code": "x"}}


def test_downloads_list_and_serve(tmp_path, monkeypatch):
    monkeypatch.setenv("TT_DESKTOP_DOWNLOADS_DIR", str(tmp_path))
    assert body(views.downloads(rf.get("/")))["files"] == []
    (tmp_path / "TT-Studio_0.1.0_amd64.deb").write_bytes(b"deb")
    (tmp_path / "secret.txt").write_bytes(b"no")
    (tmp_path / "manifest.json").write_text(
        json.dumps(
            {
                "version": "0.1.0",
                "files": [
                    {"name": "TT-Studio_0.1.0_amd64.deb", "os": "linux", "arch": "x64", "kind": "Debian/Ubuntu package"},
                    {"name": "missing.dmg", "os": "mac", "arch": "universal", "kind": "Disk image"},
                    {"name": "../etc/passwd", "os": "linux"},
                ],
            }
        )
    )
    files = body(views.downloads(rf.get("/")))["files"]
    assert [f["name"] for f in files] == ["TT-Studio_0.1.0_amd64.deb"]
    assert files[0]["url"] == "/remote-access-api/downloads/TT-Studio_0.1.0_amd64.deb"
    resp = views.download(rf.get("/"), "TT-Studio_0.1.0_amd64.deb")
    assert b"".join(resp.streaming_content) == b"deb"
    for name in ("secret.txt", "manifest.json", "missing.dmg"):
        with pytest.raises(views.Http404):
            views.download(rf.get("/"), name)
