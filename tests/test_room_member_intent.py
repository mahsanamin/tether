"""A statement belongs to one membership and never joins the conversation."""

import asyncio
import json
import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from starlette.testclient import WebSocketTestSession as WS
from starlette.websockets import WebSocketDisconnect
from test_room_member_disconnect import Member, create
from test_room_member_waits import broadcasts
from test_room_members import (
    AGENT,
    MEMBER,
    call,
    change,
    denied,
    frame,
    invite,
    member,
    owner,
    register,
    server,
    snapshot,
    state,
)
from test_room_members_controls import quiet_connector
from test_rooms import peers

from server import main, protocol
from server.room_members_ws import serve


def records() -> list[tuple]:
    with sqlite3.connect(os.environ["TETHER_DB"]) as db:
        return db.execute("SELECT * FROM room_records ORDER BY rowid").fetchall()


def inspect_intent(ws: WS, creds: dict) -> dict | None:
    reply = call(ws, frame("room_intent"))
    assert reply.keys() == {"request_id", "room_id", "member_id", "intent"}
    assert reply["room_id"] == creds["room_id"]
    assert reply["member_id"] == creds["member_id"]
    return reply["intent"]


def test_private_statement_does_not_change_work_history_waits_or_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with (
        server(monkeypatch, legacy=True) as client,
        owner(client) as ui,
        owner(client) as other,
        client.websocket_connect("/ws/terminal") as connector,
    ):
        register(connector)
        made = change(ui, "room_create", title="Work", intent="Owner plan", agent=AGENT)
        room = made["room_id"]
        first, second = invite(ui, room), invite(ui, room, "Writer")
        pending = invite(ui, room, "Pending")
        private = "@Blue [NEEDS_INPUT] <a href='https://example.org'>$(run)</a>"
        with member(client, first) as a, member(client, second) as b:
            call(a, frame("room_read", wait_mode="mentions"))
            change(ui, "room_note", room_id=room, text="A note")
            before = snapshot(ui, room)
            assert before["member_intents"] == []
            discovery = state(other)
            assert "room_intent" not in discovery["features"]
            assert "intent_status" not in str(discovery)
            assert inspect_intent(a, first) is None
            write = frame("room_intent", text=f"  {private}  ")
            ack = call(a, write)
            assert ack == dict(
                request_id=write["payload"]["request_id"],
                room_id=room,
                member_id=first["member_id"],
                at=ack["at"],
            )
            assert datetime.fromisoformat(ack["at"]).tzinfo == UTC
            mine = dict(text=private, at=ack["at"])
            assert inspect_intent(a, first) == mine
            expected = dict(
                before, member_intents=[dict(member_id=ack["member_id"], **mine)]
            )
            other.send_json(frame("rooms_list", features=True))
            event = other.receive_json()
            assert event["type"] == "rooms_state"
            assert event["payload"] == {"rooms": [expected]}
            assert snapshot(ui, room) == expected
            assert inspect_intent(b, second) is None
            with client.websocket_connect(MEMBER) as old:
                join = call(old, frame("room_join", **second))
                assert join.pop("intent_status") is join.pop("wait_status") is True
                replies = [
                    join,
                    call(old, frame("room_agents")),
                    call(old, frame("room_read")),
                ]
                assert [m["text"] for m in replies[-1]["messages"]] == ["A note"]
                for hidden in (
                    private,
                    first["member_id"],
                    pending["secret"],
                    "Owner plan",
                    AGENT["project"],
                    "member_intents",
                    "intent_status",
                ):
                    assert hidden not in json.dumps(replies)
            call(a, frame("room_pause", agent_id=made["agent_id"]), error="forbidden")
            assert not main.hub.rooms.runs
            with sqlite3.connect(os.environ["TETHER_DB"]) as db:
                assert not db.execute("SELECT 1 FROM tasks").fetchone()
            quiet_connector(connector)
            change(ui, "room_send", room_id=room, agent_id=made["agent_id"], text="Go")
            run = connector.receive_json()
            assert run["type"] == "room_run"
            assert run["payload"]["context"] == [dict(author="You", text="A note")]
            assert private not in str(run) and "intent" not in str(run)


def test_retries_are_scoped_to_one_identity_and_never_restore_old_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with server(monkeypatch) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Retries")["room_id"]
        first, second = invite(ui, room), invite(ui, room, "Second")
        rid = str(uuid4())
        change(ui, "room_note", room_id=room, text="Independent", request_id=rid)
        write = frame("room_intent", request_id=rid, text="  First job ")
        with (
            member(client, first) as a,
            member(client, first) as peer,
            member(client, second) as b,
        ):
            ack = call(a, write)
            other = call(b, frame("room_intent", request_id=rid, text="Other job"))
            assert other["member_id"] == second["member_id"]
            assert len(snapshot(ui, room)["member_intents"]) == 2
            peer.send_json(write)
            retry = peer.receive_json()
            assert retry["payload"] == ack and "_intent_id" not in retry
            same = frame("room_intent", text="First job")
            unchanged = call(peer, same)
            assert unchanged["at"] == ack["at"]
            assert call(a, same) == unchanged
            for msg in (
                frame("room_intent", request_id=rid, text="Later job"),
                frame("room_intent", request_id=rid, text=""),
                frame("room_post", request_id=rid, text="First job"),
                frame("room_leave", request_id=rid),
            ):
                call(a, msg, error="stale_request")
            assert not broadcasts(ui)
            # Separate writes can have the same wall clock timestamp.
            monkeypatch.setattr(protocol, "now_iso", lambda: ack["at"])
            newer = call(peer, frame("room_intent", text="Later job"))
            call(a, write, error="stale_request")
            call(a, same, error="stale_request")
            call(
                a,
                frame("room_intent", request_id=rid, text="Later job"),
                error="stale_request",
            )
            assert inspect_intent(a, first) == dict(text="Later job", at=newer["at"])
            clear = frame("room_intent", text="")
            cleared = call(a, clear)
            assert cleared == dict(
                room_id=room,
                member_id=first["member_id"],
                request_id=clear["payload"]["request_id"],
                at=None,
            )
            assert inspect_intent(peer, first) is None
            assert snapshot(ui, room)["member_intents"] == [
                dict(member_id=second["member_id"], text="Other job", at=other["at"])
            ]
            assert call(peer, clear) == cleared
            assert call(peer, frame("room_intent", text=""))["at"] is None
            assert not broadcasts(ui)
            call(a, frame("room_intent", text="Final job"))
            call(peer, clear, error="stale_request")
            assert inspect_intent(peer, first)["text"] == "Final job"
            assert inspect_intent(b, second)["text"] == "Other job"
        rows = records()
        assert "First job" not in str(rows) and "Later job" not in str(rows)
        for kind, _, body in rows:
            if kind.startswith("member_receipt:"):
                assert json.loads(body)["payload"].keys() == {
                    "request_id",
                    "room_id",
                    "member_id",
                    "at",
                }
                assert "job" not in body and "text" not in body


def test_only_literal_empty_clears_and_limits_count_unicode_code_points(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with server(monkeypatch) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Input")["room_id"]
        creds = invite(ui, room)
        with member(client, creds) as ws:
            text = "🦊" * 297 + "👩\u200d💻"
            ack = call(ws, frame("room_intent", text="\u3000" + text + " "))
            before = snapshot(ui, room)
            rows = records()
            for value in (
                None,
                False,
                0,
                [],
                {},
                "  \u00a0",
                text + "x",
                "a\n",
                "\tb",
                "a\rb",
                "\x00",
                "\x1b[0m",
                "x\x7f",
                "\x85",
                "x\x9f",
                "\u2028x",
                "x\u2029",
                "\ud800",
                "\udfff",
                "x\u061c",
                "\u200e",
                "\u200f",
                "x\u202a",
                "x\u202e",
                "\u2066",
                "\u2069",
            ):
                msg = frame("room_intent", text=value)
                # Transmit escaped surrogates as JSON, never as raw UTF-8.
                ws.send_text(json.dumps(msg))
                result = ws.receive_json()
                assert result["type"] == "room_error", repr(value)
                assert result["payload"]["code"] == "invalid_request"
                assert result["payload"]["request_id"] == msg["payload"]["request_id"]
            assert inspect_intent(ws, creds) == dict(text=text, at=ack["at"])
            assert records() == rows
            assert not broadcasts(ui)
            assert snapshot(ui, room) == before


def test_only_the_joined_socket_can_inspect_or_change_its_statement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with server(monkeypatch) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Access")["room_id"]
        first, second = invite(ui, room), invite(ui, room, "Second")
        denied(client, **dict(first, secret=second["secret"]))
        denied(client, **first, intent_status=True)
        with client.websocket_connect(MEMBER) as stranger:
            refusal = call(
                stranger, frame("room_intent", **first), error="unauthorized"
            )
            assert refusal.keys() == {"request_id", "code", "message"}
        with member(client, first) as a, member(client, second) as b:
            write = frame("room_intent", text="First statement")
            ack = call(a, write)
            change(
                ui,
                "room_intent",
                room_id=room,
                member_id=first["member_id"],
                text="Override",
                error="any",
            )
            before = snapshot(ui, room)
            rows = records()
            for extra in (
                dict(member_id=first["member_id"]),
                dict(room_id=room),
                dict(secret=first["secret"]),
                dict(lead=True),
                dict(wait_mode="all"),
                dict(intent_status=True),
                dict(at=ack["at"]),
                dict(intent="Overridden"),
                dict(file_id=str(uuid4())),
            ):
                for payload in (extra, dict(extra, text="Overridden")):
                    error = call(
                        b, frame("room_intent", **payload), error="invalid_request"
                    )
                    assert error.keys() == {"request_id", "code", "message"}
            call(
                a,
                frame("room_intent", request_id=ack["request_id"]),
                error="stale_request",
            )
            call(
                a,
                frame("room_intent", **write["payload"], member_id=second["member_id"]),
                error="stale_request",
            )
            assert inspect_intent(b, second) is None
            assert inspect_intent(a, first)["text"] == "First statement"
            assert snapshot(ui, room) == before and records() == rows


def test_racing_connections_share_one_receipt(monkeypatch: pytest.MonkeyPatch) -> None:
    with server(monkeypatch) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Race")["room_id"]
        creds = invite(ui, room)
        with member(client, creds) as a, member(client, creds) as b:
            state(ui)
            rid = str(uuid4())
            a.send_json(frame("room_intent", request_id=rid, text="A"))
            b.send_json(frame("room_intent", request_id=rid, text="B"))
            replies = [a.receive_json(), b.receive_json()]
            assert sorted(r["type"] for r in replies) == ["room_ack", "room_error"]
            winner = int(replies[0]["type"] == "room_error")
            assert replies[1 - winner]["payload"]["code"] == "stale_request"
            at = replies[winner]["payload"]["at"]
            expected = dict(text="AB"[winner], at=at)
            assert inspect_intent(a, creds) == inspect_intent(b, creds) == expected
            assert len(broadcasts(ui)) == 1
            assert snapshot(ui, room)["member_intents"] == [
                dict(member_id=creds["member_id"], **expected)
            ]


@pytest.mark.parametrize("text", ["Replacement", ""])
def test_failed_receipt_preserves_memory_and_storage(tmp_path: Path, text: str) -> None:
    async def check() -> None:
        async with asyncio.timeout(5), peers(tmp_path / "db") as (hub, ui, other, _):
            creds = await create(hub, ui)
            ws = Member()
            session = asyncio.create_task(serve(hub.rooms, ws))
            await ws.call(frame("room_join", **creds))
            await ws.call(frame("room_intent", text="Original"))
            await hub.ui_message(ui, frame("rooms_list"))
            before = ui.room
            other.frames.clear()
            db = hub.db.conn
            query = "SELECT * FROM room_records ORDER BY rowid"
            rows = await db.execute_fetchall(query)
            await db.execute(
                "CREATE TEMP TRIGGER refuse BEFORE INSERT ON room_records "
                "WHEN NEW.kind LIKE 'member_receipt:%' "
                "BEGIN SELECT RAISE(ABORT, 'refused'); END"
            )
            write = frame("room_intent", text=text)
            ws.incoming.put_nowait(json.dumps(write))
            with pytest.raises(sqlite3.IntegrityError, match="refused"):
                await session
            assert await db.execute_fetchall(query) == rows
            await hub.ui_message(ui, frame("rooms_list"))
            assert ui.room == before and not other.frames
            assert write["payload"]["request_id"] not in str(ws.frames)

    asyncio.run(check())


def test_old_member_restart_closed_room_and_authentication_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with server(monkeypatch) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Old", intent="Owner work")["room_id"]
        creds = invite(ui, room)
        with member(client, creds):
            pass
    # An older joined record has no statement, even when the room has an intent.
    with sqlite3.connect(os.environ["TETHER_DB"]) as db:
        body = json.loads(
            db.execute("SELECT body FROM room_records WHERE kind='room'").fetchone()[0]
        )
        body["members"][0].pop("intent", None)
        db.execute(
            "UPDATE room_records SET body=? WHERE kind='room'", (json.dumps(body),)
        )
    write = frame("room_intent", text="Retained statement")
    with (
        server(monkeypatch) as client,
        member(client, creds) as ws,
        owner(client) as ui,
    ):
        assert inspect_intent(ws, creds) is None
        assert snapshot(ui, room)["member_intents"] == []
        ack = call(ws, write)
        mine = dict(text=write["payload"]["text"], at=ack["at"])
        expected = [dict(member_id=creds["member_id"], **mine)]
    saved = next(json.loads(body) for kind, _, body in records() if kind == "room")
    assert "member_intents" not in saved
    assert saved["members"][0]["intent"]["text"] == mine["text"]
    for token in ("", "change-me"):
        with server(monkeypatch, token=token) as client, owner(client) as ui:
            denied(client, **creds)
            hidden = snapshot(ui, room)
            assert "member_intents" not in hidden and mine["text"] not in str(hidden)
            assert hidden["intent"] == "Owner work"
            change(ui, "room_note", room_id=room, text="Unrelated")
            broadcast = ui.receive_json()["payload"]
            assert "member_intents" not in str(broadcast) and mine["text"] not in str(
                broadcast
            )
    with server(monkeypatch) as client, owner(client) as ui:
        assert snapshot(ui, room)["member_intents"] == expected
        with member(client, creds) as ws:
            assert call(ws, write) == ack
            assert inspect_intent(ws, creds) == mine
            change(ui, "room_close", room_id=room, expected_revision=0)
            with pytest.raises(WebSocketDisconnect):
                ws.receive_json()
        denied(client, **creds)
        assert snapshot(ui, room)["member_intents"] == expected
        change(ui, "room_reopen", room_id=room, expected_revision=1)
        with member(client, creds) as ws:
            assert inspect_intent(ws, creds) == mine
            call(ws, frame("room_intent", text=""))
    with server(monkeypatch) as client, member(client, creds) as ws:
        assert inspect_intent(ws, creds) is None
        call(ws, write, error="stale_request")
        assert mine["text"] not in str(records())


@pytest.mark.parametrize("leave", [True, False])
def test_losing_access_removes_the_statement_even_if_the_name_is_reused(
    monkeypatch: pytest.MonkeyPatch, leave: bool
) -> None:
    with server(monkeypatch) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Names")["room_id"]
        first, second = invite(ui, room), invite(ui, room, "Second")
        with (
            member(client, first) as a,
            member(client, first) as peer,
            member(client, second) as b,
        ):
            ack = call(a, frame("room_intent", text="Removed statement"))
            kept = call(b, frame("room_intent", text="Retained statement"))
            if leave:
                call(a, frame("room_leave"))
            else:
                change(
                    ui, "room_member_revoke", room_id=room, member_id=first["member_id"]
                )
            for socket in (a, peer):
                with pytest.raises(WebSocketDisconnect):
                    socket.receive_json()
            assert snapshot(ui, room)["member_intents"] == [
                dict(
                    member_id=second["member_id"],
                    text="Retained statement",
                    at=kept["at"],
                )
            ]
            assert "Removed statement" not in str(records())
            replacement = invite(ui, room)
    with server(monkeypatch) as client, owner(client) as ui:
        denied(client, **first)
        denied(client, **dict(replacement, secret=first["secret"]))
        with member(client, replacement) as fresh:
            assert inspect_intent(fresh, replacement) is None
            call(
                fresh, frame("room_intent", request_id=ack["request_id"], text="Fresh")
            )
            assert inspect_intent(fresh, replacement)["text"] == "Fresh"
            assert first["member_id"] not in str(snapshot(ui, room))
