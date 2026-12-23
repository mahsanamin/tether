"""Only successful, explicit member reads report a wait to the room owner."""

import asyncio
import json
import os
import sqlite3
from pathlib import Path
from uuid import uuid4

import pytest
from starlette.testclient import WebSocketTestSession as WS
from starlette.websockets import WebSocketDisconnect
from test_room_member_disconnect import Member, create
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
from test_rooms import peers

from server.room_members_ws import MAX_FRAME, serve


def broadcasts(ui: WS) -> list[list[dict]]:
    """A requested feature list follows all earlier broadcasts on this socket."""
    ui.send_json(frame("rooms_list", features=True))
    updates = []
    while True:
        event = ui.receive_json()
        assert event["type"] == "rooms_state"
        payload = event["payload"]
        if "features" in payload:
            return updates
        updates.append(payload["rooms"][0]["member_waits"])


def test_refused_reads_cannot_start_change_or_clear_a_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with server(monkeypatch) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Read")["room_id"]
        creds = invite(ui, room)
        denied(client, **creds, wait_mode="all")
        with client.websocket_connect(MEMBER) as stranger:
            call(stranger, frame("room_read", wait_mode="all"), error="unauthorized")
        with member(client, creds) as ws:
            change(ui, "room_note", room_id=room, text="First")
            before = snapshot(ui, room)
            assert before["member_waits"] == []
            for mode in (None, False, 1, [], {}, "", "All", "mentions ", "other"):
                call(ws, frame("room_read", wait_mode=mode), error="invalid_request")
            call(ws, frame("room_agents", wait_mode="all"), error="forbidden")
            call(
                ws,
                frame("room_read", wait_mode="all", limit=0),
                error="invalid_request",
            )
            assert not broadcasts(ui)
            assert snapshot(ui, room) == before
            call(ws, frame("room_read", wait_mode="mentions"))
            change(ui, "room_note", room_id=room, text="Next")
            waiting = snapshot(ui, room)
            assert waiting["member_waits"] == [
                dict(member_id=creds["member_id"], mode="mentions")
            ]
            for extra in ({}, {"wait_mode": "all"}):
                query = frame("room_read", after=str(uuid4()), **extra)
                call(ws, query, error="invalid_cursor")
            for extra in (dict(wait_mode=None), dict(room_id=room), dict(limit=True)):
                call(ws, frame("room_read", **extra), error="invalid_request")
            assert not broadcasts(ui)
            assert snapshot(ui, room) == waiting


def test_each_socket_owns_its_wait_and_only_visible_changes_broadcast(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with server(monkeypatch) as client, owner(client) as ui, owner(client) as other:
        room = change(ui, "room_create", title="Poll")["room_id"]
        creds = invite(ui, room)
        mentions = [dict(member_id=creds["member_id"], mode="mentions")]
        everyone = [dict(member_id=creds["member_id"], mode="all")]
        with member(client, creds) as a, member(client, creds) as b:
            state(ui)
            call(a, frame("room_read", wait_mode="mentions"))
            assert broadcasts(ui) == [mentions]
            call(a, frame("room_read", wait_mode="mentions"))
            call(b, frame("room_read", wait_mode="mentions"))
            call(a, frame("room_read"))
            assert not broadcasts(ui)
            call(a, frame("room_read", wait_mode="all"))
            call(b, frame("room_read", wait_mode="all"))
            call(b, frame("room_read", wait_mode="mentions"))
            assert broadcasts(ui) == [everyone]
            assert snapshot(other, room)["member_waits"] == everyone
            call(a, frame("room_read"))
            assert broadcasts(ui) == [mentions]
            call(b, frame("room_read"))
            call(b, frame("room_read"))
            assert broadcasts(ui) == [[]]
            assert snapshot(other, room)["member_waits"] == []


def test_disconnect_falls_back_to_the_remaining_wait_then_clears_the_last(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with server(monkeypatch) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Disconnect")["room_id"]
        creds = invite(ui, room)
        with member(client, creds) as first:
            call(first, frame("room_read", wait_mode="mentions"))
            with member(client, creds) as second:
                call(second, frame("room_read", wait_mode="all"))
                with member(client, creds) as third:
                    call(third, frame("room_read", wait_mode="all"))
                    state(ui)
                assert not broadcasts(ui)
            assert broadcasts(ui) == [
                [dict(member_id=creds["member_id"], mode="mentions")]
            ]
        assert broadcasts(ui) == [[]]
        with member(client, creds):
            assert snapshot(ui, room)["member_waits"] == []


def test_scans_keep_page_bounds_and_cursor_but_never_save_or_export_waits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def records() -> list[tuple]:
        with sqlite3.connect(os.environ["TETHER_DB"]) as db:
            return db.execute("SELECT * FROM room_records ORDER BY rowid").fetchall()

    with (
        server(monkeypatch) as client,
        owner(client) as ui,
        client.websocket_connect("/ws/terminal") as connector,
    ):
        register(connector)
        created = change(ui, "room_create", title="Scan", agent=AGENT)
        room = created["room_id"]
        creds = invite(ui, room)
        ids = [
            change(ui, "room_note", room_id=room, text="🍊" * 32768)["message_id"]
            for _ in range(2)
        ]
        with member(client, creds) as ws:
            state(ui)
            wait = [dict(member_id=creds["member_id"], mode="mentions")]
            for i, message_id in enumerate(ids):
                page = call(ws, frame("room_read", wait_mode="mentions"))
                assert page["cursor"] == message_id
                assert page["has_more"] is (i == 0)
                assert len(page["messages"]) == 1
                assert broadcasts(ui) == [wait]
            saved = records()
            call(ws, frame("room_read", wait_mode="all"))
            call(ws, frame("room_read", after=None))
            assert records() == saved
            call(ws, frame("room_read", wait_mode="mentions"))
            with client.websocket_connect(MEMBER) as older:
                join = call(older, frame("room_join", **creds))
                assert join.pop("wait_status") is True
                plain = call(older, frame("room_read"))
                assert plain["cursor"] == ids[-1] and not plain["messages"]
                agents = call(older, frame("room_agents"))
            assert snapshot(ui, room)["member_waits"] == wait
            change(
                ui, "room_send", room_id=room, agent_id=created["agent_id"], text="Go"
            )
            run = connector.receive_json()
            assert run["type"] == "room_run"
            private = (page, plain, agents, join, run, records())
            for key in ("wait_status", "wait_mode", "member_waits", "mentions"):
                assert key not in str(private)
    with server(monkeypatch) as client, owner(client) as ui:
        restored = snapshot(ui, room)
        assert restored["member_waits"] == []
        assert restored["members"][0]["read_id"] == ids[-1]
    with server(monkeypatch, token="") as client, owner(client) as ui:
        assert "member_waits" not in snapshot(ui, room)
        denied(client, **creds)


@pytest.mark.parametrize("leave", [True, False])
def test_access_loss_clears_only_the_target_members_sockets(
    monkeypatch: pytest.MonkeyPatch, leave: bool
) -> None:
    with server(monkeypatch) as client, owner(client) as ui:
        room = change(ui, "room_create", title="First")["room_id"]
        other = change(ui, "room_create", title="Second")["room_id"]
        first, second = invite(ui, room), invite(ui, room, "Writer")
        remote = invite(ui, other)
        with (
            member(client, first) as a,
            member(client, first) as b,
            member(client, second) as c,
            member(client, remote) as d,
        ):
            for ws in (a, b, c, d):
                call(ws, frame("room_read", wait_mode="all"))
            assert snapshot(ui, room)["member_waits"] == [
                dict(member_id=creds["member_id"], mode="all")
                for creds in (first, second)
            ]
            if leave:
                call(a, frame("room_leave"))
            else:
                change(
                    ui, "room_member_revoke", room_id=room, member_id=first["member_id"]
                )
            for ws in (a, b):
                with pytest.raises(WebSocketDisconnect):
                    ws.receive_json()
            denied(client, **first)
            with member(client, invite(ui, room)):
                assert snapshot(ui, room)["member_waits"] == [
                    dict(member_id=second["member_id"], mode="all")
                ]
            assert snapshot(ui, other)["member_waits"] == [
                dict(member_id=remote["member_id"], mode="all")
            ]


@pytest.mark.parametrize(
    "end",
    ["cancel", "cancel_at_lock", "send_error", "save_error", "invalid", "oversize"],
)
def test_abnormal_exit_drops_the_wait_before_close(tmp_path: Path, end: str) -> None:
    async def check() -> None:
        async with asyncio.timeout(5), peers(tmp_path / "db") as (hub, ui, other, _):
            creds = await create(hub, ui)
            ws = Member()
            session = asyncio.create_task(serve(hub.rooms, ws))
            await ws.call(frame("room_join", **creds))
            await ws.call(frame("room_read", wait_mode="mentions"))
            await hub.ui_message(
                ui, frame("room_note", room_id=creds["room_id"], text="New")
            )
            assert other.room["member_waits"] == [
                dict(member_id=creds["member_id"], mode="mentions")
            ]
            other.frames.clear()
            if end in ("cancel", "cancel_at_lock"):
                ws.release.set()
                async with hub.rooms.lock:
                    if end == "cancel_at_lock":
                        ws.received.clear()
                        ws.incoming.put_nowait("{")
                        await ws.received.wait()
                    session.cancel()
                    if end == "cancel_at_lock":
                        # A disconnect can cancel the same blocked handler again.
                        await asyncio.sleep(0)
                        session.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await session
                assert ws.codes == ([1008] if end == "cancel_at_lock" else [])
            elif end == "send_error":
                ws.failed = True
                ws.incoming.put_nowait(
                    json.dumps(
                        frame(
                            "room_read",
                            wait_mode="all",
                            after=ui.room["messages"][-1]["id"],
                        )
                    )
                )
                await session
            elif end == "save_error":
                await hub.db.conn.execute(
                    "CREATE TEMP TRIGGER refuse BEFORE INSERT ON room_records "
                    "BEGIN SELECT RAISE(ABORT, 'test'); END"
                )
                ws.incoming.put_nowait(json.dumps(frame("room_read", wait_mode="all")))
                with pytest.raises(sqlite3.IntegrityError):
                    await session
            else:
                ws.incoming.put_nowait(
                    "{" if end == "invalid" else "x" * (MAX_FRAME + 1)
                )
                await ws.closing.wait()
                assert ws.codes == [1008 if end == "invalid" else 1009]
                assert not session.done() and not hub.rooms.lock.locked()
                assert not other.room["member_waits"]
                ws.release.set()
                await session
            assert not hub.rooms.member_sockets
            assert len(other.frames) == 1 and not other.room["member_waits"]
            assert other.room["members"][0]["read_id"] is None

    asyncio.run(check())


@pytest.mark.parametrize("action", ["room_read", "room_leave", "invalid_frame"])
def test_cancellation_during_the_last_update_reaches_both_owners(
    tmp_path: Path, action: str
) -> None:
    async def check() -> None:
        async with asyncio.timeout(5), peers(tmp_path / "db") as (hub, ui, other, _):
            creds = await create(hub, ui)
            ws = Member()
            ws.release.set()
            session = asyncio.create_task(serve(hub.rooms, ws))
            await ws.call(frame("room_join", **creds))
            await ws.call(frame("room_read", wait_mode="all"))
            await hub.ui_message(ui, frame("rooms_list"))
            assert other.room["member_waits"]
            sending, release = asyncio.Event(), asyncio.Event()
            send = other.send_text

            async def delayed(data: str) -> None:
                sending.set()
                await release.wait()
                await send(data)

            other.send_text = delayed
            if action == "invalid_frame":
                ws.incoming.put_nowait("{")
            else:
                await ws.call(frame(action))
            await sending.wait()
            session.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await session
            assert ui.room["member_waits"] == other.room["member_waits"] == []
            assert not hub.rooms.member_sockets

    asyncio.run(check())


@pytest.mark.parametrize("action", ["room_close", "room_archive", "room_delete"])
def test_a_slow_close_cannot_hold_a_wait_or_disturb_a_reopened_room(
    tmp_path: Path, action: str
) -> None:
    async def check() -> None:
        async with asyncio.timeout(5), peers(tmp_path / "db") as (hub, ui, other, _):
            creds = await create(hub, ui)
            room = creds["room_id"]
            ws = Member()
            session = asyncio.create_task(serve(hub.rooms, ws))
            await ws.call(frame("room_join", **creds))
            await ws.call(frame("room_read", wait_mode="all"))
            fields = {} if action == "room_delete" else {"expected_revision": 0}
            change = asyncio.create_task(
                hub.ui_message(ui, frame(action, room_id=room, **fields))
            )
            await ws.closing.wait()
            assert not hub.rooms.lock.locked() and not hub.rooms.member_sockets
            if action == "room_delete":
                assert other.last("rooms_state")["rooms"] == []
            else:
                assert other.room["member_waits"] == []
                if action == "room_archive":
                    await hub.ui_message(
                        other, frame("room_restore", room_id=room, expected_revision=1)
                    )
                await hub.ui_message(
                    other,
                    frame(
                        "room_reopen",
                        room_id=room,
                        expected_revision=ui.room["revision"],
                    ),
                )
                fresh = Member()
                current = asyncio.create_task(serve(hub.rooms, fresh))
                await fresh.call(frame("room_join", **creds))
                await hub.ui_message(other, frame("rooms_list"))
                assert other.room["member_waits"] == []
                await fresh.call(frame("room_read", wait_mode="mentions"))
            ws.incoming.put_nowait(json.dumps(frame("room_read", wait_mode="all")))
            await session
            assert not change.done() and ws.codes == [1008]
            ws.release.set()
            await change
            if action != "room_delete":
                assert ui.room["member_waits"] == [
                    dict(member_id=creds["member_id"], mode="mentions")
                ]
                current.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await current
                assert ui.room["member_waits"] == []

    asyncio.run(check())


def test_revocation_still_publishes_if_the_requesting_owner_disconnects(
    tmp_path: Path,
) -> None:
    async def check() -> None:
        async with asyncio.timeout(5), peers(tmp_path / "db") as (hub, ui, other, _):
            creds = await create(hub, ui)
            ws = Member()
            ws.release.set()
            session = asyncio.create_task(serve(hub.rooms, ws))
            await ws.call(frame("room_join", **creds))
            await ws.call(frame("room_read", wait_mode="all"))
            await hub.ui_message(ui, frame("rooms_list"))
            assert other.room["member_waits"]

            async def disconnect(data: str) -> None:
                if json.loads(data)["type"] == "room_ack":
                    raise asyncio.CancelledError

            ui.send_text = disconnect
            with pytest.raises(asyncio.CancelledError):
                await hub.ui_message(
                    ui,
                    frame(
                        "room_member_revoke",
                        room_id=creds["room_id"],
                        member_id=creds["member_id"],
                    ),
                )
            assert ws.codes == [1008] and not hub.rooms.member_sockets
            ws.incoming.put_nowait(json.dumps(frame("room_read", wait_mode="all")))
            await session
            assert other.room["member_waits"] == [] and not other.room["members"]

    asyncio.run(check())
