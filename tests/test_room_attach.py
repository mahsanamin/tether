"""Running conversations use real owner, connector and member sockets."""

import secrets
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_browser_login import CONFIG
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
from test_room_tabs import DESIGN, GAMES, OTHER
from test_room_tabs import MEMBER as SHORTCUT
from test_tailscale import BROWSER, DIRECT, HOST, PEER, PREFIX, SERVE, load_site
from test_tailscale import listener as listener

from server import main, room_members
from server import protocol as P

CLAUDE = dict(
    provider="claude",
    key="a" * 32,
    id="b" * 32,
    terminal="games",
    tab=DESIGN,
    pane=0,
    name="Check layout",
    status="idle",
    updated=12,
    folder="work",
)
CODEX = dict(
    provider="codex",
    key="c" * 32,
    id="d" * 32,
    name="Check layout",
    status="busy",
    updated=21,
    folder="work",
)
TABS = dict(GAMES, tab_providers={DESIGN["id"]: "claude"})
PICK = dict(machine="box", key=CLAUDE["key"])


def listing(ui, term, *rows):
    term.send_json(
        P.frame(P.TERM_SESSIONS, dict(sessions=[TABS], conversations=list(rows)))
    )
    while True:
        event = ui.receive_json()
        if event["type"] == P.TERM_MACHINES:
            machine = event["payload"]["machines"][0]
            if machine["reported"]:
                return machine


def register(term, token=TOKEN):
    term.send_json(
        P.frame(
            P.TERM_REGISTER,
            dict(
                machine="box",
                backend="zellij",
                room_tabs=True,
                session_catalog=True,
                projects=[],
                providers=[],
                token=token,
            ),
        )
    )
    event = term.receive_json()
    assert event["type"] == P.TERM_REGISTERED
    return event["payload"]


def invitation(term, ack, row):
    data = dict(room_id=ack["room_id"], member_id=ack["member_id"], key=row["key"])
    event = term.receive_json()
    assert event["type"] == P.TERM_SESSION_INVITE and event["payload"] == data
    return data


@pytest.mark.parametrize("source", ["new", "saved", "add", "reuse"])
def test_one_invitation_real_member_exchange_and_no_terminal_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    site = load_site(tmp_path, monkeypatch, CONFIG)
    with (
        TestClient(site.app, client=PEER) as client,
        client.websocket_connect(PREFIX + "/ws/ui", headers=BROWSER) as ui,
        client.websocket_connect("/ws/terminal", headers=DIRECT) as term,
    ):
        assert ui.receive_json()["type"] == "welcome"
        assert "room_attach_session" in state(ui)["features"]
        assert register(term, "")["session_origin"] == "https://" + HOST
        assert listing(ui, term, CLAUDE, CODEX)["conversations"] == [CLAUDE, CODEX]
        if source == "new":
            request = frame("room_create", title="private title", attach=PICK)
        else:
            settings = dict(purpose="live", agent=SHORTCUT) if source == "saved" else {}
            saved = change(ui, "room_create", title="Already saved", **settings)
            if source == "reuse":
                # The old Add agent path saved a terminal shortcut without chat.
                saved = change(
                    ui, "room_agent_add", room_id=saved["room_id"], **SHORTCUT
                )
            change(
                ui, "room_note", room_id=saved["room_id"], text="Earlier private note"
            )
            before = snapshot(ui, saved["room_id"])
            pin = dict(agent_id=saved["agent_id"]) if source == "saved" else {}
            request = frame(
                "room_session_invite", room_id=saved["room_id"], attach=PICK, **pin
            )
        ack = call(ui, request, ui=True)
        room, mid = ack["room_id"], ack["member_id"]
        data = invitation(term, ack, CLAUDE)
        assert call(ui, request, ui=True) == ack
        call(
            ui,
            dict(
                request,
                payload=dict(request["payload"], attach=dict(PICK, key=CODEX["key"])),
            ),
            ui=True,
            error="stale_request",
        )
        change(
            ui, "room_create", title="Duplicate", attach=PICK, error="session_in_room"
        )
        [result] = state(ui)["rooms"]
        [shortcut] = result["agents"]
        assert result["id"] == room and shortcut["tab"] == DESIGN
        assert shortcut["kind"] == "terminal" and shortcut["id"] == ack["agent_id"]
        if source != "new":
            for key in (
                "id",
                "title",
                "purpose",
                "live_source",
                "revision",
                "messages",
            ):
                assert result[key] == before[key]
            if source in ("saved", "reuse"):
                assert result["agents"] == before["agents"]
            change(
                ui,
                "room_session_invite",
                room_id=room,
                attach=PICK,
                error="session_in_room",
            )
            changed = request["payload"].copy()
            if source == "saved":
                del changed["agent_id"]
            else:
                changed["agent_id"] = shortcut["id"]
            call(ui, dict(request, payload=changed), ui=True, error="stale_request")
        [pending] = result["members"]
        assert pending["terminal_agent_id"] == shortcut["id"]
        assert pending["state"] == "invited" and pending["attachment"] == dict(
            machine="box", id=CLAUDE["id"], status="unconfirmed"
        )
        term.send_json(P.frame(P.TERM_SESSION_RESULT, dict(data, status="requested")))
        while True:
            event = ui.receive_json()
            if (
                event["type"] == "rooms_state"
                and event["payload"]["rooms"][0]["members"][0]["attachment"]["status"]
                == "requested"
            ):
                break
        assert snapshot(ui, room)["members"][0]["state"] == "invited"
        change(
            ui,
            "room_member_message",
            room_id=room,
            member_id=mid,
            text="too early",
            error="stale_request",
        )
        creds = dict(room_id=room, member_id=mid, secret=secrets.token_hex(32))
        claim = dict(
            name="claude",
            kind="claude",
            tab_id=DESIGN["id"],
            conversation_id=CLAUDE["id"],
        )
        for bad in (
            dict(claim, conversation_id=CODEX["id"]),
            dict(claim, kind="codex"),
            dict(claim, tab_id="f" * 32),
        ):
            with client.websocket_connect(PREFIX + MEMBER, headers=SERVE) as ws:
                call(ws, frame("room_join", **creds, claim=bad), error="unauthorized")
        with client.websocket_connect(PREFIX + MEMBER, headers=SERVE) as ws:
            call(ws, frame("room_join", **creds, claim=claim))
            assert call(ws, frame("room_read"))["messages"] == []
            change(
                ui,
                "room_member_message",
                room_id=room,
                member_id=mid,
                text="Check please",
            )
            assert [m["text"] for m in call(ws, frame("room_read"))["messages"]] == [
                "@claude Check please"
            ]
            call(ws, frame("room_post", text="I see it"))
            result = snapshot(ui, room)
            assert result["members"][0]["state"] == "joined"
            assert result["messages"][-1]["author_id"] == mid
            assert not site.hub.rooms.runs and not site.hub.term.streams
        # A replay, terminal input or a managed run would be the next frame.
        second = change(
            ui, "room_create", title="Separate", attach=dict(PICK, key=CODEX["key"])
        )
        invitation(term, second, CODEX)


@pytest.mark.parametrize("existing", [False, True])
def test_tabless_codex_requires_identity_and_owner_confirmation(
    monkeypatch: pytest.MonkeyPatch, existing: bool
) -> None:
    with (
        server(monkeypatch) as client,
        owner(client) as ui,
        client.websocket_connect("/ws/terminal") as term,
    ):
        assert register(term)["session_catalog"] is True
        assert listing(ui, term, CODEX)["conversations"] == [CODEX]
        pick = dict(PICK, key=CODEX["key"])
        if existing:
            rid = change(ui, "room_create", title="Keep this room")["room_id"]
            request = frame("room_session_invite", room_id=rid, attach=pick)
        else:
            request = frame("room_create", title="No tab", attach=pick)
        ack = call(ui, request, ui=True)
        assert call(ui, request, ui=True) == ack and "agent_id" not in ack
        if existing:
            assert ack["room_id"] == rid and len(state(ui)["rooms"]) == 1
        invitation(term, ack, CODEX)
        room = ack["room_id"]
        result = snapshot(ui, room)
        assert "terminal_agent_id" not in result["members"][0]
        assert (
            not result["agents"] and not result["terminals"] and not result["messages"]
        )
        creds = dict(
            room_id=room, member_id=ack["member_id"], secret=secrets.token_hex(32)
        )
        claim = dict(
            name="codex", kind="codex", tab_id=None, conversation_id=CODEX["id"]
        )
        denied(client, **creds)
        denied(client, **creds, claim=dict(claim, conversation_id=CLAUDE["id"]))
        with client.websocket_connect(MEMBER) as ws:
            call(ws, frame("room_join", **creds, claim=claim), error="join_pending")
        pending = snapshot(ui, room)["members"][0]
        assert pending["state"] == "invited"
        change(
            ui,
            "room_session_confirm",
            room_id=room,
            member_id=ack["member_id"],
            code=pending["join_code"],
        )
        denied(client, **creds)
        with member(client, dict(creds, claim=claim)) as ws:
            change(
                ui,
                "room_member_message",
                room_id=room,
                member_id=ack["member_id"],
                text="Hello",
            )
            assert call(ws, frame("room_read"))["messages"][0]["text"] == "@codex Hello"
            call(ws, frame("room_post", text="Real reply"))
        with member(client, creds):
            assert snapshot(ui, room)["messages"][-1]["author_id"] == ack["member_id"]
        assert not main.hub.rooms.runs and not main.hub.term.streams


def test_untrusted_partial_stale_and_unavailable_conversations(monkeypatch):
    with (
        server(monkeypatch) as client,
        owner(client) as ui,
        client.websocket_connect("/ws/terminal") as term,
    ):
        register(term)
        for rows in (
            [dict(CLAUDE, command="echo forbidden")],
            [dict(CLAUDE, pane=False)],
            [dict(CLAUDE, tab=dict(DESIGN, name="Changed"))],
            [dict(CLAUDE, provider="codex")],
            [dict(CLAUDE, folder="/private/path")],
            [CLAUDE, CLAUDE],
            [CLAUDE, dict(CODEX, id=CLAUDE["id"])],
        ):
            assert listing(ui, term, *rows)["conversations"] == []
        assert listing(ui, term, CLAUDE)["conversations"] == [CLAUDE]
        for extra in (
            dict(member={}),
            dict(permission="workspace-write"),
            dict(agent=SHORTCUT),
            dict(text="free form"),
        ):
            change(
                ui,
                "room_create",
                title="Room",
                attach=PICK,
                **extra,
                error="invalid_request",
            )
        change(
            ui,
            "room_create",
            title="Room",
            attach=dict(PICK, path="/tmp"),
            error="session_unavailable",
        )
        assert listing(ui, term, dict(CLAUDE, key="f" * 32))["conversations"]
        change(
            ui, "room_create", title="Gone", attach=PICK, error="session_unavailable"
        )
        assert state(ui)["rooms"] == []


def test_open_server_does_not_negotiate_or_accept_catalog(monkeypatch):
    with (
        server(monkeypatch, token="") as client,
        owner(client, "") as ui,
        client.websocket_connect("/ws/terminal") as term,
    ):
        assert "room_attach_session" not in state(ui)["features"]
        assert "session_catalog" not in register(term, "")
        assert "conversations" not in listing(ui, term, CLAUDE)
        change(
            ui, "room_create", title=str(uuid4()), attach=PICK, error="auth_required"
        )
        room = change(ui, "room_create", title="Existing")["room_id"]
        change(
            ui, "room_session_invite", room_id=room, attach=PICK, error="auth_required"
        )


def test_add_to_one_room_is_atomic_and_never_redirects_a_saved_tab(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with (
        server(monkeypatch) as client,
        owner(client) as ui,
        client.websocket_connect("/ws/terminal") as term,
    ):
        register(term)
        listing(ui, term, CLAUDE, CODEX)
        other = change(ui, "room_create", title="Same title", agent=SHORTCUT)
        saved = change(
            ui,
            "room_create",
            title="Same title",
            agent=dict(SHORTCUT, name="Claude", tab=OTHER),
        )
        rid = saved["room_id"]
        before = state(ui)["rooms"]
        for extra in (
            dict(title="Rename"),
            dict(start_from="recent"),
            dict(text="Hello"),
            dict(tab=DESIGN),
        ):
            change(
                ui,
                "room_session_invite",
                room_id=rid,
                attach=PICK,
                **extra,
                error="invalid_request",
            )
        for aid in (None, other["agent_id"], saved["agent_id"]):
            change(
                ui,
                "room_session_invite",
                room_id=rid,
                agent_id=aid,
                attach=PICK,
                error="session_unavailable",
            )
        change(
            ui,
            "room_session_invite",
            room_id=rid,
            attach=dict(PICK, key="0" * 32),
            error="session_unavailable",
        )
        with monkeypatch.context() as patch:
            patch.setattr(room_members, "MAX_MEMBERS", 0)
            change(ui, "room_session_invite", room_id=rid, attach=PICK, error="limit")
        assert state(ui)["rooms"] == before

        request = frame("room_session_invite", room_id=rid, attach=PICK)
        ack = call(ui, request, ui=True)
        assert term.receive_json()["payload"] == dict(
            room_id=rid, member_id=ack["member_id"], key=PICK["key"], slot=2
        )
        first, result = state(ui)["rooms"]
        assert first == before[0]
        assert result["agents"][0] == before[1]["agents"][0]
        assert result["agents"][1]["name"] == result["members"][0]["name"] == "claude-2"
        assert result["agents"][1]["id"] == result["members"][0]["terminal_agent_id"]
        assert result["agents"][1]["tab"] == DESIGN
        change(
            ui,
            "room_session_invite",
            room_id=other["room_id"],
            attach=PICK,
            error="session_in_room",
        )
        change(ui, "room_close", room_id=rid, expected_revision=result["revision"])
        call(ui, request, ui=True, error="stale_request")
        change(
            ui,
            "room_session_invite",
            room_id=rid,
            attach=dict(PICK, key=CODEX["key"]),
            error="room_closed",
        )
        assert not main.hub.rooms.runs and not main.hub.term.streams


def test_shortcut_collision_fixed_alias_and_replaced_target_cannot_join(monkeypatch):
    with (
        server(monkeypatch) as client,
        owner(client) as ui,
        client.websocket_connect("/ws/terminal") as term,
    ):
        register(term)
        listing(ui, term, CLAUDE)
        saved = change(
            ui, "room_create", title="Existing", purpose="live", agent=SHORTCUT
        )
        room = saved["room_id"]
        change(
            ui,
            "room_member_invite",
            room_id=room,
            name="Claude",
            kind="claude",
            secret=secrets.token_hex(32),
        )
        ack = change(
            ui,
            "room_session_invite",
            room_id=room,
            agent_id=saved["agent_id"],
            attach=PICK,
        )
        event = term.receive_json()
        assert event["type"] == P.TERM_SESSION_INVITE
        assert event["payload"] == dict(
            room_id=room, member_id=ack["member_id"], key=PICK["key"], slot=2
        )
        assert snapshot(ui, room)["members"][-1]["name"] == "claude-2"
        listing(ui, term, dict(CLAUDE, key="9" * 32))
        claim = dict(
            name="claude-2",
            kind="claude",
            tab_id=DESIGN["id"],
            conversation_id=CLAUDE["id"],
        )
        with client.websocket_connect(MEMBER) as ws:
            call(
                ws,
                frame(
                    "room_join",
                    room_id=room,
                    member_id=ack["member_id"],
                    secret=secrets.token_hex(32),
                    claim=claim,
                ),
                error="unauthorized",
            )
        assert snapshot(ui, room)["members"][-1]["state"] == "invited"
