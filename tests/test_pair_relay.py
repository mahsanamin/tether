"""Pairing is a separate, authenticated connector role on the existing socket."""

import base64
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from cli.pair_store import manager_capability
from server import pair_control, pairing
from server import protocol as P
from server.main import app, hub
from server.pair_relay import PairRelay

ID = "a" * 32
RID = "b" * 32
PUBLIC = "ssh-ed25519 " + base64.b64encode(pairing.ED25519 + bytes(32)).decode()
ROW = {
    "id": ID,
    "machine": "lab",
    "host": "lab.vpn",
    "port": 22,
    "status": "connecting",
}
PREPARE = {
    "request": RID,
    "machine": "lab",
    "host": "lab.vpn",
    "port": 22,
    "projects": ["web"],
    "claude_profiles": ["qa"],
    "create": True,
    "manage": False,
}


@pytest.fixture(autouse=True)
def relay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TETHER_DB", str(tmp_path / "test.db"))
    monkeypatch.setattr(hub, "pairs", PairRelay(hub))


def manager(**fields: object) -> dict:
    return P.frame(
        P.PAIR_MANAGER,
        {
            "token": "",
            "capability": manager_capability(),
            "machines": [],
            **fields,
        },
    )


def test_disabled_needs_a_private_local_capability() -> None:
    request = P.frame(P.PAIR_PREPARE, PREPARE)
    with TestClient(app) as client, client.websocket_connect("/ws/ui") as ui:
        assert "pairing" not in ui.receive_json()["payload"]
        ui.send_json(request)
        assert ui.receive_json()["payload"] == {"request": RID, "code": "disabled"}
        assert not pair_control.capability_path().exists()
        for attempt in [
            manager(capability="0" * 64),
            manager(path="/some/file"),
            manager(machines=[dict(ROW, key=PUBLIC)]),
            manager(machines=[ROW, ROW]),
            manager(machines=[dict(ROW, status="custom text")]),
        ]:
            with client.websocket_connect("/ws/terminal") as term:
                term.send_json(attempt)
                with pytest.raises(WebSocketDisconnect):
                    term.receive_json()
        with client.websocket_connect(
            "/ws/terminal", headers={"Origin": "http://testserver"}
        ) as term:
            term.send_json(manager())
            with pytest.raises(WebSocketDisconnect):
                term.receive_json()
        cap = pair_control.capability_path()
        assert cap.stat().st_mode & 0o777 == 0o600
        attempt = manager()
        cap.chmod(0o644)
        with client.websocket_connect("/ws/terminal") as term:
            term.send_json(attempt)
            with pytest.raises(WebSocketDisconnect):
                term.receive_json()
        other = cap.with_name("other")
        cap.rename(other)
        other.chmod(0o600)
        cap.symlink_to(other)
        with pytest.raises(OSError):
            pair_control.capability()
        assert hub.pairs.manager is None


def test_manager_and_owners_still_require_the_configured_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hub, "auth_token", "test-owner")
    with TestClient(app) as client:
        with client.websocket_connect("/ws/terminal") as term:
            term.send_json(manager())
            with pytest.raises(WebSocketDisconnect):
                term.receive_json()
        with (
            client.websocket_connect("/ws/terminal") as term,
            client.websocket_connect("/ws/ui") as ui,
        ):
            term.send_json(manager(token="test-owner"))
            assert term.receive_json()["type"] == P.PAIR_REGISTERED
            ui.send_json(P.frame(P.PAIR_PREPARE, PREPARE))
            ui.send_json(P.frame(P.HELLO, {"token": "wrong"}))
            assert ui.receive_json()["payload"]["code"] == "unauthorized"
            assert not hub.pairs.pending


def test_an_owner_request_has_one_answer_and_disconnect_never_replays_it() -> None:
    with (
        TestClient(app) as client,
        client.websocket_connect("/ws/ui") as first,
        client.websocket_connect("/ws/ui") as second,
    ):
        for ui in (first, second):
            assert "pairing" not in ui.receive_json()["payload"]
        with client.websocket_connect("/ws/terminal") as term:
            auth = manager()
            term.send_json(auth)
            ticket = term.receive_json()["payload"]["ticket"]
            with client.websocket_connect("/ws/terminal") as duplicate:
                duplicate.send_json(auth)
                with pytest.raises(WebSocketDisconnect):
                    duplicate.receive_json()
            for ui in (first, second):
                assert ui.receive_json()["payload"] == {"enabled": True, "machines": []}
            for bad in (
                dict(PREPARE, project="/secret"),
                dict(PREPARE, host="-x"),
                [],
                None,
            ):
                first.send_json({"type": P.PAIR_PREPARE, "payload": bad})
                assert first.receive_json()["payload"]["code"] == "invalid"
            first.send_json(P.frame(P.PAIR_PREPARE, PREPARE))
            forwarded = term.receive_json()
            rid = forwarded["payload"]["request"]
            assert rid != RID and forwarded["payload"] == dict(PREPARE, request=rid)
            first.send_json(P.frame(P.PAIR_PREPARE, PREPARE))
            assert first.receive_json()["payload"]["code"] == "busy"
            ready = {"id": ID, "key": PUBLIC, "request": rid}
            term.send_json(P.frame(P.PAIR_READY, ready))
            assert first.receive_json()["payload"] == dict(ready, request=RID)
            term.send_json(P.frame(P.PAIR_READY, ready))
            term.send_json(
                P.frame(P.PAIR_STATE, {"machines": [dict(ROW, status="pending")]})
            )
            for ui in (second, first):
                state = ui.receive_json()
                assert state["type"] == P.PAIR_STATE
                assert not any(
                    k in str(state)
                    for k in (PUBLIC, ticket, auth["payload"]["capability"])
                )
            first.send_json(
                P.frame(
                    P.PAIR_CONNECT,
                    {
                        "request": RID,
                        "id": ID,
                        "result": f"tether1 {ID} dev {PUBLIC}",
                    },
                )
            )
            assert term.receive_json()["type"] == P.PAIR_CONNECT
            # Let the disconnect reach the relay before TestClient cancels its task.
            term.close()
            assert first.receive_json()["payload"] == {
                "request": RID,
                "code": "unconfirmed",
            }
            assert first.receive_json()["payload"] == {
                "enabled": False,
                "machines": [dict(ROW, status="offline")],
            }
        with client.websocket_connect("/ws/terminal") as term:
            term.send_json(manager(machines=[ROW]))
            assert term.receive_json()["payload"]["ticket"] != ticket
            assert not hub.pairs.pending


def test_registration_is_bound_to_the_live_manager_and_grant() -> None:
    with (
        TestClient(app) as client,
        client.websocket_connect("/ws/terminal") as manager_ws,
    ):
        manager_ws.send_json(manager(machines=[dict(ROW, status="online")]))
        ticket = manager_ws.receive_json()["payload"]["ticket"]
        with client.websocket_connect("/ws/ui") as ui:
            assert (
                ui.receive_json()["payload"]["pairing"]["machines"][0]["status"]
                == "offline"
            )
            registration = {
                "machine": "lab",
                "transport": "ssh",
                "pair_id": ID,
                "pair_ticket": ticket,
            }
            for change in (
                {"machine": "other"},
                {"pair_id": RID},
                {"pair_ticket": RID},
                {"transport": "local"},
            ):
                with client.websocket_connect("/ws/terminal") as impostor:
                    impostor.send_json(
                        P.frame(P.TERM_REGISTER, {**registration, **change})
                    )
                    with pytest.raises(WebSocketDisconnect):
                        impostor.receive_json()
            with client.websocket_connect("/ws/terminal") as bridge:
                bridge.send_json(P.frame(P.TERM_REGISTER, registration))
                assert bridge.receive_json()["type"] == P.TERM_REGISTERED
                listing = ui.receive_json()
                assert listing["payload"]["machines"][0]["pair_id"] == ID
                assert ticket not in str(listing)
                ui.send_json(P.frame(P.PAIR_PREPARE, dict(PREPARE, machine="LAB")))
                assert ui.receive_json()["payload"]["code"] == "duplicate"
                ui.send_json(
                    P.frame(P.PAIR_FORGET, {"request": RID, "id": ID, "machine": "lab"})
                )
                p = manager_ws.receive_json()["payload"]
                manager_ws.send_json(
                    P.frame(P.PAIR_ACK, {"request": p["request"], "id": RID})
                )
                assert ui.receive_json()["payload"]["code"] == "unconfirmed"
