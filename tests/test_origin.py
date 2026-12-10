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
