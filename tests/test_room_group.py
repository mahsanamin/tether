"""A single owner post with explicit, stable recipient IDs."""

import asyncio
import hashlib
from pathlib import Path
from uuid import uuid4

import pytest
from test_room_members import (
    AGENT,
    MEMBER,
    call,
    change,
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
from test_rooms import ADD, peers, request, setup
from test_session_chat import CLAIM, GAMES, TAB, reserve, sessions

SEND = "room_send_many"


@pytest.mark.parametrize("reverse", [False, True])
def test_joined_session_and_managed_agent(
    monkeypatch: pytest.MonkeyPatch, reverse: bool
) -> None:
    with (
        server(monkeypatch) as client,
        owner(client) as ui,
        client.websocket_connect("/ws/terminal") as connector,
    ):
        register(connector, backend="zellij", room_tabs=True)
        sessions(ui, connector, GAMES)
        assert SEND in state(ui)["features"]
        created = change(
            ui, "room_create", title="Review", agent=dict(AGENT, name="reviewer")
        )
        room, aid = created["room_id"], created["agent_id"]
        tab = change(
            ui, "room_agent_add", room_id=room, **dict(TAB, name="MainSession")
        )
        target = dict(room_id=room, agent_id=tab["agent_id"])
        creds = reserve(ui, target, name="MainSession")
        mid = creds["member_id"]
        ids = [aid, mid] if reverse else [mid, aid]
        text = "both please review, including @Other in this sentence"
        send = frame(SEND, room_id=room, recipient_ids=ids, text=text)
        call(ui, send, ui=True, error="stale_request")
        assert not snapshot(ui, room)["messages"]
        quiet_connector(connector)
        with client.websocket_connect(MEMBER) as ws:
            call(
                ws,
                frame("room_join", **creds, claim=dict(CLAIM, name="MainSession")),
                error="join_pending",
            )
        code = hashlib.sha256(("pair:" + creds["secret"]).encode()).hexdigest()[:12]
        change(ui, "room_session_confirm", room_id=room, member_id=mid, code=code)
        with member(client, creds) as joined:
            change(
                ui,
                SEND,
                room_id=room,
                recipient_ids=[aid, tab["agent_id"]],
                text=text,
                error="terminal_only",
            )
            quiet_connector(connector)
            call(joined, frame("room_read", wait_mode="mentions"))
            send = frame(SEND, room_id=room, recipient_ids=ids, text=text)
            call(joined, send, error="forbidden")
            ack = call(ui, send, ui=True)
            assert call(ui, send, ui=True) == ack
            run = connector.receive_json()
            assert run["type"] == "room_run"
            assert run["payload"]["text"] == text and run["payload"]["agent_id"] == aid
            assert (
                run["payload"]["context"] == []
                and run["payload"]["permission"] == "read-only"
            )
            quiet_connector(connector)
            (message,) = snapshot(ui, room)["messages"]
            assert message["id"] == ack["message_id"]
            assert message["recipient_ids"] == ack["recipient_ids"] == ids
            assert message["agent_id"] is None and message["author_kind"] == "owner"
            prefix = "@reviewer @MainSession" if reverse else "@MainSession @reviewer"
            assert message["text"] == prefix + " " + text
            (seen,) = call(joined, frame("room_read"))["messages"]
            assert seen["text"] == message["text"] and "recipient_ids" not in seen
            call(
                ui,
                dict(send, payload=dict(send["payload"], text="different")),
                ui=True,
                error="stale_request",
            )
            quiet_connector(connector)


def test_two_sessions_one_post(monkeypatch: pytest.MonkeyPatch) -> None:
    with server(monkeypatch) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Shared")["room_id"]
        a, b = invite(ui, room, "One"), invite(ui, room, "Two")
        with member(client, a) as one, member(client, b) as two:
            ids = [a["member_id"], b["member_id"]]
            ack = change(ui, SEND, room_id=room, recipient_ids=ids, text="please check")
            for ws in [one, two]:
                (post,) = call(ws, frame("room_read"))["messages"]
                assert post["id"] == ack["message_id"]
                assert post["text"] == "@One @Two please check"
            assert len(snapshot(ui, room)["messages"]) == 1


@pytest.mark.parametrize("failure", [False, True])
def test_two_agents_replay_and_partial_write(tmp_path: Path, failure: bool) -> None:
    async def check() -> None:
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            rid = ids["room_id"]
            await hub.ui_message(
                ui, request("room_agent_add", room_id=rid, **dict(ADD, name="Two"))
            )
            targets = [a["id"] for a in ui.room["agents"]]
            send = request(SEND, room_id=rid, recipient_ids=targets, text="Review")
            original = connector.send_text

            async def write(data: str) -> None:
                await original(data)
                if failure and len(connector.frames) == 1:
                    raise TimeoutError

            connector.send_text = write
            await asyncio.gather(hub.ui_message(ui, send), hub.ui_message(other, send))
            runs = [f["payload"] for f in connector.frames]
            assert [r["agent_id"] for r in runs] == targets
            assert runs[0]["run_id"] != runs[1]["run_id"]
            assert all(r["context"] == [] and r["text"] == "Review" for r in runs)
            assert len(ui.room["messages"]) == 1
            reply = "room_error" if failure else "room_ack"
            assert ui.last(reply) == other.last(reply)
            if failure:
                assert ui.last(reply)["uncertain_ids"] == targets[:1]
                assert ui.room["agents"][0]["state"] == "unconfirmed"
            assert ui.room["agents"][1]["state"] == "working"
            for run in runs:
                await hub.rooms.event(
                    connector, dict(run, state="idle", text="Complete")
                )
            assert [a["state"] for a in ui.room["agents"]] == ["idle", "idle"]
            assert len(ui.room["messages"]) == 3
        async with peers(tmp_path / "db") as (hub, ui, _, connector):
            await hub.ui_message(ui, send)
            assert not connector.frames
            assert ui.last(reply)["recipient_ids"] == targets

    asyncio.run(check())


def test_rejected_selection_delivers_nothing(tmp_path: Path) -> None:
    async def check() -> None:
        async with peers(tmp_path / "db") as (hub, ui, _, connector):
            ids = await setup(hub, ui)
            rid, first = ids["room_id"], ids["agent_id"]
            await hub.ui_message(
                ui, request("room_agent_add", room_id=rid, **dict(ADD, name="Two"))
            )
            second = ui.room["agents"][1]["id"]
            await hub.ui_message(
                ui, request("room_agent_pause", room_id=rid, agent_id=second)
            )
            for selection in (
                [first, second],
                [first],
                [first, first],
                [first, str(uuid4())],
                [first, {}],
                None,
            ):
                await hub.ui_message(
                    ui,
                    request(SEND, room_id=rid, recipient_ids=selection, text="Review"),
                )
                assert ui.frames[-1]["type"] == "room_error"
                assert (
                    not connector.frames
                    and not ui.room["messages"]
                    and not hub.rooms.runs
                )
            await hub.ui_message(ui, request("room_send", **ids, text="One"))
            assert len(connector.frames) == 1

    asyncio.run(check())
