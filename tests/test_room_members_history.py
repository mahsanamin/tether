"""History bounds, stable identities, restart and revocation on live connections."""

import json
import os
import sqlite3
from uuid import uuid4

import pytest
from starlette.websockets import WebSocketDisconnect
from test_room_members import (
    MEMBER,
    SUGGESTION,
    call,
    change,
    denied,
    frame,
    invitation,
    invite,
    member,
    owner,
    server,
    snapshot,
    state,
)

from server import main


def texts(page: dict) -> list[str]:
    return [m["text"] for m in page["messages"]]


def test_start_points_are_frozen_and_read_cursors_survive_restart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with server(monkeypatch) as client, owner(client) as ui:
        room = change(ui, "room_create", title="History")["room_id"]
        other = change(ui, "room_create", title="Private")["room_id"]
        foreign = change(ui, "room_note", room_id=other, text="Elsewhere")["message_id"]
        ids = [
            change(ui, "room_note", room_id=room, text=str(i))["message_id"]
            for i in range(15)
        ]
        change(
            ui,
            "room_member_invite",
            room_id=room,
            **invitation(start_from=foreign),
            error="invalid_start_from",
        )
        selected = invite(ui, room, start_from=ids[11])
        recent = invite(ui, room, "Reporter", start_from="recent", kind="claude")
        latest = invite(ui, room, "Observer")
        after = change(ui, "room_note", room_id=room, text="After invite")["message_id"]
        with (
            member(client, selected) as a,
            member(client, recent) as b,
            member(client, latest) as c,
        ):
            for wrong in (ids[10], foreign, [], False, "", str(uuid4())):
                call(a, frame("room_read", after=wrong), error="invalid_cursor")
            for limit in (True, -1, 0, 21, 1.1, "2", None):
                call(a, frame("room_read", limit=limit), error="invalid_request")
            call(a, frame("room_read", room_id=other), error="invalid_request")
            first = call(a, frame("room_read", limit=2))
            assert texts(first) == ["11", "12"]
            assert first["has_more"] and first["cursor"] == ids[12]
            assert set(first["messages"][0]) == {
                "id",
                "author",
                "author_id",
                "author_kind",
                "text",
                "at",
            }
            assert texts(call(a, frame("room_read", after=None, limit=1))) == ["11"]
            page = call(b, frame("room_read"))
            assert texts(page) == [str(i) for i in range(3, 15)]
            assert page["has_more"] and page["cursor"] == ids[14]
            call(c, frame("room_read", after=ids[14]), error="invalid_cursor")
            assert texts(call(c, frame("room_read"))) == ["After invite"]
            current = snapshot(ui, room)
            assert current["read_id"] is None
            assert [m["read_id"] for m in current["members"]] == [
                ids[12],
                ids[14],
                after,
            ]
        change(ui, "room_note", room_id=room, text="Disconnected")
        assert not main.hub.rooms.member_sockets

    with (
        server(monkeypatch) as client,
        client.websocket_connect(MEMBER) as a,
        member(client, recent) as b,
        member(client, latest) as c,
    ):
        join = call(a, frame("room_join", **selected))
        assert join["member"]["read_id"] == ids[12]
        page = call(a, frame("room_read"))
        assert texts(page) == ["13", "14", "After invite", "Disconnected"]
        assert not page["has_more"]
        empty = call(a, frame("room_read", after=page["cursor"]))
        assert not empty["messages"] and empty["cursor"] == page["cursor"]
        assert texts(call(b, frame("room_read"))) == ["After invite", "Disconnected"]
        assert texts(call(c, frame("room_read"))) == ["Disconnected"]


def test_expired_start_and_cursor_only_reveal_retained_messages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with server(monkeypatch) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Retention")["room_id"]
        change(ui, "room_note", room_id=room, text="Hidden")
        start = change(ui, "room_note", room_id=room, text="First")["message_id"]
        creds = invite(ui, room, start_from=start)
        with member(client, creds) as ws:
            assert texts(call(ws, frame("room_read"))) == ["First"]
            old = frame("room_post", text="Old")
            call(ws, old)
            for i in range(101):
                change(ui, "room_note", room_id=room, text=str(i))
            call(ws, old, error="stale_request")
            call(ws, frame("room_read", after=start), error="invalid_cursor")
            page = call(ws, frame("room_read", limit=20))
            assert texts(page) == [str(i) for i in range(1, 21)]
            assert page["has_more"]
            assert len(snapshot(ui, room)["messages"]) == 100
            for _ in range(2):
                call(ws, frame("room_post", text="🍊" * 32768))
            page = call(
                ws, frame("room_read", after=snapshot(ui, room)["messages"][-3]["id"])
            )
            assert len(page["messages"]) == 1 and page["has_more"]
            assert len(texts(page)[0]) == 32768


def test_receipts_are_scoped_across_restart_and_member_departure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with server(monkeypatch) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Names")["room_id"]
        first = invite(ui, room)
        second = invite(ui, room, "Writer")
        post = frame("room_post", text="Member")
        rid = post["payload"]["request_id"]
        change(ui, "room_note", room_id=room, request_id=rid, text="Note")
        with member(client, first) as a, member(client, second) as b:
            ack = call(a, post)
            assert call(a, post) == ack
            call(
                a,
                frame("room_post", text="Changed", request_id=rid),
                error="stale_request",
            )
            call(a, frame("room_leave", request_id=rid), error="stale_request")
            assert call(b, post)["message_id"] != ack["message_id"]
            public = call(b, frame("room_read"))["messages"]
            assert [m["author"] for m in public] == ["You", "Reader", "Writer"]
            assert [m["author_id"] for m in public] == [
                "owner",
                first["member_id"],
                second["member_id"],
            ]
            assert [m["author_kind"] for m in public] == ["owner", "member", "member"]
            assert all(m["agent_id"] is None for m in snapshot(ui, room)["messages"])
            call(a, frame("room_request_agent", **SUGGESTION))

    with server(monkeypatch) as client, owner(client) as ui:
        with member(client, first) as a, member(client, first) as peer:
            assert call(a, post) == ack
            assert len(snapshot(ui, room)["messages"]) == 3
            assert snapshot(ui, room)["agent_requests"]
            call(a, frame("room_leave"))
            for ws in (a, peer):
                with pytest.raises(WebSocketDisconnect):
                    ws.receive_json()
        denied(client, **first)
        saved = snapshot(ui, room)
        assert not saved["agent_requests"] and len(saved["members"]) == 1
        assert saved["messages"][1]["author_id"] == first["member_id"]
        replacement = invite(ui, room)
        assert replacement["member_id"] != first["member_id"]
        denied(client, **{**replacement, "secret": first["secret"]})
        with member(client, replacement) as fresh:
            assert not call(fresh, frame("room_read"))["messages"]
            assert call(fresh, post)["message_id"] != ack["message_id"]


@pytest.mark.parametrize("remove", ["room_member_revoke", "room_delete"])
def test_revocation_invalidates_all_sockets_and_invite_replays(
    monkeypatch: pytest.MonkeyPatch, remove: str
) -> None:
    with server(monkeypatch) as client, owner(client) as ui:
        fields = invitation()
        create = frame("room_create", title="Revoked", member=fields)
        ack = call(ui, create, ui=True)
        room = ack["room_id"]
        ids = dict(room_id=room, member_id=ack["member_id"])
        creds = dict(**ids, secret=fields["secret"])
        with member(client, creds) as a, member(client, creds) as b:
            call(a, frame("room_post", text="Before"))
            call(a, frame("room_request_agent", **SUGGESTION))
            change(
                ui,
                remove,
                **(ids if remove == "room_member_revoke" else dict(room_id=room)),
            )
            for ws in (a, b):
                with pytest.raises(WebSocketDisconnect):
                    ws.receive_json()
        assert not main.hub.rooms.member_sockets
        call(ui, create, ui=True, error="stale_request")
        if remove == "room_member_revoke":
            saved = snapshot(ui, room)
            assert not saved["members"] and not saved["agent_requests"]
        else:
            assert not state(ui)["rooms"]
    with server(monkeypatch) as client, owner(client) as ui:
        denied(client, **creds)
        change(ui, "room_create", title="Reuse", member=fields, error="invalid_member")
        call(ui, create, ui=True, error="stale_request")


def test_closed_archived_and_restored_history(monkeypatch: pytest.MonkeyPatch) -> None:
    with server(monkeypatch) as client, owner(client) as ui:
        room = change(ui, "room_create", title="History")["room_id"]
        creds = invite(ui, room)
        post = frame("room_post", text="Before")
        with member(client, creds) as ws:
            ack = call(ws, post)
            change(ui, "room_close", room_id=room, expected_revision=0)
            with pytest.raises(WebSocketDisconnect):
                ws.receive_json()
        for revision, transition in enumerate(
            ("room_archive", "room_restore", "room_reopen"), 1
        ):
            before = snapshot(ui, room)
            denied(client, **creds)
            change(ui, "room_note", room_id=room, text="Closed", error="room_closed")
            change(
                ui,
                "room_member_revoke",
                room_id=room,
                member_id=creds["member_id"],
                error="room_closed",
            )
            change(
                ui,
                "room_member_invite",
                room_id=room,
                **invitation("Next"),
                error="room_closed",
            )
            assert snapshot(ui, room) == before
            change(ui, transition, room_id=room, expected_revision=revision)
        with member(client, creds) as ws:
            assert call(ws, post) == ack
            assert texts(call(ws, frame("room_read"))) == ["Before"]


def test_old_room_and_receipt_upgrade_without_guessing_authors_from_new_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with server(monkeypatch) as client, owner(client) as ui:
        create = frame("room_create", title="Old")
        receipt = call(ui, create, ui=True)
    room = receipt["room_id"]
    old_agent = str(uuid4())
    messages = [
        dict(
            id=str(uuid4()),
            author=name,
            text="Past",
            agent_id=old_agent,
            at="2025-01-01T00:00:00Z",
        )
        for name in ("You", "Reader")
    ]
    legacy = dict(id=room, title="Old", agents=[], messages=messages)
    with sqlite3.connect(os.environ["TETHER_DB"]) as db:
        db.execute(
            "UPDATE room_records SET body=? WHERE kind='room' AND id=?",
            (json.dumps(legacy), room),
        )
    with server(monkeypatch) as client, owner(client) as ui:
        assert call(ui, create, ui=True) == receipt
        saved = snapshot(ui, room)
        assert not saved["members"] and not saved["agent_requests"]
        creds = invite(ui, room, start_from="recent")
        with member(client, creds) as ws:
            call(ws, frame("room_post", text="Present"))
            history = call(ws, frame("room_read"))["messages"]
            assert [(m["author_kind"], m["author_id"]) for m in history] == [
                ("owner", "owner"),
                ("agent", old_agent),
                ("member", creds["member_id"]),
            ]
