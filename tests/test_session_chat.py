"""Real owner, terminal and scoped sockets. No project or provider on the tab."""

import hashlib
import json
import secrets
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from test_browser_login import CONFIG, SAME, exchange, ticket
from test_room_members import (
    MEMBER,
    TOKEN,
    call,
    change,
    denied,
    frame,
    member,
    owner,
    server,
    snapshot,
    state,
)
from test_room_tabs import DESIGN, GAMES
from test_room_tabs import MEMBER as TAB
from test_room_tabs import OTHER as SECOND
from test_tailscale import (
    BROWSER,
    DIRECT,
    HOST,
    KEY,
    LOGIN,
    OTHER,
    PEER,
    PREFIX,
    SERVE,
    load_site,
    refuse,
)
from test_tailscale import listener as listener

from server import main, session_chat

CLAIM = dict(name=TAB["name"], kind="codex", tab_id=DESIGN["id"])


def sessions(ui, term, *items):
    term.send_json(dict(type="term_sessions", payload=dict(sessions=items)))
    while True:
        event = ui.receive_json()
        if (
            event["type"] == "term_machines"
            and event["payload"]["machines"][0]["reported"]
        ):
            return


def pinned(ui, term, token=TOKEN):
    term.send_json(
        dict(
            type="term_register",
            payload=dict(
                token=token,
                machine="box",
                backend="zellij",
                room_tabs=True,
                projects=[],
                providers=[],
            ),
        )
    )
    assert term.receive_json()["type"] == "term_registered"
    sessions(ui, term, GAMES)
    ack = change(ui, "room_create", title="Existing room", purpose="live", agent=TAB)
    return dict(room_id=ack["room_id"], agent_id=ack["agent_id"])


def reserve(ui, target, **options):
    request = frame("room_session_invite", **target, **(CLAIM | options))
    ack = call(ui, request, ui=True)
    assert call(ui, request, ui=True) == ack
    return dict(
        room_id=ack["room_id"], member_id=ack["member_id"], secret=secrets.token_hex(32)
    )


@pytest.mark.parametrize("custom", [False, True])
def test_same_serve_login_exact_tab_message_wait_and_reply(
    tmp_path: Path, monkeypatch, custom
):
    site = load_site(tmp_path, monkeypatch, CONFIG)
    with TestClient(site.app, client=PEER) as client:
        path, headers = PREFIX + "/ws/ui", BROWSER
        if custom:
            cookie = exchange(client, ticket(client))
            path, headers = "/ws/ui", {**SAME, "cookie": cookie}
            refuse(client, MEMBER, headers)
        refuse(client, MEMBER, DIRECT)
        with (
            client.websocket_connect(path, headers=headers) as ui,
            client.websocket_connect("/ws/terminal", headers=DIRECT) as term,
        ):
            assert ui.receive_json()["type"] == "welcome"
            features = state(ui)
            assert set(session_chat.ACTIONS) <= set(features["features"])
            assert "room_files" not in features["features"]
            assert features["session_chat"] == dict(
                cli=session_chat.CLI, serve_host=HOST
            )
            target = pinned(ui, term, "")
            room = target["room_id"]
            change(ui, "room_note", room_id=room, text="Earlier private context")
            change(
                ui,
                "room_session_invite",
                **target,
                **(CLAIM | {"tab_id": SECOND["id"]}),
                error="tab_unavailable",
            )
            creds = reserve(ui, target)
            mid = creds["member_id"]
            pending = snapshot(ui, room)["members"][0]
            assert (
                pending["state"] == "invited"
                and pending["terminal_agent_id"] == target["agent_id"]
            )
            assert "join_until" in pending and "join_code" not in pending
            assert "invited_by" not in pending and "tab_id" not in pending
            change(
                ui,
                "room_member_message",
                room_id=room,
                member_id=mid,
                text="Too early",
                error="stale_request",
            )
            change(ui, "room_session_invite", **target, **CLAIM, error="stale_request")
            change(ui, "room_send", **target, text="Never run", error="terminal_only")
            for claim, login in (
                (CLAIM, OTHER),
                (dict(CLAIM, kind="claude"), LOGIN),
                (dict(CLAIM, tab_id=SECOND["id"]), LOGIN),
                (dict(CLAIM, token=TOKEN), LOGIN),
            ):
                with client.websocket_connect(
                    PREFIX + MEMBER, headers={**SERVE, "tailscale-user-login": login}
                ) as ws:
                    call(
                        ws,
                        frame("room_join", **creds, claim=claim),
                        error="unauthorized",
                    )
            assert snapshot(ui, room)["members"] == [pending]
            with client.websocket_connect(PREFIX + MEMBER, headers=SERVE) as ws:
                joined = call(ws, frame("room_join", **creds, claim=CLAIM))
                assert joined["member"]["id"] == mid and joined["agents"] == []
                assert not call(ws, frame("room_read", wait_mode="mentions"))[
                    "messages"
                ]
                status = snapshot(ui, room)
                assert status["members"][0]["state"] == "joined"
                assert status["member_waits"] == [dict(member_id=mid, mode="mentions")]
                request = frame(
                    "room_member_message",
                    member_id=mid,
                    room_id=room,
                    text="Please check",
                )
                ack = call(ui, request, ui=True)
                assert call(ui, request, ui=True) == ack
                page = call(ws, frame("room_read"))
                assert [m["text"] for m in page["messages"]] == [
                    "@Designer Please check"
                ]
                call(ws, frame("room_post", text="I see it"))
                call(
                    ws,
                    frame("room_member_message", text="Forbidden"),
                    error="forbidden",
                )
                result = snapshot(ui, room)
                before, addressed, reply = result["messages"]
                assert "recipient_id" not in before and addressed["recipient_id"] == mid
                assert (
                    addressed["agent_id"] is None
                    and addressed["author_kind"] == "owner"
                )
                assert reply["author_id"] == mid and reply["author_kind"] == "member"
                assert reply["text"] == "I see it"
                assert not result["member_waits"] and not site.hub.rooms.runs
                assert not site.hub.term.streams
                for private in (KEY, LOGIN, creds["secret"], "invited_by", "join_code"):
                    assert private not in json.dumps(state(ui))
            for more in (
                dict(secret=secrets.token_hex(32), claim=CLAIM),
                dict(claim=dict(CLAIM, tab_id=SECOND["id"])),
            ):
                with client.websocket_connect(PREFIX + MEMBER, headers=SERVE) as ws:
                    call(ws, frame("room_join", **(creds | more)), error="unauthorized")
            with client.websocket_connect(PREFIX + MEMBER, headers=SERVE) as ws:
                call(ws, frame("room_join", **creds))
                change(
                    ui, "room_agent_terminal", **target, terminal="games", tab=SECOND
                )
                with pytest.raises(WebSocketDisconnect):
                    ws.receive_json()
            assert snapshot(ui, room)["members"] == []
            change(
                ui,
                "room_member_message",
                member_id=mid,
                room_id=room,
                text="Late",
                error="stale_request",
            )
            with client.websocket_connect(PREFIX + MEMBER, headers=SERVE) as ws:
                call(ws, frame("room_join", **creds), error="unauthorized")


def test_token_requires_code_then_proof_and_respects_revoke(monkeypatch):
    with (
        server(monkeypatch) as client,
        owner(client) as ui,
        client.websocket_connect("/ws/terminal") as term,
    ):
        target = pinned(ui, term)
        creds = reserve(ui, target, kind="claude")
        room, mid = creds["room_id"], creds["member_id"]
        claim = dict(CLAIM, kind="claude")
        denied(client, **creds)
        with client.websocket_connect(MEMBER) as ws:
            call(ws, frame("room_join", **creds, claim=claim), error="join_pending")
        code = hashlib.sha256(("pair:" + creds["secret"]).encode()).hexdigest()[:12]
        assert snapshot(ui, room)["members"][0]["join_code"] == code
        denied(client, **dict(creds, secret=secrets.token_hex(32)), claim=claim)
        change(
            ui,
            "room_session_confirm",
            room_id=room,
            member_id=mid,
            code="wrong",
            error="stale_request",
        )
        request = frame("room_session_confirm", room_id=room, member_id=mid, code=code)
        assert call(ui, request, ui=True) == call(ui, request, ui=True)
        pending = snapshot(ui, room)["members"][0]
        assert pending["state"] == "invited" and "join_code" not in pending
        denied(client, **dict(creds, secret=secrets.token_hex(32)), claim=claim)
        with member(client, creds) as ws:
            assert snapshot(ui, room)["members"][0]["state"] == "joined"
            change(ui, "room_member_revoke", room_id=room, member_id=mid)
            with pytest.raises(WebSocketDisconnect):
                ws.receive_json()
        denied(client, **creds)
        assert snapshot(ui, room)["agents"][0]["tab"] == DESIGN
        assert main.hub.term.has_tab("box", "games", DESIGN)


def test_pending_tab_removal_and_expiry_fail_closed(monkeypatch):
    with (
        server(monkeypatch) as client,
        owner(client) as ui,
        client.websocket_connect("/ws/terminal") as term,
    ):
        target = pinned(ui, term)
        creds = reserve(ui, target)
        room, mid = creds["room_id"], creds["member_id"]
        with client.websocket_connect(MEMBER) as ws:
            call(
                ws,
                frame("room_join", **creds, claim=dict(CLAIM, tab_id=None)),
                error="join_pending",
            )
        pending = snapshot(ui, room)["members"][0]
        code = pending["join_code"]
        sessions(ui, term)
        change(
            ui,
            "room_session_confirm",
            room_id=room,
            member_id=mid,
            code=code,
            error="tab_unavailable",
        )
        denied(client, **creds, claim=CLAIM)
        sessions(ui, term, GAMES)
        with monkeypatch.context() as patch:
            patch.setattr(session_chat, "monotonic", lambda: float("inf"))
            change(
                ui,
                "room_session_confirm",
                room_id=room,
                member_id=mid,
                code=code,
                error="stale_request",
            )
        monkeypatch.setattr(session_chat, "time", lambda: pending["join_until"])
        denied(client, **creds, claim=CLAIM)
        change(ui, "room_agent_remove", **target)
        assert snapshot(ui, room)["members"] == []
        denied(client, **creds, claim=CLAIM)


def test_no_owner_auth_or_spoofed_header_cannot_enable_chat(monkeypatch):
    with server(monkeypatch, token="") as client:
        with client.websocket_connect(
            "/ws/ui", headers=SERVE | {"host": "testserver"}
        ) as ui:
            assert ui.receive_json()["type"] == "welcome"
            features = state(ui)
            assert not set(session_chat.ACTIONS).intersection(features["features"])
            assert "session_chat" not in features
            for kind in session_chat.ACTIONS:
                change(ui, kind, error="auth_required")
