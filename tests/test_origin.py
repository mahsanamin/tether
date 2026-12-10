"""WebSockets refuse browser pages from other sites (cross-site WebSocket
hijacking), while same-site pages and non-browser clients still connect."""

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from server.main import app


@pytest.mark.parametrize("path", ["/ws/ui", "/ws/routine", "/ws/terminal"])
def test_other_site_is_refused(path):
    with TestClient(app) as c, pytest.raises(WebSocketDisconnect):
        with c.websocket_connect(path, headers={"origin": "https://evil.example"}):
            pass


def test_same_site_page_connects():
    with TestClient(app) as c:
        with c.websocket_connect(
            "/ws/ui", headers={"origin": "http://testserver"}
        ) as ws:
            ws.send_json({"type": "hello", "payload": {}})
            assert ws.receive_json()["type"] == "welcome"


def test_rebound_host_is_refused():
    """DNS rebinding: Origin and Host match, but the host is not tether's."""
    with TestClient(app) as c:
        r = c.get("/health", headers={"host": "evil.example:4444"})
        assert r.status_code == 403
        with pytest.raises(WebSocketDisconnect):
            with c.websocket_connect(
                "/ws/ui",
                headers={"host": "evil.example", "origin": "http://evil.example"},
            ):
                pass


@pytest.mark.parametrize(
    "host",
    [
        "127.0.0.1:4444",
        "localhost:4444",
        "[::1]:4444",
        "100.64.1.2",
        "box.tail1.ts.net",
    ],
)
def test_normal_hosts_are_allowed(host):
    from server.hosts import host_allowed

    assert host_allowed(host, [])


def test_configured_proxy_host_is_allowed():
    from server.hosts import host_allowed

    assert host_allowed("tether.example.com", ["tether.example.com"])
    assert host_allowed("a.example.com", ["*.example.com"])
    assert not host_allowed("example.com.evil.net", ["example.com"])
