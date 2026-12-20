"""Exercise the Hub with real SQLite and in-memory websocket peers."""

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from server.db import Database
from server.hub import Hub
from server.rooms import HISTORY, append


class Socket:
    def __init__(self):
        self.frames = []
        self.failed = False

    async def send_text(self, data):
        if self.failed:
            raise OSError
        self.frames.append(json.loads(data))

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
            for overrides in (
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
            assert not ui.room["messages"]
            hub.term.machines["box"].projects = []
            await hub.ui_message(ui, request("room_send", **ids, text="Test"))
            assert ui.frames[-1]["type"] == "room_error"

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
