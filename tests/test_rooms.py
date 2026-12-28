"""Exercise the Hub with real SQLite and in-memory websocket peers."""

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from server.db import Database
from server.hub import Hub
from server.rooms import HISTORY, append


class Socket:
    def __init__(self):
        self.frames = []
        self.failed = False
        self.timeout_after_receipt = False

    async def send_text(self, data):
        if self.failed:
            raise OSError
        self.frames.append(json.loads(data))
        if self.timeout_after_receipt:
            raise TimeoutError

    def last(self, kind):
        return next(f["payload"] for f in reversed(self.frames) if f["type"] == kind)

    @property
    def room(self):
        return self.last("rooms_state")["rooms"][0]


def request(kind, **data):
    return dict(type=kind, payload={"request_id": str(uuid4()), **data})


@asynccontextmanager
async def peers(path):
    db = Database(path)
    await db.connect()
    try:
        hub = Hub(db)
        ui, other, connector = Socket(), Socket(), Socket()
        hub.ui = {ui: "", other: ""}
        hub.term.machines["box"] = SimpleNamespace(
            ws=connector, projects=["demo"], providers=["codex"]
        )
        yield hub, ui, other, connector
    finally:
        await db.close()


ADD = dict(name="Blue", machine="box", project="demo", provider="codex")


async def setup(hub, ui):
    await hub.ui_message(ui, request("room_create", title="Demo"))
    await hub.ui_message(ui, request("room_agent_add", room_id=ui.room["id"], **ADD))
    return dict(room_id=ui.room["id"], agent_id=ui.room["agents"][0]["id"])


def test_route_and_validation(tmp_path: Path):
    async def check():
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            hub.auth_token = "test"
            await hub.ui_message(Socket(), request("room_create", title="Hidden"))
            await hub.ui_message(ui, dict(type="rooms_list", payload={}))
            assert ui.last("rooms_state") == {"rooms": []}
            ids = await setup(hub, ui)
            assert not connector.frames
            assert ui.room == other.room
            assert all(f["type"] == "rooms_state" for f in other.frames)
            assert ui.room["agents"][0]["state"] == "idle"
            await hub.ui_message(
                ui, request("room_rename", room_id=ids["room_id"], title="New")
            )
            assert other.room["title"] == "New"
            hub.term.machines["box"].providers.append("opencode")
            for overrides in (
                dict(provider="opencode"),
                dict(name="blue"),
                dict(name="x x"),
                dict(name="a" * 33),
                dict(provider="claude"),
                dict(project="other"),
                dict(project="/tmp"),
                dict(model=42),
                dict(permission="all"),
                dict(machine="other"),
            ):
                data = {**ADD, "name": "Green", **overrides}
                frame = request("room_agent_add", room_id=ids["room_id"], **data)
                await hub.ui_message(ui, frame)
                assert ui.frames[-1]["type"] == "room_error"
            assert len(ui.room["agents"]) == 1
            for frame in (
                request("room_send", **ids, text=" "),
                request("room_send", **ids, text="x", request_id="bad"),
                request(
                    "room_send", room_id="wrong", agent_id=ids["agent_id"], text="x"
                ),
                dict(type="room_create", payload=[]),
            ):
                await hub.ui_message(ui, frame)
                assert ui.frames[-1]["type"] == "room_error"
            assert not connector.frames

    asyncio.run(check())


def test_announced_progress_blocks_keys_on_an_existing_stream(tmp_path: Path) -> None:
    async def check() -> None:
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            hub.term.machines["box"].name = "box"
            hub.term.machines["box"].sessions = [{"name": "demo", "exited": False}]
            await hub.ui_message(
                other, request("term_open", machine="box", session="demo")
            )
            stream = other.last("term_opened")["stream"]
            enable = request("term_typing", stream=stream, on=True)
            await hub.ui_message(other, enable)
            assert connector.last("term_typing")["on"]
            await hub.ui_message(ui, request("room_send", **ids, text="Check"))
            run = connector.last("room_run")
            await hub.rooms.event(
                connector,
                dict(
                    agent_id=ids["agent_id"],
                    run_id=run["run_id"],
                    state="working",
                    session="demo",
                ),
            )
            before = len(connector.frames)
            await hub.ui_message(other, request("term_input", stream=stream, data="x"))
            await hub.ui_message(other, enable)
            await hub.ui_message(other, request("term_input", stream=stream, data="y"))
            assert len(connector.frames) == before
            await hub.ui_message(
                ui, request("room_agent_terminal", **ids, terminal="demo")
            )
            assert ui.frames[-1]["type"] == "room_error"
            await hub.ui_message(other, request("term_close", stream=stream))
            assert connector.frames[-1]["type"] == "term_detach"

    asyncio.run(check())


def test_run_and_retries(tmp_path):
    async def check():
        path = tmp_path / "db"
        async with peers(path) as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            prompt = "  $(echo test)\n"
            send = request("room_send", **ids, text=prompt)
            await asyncio.gather(hub.ui_message(ui, send), hub.ui_message(other, send))
            assert len(connector.frames) == 1
            assert ui.last("room_ack") == other.last("room_ack")
            run = connector.last("room_run")
            assert run["text"] == prompt and run["context"] == []
            assert run["resume_id"] is None and run["permission"] == "read-only"
            assert run["model"] == ""
            assert datetime.fromisoformat(ui.room["messages"][0]["at"]).tzinfo == UTC
            await hub.ui_message(ui, request("room_send", **ids, text="busy"))
            assert ui.frames[-1]["type"] == "room_error"
            event = dict(agent_id=ids["agent_id"], run_id=run["run_id"])
            final = dict(**event, state="idle", text="OK", resume_id="resume-1")
            await hub.rooms.event(Socket(), final)
            await hub.rooms.event(connector, {**final, "run_id": "bad"})
            assert ui.room["agents"][0]["state"] == "working"
            await hub.rooms.event(
                connector, dict(**event, state="waiting", session="demo")
            )
            assert other.room["agents"][0]["session"] == "demo"
            await asyncio.gather(*(hub.rooms.event(connector, final) for _ in range(2)))
            assert ui.room["agents"][0]["session"] is None
            assert "resume_id" not in ui.room["agents"][0]
            assert len(ui.room["messages"]) == 2
        async with peers(path) as (hub, ui, other, connector):
            await hub.ui_message(ui, dict(type="rooms_list"))
            await hub.ui_message(ui, send)
            assert not connector.frames
            await hub.ui_message(ui, request("room_send", **ids, text="Next"))
            run = connector.last("room_run")
            assert run["resume_id"] == "resume-1"
            assert run["context"] == [
                dict(author="You", text=prompt),
                dict(author="Blue", text="OK"),
            ]
        async with peers(path) as (hub, ui, other, connector):
            await hub.ui_message(ui, dict(type="rooms_list"))
            assert ui.room["agents"][0]["state"] == "error"
            assert not connector.frames

    asyncio.run(check())


def test_cancel_and_disconnect(tmp_path):
    async def check():
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids = await setup(hub, ui)

            async def send():
                await hub.ui_message(ui, request("room_send", **ids, text="Test"))

            await send()
            run = connector.last("room_run")
            stop = request("room_agent_stop", **ids)
            await hub.ui_message(ui, stop)
            await hub.ui_message(ui, stop)
            assert len(connector.frames) == 2
            assert connector.last("room_cancel") == dict(
                agent_id=ids["agent_id"], run_id=run["run_id"]
            )
            await hub.rooms.event(connector, {**run, "state": "idle", "text": "late"})
            await send()
            assert ui.frames[-1]["type"] == "room_error"
            assert ui.room["agents"][0]["state"] == "stopped"
            await hub.ui_message(ui, request("room_agent_start", **ids))
            assert ui.room["agents"][0]["state"] == "idle"
            await send()
            hub.term.machines.pop("box")
            await hub.rooms.disconnect(connector)
            assert other.room["agents"][0]["state"] == "offline"
            await send()
            assert ui.frames[-1]["type"] == "room_error"
            assert len(ui.room["messages"]) == 2

    asyncio.run(check())


def test_delivery_failure(tmp_path):
    async def check():
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            connector.failed = True
            frame = request("room_send", **ids, text="Test")
            await hub.ui_message(ui, frame)
            connector.failed = False
            await hub.ui_message(ui, frame)
            assert ui.frames[-1]["type"] == "room_error"
            assert not connector.frames
            await hub.ui_message(ui, dict(type="rooms_list"))
            # A transport exception is ambiguous even when this test double
            # recorded no bytes. The relay cannot safely infer non-delivery.
            assert ui.room["agents"][0]["state"] == "unconfirmed"
            assert [m["text"] for m in ui.room["messages"]] == ["Test"]
            await hub.ui_message(ui, request("room_agent_stop", **ids))
            hub.term.machines["box"].projects = []
            await hub.ui_message(ui, request("room_send", **ids, text="Test"))
            assert ui.frames[-1]["type"] == "room_error"

    asyncio.run(check())


async def timed_out_run(hub, ui, connector, ids):
    send = request("room_send", **ids, text="Edit")
    connector.timeout_after_receipt = True
    await hub.ui_message(ui, send)
    connector.timeout_after_receipt = False
    run = connector.last("room_run")
    return send, dict(agent_id=ids["agent_id"], run_id=run["run_id"])


def test_timeout_reconciles_once(tmp_path):
    async def check():
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            send, event = await timed_out_run(hub, ui, connector, ids)
            receipt = ui.last("room_error")
            assert receipt["request_id"] == send["payload"]["request_id"]
            assert receipt["code"] == "run_unconfirmed"
            assert "Delivery unconfirmed" in receipt["message"]
            assert ui.last("room_ack")["request_id"] != receipt["request_id"]
            agent = other.room["agents"][0]
            assert agent["state"] == "unconfirmed"
            assert agent["error"] == receipt["message"]
            assert [m["text"] for m in ui.room["messages"]] == ["Edit"]
            await hub.ui_message(other, send)
            assert other.frames[-1]["payload"] == receipt
            final = dict(**event, state="idle", text="Done")
            await hub.rooms.event(Socket(), final)
            await hub.rooms.event(connector, {**final, "run_id": "wrong"})
            await hub.ui_message(ui, request("room_send", **ids, text="Again"))
            assert ui.frames[-1]["type"] == "room_error"
            assert len(connector.frames) == 1
            await hub.rooms.event(connector, final)
            await hub.rooms.event(connector, final)
            assert [m["text"] for m in other.room["messages"]] == ["Edit", "Done"]
            assert other.room["agents"][0]["state"] == "idle"
            assert other.room["agents"][0]["error"] is None
            await hub.ui_message(ui, send)
            assert len(connector.frames) == 1
            await hub.ui_message(ui, request("room_send", **ids, text="Next"))
            assert connector.last("room_run")["text"] == "Next"

    asyncio.run(check())


def test_timeout_stop(tmp_path):
    async def check():
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            _, event = await timed_out_run(hub, ui, connector, ids)
            connector.timeout_after_receipt = True
            await hub.ui_message(ui, request("room_agent_stop", **ids))
            assert ui.frames[-1]["type"] == "room_error"
            assert ui.room["agents"][0]["state"] == "unconfirmed"
            connector.timeout_after_receipt = False
            await hub.ui_message(ui, request("room_agent_stop", **ids))
            assert connector.last("room_cancel") == event
            await hub.rooms.event(connector, dict(**event, state="idle", text="Late"))
            assert other.room["agents"][0]["state"] == "stopped"
            assert len(other.room["messages"]) == 1

    asyncio.run(check())


def test_timeout_disconnect_requires_stop_even_after_restart(tmp_path):
    async def check():
        path = tmp_path / "db"
        async with peers(path) as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            send, event = await timed_out_run(hub, ui, connector, ids)
            replacement = Socket()
            hub.term.machines["box"].ws = replacement
            await hub.rooms.disconnect(connector)
            assert not hub.rooms.runs
            await hub.rooms.event(replacement, dict(**event, state="idle", text="Late"))
            await hub.ui_message(ui, request("room_send", **ids, text="Again"))
            assert ui.frames[-1]["type"] == "room_error"
            assert not replacement.frames
        async with peers(path) as (hub, ui, other, connector):
            await hub.ui_message(ui, dict(type="rooms_list"))
            assert ui.room["agents"][0]["state"] == "unconfirmed"
            await hub.ui_message(ui, send)
            await hub.ui_message(ui, request("room_agent_start", **ids))
            assert ui.frames[-1]["type"] == "room_error"
            await hub.ui_message(ui, request("room_send", **ids, text="Again"))
            assert not connector.frames
            await hub.ui_message(ui, request("room_agent_stop", **ids))
            await hub.ui_message(ui, request("room_agent_start", **ids))
            await hub.ui_message(ui, request("room_send", **ids, text="Next"))
            assert len(connector.frames) == 1
            assert connector.last("room_run")["text"] == "Next"

    asyncio.run(check())


def test_history_bound():
    room = dict(messages=[])
    for i in range(HISTORY + 2):
        append(room, dict(id="agent"), "You", str(i))
    assert len(room["messages"]) == HISTORY
    assert room["messages"][0]["text"] == "2"


def test_replaced_machine_cannot_take_over_run(tmp_path):
    async def check():
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            await hub.ui_message(ui, request("room_send", **ids, text="Test"))
            run = connector.last("room_run")
            replacement = Socket()
            hub.term.machines["box"].ws = replacement
            for socket in (connector, replacement):
                await hub.rooms.event(
                    socket, {**run, "state": "idle", "text": "Ignored"}
                )
            await hub.ui_message(ui, request("room_agent_stop", **ids))
            assert ui.frames[-1]["type"] == "room_error"
            assert not replacement.frames
            await hub.rooms.disconnect(connector)
            assert len(ui.room["messages"]) == 1
            await hub.ui_message(ui, request("room_send", **ids, text="New"))
            new = replacement.last("room_run")
            await hub.rooms.disconnect(connector)
            await hub.rooms.event(
                replacement, {**new, "state": "error", "error": "Unavailable"}
            )
            assert ui.room["agents"][0]["error"] == "Unavailable"

    asyncio.run(check())


def test_question_survives_restart_and_reply_resumes(tmp_path):
    async def check():
        path = tmp_path / "rooms.db"
        async with peers(path) as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            await hub.ui_message(ui, request("room_send", **ids, text="Choose a theme"))
            run = connector.last("room_run")
            await hub.rooms.event(
                connector,
                dict(
                    agent_id=ids["agent_id"],
                    run_id=run["run_id"],
                    state="idle",
                    needs_input=True,
                    text="Dark or light?",
                    resume_id="session",
                ),
            )
            assert other.room["agents"][0]["state"] == "question"
        async with peers(path) as (hub, ui, other, connector):
            await hub.ui_message(ui, dict(type="rooms_list"))
            assert ui.room["agents"][0]["question"] == "Dark or light?"
            qid = ui.room["agents"][0]["question_id"]
            await hub.ui_message(
                ui, request("room_answer", **ids, question_id="expired", text="Dark")
            )
            assert ui.frames[-1]["type"] == "room_error"
            assert not connector.frames
            await hub.ui_message(
                ui, request("room_answer", **ids, question_id=qid, text="Dark")
            )
            assert connector.last("room_run")["resume_id"] == "session"
            assert ui.room["agents"][0]["question"] is None
            run = connector.last("room_run")
            await hub.rooms.event(
                connector,
                dict(
                    agent_id=ids["agent_id"],
                    run_id=run["run_id"],
                    state="idle",
                    needs_input=True,
                    text="Dark or light?",
                ),
            )
            assert ui.room["agents"][0]["question_id"] != qid
            await hub.ui_message(
                other, request("room_answer", **ids, question_id=qid, text="Light")
            )
            assert other.frames[-1]["type"] == "room_error"
            assert connector.last("room_run") == run

    asyncio.run(check())


def test_terminal_shortcut_is_scoped_persistent_and_does_not_launch(tmp_path):
    async def check():
        path = tmp_path / "rooms.db"
        async with peers(path) as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            hub.term.machines["box"].sessions = [
                dict(name="code", exited=False),
                dict(name="old", exited=True),
                dict(name="room-0123456789abcdef", exited=False),
            ]
            for name in ["foreign", "old", "room-0123456789abcdef"]:
                await hub.ui_message(
                    ui, request("room_agent_terminal", **ids, terminal=name)
                )
                assert ui.frames[-1]["type"] == "room_error"
            await hub.ui_message(
                ui, request("room_agent_terminal", **ids, terminal="code")
            )
            assert other.room["agents"][0]["terminal"] == "code"
            assert not connector.frames
        async with peers(path) as (hub, ui, other, connector):
            await hub.ui_message(ui, dict(type="rooms_list"))
            assert ui.room["agents"][0]["terminal"] == "code"
            del hub.term.machines["box"]
            await hub.ui_message(ui, request("room_agent_terminal", **ids, terminal=""))
            assert ui.room["agents"][0]["terminal"] is None

    asyncio.run(check())


def test_hung_write_cannot_dispatch_twice(tmp_path, monkeypatch):
    monkeypatch.setattr("server.rooms.DISPATCH_TIMEOUT", 0.02)

    async def check():
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids = await setup(hub, ui)

            async def stall(data):
                connector.frames.append(json.loads(data))
                await asyncio.Event().wait()

            connector.send_text = stall
            await hub.ui_message(ui, request("room_send", **ids, text="Edit"))
            assert ui.last("room_error")["code"] == "run_unconfirmed"
            await hub.ui_message(other, request("room_send", **ids, text="Edit"))
            assert len(connector.frames) == 1
            assert other.room["agents"][0]["state"] == "unconfirmed"

    asyncio.run(check())


def test_remove_reuse_and_delete_across_clients_and_restart(tmp_path: Path) -> None:
    async def check() -> None:
        path = tmp_path / "db"
        async with peers(path) as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            room_id = ids["room_id"]
            send = request("room_send", **ids, text="Hello")
            await hub.ui_message(ui, send)
            sent = ui.last("room_ack")
            run = connector.last("room_run")
            await hub.rooms.event(connector, {**run, "state": "idle", "text": "Hi"})
            history = ui.room["messages"]
            assert [m["author"] for m in history] == ["You", "Blue"]
            assert all(m["agent_id"] == ids["agent_id"] for m in history)
            remove = request("room_agent_remove", **ids)
            await hub.ui_message(other, remove)
            removed = other.last("room_ack")
            assert removed == remove["payload"]
            assert ui.room == other.room and ui.room["agents"] == []
            await hub.ui_message(ui, request("room_agent_add", room_id=room_id, **ADD))
            replacement = ui.room["agents"][0]
            assert replacement["id"] != ids["agent_id"]
            await hub.ui_message(ui, request("room_agent_remove", **ids))
            assert ui.last("room_error")["message"] == "Unknown agent"
            assert ui.room["messages"] == history
            assert len(connector.frames) == 1

        async with peers(path) as (hub, ui, other, connector):
            await hub.ui_message(ui, request("rooms_list"))
            assert ui.room["messages"] == history
            assert ui.room["agents"] == [replacement]
            await hub.ui_message(other, request("room_create", title="Keep"))
            keep = other.last("rooms_state")["rooms"][1]
            delete = request("room_delete", room_id=room_id)
            await asyncio.gather(
                hub.ui_message(ui, delete), hub.ui_message(other, delete)
            )
            assert ui.last("room_ack") == other.last("room_ack") == delete["payload"]
            for client in (ui, other):
                assert client.last("rooms_state") == {"rooms": [keep]}
            for stale in (
                request("room_delete", room_id=room_id),
                request("room_send", **ids, text="Late"),
            ):
                await hub.ui_message(other, stale)
                assert other.last("room_error")["message"] == "Unknown room"
            assert not connector.frames

        async with peers(path) as (hub, ui, other, connector):
            for frame, ack in (
                (send, sent),
                (remove, removed),
                (delete, delete["payload"]),
            ):
                await hub.ui_message(other, frame)
                assert other.frames[-1]["type"] == "room_ack"
                assert other.frames[-1]["payload"] == ack
            await hub.ui_message(ui, request("rooms_list"))
            assert ui.last("rooms_state") == {"rooms": [keep]}
            assert not connector.frames

    asyncio.run(check())


async def assert_management_blocked(hub: Hub, ui: Socket, ids: dict) -> None:
    before = len(ui.frames)
    for frame in (
        request("room_agent_remove", **ids),
        request("room_delete", room_id=ids["room_id"]),
    ):
        await hub.ui_message(ui, frame)
        assert ui.frames[-1]["type"] == "room_error"
        assert ui.last("room_error")["request_id"] == frame["payload"]["request_id"]
        assert "Stop" in ui.last("room_error")["message"]
    assert len(ui.frames) == before + 2
    for extra in (dict(role="Edit"), dict(terminal=""), dict(zellij_session="games")):
        edit = request("room_agent_update", **ids, icon="bug", **extra)
        await hub.ui_message(ui, edit)
        assert ui.frames[-1]["payload"]["code"] == "agent_not_idle"
    await hub.ui_message(ui, request("rooms_list"))
    agent = ui.room["agents"][0]
    await hub.ui_message(ui, request("room_agent_update", **ids, icon="bug"))
    assert ui.room["agents"][0] == dict(agent, icon="bug")


def test_management_requires_stop_for_runs_and_questions(tmp_path: Path) -> None:
    async def check() -> None:
        path = tmp_path / "db"
        async with peers(path) as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            await hub.ui_message(ui, request("room_send", **ids, text="Go"))
            run = connector.last("room_run")
            await assert_management_blocked(hub, other, ids)
            await hub.rooms.event(connector, {**run, "state": "waiting"})
            await assert_management_blocked(hub, other, ids)
            # A tracked run alone must also protect an apparently idle agent.
            hub.rooms.rooms[0]["agents"][0]["state"] = "idle"
            await assert_management_blocked(hub, other, ids)
            await hub.rooms.event(
                connector, {**run, "state": "idle", "text": "OK?", "needs_input": True}
            )
            assert not hub.rooms.runs
            await assert_management_blocked(hub, other, ids)
            assert len(connector.frames) == 1

        async with peers(path) as (hub, ui, other, connector):
            await assert_management_blocked(hub, ui, ids)
            blocked = request("room_delete", room_id=ids["room_id"])
            await hub.ui_message(ui, blocked)
            error = ui.frames[-1]
            await hub.ui_message(other, request("room_agent_stop", **ids))
            await hub.ui_message(other, blocked)
            assert other.frames[-1] == error and error["type"] == "room_error"
            await hub.ui_message(ui, request("room_agent_remove", **ids))
            assert other.room["agents"] == []
            assert not connector.frames

    asyncio.run(check())


def test_unconfirmed_blocks_management_after_restart(tmp_path: Path) -> None:
    async def check() -> None:
        path = tmp_path / "db"
        async with peers(path) as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            await timed_out_run(hub, ui, connector, ids)
            await assert_management_blocked(hub, other, ids)
        async with peers(path) as (hub, ui, other, connector):
            await assert_management_blocked(hub, other, ids)
            await hub.ui_message(ui, request("room_agent_stop", **ids))
            await hub.ui_message(ui, request("room_delete", room_id=ids["room_id"]))
            assert other.last("rooms_state") == {"rooms": []}
            assert not connector.frames

    asyncio.run(check())


LIVE = [
    dict(name="code", exited=False),
    dict(name="old", exited=True),
    dict(name="room-0123456789abcdef", exited=False),
]


def test_create_with_agent_and_pin_is_one_change(tmp_path: Path) -> None:
    async def check() -> None:
        path = tmp_path / "db"
        async with peers(path) as (hub, ui, other, connector):
            hub.term.machines["box"].sessions = LIVE
            create = request(
                "room_create", title=" Demo ", agent={**ADD, "terminal": "code"}
            )
            await asyncio.gather(
                hub.ui_message(ui, create), hub.ui_message(other, create)
            )
            ack = ui.last("room_ack")
            assert ack == other.last("room_ack")
            states = [f for f in ui.frames if f["type"] == "rooms_state"]
            assert len(states) == 1 and len(states[0]["payload"]["rooms"]) == 1
            room = other.room
            agent = room["agents"][0]
            assert room == ui.room and room["title"] == "Demo"
            assert (ack["room_id"], ack["agent_id"]) == (room["id"], agent["id"])
            assert agent["terminal"] == "code" and agent["machine"] == "box"
            assert agent["permission"] == "read-only" and agent["state"] == "idle"
            assert room["messages"] == [] and not hub.rooms.runs
            assert not connector.frames
        async with peers(path) as (hub, ui, other, connector):
            # A retry after a restart returns the receipt, not a second room.
            hub.term.machines.clear()
            await hub.ui_message(ui, create)
            assert ui.frames[-1]["payload"] == ack
            await hub.ui_message(ui, dict(type="rooms_list"))
            assert ui.last("rooms_state") == {"rooms": [room]}
            assert not connector.frames

    asyncio.run(check())


def test_create_without_pin_or_agent(tmp_path: Path) -> None:
    async def check() -> None:
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            agent = {**ADD, "terminal": "", "permission": "workspace-write"}
            await hub.ui_message(ui, request("room_create", title="A", agent=agent))
            assert ui.room["agents"][0]["permission"] == "workspace-write"
            assert not ui.room["agents"][0].get("terminal")
            hub.term.machines.clear()
            await hub.ui_message(ui, request("room_create", title="B"))
            assert "agent_id" not in ui.last("room_ack")
            assert other.last("rooms_state")["rooms"][1]["agents"] == []
            assert not connector.frames

    asyncio.run(check())


def test_failed_setup_leaves_no_room(tmp_path: Path) -> None:
    async def check() -> None:
        path = tmp_path / "db"
        async with peers(path) as (hub, ui, other, connector):
            box = hub.term.machines["box"]
            box.sessions = LIVE
            hub.term.machines["lab"] = SimpleNamespace(
                ws=Socket(),
                projects=["demo"],
                providers=["codex"],
                sessions=[dict(name="shell", exited=False)],
            )
            bad = [
                dict(title="Demo", agent=agent)
                for agent in (
                    None,
                    [],
                    "Blue",
                    {},
                    *(
                        {**ADD, **override}
                        for override in (
                            dict(name="you"),
                            dict(name="x x"),
                            dict(machine="gone"),
                            dict(project="other"),
                            dict(project="/tmp"),
                            dict(provider="claude"),
                            dict(permission="all"),
                            dict(model="--flag"),
                            dict(terminal=None),
                            dict(terminal="old"),
                            dict(terminal="shell"),
                            dict(terminal="room-0123456789abcdef"),
                        )
                    ),
                )
            ]
            bad += [dict(title=title, agent=ADD) for title in (" ", None, "x" * 161)]
            for data in bad:
                await hub.ui_message(ui, request("room_create", **data))
                assert ui.frames[-1]["type"] == "room_error", data
            # Both choices were valid when shown, then changed before saving.
            pinned = {**ADD, "terminal": "code"}
            box.sessions = []
            stale = request("room_create", title="Demo", agent=pinned)
            await hub.ui_message(ui, stale)
            assert "Terminal unavailable" in ui.last("room_error")["message"]
            box.projects = []
            await hub.ui_message(ui, request("room_create", title="Demo", agent=ADD))
            assert "unavailable" in ui.last("room_error")["message"]
            assert hub.rooms.rooms == [] and not connector.frames
            assert not other.frames
        async with peers(path) as (hub, ui, other, connector):
            await hub.ui_message(ui, dict(type="rooms_list"))
            assert ui.last("rooms_state") == {"rooms": []}

    asyncio.run(check())


def test_unsaved_setup_is_not_shown_and_can_be_retried(tmp_path, monkeypatch):
    async def check():
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            create = request("room_create", title="Demo", agent=ADD)
            save = hub.rooms._save

            async def fail(*_):
                raise OSError("disk full")

            monkeypatch.setattr(hub.rooms, "_save", fail)
            with pytest.raises(OSError):
                await hub.ui_message(ui, create)
            assert hub.rooms.rooms == [] and not ui.frames and not other.frames
            monkeypatch.setattr(hub.rooms, "_save", save)
            await hub.ui_message(ui, create)
            assert len(other.last("rooms_state")["rooms"]) == 1
            assert not connector.frames

    asyncio.run(check())


def allow_options(hub: Hub) -> None:
    box = hub.term.machines["box"]
    box.providers = ["codex", "claude"]
    box.agent_options = True
    box.claude_profiles = ["work"]


def test_profile_and_role_follow_resumes_but_duplicate_starts_fresh(
    tmp_path: Path,
) -> None:
    async def check() -> None:
        path = tmp_path / "db"
        options = dict(
            ADD,
            provider="claude",
            model="opus[1m]",
            claude_profile="work",
            role="Review tests",
            icon="search",
            color="rose",
            start_from="latest",
        )
        async with peers(path) as (hub, ui, other, connector):
            allow_options(hub)
            await hub.ui_message(
                ui, request("room_create", title="Demo", agent=options)
            )
            agent = other.room["agents"][0]
            assert options.items() <= agent.items()
            ids = dict(room_id=ui.room["id"], agent_id=agent["id"])
            edit = request("room_agent_update", **ids, role="Review code", icon="code")
            await hub.ui_message(other, edit)
            receipt = other.last("room_ack")
            assert receipt == dict(**ids, request_id=edit["payload"]["request_id"])
            assert ui.room == other.room and not connector.frames
            await hub.ui_message(
                ui,
                request(
                    "room_send",
                    **ids,
                    text="Check",
                    role="Write",
                    claude_profile="wrong",
                    permission="workspace-write",
                    command="/private",
                    env={"key": "secret"},
                ),
            )
            first = connector.last("room_run")
            assert first["permission"] == "read-only" and first["resume_id"] is None
            assert first["role"] == "Review code" and first["claude_profile"] == "work"
            assert first["model"] == "opus[1m]" and first["context"] == []
            assert (
                not {"command", "env", "icon", "color", "trait", "start_from"}
                & first.keys()
            )
            await hub.rooms.event(
                connector,
                dict(
                    first,
                    state="idle",
                    text="Which?",
                    needs_input=True,
                    resume_id="private-session",
                ),
            )
            question_id = ui.room["agents"][0]["question_id"]

        async with peers(path) as (hub, ui, other, connector):
            allow_options(hub)
            await hub.ui_message(ui, request("rooms_list"))
            agent = ui.room["agents"][0]
            assert agent["role"] == "Review code" and agent["icon"] == "code"
            assert agent["color"] == "rose"
            assert "resume_id" not in agent
            await hub.ui_message(ui, edit)
            assert ui.frames[-1]["payload"] == receipt
            duplicate = dict(agent, name="Copy", resume_id="forged")
            await hub.ui_message(
                ui, request("room_agent_add", room_id=ui.room["id"], **duplicate)
            )
            copy = other.room["agents"][1]
            assert copy["id"] != agent["id"] and copy["state"] == "idle"
            assert "history_after" not in copy and "resume_id" not in copy
            for field in (
                "model",
                "role",
                "claude_profile",
                "icon",
                "color",
                "start_from",
            ):
                assert copy[field] == agent[field]
            assert not connector.frames
            answer = dict(**ids, question_id=question_id, text="Code")
            box = hub.term.machines["box"]
            box.claude_profiles.clear()
            await hub.ui_message(ui, request("room_answer", **answer))
            assert ui.frames[-1]["payload"]["code"] == "profile_unavailable"
            box.agent_options = False
            await hub.ui_message(ui, request("room_answer", **answer))
            assert ui.frames[-1]["payload"]["code"] == "connector_upgrade"
            assert not connector.frames
            allow_options(hub)
            await hub.ui_message(ui, request("room_answer", **answer))
            resume = connector.last("room_run")
            assert "color" not in resume and "rose" not in str(resume)
            assert resume["resume_id"] == "private-session"
            assert [m["text"] for m in resume["context"]] == ["Check", "Which?"]
            for key in ("model", "role", "claude_profile", "permission"):
                assert resume[key] == first[key]
        async with peers(path) as (hub, ui, other, connector):
            allow_options(hub)
            await hub.ui_message(
                ui,
                request(
                    "room_send",
                    room_id=ids["room_id"],
                    agent_id=copy["id"],
                    text="Next",
                ),
            )
            run = connector.last("room_run")
            assert run["context"] == [{"author": "You", "text": "Code"}]
            assert run["resume_id"] is None and run["claude_profile"] == "work"

    asyncio.run(check())


def test_context_starts_at_retained_message_and_stays_capped(tmp_path: Path) -> None:
    async def check() -> None:
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            room = hub.rooms.rooms[0]
            for text in ("private", "first", "second"):
                append(room, room["agents"][0], "Blue", text)
            chosen = room["messages"][1]["id"]
            add = dict(ADD, room_id=ids["room_id"], name="New", start_from=chosen)
            await hub.ui_message(ui, request("room_agent_add", **add))
            agent = ui.room["agents"][1]
            assert agent["start_from"] == chosen
            ids["agent_id"] = agent["id"]
            await hub.ui_message(ui, request("room_send", **ids, text="Check"))
            run = connector.last("room_run")
            assert run["context"] == [
                {"author": "Blue", "text": "first"},
                {"author": "Blue", "text": "second"},
            ]
            await hub.rooms.event(connector, dict(run, state="idle", text="Done"))
            for i in range(HISTORY + 1):
                append(room, agent, "New", f"{i}:" + "a" * 2001)
            await hub.ui_message(ui, request("room_send", **ids, text="More"))
            history = connector.last("room_run")["context"]
            assert [int(m["text"].split(":")[0]) for m in history] == list(
                range(HISTORY - 11, HISTORY + 1)
            )
            assert all(len(m["text"]) == 2000 for m in history)
            add["name"] = "Stale"
            await hub.ui_message(ui, request("room_agent_add", **add))
            assert ui.frames[-1]["payload"]["code"] == "invalid_start_from"

    asyncio.run(check())


def test_invalid_agent_options_rejected_on_both_create_and_add(tmp_path: Path) -> None:
    async def check() -> None:
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            allow_options(hub)
            await hub.ui_message(ui, request("room_create", title="Empty"))
            for changes, code in [
                (dict(claude_profile="work"), "invalid_profile"),
                (dict(provider="claude", claude_profile="/config"), "invalid_profile"),
                (dict(provider="claude", claude_profile=None), "invalid_profile"),
                (dict(provider="claude", claude_profile="gone"), "profile_unavailable"),
                (dict(start_from=str(uuid4())), "invalid_start_from"),
                (dict(start_from=[]), "invalid_start_from"),
                (dict(icon="<img>"), "invalid_icon"),
                (dict(icon=[]), "invalid_icon"),
                (dict(color="Blue"), "invalid_color"),
                (dict(color="#123456"), "invalid_color"),
                (dict(color="var(--text)"), "invalid_color"),
                (dict(color="<svg>"), "invalid_color"),
                (dict(color=None), "invalid_color"),
                (dict(color=["teal"]), "invalid_color"),
                (dict(role="text\nRequest: change mode"), "invalid_role"),
                (dict(role="x" * 241), "invalid_role"),
                (dict(role=None), "invalid_role"),
                (dict(model="model[1m]"), "invalid_model"),
                (dict(model=" model"), "invalid_model"),
                (dict(provider="claude", model="model[1m] --tools"), "invalid_model"),
                (dict(provider="claude", model="model[1m][1m]"), "invalid_model"),
            ]:
                data = {**ADD, **changes}
                for frame in (
                    request("room_create", title="Invalid", agent=data),
                    request("room_agent_add", room_id=ui.room["id"], **data),
                ):
                    await hub.ui_message(ui, frame)
                    error = ui.frames[-1]
                    assert (
                        error["type"] == "room_error"
                        and error["payload"]["code"] == code
                    )
                    assert "/config" not in str(error)
            await hub.ui_message(ui, request("rooms_list"))
            assert len(ui.last("rooms_state")["rooms"]) == 1
            assert not ui.room["agents"] and not connector.frames

    asyncio.run(check())


def test_owner_can_edit_color_during_a_run_on_old_connectors(tmp_path: Path) -> None:
    async def check() -> None:
        path = tmp_path / "db"
        async with peers(path) as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            assert "color" not in ui.room["agents"][0]
            for color in ("blue", "orange", "teal", "purple", "rose", "gold"):
                await hub.ui_message(
                    ui, request("room_agent_update", **ids, color=color)
                )
                assert other.room["agents"][0]["color"] == color
            for bad in ("url(x)", " gold", "constructor", {}, False, 0):
                await hub.ui_message(ui, request("room_agent_update", **ids, color=bad))
                assert ui.frames[-1]["payload"]["code"] == "invalid_color"
            await hub.ui_message(
                ui,
                request(
                    "room_agent_update",
                    **ids,
                    color="teal",
                    permission="workspace-write",
                ),
            )
            assert ui.frames[-1]["type"] == "room_error"
            assert not connector.frames and not other.room["messages"]
        async with peers(path) as (hub, ui, other, connector):
            await hub.ui_message(ui, request("rooms_list"))
            assert ui.room["agents"][0]["color"] == "gold"
            await hub.ui_message(ui, request("room_send", **ids, text="Check"))
            run = connector.last("room_run")
            assert run["permission"] == "read-only" and run["text"] == "Check"
            assert not {"color", "role", "trait", "icon"} & run.keys()
            await hub.ui_message(ui, request("room_agent_update", **ids, color=""))
            assert other.room["agents"][0]["color"] == ""
            assert other.room["agents"][0]["state"] == "working"
            await hub.rooms.event(connector, dict(run, state="idle", text="OK"))
            assert "color" not in str(ui.room["messages"])
            assert ui.room["agents"][0]["color"] == ""
            await hub.ui_message(ui, request("room_agent_update", **ids, color=""))
            assert other.room["agents"][0]["color"] == ""
            assert len(connector.frames) == 1
        async with peers(path) as (hub, ui, other, connector):
            await hub.ui_message(ui, request("rooms_list"))
            assert not ui.room["agents"][0].get("color")

    asyncio.run(check())


def test_idle_edit_is_scoped_and_legacy_agents_keep_working(tmp_path: Path) -> None:
    async def check() -> None:
        path = tmp_path / "db"
        async with peers(path) as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            # Simulate a pre-options snapshot.
            room = hub.rooms.rooms[0]
            for key in ("claude_profile", "start_from", "icon", "role"):
                room["agents"][0].pop(key, None)
            await hub.rooms._save(room)
        async with peers(path) as (hub, ui, other, connector):
            await hub.ui_message(ui, request("rooms_list"))
            await hub.ui_message(ui, request("room_agent_update", **ids, role="Read"))
            assert ui.frames[-1]["payload"]["code"] == "connector_upgrade"
            await hub.ui_message(ui, request("room_agent_update", **ids, icon="bot"))
            assert ui.room["agents"][0]["icon"] == "bot"
            await hub.ui_message(ui, request("room_send", **ids, text="Old connector"))
            run = connector.last("room_run")
            assert not {"claude_profile", "role", "icon", "start_from"} & run.keys()
            await hub.rooms.event(connector, dict(run, state="idle", text="OK"))
            allow_options(hub)
            for extra in (
                {},
                dict(icon="other"),
                dict(role="x" * 241),
                dict(role="ok", project="new"),
                dict(icon="code", start_from="latest"),
                dict(icon="code", permission="workspace-write"),
            ):
                await hub.ui_message(ui, request("room_agent_update", **ids, **extra))
                assert ui.frames[-1]["type"] == "room_error"
            assert ui.room["agents"][0]["icon"] == "bot"
            edit = request("room_agent_update", **ids, role="x" * 240)
            await hub.ui_message(ui, edit)
            assert other.room["agents"][0]["role"] == "x" * 240
            await hub.ui_message(ui, request("room_send", **ids, text="Codex"))
            run = connector.last("room_run")
            assert run["role"] == "x" * 240 and run["permission"] == "read-only"
            assert "claude_profile" not in run
            await hub.rooms.event(connector, dict(run, state="idle", text="OK"))
            await hub.ui_message(
                ui, request("room_agent_update", **ids, role="", icon="")
            )
            await hub.ui_message(other, edit)
            assert other.frames[-1]["type"] == "room_ack"
            assert (
                not other.room["agents"][0]["role"]
                and not other.room["agents"][0]["icon"]
            )
            await hub.ui_message(ui, request("room_agent_stop", **ids))
            await hub.ui_message(ui, request("room_agent_update", **ids, icon="bot"))
            assert other.room["agents"][0]["icon"] == "bot"
            assert other.room["agents"][0]["state"] == "stopped"
            assert len(connector.frames) == 2

    asyncio.run(check())
