"""Renewing one expired invitation. Real sockets, test doubles for every session."""

import secrets

import pytest
from test_room_attach import CLAUDE, PICK, invitation, listing, register
from test_room_members import (
    MEMBER,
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
from test_session_chat import CLAIM, pinned, reserve

from server import main, room_attach, session_chat


def expire(monkeypatch: pytest.MonkeyPatch, until: int) -> None:
    for module in (session_chat, room_attach):
        monkeypatch.setattr(module, "time", lambda: until + 1)


def join(client, creds, claim):
    with client.websocket_connect(MEMBER) as ws:
        call(ws, frame("room_join", **creds, claim=claim), error="join_pending")


def test_rejoin_keeps_identity_and_old_credentials_stay_dead(monkeypatch):
    with (
        server(monkeypatch) as client,
        owner(client) as ui,
        client.websocket_connect("/ws/terminal") as term,
    ):
        target = pinned(ui, term)
        assert session_chat.REJOIN in state(ui)["features"]
        room = target["room_id"]
        change(ui, "room_note", room_id=room, text="Before")
        old = reserve(ui, target, start_from="recent")
        join(client, old, CLAIM)
        [pending] = snapshot(ui, room)["members"]
        renew = CLAIM | dict(start_from="recent", replace=old["member_id"])
        # A live invitation is never replaced.
        change(ui, "room_session_invite", **target, **renew, error="stale_request")
        change(ui, "room_note", room_id=room, text="While pending")
        boundary = main.hub.rooms.rooms[0]["members"][0]["history_after"]
        expire(monkeypatch, pending["join_until"])
        for wrong in (
            dict(name="Other"),
            dict(kind="claude"),
            dict(start_from="latest"),
            dict(replace=secrets.token_hex(16)),
        ):
            change(
                ui,
                "room_session_invite",
                **target,
                **(renew | wrong),
                error="stale_request",
            )
        request = frame("room_session_invite", **target, **renew)
        ack = call(ui, request, ui=True)
        assert call(ui, request, ui=True) == ack
        # A second click from another page cannot create a second invitation.
        change(ui, "room_session_invite", **target, **renew, error="stale_request")
        [fresh] = snapshot(ui, room)["members"]
        assert fresh["id"] == ack["member_id"] != old["member_id"]
        assert (fresh["name"], fresh["kind"]) == (CLAIM["name"], CLAIM["kind"])
        assert fresh["terminal_agent_id"] == target["agent_id"]
        saved = main.hub.rooms.rooms[0]["members"][0]
        assert saved["history_after"] == boundary
        denied(client, **old, claim=CLAIM)
        denied(client, **dict(old, member_id=fresh["id"]))
        assert old["member_id"] not in main.hub.rooms.chat_proposals


def test_plain_join_replaces_only_an_expired_invitation(monkeypatch):
    with (
        server(monkeypatch) as client,
        owner(client) as ui,
        client.websocket_connect("/ws/terminal") as term,
    ):
        target = pinned(ui, term)
        room = target["room_id"]
        old = reserve(ui, target)
        change(ui, "room_session_invite", **target, **CLAIM, error="stale_request")
        [pending] = snapshot(ui, room)["members"]
        expire(monkeypatch, pending["join_until"])
        new = reserve(ui, target)
        assert new["member_id"] != old["member_id"]
        assert [m["id"] for m in snapshot(ui, room)["members"]] == [new["member_id"]]


def test_joined_member_and_other_login_are_never_replaced(monkeypatch):
    with (
        server(monkeypatch) as client,
        owner(client) as ui,
        client.websocket_connect("/ws/terminal") as term,
    ):
        target = pinned(ui, term)
        room = target["room_id"]
        creds = reserve(ui, target)
        join(client, creds, CLAIM)
        code = snapshot(ui, room)["members"][0]["join_code"]
        change(
            ui,
            "room_session_confirm",
            room_id=room,
            member_id=creds["member_id"],
            code=code,
        )
        with member(client, creds):
            pass
        [joined] = snapshot(ui, room)["members"]
        assert joined["state"] == "joined"
        monkeypatch.setattr(session_chat, "time", lambda: 2**40)
        renew = CLAIM | dict(replace=creds["member_id"])
        change(ui, "room_session_invite", **target, **renew, error="stale_request")
        change(ui, "room_session_invite", **target, **CLAIM, error="stale_request")
        assert snapshot(ui, room)["members"] == [joined]
    # The digest of the inviting login has to match.
    member_ = dict(id="x", state="invited", invited_by="a", join_until=0)
    rooms = type("Rooms", (), dict(shared_owner_logins={"a", "c"}))()
    with pytest.raises(session_chat.Invalid):
        session_chat.replaceable(rooms, dict(members=[member_]), "x", "b")
    assert session_chat.replaceable(rooms, dict(members=[member_]), "x", "c")


def test_automatic_rejoin_keeps_the_name_and_sends_once(monkeypatch):
    with (
        server(monkeypatch) as client,
        owner(client) as ui,
        client.websocket_connect("/ws/terminal") as term,
    ):
        register(term)
        listing(ui, term, CLAUDE)
        saved = change(ui, "room_create", title="Already saved")
        room = saved["room_id"]
        ack = change(ui, "room_session_invite", room_id=room, attach=PICK)
        invitation(term, ack, CLAUDE)
        [pending] = snapshot(ui, room)["members"]
        aid = pending["terminal_agent_id"]
        data = dict(room_id=room, attach=PICK, agent_id=aid)
        renew = data | dict(replace=ack["member_id"])
        change(ui, "room_session_invite", **renew, error="stale_request")
        expire(monkeypatch, pending["join_until"])
        other = dict(CLAUDE, id="e" * 32, key="f" * 32)
        listing(ui, term, other)
        change(
            ui,
            "room_session_invite",
            **(renew | dict(attach=dict(PICK, key=other["key"]))),
            error="stale_request",
        )
        listing(ui, term, CLAUDE)
        change(
            ui,
            "room_session_invite",
            room_id=room,
            agent_id=aid,
            tab_id=DESIGN["id"],
            name=pending["name"],
            kind=pending["kind"],
            start_from="latest",
            replace=ack["member_id"],
            error="stale_request",
        )
        request = frame("room_session_invite", **renew)
        again = call(ui, request, ui=True)
        payload = invitation(term, again, CLAUDE)
        assert payload["member_id"] != ack["member_id"]
        assert call(ui, request, ui=True) == again
        change(ui, "room_session_invite", **renew, error="stale_request")
        [fresh] = snapshot(ui, room)["members"]
        assert fresh["id"] == again["member_id"]
        assert (fresh["name"], fresh["terminal_agent_id"]) == (pending["name"], aid)
        # The next frame the connector sees is a new request, not a second send.
        change(ui, "room_note", room_id=room, text="No further invitation")
        listing(
            ui,
            term,
            CLAUDE,
            session=GAMES | dict(tab_providers={DESIGN["id"]: "claude"}),
        )


def test_expired_invitation_does_not_block_the_picker(monkeypatch):
    with (
        server(monkeypatch) as client,
        owner(client) as ui,
        client.websocket_connect("/ws/terminal") as term,
    ):
        register(term)
        listing(ui, term, CLAUDE)
        first = change(ui, "room_create", title="First")
        ack = change(ui, "room_session_invite", room_id=first["room_id"], attach=PICK)
        invitation(term, ack, CLAUDE)
        change(
            ui,
            "room_session_invite",
            room_id=first["room_id"],
            attach=PICK,
            error="session_in_room",
        )
        [pending] = snapshot(ui, first["room_id"])["members"]
        expire(monkeypatch, pending["join_until"])
        again = change(ui, "room_session_invite", room_id=first["room_id"], attach=PICK)
        invitation(term, again, CLAUDE)
        [fresh] = snapshot(ui, first["room_id"])["members"]
        assert fresh["id"] == again["member_id"]
        assert fresh["terminal_agent_id"] == pending["terminal_agent_id"]


def test_expired_manual_invitation_renews_as_automatic_delivery(monkeypatch):
    with (
        server(monkeypatch) as client,
        owner(client) as ui,
        client.websocket_connect("/ws/terminal") as term,
    ):
        register(term)
        row = dict(CLAUDE, provider="codex")
        tabs = GAMES | dict(tab_providers={DESIGN["id"]: "codex"})
        listing(ui, term, row, session=tabs)
        saved = change(ui, "room_create", title="Saved", purpose="live", agent=TAB)
        target = dict(room_id=saved["room_id"], agent_id=saved["agent_id"])
        old = reserve(ui, target)
        [pending] = snapshot(ui, saved["room_id"])["members"]
        assert "attachment" not in pending
        expire(monkeypatch, pending["join_until"])
        ack = change(
            ui, "room_session_invite", **target, attach=PICK, replace=old["member_id"]
        )
        payload = invitation(term, ack, row)
        assert payload["member_id"] == ack["member_id"] != old["member_id"]
        [fresh] = snapshot(ui, saved["room_id"])["members"]
        assert fresh["attachment"]["id"] == row["id"]
        assert (fresh["name"], fresh["kind"]) == (pending["name"], pending["kind"])
        denied(client, **old, claim=CLAIM)


def test_another_login_cannot_renew_by_any_path(monkeypatch):
    member_ = dict(id="x", state="invited", invited_by="a", join_until=0)
    rooms = type("Rooms", (), dict(shared_owner_logins=set()))()
    assert session_chat.renewable(rooms, member_, "a")
    assert not session_chat.renewable(rooms, member_, "b")
    with (
        server(monkeypatch) as client,
        owner(client) as ui,
        client.websocket_connect("/ws/terminal") as term,
    ):
        target = pinned(ui, term)
        old = reserve(ui, target)
        [pending] = snapshot(ui, target["room_id"])["members"]
        expire(monkeypatch, pending["join_until"])
        main.hub.rooms.rooms[0]["members"][0]["invited_by"] = "someone-else"
        change(ui, "room_session_invite", **target, **CLAIM, error="stale_request")
        assert [m["id"] for m in snapshot(ui, target["room_id"])["members"]] == [
            old["member_id"]
        ]
