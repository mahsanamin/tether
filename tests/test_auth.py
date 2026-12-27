"""M7 acceptance: when a real token is set, WS connects require it."""

import pytest
from fastapi.testclient import TestClient

from server.main import app, hub


def test_auth_rejects_wrong_token():
    hub.auth_token = "secret"
    try:
        with TestClient(app) as client:
            with client.websocket_connect("/ws/ui") as ui:
                ui.send_json({"type": "hello", "payload": {"token": "wrong"}})
                f = ui.receive_json()
                assert f["type"] == "error"
                assert f["payload"]["code"] == "unauthorized"
    finally:
        hub.auth_token = ""


def test_auth_allows_correct_token():
    hub.auth_token = "secret"
    try:
        with TestClient(app) as client:
            with client.websocket_connect("/ws/ui") as ui:
                ui.send_json({"type": "hello", "payload": {"token": "secret"}})
                assert ui.receive_json()["type"] == "welcome"
    finally:
        hub.auth_token = ""


@pytest.mark.parametrize("legacy", [False, True])
def test_ui_ping_only_replies_to_the_admitted_sender(
    monkeypatch: pytest.MonkeyPatch, legacy: bool
) -> None:
    monkeypatch.setattr(hub, "auth_token", "secret")
    monkeypatch.setattr(hub, "legacy", legacy)
    with (
        TestClient(app) as client,
        client.websocket_connect("/ws/ui") as ui,
        client.websocket_connect("/ws/ui") as other,
    ):
        for peer in (ui, other):
            peer.send_json({"type": "ping", "payload": {}})
            peer.send_json({"type": "hello", "payload": {"token": "secret"}})
            assert peer.receive_json()["type"] == "welcome"

        ui.send_json({"type": "ping", "payload": {"ignored": "never echo"}})
        ui.send_json({"type": "term_list", "payload": {}})
        reply = ui.receive_json()
        assert reply["type"] == "pong" and reply["payload"] == {}
        assert ui.receive_json()["type"] == "term_machines"
        other.send_json({"type": "term_list", "payload": {}})
        assert other.receive_json()["type"] == "term_machines"
