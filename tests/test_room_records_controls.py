"""History boundaries, read cursors and explicit agent controls."""

import asyncio
from pathlib import Path

from test_room_records import SHELL, edit, refused
from test_rooms import (
    ADD,
    LIVE,
    Socket,
    allow_options,
    peers,
    request,
    setup,
    timed_out_run,
)

from server.hub import Hub
from server.rooms import HISTORY, Run, append

WRITE = dict(
    expected_permission="read-only", permission="workspace-write", confirmed=True
)
READ = dict(
    expected_permission="workspace-write", permission="read-only", confirmed=True
)


async def history_only(hub: Hub, ui: Socket, ids: dict) -> None:
    rid = ids["room_id"]
    for frame in (
        request("room_rename", room_id=rid, title="Other"),
        edit(ui, "room_update", title="Other"),
        edit(ui, "room_terminal_link", **SHELL),
        edit(ui, "room_terminal_replace", **SHELL),
        edit(ui, "room_terminal_unlink", **SHELL),
        request(
            "room_mark_read", room_id=rid, message_id=ui.room["messages"][-1]["id"]
        ),
        request("room_agent_add", room_id=rid, **dict(ADD, name="Other")),
        request("room_agent_remove", **ids),
        request("room_agent_terminal", **ids, terminal=""),
        request("room_agent_update", **ids, role="Edit"),
        request("room_agent_permission", **ids, **WRITE),
        request("room_agent_pause", **ids),
        request("room_agent_resume", **ids),
        request("room_agent_start", **ids),
        request("room_agent_stop", **ids),
        request("room_send", **ids, text="Go"),
        request("room_answer", **ids, question_id="old", text="Yes"),
    ):
        await refused(hub, ui, frame, "room_closed")


def test_history_is_read_only_until_reopened_and_delete_is_separate(
    tmp_path: Path,
) -> None:
    async def check() -> None:
        path = tmp_path / "db"
        async with peers(path) as (hub, ui, other, connector):
            hub.term.machines["box"].sessions = LIVE
            await hub.ui_message(
                ui,
                request(
                    "room_create",
                    title="Demo",
                    shared_terminal=SHELL,
                    agent=dict(ADD, terminal="code"),
                ),
            )
            ids = dict(room_id=ui.room["id"], agent_id=ui.room["agents"][0]["id"])
            await hub.ui_message(ui, request("room_send", **ids, text="Ready?"))
            run = connector.last("room_run")
            await hub.rooms.event(
                connector, dict(run, state="idle", text="Yes", resume_id="private")
            )
            await hub.ui_message(ui, request("room_agent_pause", **ids))
            await hub.ui_message(
                ui,
                request(
                    "room_agent_add", room_id=ids["room_id"], **dict(ADD, name="Red")
                ),
            )
            aid = ui.last("room_ack")["agent_id"]
            await hub.ui_message(
                ui, request("room_agent_stop", room_id=ids["room_id"], agent_id=aid)
            )
            saved = ui.room
            close = edit(ui, "room_close")
            await hub.ui_message(ui, close)
            assert other.room == dict(saved, status="closed", revision=1)
            await history_only(hub, other, ids)
            await refused(hub, ui, edit(ui, "room_restore"), "invalid_transition")
            await hub.ui_message(ui, edit(ui, "room_archive"))
            assert other.room == dict(saved, status="archived", revision=2)
            await history_only(hub, other, ids)
            assert len(connector.frames) == 1 and not hub.rooms.runs
        async with peers(path) as (hub, ui, other, connector):
            hub.term.machines.clear()
            await hub.ui_message(ui, request("rooms_list"))
            assert ui.room == dict(saved, status="archived", revision=2)
            await refused(hub, ui, edit(ui, "room_reopen"), "invalid_transition")
            await hub.ui_message(ui, edit(ui, "room_restore"))
            assert other.room == dict(saved, status="closed", revision=3)
            await hub.ui_message(ui, edit(ui, "room_reopen"))
            await hub.ui_message(other, close)
            assert other.frames[-1]["type"] == "room_ack"
            assert ui.room == other.room == dict(saved, revision=4)
            assert [a["state"] for a in ui.room["agents"]] == ["idle", "stopped"]
            assert ui.room["agents"][0]["paused"] is True
            assert hub.rooms.rooms[0]["agents"][0]["resume_id"] == "private"
            await hub.ui_message(ui, edit(ui, "room_archive"))
            assert other.room["status"] == "archived"
            delete = request("room_delete", room_id=ids["room_id"])
            await hub.ui_message(other, delete)
            assert ui.last("rooms_state") == {"rooms": []}
            assert not connector.frames
        async with peers(path) as (hub, ui, _, connector):
            await hub.ui_message(ui, delete)
            assert ui.last("room_ack") == delete["payload"]
            await hub.ui_message(ui, request("rooms_list"))
            assert not ui.last("rooms_state")["rooms"] and not connector.frames

    asyncio.run(check())


def test_closure_needs_known_inactive_state_and_no_runs(tmp_path: Path) -> None:
    async def check() -> None:
        async with peers(tmp_path / "db") as (hub, ui, _, connector):
            ids = await setup(hub, ui)

            async def blocked() -> None:
                for action in ("room_close", "room_archive", "room_delete"):
                    await refused(hub, ui, edit(ui, action), "room_active")

            agent = hub.rooms.rooms[0]["agents"][0]
            for state in (
                "queued",
                "working",
                "waiting",
                "question",
                "unconfirmed",
                "new",
                None,
            ):
                agent["state"] = state
                await blocked()
            agent.update(state="idle", question_id="pending")
            await blocked()
            agent.pop("question_id")
            hub.rooms.runs["orphan"] = Run(connector, "other", ids["room_id"])
            await blocked()
            hub.rooms.runs.clear()
            await timed_out_run(hub, ui, connector, ids)
            await blocked()
            await refused(hub, ui, request("room_agent_pause", **ids), "invalid_pause")
            await refused(
                hub,
                ui,
                request("room_agent_permission", **ids, **WRITE),
                "agent_not_idle",
            )
            assert len(connector.frames) == 1
        async with peers(tmp_path / "db") as (hub, ui, _, connector):
            await hub.ui_message(ui, request("rooms_list"))
            assert not hub.rooms.runs and ui.room["agents"][0]["state"] == "unconfirmed"
            await refused(hub, ui, edit(ui, "room_close"), "room_active")
            await hub.ui_message(ui, request("room_agent_stop", **ids))
            await hub.ui_message(ui, edit(ui, "room_close"))
            assert ui.room["status"] == "closed" and not connector.frames
            await hub.ui_message(ui, request("room_delete", room_id=ids["room_id"]))
            assert not hub.rooms.rooms

    asyncio.run(check())


def test_mark_read_is_explicit_shared_monotonic_and_retained(tmp_path: Path) -> None:
    async def check() -> None:
        path = tmp_path / "db"
        async with peers(path) as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            await hub.ui_message(ui, request("room_send", **ids, text="Go"))
            run = connector.last("room_run")
            await hub.rooms.event(connector, dict(run, state="idle", text="OK"))
            await hub.ui_message(ui, request("rooms_list"))
            assert ui.room["read_id"] is None
            first, last = [m["id"] for m in ui.room["messages"]]

            def mark(message: object) -> dict:
                return request(
                    "room_mark_read", room_id=ids["room_id"], message_id=message
                )

            for bad in (None, "wrong", [], True):
                await refused(hub, ui, mark(bad), "invalid_message")
            await hub.ui_message(ui, mark(last))
            await hub.ui_message(other, mark(first))
            assert ui.room["read_id"] == other.room["read_id"] == last
            assert ui.room["revision"] == 0
            room = hub.rooms.rooms[0]
            for i in range(HISTORY):
                append(room, room["agents"][0], "Blue", str(i))
            await refused(hub, other, mark(last), "invalid_message")
            new = room["messages"][0]["id"]
            await hub.ui_message(other, mark(new))
            assert ui.room["read_id"] == new
            assert len(connector.frames) == 1
        async with peers(path) as (hub, ui, _, connector):
            await hub.ui_message(ui, request("rooms_list"))
            assert ui.room["read_id"] == new and not connector.frames

    asyncio.run(check())


def test_pause_during_turn_preserves_question_until_resume_and_answer(
    tmp_path: Path,
) -> None:
    async def check() -> None:
        path = tmp_path / "db"
        async with peers(path) as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            await hub.ui_message(ui, request("room_send", **ids, text="Choose"))
            run = connector.last("room_run")
            pause = request("room_agent_pause", **ids)
            await hub.ui_message(other, pause)
            assert ui.room["agents"][0]["paused"] is True
            assert ui.room["agents"][0]["state"] == "working"
            assert hub.rooms.runs[ids["agent_id"]].id == run["run_id"]
            await hub.rooms.event(
                connector, dict(run, state="waiting", session="progress")
            )
            await refused(hub, ui, edit(ui, "room_close"), "room_active")
            await hub.rooms.event(
                connector,
                dict(
                    run,
                    state="idle",
                    text="Which?",
                    needs_input=True,
                    resume_id="provider-id",
                ),
            )
            agent = other.room["agents"][0]
            assert agent["state"] == "question" and agent["paused"] is True
            assert agent["question"] == "Which?" and not hub.rooms.runs
            assert len(connector.frames) == 1
            answer = dict(**ids, text="One", question_id=agent["question_id"])
        async with peers(path) as (hub, ui, other, connector):
            await hub.ui_message(ui, request("rooms_list"))
            assert ui.room["agents"][0] == agent
            blocked_answer = request("room_answer", **answer)
            for frame in (
                request("room_send", **ids, text="@Blue wake up"),
                blocked_answer,
                request("room_agent_start", **ids),
            ):
                await refused(hub, ui, frame, "agent_paused")
            await refused(hub, ui, edit(ui, "room_archive"), "room_active")
            await hub.ui_message(ui, request("room_agent_resume", **ids))
            await hub.ui_message(other, pause)
            assert other.frames[-1]["type"] == "room_ack"
            assert other.room["agents"][0] == dict(agent, paused=False)
            await refused(hub, ui, request("room_agent_start", **ids), "room_active")
            await refused(
                hub,
                ui,
                request("room_agent_permission", **ids, **WRITE),
                "agent_not_idle",
            )
            await hub.ui_message(other, request("room_agent_pause", **ids))
            assert ui.room["agents"][0] == agent
            await hub.ui_message(other, request("room_agent_resume", **ids))
            assert not connector.frames
            # A refusal keeps its receipt after resume. A fresh answer goes once.
            await hub.ui_message(ui, blocked_answer)
            assert ui.frames[-1]["payload"]["code"] == "agent_paused"
            send = request("room_answer", **answer)
            await asyncio.gather(hub.ui_message(ui, send), hub.ui_message(other, send))
            assert len(connector.frames) == 1
            resumed = connector.last("room_run")
            assert resumed["resume_id"] == "provider-id" and resumed["text"] == "One"
            await hub.rooms.event(connector, dict(resumed, state="idle", text="Done"))
            assert ui.room["agents"][0]["state"] == "idle"
            assert ui.room["agents"][0]["question_id"] is None

    asyncio.run(check())


def test_connector_stop_overrides_pause_without_restarting(tmp_path: Path) -> None:
    async def check() -> None:
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            await hub.ui_message(ui, request("room_send", **ids, text="Plan"))
            run = connector.last("room_run")
            await hub.ui_message(ui, request("room_agent_pause", **ids))
            await hub.rooms.event(connector, dict(run, state="stopped"))
            agent = other.room["agents"][0]
            assert agent["state"] == "stopped" and not agent["paused"]
            await refused(hub, ui, request("room_send", **ids, text="Go"))
            await hub.ui_message(other, request("room_agent_start", **ids))
            assert ui.room["agents"][0]["state"] == "idle"
            assert not hub.rooms.runs and len(connector.frames) == 1

    asyncio.run(check())


def test_pause_survives_edits_completion_disconnect_and_stop_races(
    tmp_path: Path,
) -> None:
    async def check() -> None:
        path = tmp_path / "db"
        async with peers(path) as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            pause = request("room_agent_pause", **ids)
            await hub.ui_message(ui, pause)
            await hub.ui_message(ui, request("room_agent_update", **ids, icon="search"))
            await hub.ui_message(ui, edit(ui, "room_update", intent="Planning"))
            assert other.room["agents"][0]["paused"] is True
            await refused(hub, ui, request("room_agent_pause", **ids), "invalid_pause")
            await refused(
                hub,
                ui,
                request("room_agent_resume", **ids, permission="workspace-write"),
                "invalid_pause",
            )
            await refused(
                hub, ui, request("room_send", **ids, text="Wake"), "agent_paused"
            )
            assert not connector.frames
            for state in ("idle", "error", "offline"):
                await hub.ui_message(ui, request("room_agent_resume", **ids))
                await hub.ui_message(ui, request("room_send", **ids, text="Go"))
                run = connector.last("room_run")
                await hub.ui_message(other, request("room_agent_pause", **ids))
                if state == "offline":
                    await hub.rooms.disconnect(connector)
                else:
                    await hub.rooms.event(
                        connector, dict(run, state=state, text="Done")
                    )
                assert ui.room["agents"][0]["paused"] is True
                assert ui.room["agents"][0]["state"] == state
                assert not hub.rooms.runs
            assert len(connector.frames) == 3
        async with peers(path) as (hub, ui, other, connector):
            await hub.ui_message(ui, request("rooms_list"))
            assert ui.room["agents"][0]["paused"] is True
            await refused(
                hub, ui, request("room_send", **ids, text="Go"), "agent_paused"
            )
            await hub.ui_message(ui, request("room_agent_resume", **ids))
            assert not connector.frames
            await hub.ui_message(ui, request("room_send", **ids, text="Go"))
            run = connector.last("room_run")
            await hub.ui_message(ui, request("room_agent_pause", **ids))
            stop = request("room_agent_stop", **ids)
            await asyncio.gather(hub.ui_message(ui, stop), hub.ui_message(other, stop))
            await hub.rooms.event(
                connector, dict(run, state="idle", text="Late", needs_input=True)
            )
            agent = ui.room["agents"][0]
            assert agent["state"] == "stopped" and not agent["paused"]
            assert not agent["question_id"] and ui.room["messages"][-1]["text"] == "Go"
            await refused(
                hub, other, request("room_agent_resume", **ids), "invalid_pause"
            )
            await refused(
                hub, other, request("room_agent_pause", **ids), "invalid_pause"
            )
            assert [f["type"] for f in connector.frames] == ["room_run", "room_cancel"]

    asyncio.run(check())


def test_permission_change_is_idle_confirmed_and_checks_connector(
    tmp_path: Path,
) -> None:
    async def check() -> None:
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            for invalid in (
                {},
                dict(WRITE, confirmed=1),
                dict(WRITE, confirmed="true"),
                dict(WRITE, confirmed=False),
                dict(WRITE, permission=["workspace-write"]),
                dict(WRITE, permission="allow-all"),
                dict(WRITE, expected_permission=None),
                dict(WRITE, permission="read-only"),
                dict(WRITE, project="demo"),
                dict(WRITE, role="Write"),
                dict(WRITE, text="Go"),
            ):
                await refused(
                    hub,
                    ui,
                    request("room_agent_permission", **ids, **invalid),
                    "invalid_permission",
                )
            await refused(
                hub, ui, request("room_agent_update", **ids, role="", **WRITE)
            )
            box = hub.term.machines.pop("box")
            await refused(hub, ui, request("room_agent_permission", **ids, **WRITE))
            hub.term.machines["box"] = box
            for field in ("projects", "providers"):
                saved = getattr(box, field)
                setattr(box, field, [])
                await refused(hub, ui, request("room_agent_permission", **ids, **WRITE))
                setattr(box, field, saved)
            await hub.ui_message(ui, request("room_agent_pause", **ids))
            await refused(
                hub,
                ui,
                request("room_agent_permission", **ids, **WRITE),
                "agent_not_idle",
            )
            await hub.ui_message(ui, request("room_agent_resume", **ids))
            assert not connector.frames
            await hub.ui_message(ui, request("room_send", **ids, text="Go"))
            assert connector.last("room_run")["permission"] == "read-only"
            await refused(
                hub,
                other,
                request("room_agent_permission", **ids, **WRITE),
                "agent_not_idle",
            )
            hub.rooms.rooms[0]["agents"][0]["state"] = "idle"
            await refused(
                hub,
                other,
                request("room_agent_permission", **ids, **WRITE),
                "agent_not_idle",
            )
            assert len(connector.frames) == 1

    asyncio.run(check())


def test_permission_preserves_history_and_options_and_replays_after_restart(
    tmp_path: Path,
) -> None:
    async def check() -> None:
        path = tmp_path / "db"
        async with peers(path) as (hub, ui, other, connector):
            allow_options(hub)
            agent = dict(
                ADD,
                provider="claude",
                model="opus[1m]",
                claude_profile="work",
                role="Review",
                icon="pen",
                start_from="latest",
            )
            await hub.ui_message(ui, request("room_create", title="Demo", agent=agent))
            ids = dict(room_id=ui.room["id"], agent_id=ui.room["agents"][0]["id"])
            await hub.ui_message(ui, request("room_send", **ids, text="Plan"))
            run = connector.last("room_run")
            await hub.rooms.event(
                connector, dict(run, state="idle", text="Ready", resume_id="private")
            )
            before = ui.room["agents"][0]
            history = ui.room["messages"]
            change = request("room_agent_permission", **ids, **WRITE)
            stale = request("room_agent_permission", **ids, **WRITE)
            await asyncio.gather(
                hub.ui_message(ui, change), hub.ui_message(other, stale)
            )
            assert other.frames[-1]["payload"]["code"] == "stale_permission"
            assert other.room["agents"][0] == dict(before, permission="workspace-write")
            assert ui.room["messages"] == history and len(connector.frames) == 1
        async with peers(path) as (hub, ui, other, connector):
            allow_options(hub)
            await hub.ui_message(ui, request("rooms_list"))
            assert "private" not in str(ui.room) and ui.room["messages"] == history
            await hub.ui_message(
                ui, request("room_send", **ids, text="Work", permission="other")
            )
            run = connector.last("room_run")
            assert (
                run["permission"] == "workspace-write" and run["resume_id"] == "private"
            )
            assert [m["text"] for m in run["context"]] == ["Plan", "Ready"]
            for key in ("project", "provider", "model", "claude_profile", "role"):
                assert run[key] == agent[key]
            await hub.rooms.event(connector, dict(run, state="idle", text="Done"))
            hub.term.machines["box"].claude_profiles = []
            await refused(
                hub,
                ui,
                request("room_agent_permission", **ids, **READ),
                "profile_unavailable",
            )
            allow_options(hub)
            await hub.ui_message(ui, request("room_agent_permission", **ids, **READ))
            await hub.ui_message(other, change)
            assert other.frames[-1]["type"] == "room_ack"
            await hub.ui_message(other, stale)
            assert other.frames[-1]["payload"]["code"] == "stale_permission"
            await hub.ui_message(ui, request("rooms_list"))
            assert ui.room["agents"][0] == before and len(connector.frames) == 1

    asyncio.run(check())
