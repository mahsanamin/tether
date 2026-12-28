"""Independent live owner and member WebSockets against disposable storage."""

from __future__ import annotations

import hashlib
import logging
import os
import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketTestSession as WS
from starlette.websockets import WebSocketDisconnect

from server import main
from server.hub import Hub

TOKEN = "synthetic-owner-token"
MEMBER = "/ws/room-member"
AGENT = dict(
    name="Blue", provider="codex", machine="box", project="demo", permission="read-only"
)
SUGGESTION = dict(name="Extra", provider="claude", reason="Check the result")


def server(
    patch: pytest.MonkeyPatch, *, token: str = TOKEN, legacy: bool = False
) -> TestClient:
    hub = Hub(main.db)
    hub.auth_token = token
    hub.legacy = legacy
    patch.setattr(main, "hub", hub)
    return TestClient(main.app)


@contextmanager
def owner(client: TestClient, token: str = TOKEN) -> Iterator[WS]:
    with client.websocket_connect("/ws/ui") as ws:
        ws.send_json(dict(type="hello", payload=dict(token=token)))
        assert ws.receive_json()["type"] == "welcome"
        yield ws


def frame(action: str, **data: Any) -> dict:
    return dict(type=action, payload={"request_id": str(uuid4()), **data})


def call(ws: WS, msg: dict, *, error: str | None = None, ui: bool = False) -> dict:
    ws.send_json(msg)
    result = ws.receive_json()
    while ui and result["type"] in ("rooms_state", "term_machines", "routines"):
        result = ws.receive_json()
    assert result["type"] == ("room_error" if error else "room_ack"), result
    payload = result["payload"]
    assert payload["request_id"] == msg["payload"]["request_id"]
    if error:
        assert payload["message"]
        if error != "any":
            assert payload["code"] == error
    return payload


def change(ws: WS, action: str, *, error: str | None = None, **data: Any) -> dict:
    return call(ws, frame(action, **data), ui=True, error=error)


def state(ui: WS) -> dict:
    ui.send_json(dict(type="rooms_list", payload=dict(features=True, members=True)))
    while True:
        result = ui.receive_json()
        assert result["type"] in ("rooms_state", "term_machines", "routines")
        if "features" in result["payload"]:
            return result["payload"]


def snapshot(ui: WS, room_id: str) -> dict:
    return next(room for room in state(ui)["rooms"] if room["id"] == room_id)


def invitation(name: str = "Reader", **options: Any) -> dict:
    return {"name": name, "kind": "codex", "secret": secrets.token_hex(32), **options}


def invite(ui: WS, room: str, name: str = "Reader", **options: Any) -> dict:
    fields = invitation(name, **options)
    ack = change(ui, "room_member_invite", room_id=room, **fields)
    return dict(room_id=room, member_id=ack["member_id"], secret=fields["secret"])


@contextmanager
def member(client: TestClient, credentials: dict) -> Iterator[WS]:
    with client.websocket_connect(MEMBER) as ws:
        ack = call(ws, frame("room_join", **credentials))
        assert ack["member"]["id"] == ack["member_id"] == credentials["member_id"]
        assert ack["room_id"] == credentials["room_id"]
        assert "untrusted" in ack["help"]
        yield ws


def denied(client: TestClient, **credentials: Any) -> None:
    with client.websocket_connect(MEMBER) as ws:
        error = call(ws, frame("room_join", **credentials), error="unauthorized")
        assert set(error) == {"code", "message", "request_id"}
        assert error["message"] == "Room access denied."
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()


def register(ws: WS, **options: Any) -> None:
    ws.send_json(
        dict(
            type="term_register",
            payload=dict(
                token=TOKEN,
                machine="box",
                projects=["demo"],
                providers=["codex", "claude"],
                **options,
            ),
        )
    )
    assert ws.receive_json()["type"] == "term_registered"


@pytest.mark.parametrize("legacy", [False, True])
def test_owner_only_invite_authenticated_room_scope_and_no_secrets(
    monkeypatch: pytest.MonkeyPatch, legacy: bool, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="aiosqlite")
    first = invitation()
    secret = first["secret"]
    digest = hashlib.sha256(secret.encode()).hexdigest()
    with (
        server(monkeypatch, legacy=legacy) as client,
        owner(client) as ui,
        owner(client) as other,
    ):
        features = state(ui)["features"]
        assert {
            "room_member_invite",
            "room_create_member",
            "room_member_revoke",
            "room_member_lead",
            "room_member_update",
            "room_note",
            "room_agent_request_approve",
            "room_agent_request_reject",
            "room_join",
            "room_read",
            "room_post",
            "room_agents",
            "room_request_agent",
            "room_pause",
            "room_leave",
        } <= set(features)
        create = frame("room_create", title="Private", member=first, brief="Owner only")
        ack = call(ui, create, ui=True)
        assert set(ack) == {"room_id", "member_id", "request_id"}
        assert call(other, create, ui=True) == ack
        room = ack["room_id"]
        credentials = dict(room_id=room, member_id=ack["member_id"], secret=secret)
        saved = snapshot(other, room)
        assert saved["members"] == [
            dict(
                id=ack["member_id"],
                name="Reader",
                kind="codex",
                state="invited",
                start_from="latest",
                lead=False,
                read_id=None,
            )
        ]
        assert not saved["messages"] and not saved["agent_requests"]
        second = change(ui, "room_create", title="Second")["room_id"]
        foreign = invite(ui, second)
        for overrides in (
            dict(secret=TOKEN),
            dict(secret=secrets.token_hex(32)),
            dict(secret=None),
            dict(secret=foreign["secret"]),
            dict(room_id=second),
            dict(room_id=str(uuid4())),
            dict(member_id=foreign["member_id"]),
            dict(member_id=str(uuid4())),
            dict(name="Reader"),
            dict(start_from="recent"),
        ):
            denied(client, **{**credentials, **overrides})
        denied(client, room_id=room, name="Reader")
        with client.websocket_connect("/ws/ui") as forgery:
            forgery.send_json(frame("room_note", room_id=room, text="Fake"))
            forgery.send_json(dict(type="hello", payload={"token": secret}))
            assert forgery.receive_json()["payload"]["code"] == "unauthorized"
        assert snapshot(ui, room) == saved
        with client.websocket_connect(MEMBER) as ws:
            join = call(ws, frame("room_join", **credentials))
            assert set(join) == {
                "room_id",
                "member_id",
                "request_id",
                "member",
                "help",
                "agents",
                "wait_status",
                "intent_status",
                "appearance_status",
            }
            assert join["wait_status"] is True
            assert join["intent_status"] is True
            assert join["appearance_status"] is True
            assert secret not in str(join) and digest not in str(join)
            assert "Owner only" not in str(join)
            assert len(main.hub.ui) == 2 and len(main.hub.rooms.member_sockets) == 1
            assert snapshot(other, room)["members"][0]["state"] == "joined"
            change(ui, "room_note", room_id=second, text="Elsewhere")
            page = call(ws, frame("room_read"))
            assert not page["messages"] and page["cursor"] is None
            assert "Elsewhere" not in str(page)
        for result in (ack, state(other), state(ui)):
            assert all(s not in str(result) for s in (secret, digest, "history_after"))
        change(
            ui, "room_member_invite", room_id=second, **first, error="invalid_member"
        )
        replay = frame(
            "room_create",
            request_id=ack["request_id"],
            title="Private",
            member=invitation(),
        )
        call(ui, replay, ui=True, error="stale_request")
    with sqlite3.connect(os.environ["TETHER_DB"]) as db:
        rows = db.execute("SELECT kind,body FROM room_records").fetchall()
        assert secret not in str(rows)
        assert any(kind == "member_key" and digest in body for kind, body in rows)
        assert all(digest not in body for kind, body in rows if kind != "member_key")
    assert secret not in caplog.text and digest not in caplog.text


@pytest.mark.parametrize("token", ["", "change-me"])
def test_open_owner_service_allows_notes_but_never_invites(
    monkeypatch: pytest.MonkeyPatch, token: str
) -> None:
    with server(monkeypatch, token=token) as client, owner(client) as ui:
        features = state(ui)["features"]
        assert "room_note" in features and "room_member_invite" not in features
        assert "room_member_update" not in features
        change(ui, "room_member_update", color="blue", error="auth_required")
        change(
            ui, "room_create", title="No", member=invitation(), error="auth_required"
        )
        assert state(ui)["rooms"] == []
        room = change(ui, "room_create", title="Notes")["room_id"]
        change(
            ui,
            "room_member_invite",
            room_id=room,
            **invitation(),
            error="auth_required",
        )
        change(ui, "room_note", room_id=room, text="No provider needed")
        assert len(snapshot(ui, room)["messages"]) == 1
        denied(
            client, room_id=room, member_id=str(uuid4()), secret=secrets.token_hex(32)
        )


def test_origin_handshake_frame_limits_and_correlation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with server(monkeypatch) as client, owner(client) as ui:
        for path, headers in (
            (MEMBER, {"origin": "https://another.example"}),
            (MEMBER, {"host": "other.example", "origin": "https://other.example"}),
            (MEMBER + "?token=unused", {}),
        ):
            with (
                pytest.raises(WebSocketDisconnect),
                client.websocket_connect(path, headers=headers),
            ):
                pytest.fail("unexpected upgrade")
        for action in ("hello", "room_read", "rooms_list", "room_create", "room_post"):
            with client.websocket_connect(MEMBER) as ws:
                call(ws, frame(action, token=TOKEN), error="unauthorized")
        for raw in ("{", "x" * (512 * 1024 + 1)):
            with client.websocket_connect(MEMBER) as ws:
                ws.send_text(raw)
                with pytest.raises(WebSocketDisconnect):
                    ws.receive_json()
        room = change(ui, "room_create", title="Scope")["room_id"]
        creds = invite(ui, room)
        with client.websocket_connect(
            MEMBER, headers={"origin": "http://testserver"}
        ) as ws:
            call(ws, frame("room_join", **creds))
            forged = frame("room_post", text="Wrong session")
            forged["session_id"] = str(uuid4())
            call(ws, forged, error="invalid_request")
            for rid in (None, creds["secret"], [], "x", str(uuid4()).upper()):
                ws.send_json(frame("room_post", text="Ignored", request_id=rid))
                error = ws.receive_json()["payload"]
                assert error["code"] == "invalid_request" and error["request_id"] == ""
            call(ws, frame("room_post", text="Seen"))
        assert [m["text"] for m in snapshot(ui, room)["messages"]] == ["Seen"]


def test_connection_limit_releases_on_disconnect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with server(monkeypatch) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Sessions")["room_id"]
        creds = invite(ui, room)
        with ExitStack() as sessions:
            for _ in range(8):
                sessions.enter_context(member(client, creds))
            with client.websocket_connect(MEMBER) as extra:
                call(extra, frame("room_join", **creds), error="limit")
        with member(client, creds) as fresh:
            assert not call(fresh, frame("room_read"))["messages"]


def test_atomic_setup_and_name_collisions(monkeypatch: pytest.MonkeyPatch) -> None:
    with (
        server(monkeypatch) as client,
        owner(client) as ui,
        client.websocket_connect("/ws/terminal") as connector,
    ):
        register(connector)
        for name in (
            "YOU",
            "Owner",
            "sYsTem",
            "Human",
            "User",
            "",
            "a" * 33,
            "@Blue",
            "A B",
            "🦊",
        ):
            change(
                ui,
                "room_create",
                title="Bad name",
                member=invitation(name),
                error="invalid_member",
            )
        for fields in (
            dict(kind="human"),
            dict(secret="bad"),
            dict(lead=True),
            dict(state="joined"),
            dict(member_id=str(uuid4())),
            dict(terminal="demo"),
            dict(role="lead"),
        ):
            change(
                ui,
                "room_create",
                title="Invalid",
                member=invitation(**fields),
                error="invalid_member",
            )
        change(
            ui,
            "room_create",
            title="Duplicate",
            member=invitation("BLUE"),
            agent=AGENT,
            error="name_conflict",
        )
        change(
            ui,
            "room_create",
            title="No history",
            member=invitation(start_from=str(uuid4())),
            error="invalid_start_from",
        )
        assert not state(ui)["rooms"]
        ack = change(ui, "room_create", title="Team", member=invitation(), agent=AGENT)
        room = ack["room_id"]
        for name in ("reader", "bLUE"):
            change(
                ui,
                "room_member_invite",
                room_id=room,
                **invitation(name),
                error="name_conflict",
            )
        change(
            ui,
            "room_agent_add",
            room_id=room,
            **dict(AGENT, name="READER"),
            error="name_conflict",
        )
        change(
            ui,
            "room_member_lead",
            room_id=room,
            member_id=ack["member_id"],
            lead=True,
            error="stale_request",
        )
        saved = snapshot(ui, room)
        assert len(saved["members"]) == len(saved["agents"]) == 1
        assert not main.hub.rooms.runs and not main.hub.term.streams


def test_bounded_invitations_and_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    with server(monkeypatch) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Limits")["room_id"]
        first = invite(ui, room)
        for i in range(31):
            invite(ui, room, f"Reader-{i}")
        change(
            ui, "room_member_invite", room_id=room, **invitation("Last"), error="limit"
        )
        with member(client, first) as ws:
            for i in range(16):
                call(
                    ws,
                    frame("room_request_agent", **dict(SUGGESTION, name=f"Check-{i}")),
                )
            call(ws, frame("room_request_agent", **SUGGESTION), error="limit")
        saved = snapshot(ui, room)
        assert len(saved["members"]) == 32 and len(saved["agent_requests"]) == 16


def test_wrong_key_on_restart_does_not_trigger_room_recovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with server(monkeypatch) as client, owner(client) as ui:
        rid = change(ui, "room_create", title="Recovery")["room_id"]
        access = invite(ui, rid)
    with server(monkeypatch) as client:
        denied(client, **dict(access, secret=secrets.token_hex(32)))
        denied(client, **dict(access, room_id=str(uuid4())))
        assert not main.hub.rooms.loaded
        with member(client, access):
            assert main.hub.rooms.loaded
    with server(monkeypatch, token="change-me") as client:
        denied(client, **access)
        assert not main.hub.rooms.loaded
