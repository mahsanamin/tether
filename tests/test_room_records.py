"""Room setup and edits through the real relay and disposable SQLite stores."""

import asyncio
import json
import sqlite3
from copy import deepcopy
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_rooms import ADD, LIVE, Socket, peers, request, setup

from server import main
from server.hub import Hub
from server.terminals import Machine

SHELL = dict(machine="box", session="code")
REMOTE = dict(machine="lab", session="code")
DETAILS = dict(
    brief="What changed?",
    machine="box",
    project="demo",
    source_url="https://example.org/item/2",
    intent="Investigate",
    context="Private notes\n@Blue do not send",
    now="Collect examples",
    next="Review",
    links=["http://localhost:3000/a", "https://[::1]/b#part"],
    outcomes=["Reproduced", "Found the cause"],
)


def edit(ui: Socket, action: str, **values: object) -> dict:
    return request(
        action, room_id=ui.room["id"], expected_revision=ui.room["revision"], **values
    )


async def refused(hub: Hub, ui: Socket, frame: dict, code: str | None = None) -> None:
    before = deepcopy(hub.rooms.rooms)
    await hub.ui_message(ui, frame)
    error = ui.frames[-1]
    assert error["type"] == "room_error", frame
    assert error["payload"]["request_id"] == frame["payload"]["request_id"]
    assert error["payload"]["message"]
    if code:
        assert error["payload"]["code"] == code
    assert hub.rooms.rooms == before


def test_two_websockets_discover_features_and_share_ssh_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Isolate the room cache as well as the database used by the app lifespan.
    hub = Hub(main.db)
    monkeypatch.setattr(main, "hub", hub)
    with (
        TestClient(main.app) as client,
        client.websocket_connect("/ws/terminal") as ssh,
        client.websocket_connect("/ws/ui") as ui,
        client.websocket_connect("/ws/ui") as other,
    ):
        for browser in (ui, other):
            assert browser.receive_json()["type"] == "welcome"
        ui.send_json(dict(type="rooms_list", payload={"features": True}))
        state = ui.receive_json()["payload"]
        assert state["rooms"] == []
        assert set(state["features"]) == {
            "room_update",
            "room_send_many",
            "room_queue",
            "room_send_now",
            "room_terminal_link",
            "room_terminal_replace",
            "room_terminal_unlink",
            "room_close",
            "room_reopen",
            "room_archive",
            "room_restore",
            "room_mark_read",
            "room_agent_add_terminal",
            "room_agent_identity",
            "room_agent_appearance",
            "room_tabs",
            "room_agent_pause",
            "room_agent_resume",
            "room_agent_permission",
        }
        other.send_json(dict(type="rooms_list"))
        assert other.receive_json()["payload"] == {"rooms": []}

        ssh.send_json(
            dict(type="term_register", payload=dict(machine="lab", transport="ssh"))
        )
        assert ssh.receive_json()["type"] == "term_registered"
        ssh.send_json(dict(type="term_sessions", payload=dict(sessions=LIVE)))
        for browser in (ui, other):
            assert browser.receive_json()["type"] == "term_machines"
            assert (
                browser.receive_json()["payload"]["machines"][0]["transport"] == "ssh"
            )
        ui.send_json(
            request(
                "room_create", title="Shell", purpose="live", shared_terminal=REMOTE
            )
        )
        assert ui.receive_json()["type"] == "room_ack"
        state = ui.receive_json()
        assert state == other.receive_json()
        room = state["payload"]["rooms"][0]
        assert room["terminals"] == [room["live_source"]] == [REMOTE]
        assert not room["agents"] and not hub.term.streams
        # Only an independent, explicit open from the other client attaches.
        other.send_json(dict(type="term_open", payload=room["terminals"][0]))
        opened = other.receive_json()
        assert opened["type"] == "term_opened"
        assert ssh.receive_json()["type"] == "term_attach"
        assert hub.term.streams[opened["payload"]["stream"]].typing is False


def test_old_snapshot_and_empty_task_research_rooms(tmp_path: Path) -> None:
    async def check() -> None:
        path = tmp_path / "old.db"
        async with peers(path) as (hub, ui, _, connector):
            ids = await setup(hub, ui)
            await hub.ui_message(ui, request("room_send", **ids, text="Check"))
            run = connector.last("room_run")
            await hub.rooms.event(
                connector, dict(run, state="idle", text="Done", resume_id="private")
            )
            current = hub.rooms.rooms[0]
            legacy = {k: current[k] for k in ("id", "title", "agents", "messages")}
            legacy["agents"][0].pop("paused")
            legacy["agents"][0]["history_after"] = legacy["messages"][0]["id"]
            await hub.rooms._save(legacy)

        async with peers(path) as (hub, ui, other, connector):
            await hub.ui_message(ui, request("rooms_list", features=True))
            room = ui.room
            assert room["messages"] == legacy["messages"]
            assert room["agents"][0]["paused"] is False
            assert "private" not in str(room) and "history_after" not in str(room)
            assert room["purpose"] == "general" and room["status"] == "open"
            assert room["revision"] == 0 and room["read_id"] is None
            assert room["live_source"] is None and room["terminals"] == []
            for key in DETAILS:
                assert room[key] == ([] if key in ("links", "outcomes") else "")
            hub.term.machines.clear()
            for purpose in ("general", "task", "research"):
                await hub.ui_message(
                    ui, request("room_create", title="Notes", purpose=purpose)
                )
                new = other.last("rooms_state")["rooms"][-1]
                assert new["purpose"] == purpose
                assert new["agents"] == new["messages"] == []
            await hub.ui_message(ui, edit(ui, "room_update", brief="New"))
            assert other.room["brief"] == "New" and not connector.frames

        async with peers(path) as (hub, ui, _, connector):
            await hub.ui_message(ui, request("rooms_list"))
            assert ui.room["revision"] == 1 and ui.room["brief"] == "New"
            research = ui.last("rooms_state")["rooms"][-1]
            await hub.ui_message(
                ui, request("room_agent_add", room_id=research["id"], **ADD)
            )
            assert ui.last("room_ack")["room_id"] == research["id"]
            assert not connector.frames
            await hub.ui_message(ui, request("room_send", **ids, text="Continue"))
            assert connector.last("room_run")["resume_id"] == "private"

    asyncio.run(check())


def test_atomic_setup_replay_and_work_stays_out_of_turns(tmp_path: Path) -> None:
    async def check() -> None:
        path = tmp_path / "db"
        create = request(
            "room_create",
            title=" Live ",
            purpose="live",
            **DETAILS,
            shared_terminal=SHELL,
            agent=dict(ADD, terminal="pin", icon="bot"),
        )
        async with peers(path) as (hub, ui, other, connector):
            hub.term.machines["box"].sessions = [*LIVE, dict(name="pin", exited=False)]
            await asyncio.gather(
                hub.ui_message(ui, create), hub.ui_message(other, create)
            )
            assert ui.last("room_ack") == other.last("room_ack")
            assert ui.room == other.room and ui.room["title"] == "Live"
            assert ui.room["terminals"] == [SHELL] and ui.room["live_source"] == SHELL
            assert ui.room["agents"][0]["terminal"] == "pin"
            assert {k: ui.room[k] for k in DETAILS} == DETAILS
            assert (
                not connector.frames and not ui.room["messages"] and not hub.rooms.runs
            )
            rows = await hub.db.conn.execute_fetchall(
                "SELECT kind, body FROM room_records ORDER BY kind"
            )
            assert [row[0] for row in rows] == ["receipt", "room"]
            assert json.loads(rows[0][1])["payload"] == ui.last("room_ack")
            assert json.loads(rows[1][1]) == hub.rooms.rooms[0]
            saved = ui.room
            receipt = ui.last("room_ack")

        async with peers(path) as (hub, ui, _, connector):
            await hub.ui_message(ui, create)
            assert ui.last("room_ack") == receipt and len(ui.frames) == 1
            await hub.ui_message(ui, request("rooms_list"))
            assert ui.room == saved and not connector.frames
            ids = dict(room_id=receipt["room_id"], agent_id=receipt["agent_id"])
            await hub.ui_message(ui, request("room_send", **ids, text="First"))
            run = connector.last("room_run")
            assert run["text"] == "First" and run["context"] == []
            await hub.rooms.event(connector, dict(run, state="idle", text="Reply"))
            await hub.ui_message(
                ui, request("room_send", **ids, text="Second", context=DETAILS)
            )
            run = connector.last("room_run")
            assert run["context"] == [
                dict(author="You", text="First"),
                dict(author="Blue", text="Reply"),
            ]
            assert set(run) == {
                "room_id",
                "agent_id",
                "run_id",
                "model",
                "project",
                "provider",
                "permission",
                "resume_id",
                "text",
                "context",
            }
            assert [f["type"] for f in connector.frames] == ["room_run", "room_run"]

    asyncio.run(check())


def test_invalid_records_and_forged_urls_never_create_a_partial_room(
    tmp_path: Path,
) -> None:
    async def check() -> None:
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            hub.term.machines["box"].sessions = LIVE
            bad = [
                dict(purpose="live"),
                dict(purpose="unknown"),
                dict(purpose=[]),
                dict(project="demo"),
                dict(machine="gone"),
                dict(machine=False),
                dict(machine="box", project="/path"),
                dict(machine="box", project=[]),
                dict(machine="box", project="missing"),
                dict(brief=None),
                dict(now=4),
                dict(context="a\x00b"),
                dict(intent="x" * 4097),
                dict(next={}),
                dict(links="https://example.org"),
                dict(links=[""]),
                dict(links=["https://example.org"] * 17),
                dict(outcomes=[1]),
                dict(outcomes=[" "]),
                dict(outcomes=["x" * 1025]),
                dict(outcomes=["x"] * 17),
                dict(status="closed"),
                dict(terminals=[SHELL]),
                dict(live_source=SHELL),
                dict(read_id="forged"),
                dict(messages=[]),
                dict(revision=100),
                dict(shared_terminal=None),
                dict(shared_terminal="code"),
                dict(shared_terminal=dict(SHELL, typing=True)),
                dict(shared_terminal=dict(SHELL, session=[])),
                dict(shared_terminal=dict(SHELL, machine=None)),
                dict(shared_terminal=dict(SHELL, session="old")),
                dict(shared_terminal=dict(SHELL, session=LIVE[-1]["name"])),
                dict(shared_terminal=REMOTE),
            ]
            for link in (
                None,
                [],
                3,
                "data:text/html,hello",
                "javascript:alert(1)",
                "//site",
                "file:///tmp",
                "https://",
                "http:////evil",
                "https://%0a.example.org",
                "http://[bad",
                "http://[::1]extra",
                "https://name:pw@host",
                "http://@bad",
                "https://host:99999",
                "http://host:bad",
                "https://host\\@other",
                "http://ex ample",
                "http://host/a\nb",
                "\thttps://host",
                "https://host/\x00",
                "http://a/" + "x" * 2040,
            ):
                bad.extend([dict(source_url=link), dict(links=[link])])
            for extra in bad:
                await refused(
                    hub, ui, request("room_create", title="Demo", agent=ADD, **extra)
                )
            for overrides in (
                dict(project="missing"),
                dict(provider="claude"),
                dict(permission=True),
                dict(terminal="old"),
                dict(terminal="gone"),
                dict(name="You"),
            ):
                await refused(
                    hub,
                    ui,
                    request(
                        "room_create",
                        title="Live",
                        purpose="live",
                        shared_terminal=SHELL,
                        agent=dict(ADD, **overrides),
                        **DETAILS,
                    ),
                )
            assert not hub.rooms.rooms and not other.frames and not connector.frames
            rows = await hub.db.conn.execute_fetchall(
                "SELECT * FROM room_records WHERE kind='room'"
            )
            assert not rows

    asyncio.run(check())


def test_edits_use_revision_and_leave_previous_values_intact(tmp_path: Path) -> None:
    async def check() -> None:
        path = tmp_path / "db"
        async with peers(path) as (hub, ui, other, connector):
            await hub.ui_message(
                ui, request("room_create", title="Task", purpose="task", **DETAILS)
            )
            rid = ui.room["id"]
            first = edit(
                ui,
                "room_update",
                title=" First ",
                links=["https://valid.test/"],
                now="Today",
            )
            late = edit(other, "room_update", title="Second")
            await asyncio.gather(hub.ui_message(ui, first), hub.ui_message(other, late))
            assert ui.room == other.room and ui.room["title"] == "First"
            assert ui.room["now"] == "Today" and ui.room["revision"] == 1
            stale = other.frames[-1]
            assert stale["payload"]["code"] == "stale_revision"
            for rev in (True, False, 1.0, "1", None, [], -1):
                await refused(
                    hub,
                    ui,
                    request(
                        "room_update", room_id=rid, expected_revision=rev, now="No"
                    ),
                    "stale_revision",
                )
            hub.term.machines["lab"] = Machine("lab", Socket(), projects=["demo"])
            for change in (
                {},
                dict(purpose="live"),
                dict(live_source=REMOTE),
                dict(agents=[]),
                dict(links=["https://ok", "javascript:bad"]),
                dict(outcomes=["result"], machine="lab"),
                dict(machine="", project="demo"),
                dict(brief="a", context=None),
                dict(permission="workspace-write"),
            ):
                await refused(hub, ui, edit(ui, "room_update", **change))
            await hub.ui_message(
                ui, request("room_rename", room_id=rid, title="Legacy")
            )
            assert other.room["revision"] == 2
            await refused(
                hub,
                ui,
                request("room_rename", room_id=rid, expected_revision=1, title="Old"),
                "stale_revision",
            )
            hub.term.machines.clear()
            await hub.ui_message(
                other,
                edit(
                    other,
                    "room_update",
                    next="Offline edit",
                    outcomes=[],
                    links=[],
                    source_url="",
                ),
            )
            assert ui.room["next"] == "Offline edit" and ui.room["machine"] == "box"
            await hub.ui_message(ui, edit(ui, "room_update", machine="", project=""))
            final = other.room
            assert final["revision"] == 4 and final["machine"] == final["project"] == ""
            assert (
                final["links"] == final["outcomes"] == [] and final["source_url"] == ""
            )
            assert not connector.frames
        async with peers(path) as (hub, ui, _, connector):
            await hub.ui_message(ui, first)
            assert ui.frames[-1]["type"] == "room_ack"
            await hub.ui_message(ui, late)
            assert ui.frames[-1] == stale
            await hub.ui_message(ui, request("rooms_list"))
            assert ui.room == final and not connector.frames

    asyncio.run(check())


def test_shared_shortcuts_are_scoped_and_independent_from_pins(tmp_path: Path) -> None:
    async def check() -> None:
        path = tmp_path / "db"
        async with peers(path) as (hub, ui, other, connector):
            box = hub.term.machines["box"]
            box.sessions = [*LIVE, dict(name="replacement", exited=False)]
            lab = Machine("lab", Socket(), sessions=LIVE, transport="ssh")
            hub.term.machines["lab"] = lab
            await hub.ui_message(
                ui,
                request(
                    "room_create", title="Live", purpose="live", shared_terminal=SHELL
                ),
            )
            rid = ui.room["id"]
            await hub.ui_message(
                ui, request("room_agent_add", room_id=rid, **ADD, terminal="code")
            )
            assert other.room["agents"][0]["terminal"] == "code"
            assert ui.room["revision"] == 0
            for agent in (
                dict(ADD, name="blue"),
                dict(ADD, name="Red", terminal="old"),
                dict(ADD, name="Red", terminal=None),
                dict(ADD, name="Red", terminal="gone"),
            ):
                await refused(hub, ui, request("room_agent_add", room_id=rid, **agent))
            await refused(
                hub, ui, edit(ui, "room_terminal_link", **SHELL), "terminal_conflict"
            )
            await refused(
                hub,
                ui,
                edit(ui, "room_terminal_replace", **REMOTE),
                "terminal_conflict",
            )
            replacement = dict(SHELL, session="replacement")
            await refused(
                hub,
                ui,
                edit(ui, "room_terminal_link", **dict(replacement, machine="lab")),
                "terminal_unavailable",
            )
            await hub.ui_message(ui, edit(ui, "room_terminal_link", **REMOTE))
            assert other.room["terminals"] == [SHELL, REMOTE]
            stale_unlink = edit(ui, "room_terminal_unlink", **SHELL)
            change = edit(other, "room_terminal_replace", **replacement)
            await hub.ui_message(other, change)
            assert ui.room["revision"] == 2
            assert ui.room["terminals"] == [REMOTE, replacement]
            assert ui.room["agents"][0]["terminal"] == "code"
            assert ui.room["live_source"] == SHELL
            await refused(hub, ui, stale_unlink, "stale_revision")
            await refused(
                hub, ui, edit(ui, "room_terminal_unlink", **SHELL), "terminal_conflict"
            )
            box.sessions = []
            await refused(
                hub,
                ui,
                edit(ui, "room_terminal_replace", **SHELL),
                "terminal_unavailable",
            )
            assert not lab.ws.frames and not connector.frames and not hub.term.streams
        async with peers(path) as (hub, ui, other, connector):
            hub.term.machines.clear()
            await hub.ui_message(ui, request("rooms_list"))
            assert ui.room["terminals"] == [REMOTE, replacement]
            for pair in (replacement, REMOTE):
                await hub.ui_message(ui, edit(ui, "room_terminal_unlink", **pair))
            await hub.ui_message(other, change)
            assert other.frames[-1]["type"] == "room_ack"
            assert other.room["terminals"] == [] and other.room["revision"] == 4
            assert other.room["live_source"] == SHELL
            assert other.room["agents"][0]["terminal"] == "code"
            assert not connector.frames

    asyncio.run(check())


def test_unavailable_and_progress_sessions_on_create_link_and_add(
    tmp_path: Path,
) -> None:
    async def check() -> None:
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            await hub.ui_message(ui, request("room_send", **ids, text="Go"))
            run = connector.last("room_run")
            await hub.rooms.event(
                connector, dict(run, state="working", session="display")
            )
            box = hub.term.machines["box"]
            for sessions, error, name in [
                (LIVE, None, "display"),
                ([dict(name="display", exited=False)], None, "display"),
                (LIVE, None, LIVE[-1]["name"]),
                (LIVE, None, "old"),
                (LIVE, "listing failed", "code"),
                ([*LIVE, *LIVE], None, "code"),
                ([], None, "code"),
            ]:
                box.sessions, box.error = sessions, error
                pair = dict(SHELL, session=name)
                for frame in (
                    request(
                        "room_create",
                        title="From shell",
                        purpose="live",
                        shared_terminal=pair,
                    ),
                    edit(other, "room_terminal_link", **pair),
                    request(
                        "room_agent_add",
                        room_id=ids["room_id"],
                        **dict(ADD, name="New"),
                        terminal=name,
                    ),
                    request("room_agent_terminal", **ids, terminal=name),
                ):
                    await refused(hub, other, frame, "terminal_unavailable")
            # An old refusal is a receipt even after the machine becomes ready.
            box.sessions = LIVE
            await hub.ui_message(ui, frame)
            assert ui.frames[-1]["type"] == "room_error"
            assert len(connector.frames) == 1
            assert len(ui.room["agents"]) == 1 and ui.room["terminals"] == []

    asyncio.run(check())


def test_interrupted_save_does_not_publish_setup_or_modify_nested_state(
    tmp_path: Path,
) -> None:
    async def check() -> None:
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            hub.term.machines["box"].sessions = LIVE
            create = request(
                "room_create",
                title="All",
                purpose="live",
                shared_terminal=SHELL,
                agent=dict(ADD, terminal="code"),
                **DETAILS,
            )

            await hub.ui_message(ui, request("rooms_list"))
            ui.frames.clear()
            conn = hub.db.conn
            # Reject the second row. SQLite must also undo the first row.
            trigger = """
                CREATE TEMP TRIGGER reject_receipt BEFORE INSERT ON room_records
                WHEN NEW.kind = 'receipt'
                BEGIN SELECT RAISE(ABORT, 'receipt rejected'); END
            """
            await conn.execute(trigger)
            with pytest.raises(sqlite3.IntegrityError, match="receipt rejected"):
                await hub.ui_message(ui, create)
            assert not await conn.execute_fetchall("SELECT * FROM room_records")
            assert not hub.rooms.rooms and not ui.frames and not other.frames
            await conn.execute("DROP TRIGGER reject_receipt")
            await hub.ui_message(ui, create)
            rid = ui.room["id"]
            saved = deepcopy(hub.rooms.rooms)
            await conn.execute(trigger)
            for frame in (
                edit(ui, "room_terminal_unlink", **SHELL),
                edit(ui, "room_update", links=[], outcomes=[]),
                request(
                    "room_agent_pause",
                    room_id=rid,
                    agent_id=ui.room["agents"][0]["id"],
                ),
            ):
                with pytest.raises(sqlite3.IntegrityError, match="receipt rejected"):
                    await hub.ui_message(ui, frame)
                assert hub.rooms.rooms == saved
                rows = await conn.execute_fetchall(
                    "SELECT body FROM room_records WHERE kind='room'"
                )
                assert [json.loads(row[0]) for row in rows] == saved
            assert len(other.frames) == 1 and not connector.frames

    asyncio.run(check())
