"""Real room storage, capability negotiation and the scoped terminal relay."""

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import pytest
from test_rooms import ADD, Socket, peers, request

from server import protocol as P

DESIGN = dict(id="d" * 32, name="Designer")
OTHER = dict(id="e" * 32, name="Other")
PIN = dict(terminal="games", tab=DESIGN)
MEMBER = dict(kind="terminal", name="Designer", machine="box", **PIN)
OPEN = dict(machine="box", session="games", tab=DESIGN)
GAMES = dict(
    name="games", exited=False, tabs=["Other", "Designer"], room_tabs=[OTHER, DESIGN]
)


async def connector(hub, conn, frame, **payload):
    await hub.term.connector_message(conn, P.frame(frame, payload), lambda _: True)


@asynccontextmanager
async def live(path, **settings):
    async with peers(path) as (hub, ui, other, conn):
        hub.term.machines.clear()
        hello = dict(
            machine="box",
            backend="zellij",
            room_tabs=True,
            photos=True,
            projects=["demo"],
            providers=["codex"],
            agent_options=True,
        )
        await connector(hub, conn, P.TERM_REGISTER, **(hello | settings))
        await connector(hub, conn, P.TERM_SESSIONS, sessions=[GAMES])
        yield hub, ui, other, conn


def test_terminal_member_round_trip_and_no_chat_route(tmp_path):
    async def check():
        path = tmp_path / "db"
        async with live(path, projects=[], providers=[]) as (hub, ui, other, conn):
            assert conn.last(P.TERM_REGISTERED)["room_tabs"] is True
            assert ui.last(P.TERM_MACHINES)["machines"][0]["sessions"][0][
                "room_tabs"
            ] == [OTHER, DESIGN]
            await hub.ui_message(ui, P.frame("rooms_list", {"features": True}))
            assert "room_tabs" in ui.last("rooms_state")["features"]
            create = request("room_create", title="Games", purpose="live", agent=MEMBER)
            await hub.ui_message(ui, create)
            await hub.ui_message(ui, create)
            [agent] = ui.room["agents"]
            assert ui.room == other.room
            assert ui.room["terminals"] == []
            assert ui.room["live_source"] == dict(machine="box", session="games")
            assert agent == dict(
                MEMBER,
                id=ui.last("room_ack")["agent_id"],
                state="idle",
                paused=False,
                session=None,
            )
            ids = dict(room_id=ui.room["id"], agent_id=agent["id"])
            for kind in (
                "room_send",
                "room_answer",
                "room_agent_start",
                "room_agent_stop",
                "room_agent_pause",
                "room_agent_resume",
                "room_agent_permission",
                "room_agent_update",
            ):
                await hub.ui_message(ui, request(kind, **ids, text="echo no"))
                assert ui.last("room_error")["code"] == "terminal_only"
            for extra in (
                dict(role="Edit"),
                dict(permission="workspace-write"),
                dict(terminal="games", tab=OTHER),
                dict(zellij_session="games"),
            ):
                edit = request("room_agent_update", **ids, icon="bug", **extra)
                await hub.ui_message(ui, edit)
                assert ui.frames[-1]["payload"]["code"] == "terminal_only"
            await hub.ui_message(ui, request("room_agent_update", **ids, color="red"))
            assert ui.frames[-1]["payload"]["code"] == "invalid_color"
            edit = request("room_agent_update", **ids, icon="flask", color="teal")
            await hub.ui_message(ui, edit)
            agent = dict(agent, icon="flask", color="teal")
            assert other.room["agents"] == [agent]
            for pin in (
                {"terminal": ""},
                {"terminal": "games"},
                {"terminal": "games", "tab": dict(DESIGN, id=OTHER["id"])},
            ):
                await hub.ui_message(ui, request("room_agent_terminal", **ids, **pin))
                assert ui.frames[-1]["type"] == "room_error"
            assert not ui.room["messages"]
            assert [f["type"] for f in conn.frames] == [P.TERM_REGISTERED]
        async with live(path) as (hub, ui, other, conn):
            await hub.ui_message(ui, P.frame("rooms_list"))
            assert ui.room["agents"] == [agent]
            await hub.ui_message(
                ui, request("room_agent_terminal", **ids, terminal="games", tab=OTHER)
            )
            assert ui.room["agents"][0]["tab"] == OTHER
            await hub.ui_message(
                ui, request("room_agent_add", room_id=ids["room_id"], **ADD, **PIN)
            )
            chat = ui.room["agents"][1]
            assert chat["terminal"] == "games" and chat["tab"] == DESIGN
            assert chat["permission"] == "read-only"
            assert [f["type"] for f in conn.frames] == [P.TERM_REGISTERED]
            await hub.ui_message(
                ui,
                request(
                    "room_send",
                    room_id=ids["room_id"],
                    agent_id=chat["id"],
                    text="@Designer hello",
                ),
            )
            run = conn.last("room_run")
            assert run["text"] == "@Designer hello" and run["agent_id"] == chat["id"]
            assert not ({"tab", "terminal"} & run.keys())
            assert [f["type"] for f in conn.frames] == [P.TERM_REGISTERED, "room_run"]
            await hub.ui_message(ui, request("room_agent_remove", **ids))
            assert (
                len(ui.room["agents"]) == 1 and ui.room["agents"][0]["id"] == chat["id"]
            )
            assert len(conn.frames) == 2

    asyncio.run(check())


def test_pin_edit_and_legacy_session_link(tmp_path):
    async def check():
        async with live(tmp_path / "db") as (hub, ui, other, conn):
            link = dict(machine="box", session="games")
            await hub.ui_message(
                ui,
                request(
                    "room_create",
                    title="Old",
                    agent=dict(ADD, terminal="games"),
                    shared_terminal=link,
                ),
            )
            ids = dict(room_id=ui.room["id"], agent_id=ui.room["agents"][0]["id"])
            original = ui.room["agents"][0]
            assert "tab" not in original and original["terminal"] == "games"
            await hub.ui_message(
                ui, request("room_agent_update", **ids, role="writer", **PIN)
            )
            assert ui.room["agents"][0] == dict(original, role="writer", **PIN)
            await hub.ui_message(
                ui, request("room_agent_terminal", **ids, terminal="games")
            )
            assert ui.last("room_error")["code"] == "invalid_tab"
            await hub.ui_message(
                ui,
                P.frame(
                    "room_agent_add",
                    dict(MEMBER, room_id=ids["room_id"], request_id=str(uuid4())),
                ),
            )
            assert ui.room["agents"][1]["tab"] == DESIGN
            assert ui.room["terminals"] == [link]
            await connector(hub, conn, P.TERM_SESSIONS, sessions=[])
            await hub.ui_message(
                ui,
                request(
                    "room_agent_update",
                    **ids,
                    role="changed",
                    terminal="games",
                    tab=OTHER,
                ),
            )
            assert ui.last("room_error")["code"] == "tab_unavailable"
            await hub.ui_message(ui, P.frame("rooms_list"))
            assert ui.room["agents"][0]["role"] == "writer"
            assert ui.room["agents"][0]["tab"] == DESIGN
            assert ui.room["terminals"] == [link]
            await hub.ui_message(ui, request("room_agent_update", **ids, terminal=""))
            assert (
                not ui.room["agents"][0]["terminal"]
                and "tab" not in ui.room["agents"][0]
            )
            assert ui.room["agents"][1]["tab"] == DESIGN
            assert [f["type"] for f in conn.frames] == [P.TERM_REGISTERED]

    asyncio.run(check())


def test_claim_survives_restart_and_blocks_retarget_and_chat_pins(
    tmp_path: Path,
) -> None:
    async def check() -> None:
        path = tmp_path / "db"
        async with live(path) as (hub, ui, _, conn):
            await hub.ui_message(
                ui, request("room_create", title="First", agent=MEMBER)
            )
            first = ui.room["id"]
            await hub.ui_message(
                ui, request("room_archive", room_id=first, expected_revision=0)
            )
            assert ui.room["status"] == "archived"
        async with live(path) as (hub, ui, _, conn):
            await hub.ui_message(
                ui,
                request("room_create", title="Second", agent=dict(MEMBER, tab=OTHER)),
            )
            second = ui.last("room_ack")["room_id"]
            terminal = ui.last("room_ack")["agent_id"]
            await hub.ui_message(ui, request("room_agent_add", room_id=second, **ADD))
            chat = ui.last("room_ack")["agent_id"]
            before = ui.last("rooms_state")
            for kind, fields in (
                ("room_agent_terminal", dict(agent_id=terminal)),
                ("room_agent_terminal", dict(agent_id=chat)),
                ("room_agent_update", dict(agent_id=chat, role="Changed")),
                ("room_agent_add", dict(ADD, name="New")),
            ):
                await hub.ui_message(ui, request(kind, room_id=second, **fields, **PIN))
                assert ui.frames[-1]["type"] == "room_error"
                assert ui.last("room_error")["code"] == "session_in_room"
            await hub.ui_message(ui, P.frame("rooms_list"))
            assert ui.last("rooms_state") == before
            await hub.ui_message(ui, request("room_delete", room_id=first))
            await hub.ui_message(
                ui,
                request(
                    "room_agent_terminal", room_id=second, agent_id=terminal, **PIN
                ),
            )
            assert ui.room["agents"][0]["tab"] == DESIGN
            assert [f["type"] for f in conn.frames] == [P.TERM_REGISTERED]

    asyncio.run(check())


def test_only_one_concurrent_claim_and_other_addresses_stay_available(
    tmp_path: Path,
) -> None:
    async def check() -> None:
        async with live(tmp_path / "db") as (hub, ui, other, conn):
            await asyncio.gather(
                hub.ui_message(ui, request("room_create", title="A", agent=MEMBER)),
                hub.ui_message(other, request("room_create", title="B", agent=MEMBER)),
            )
            replies = [
                f
                for ws in (ui, other)
                for f in ws.frames
                if f["type"] in ("room_ack", "room_error")
            ]
            assert [f["type"] for f in replies].count("room_ack") == 1
            assert [f["payload"].get("code") for f in replies].count(
                "session_in_room"
            ) == 1
            second = Socket()
            await connector(
                hub,
                second,
                P.TERM_REGISTER,
                machine="lab",
                backend="zellij",
                room_tabs=True,
            )
            await connector(hub, second, P.TERM_SESSIONS, sessions=[GAMES])
            await connector(
                hub, conn, P.TERM_SESSIONS, sessions=[GAMES, dict(GAMES, name="tools")]
            )
            for change in (
                dict(tab=OTHER),
                dict(machine="lab"),
                dict(terminal="tools"),
            ):
                await hub.ui_message(
                    ui, request("room_create", title="Another", agent=MEMBER | change)
                )
            rooms = ui.last("rooms_state")["rooms"]
            assert len(rooms) == 4
            assert all(len(room["agents"]) == 1 for room in rooms)

    asyncio.run(check())


def test_bad_targets_never_downgrade_to_session_or_create_partial_records(tmp_path):
    async def check():
        async with live(tmp_path / "db") as (hub, ui, _, conn):
            for override in (
                dict(machine="elsewhere"),
                dict(terminal="other"),
                dict(provider="codex"),
                dict(kind="shell"),
                dict(tab=None),
                dict(tab="Designer"),
                dict(tab=dict(DESIGN, id="A" * 32)),
                dict(tab=dict(DESIGN, name=" Designer")),
                dict(tab=dict(DESIGN, command="exit")),
                dict(tab=dict(DESIGN, name="Other")),
                dict(project="demo"),
                dict(permission="workspace-write"),
            ):
                await hub.ui_message(
                    ui,
                    request(
                        "room_create",
                        title="No",
                        purpose="live",
                        agent=MEMBER | override,
                    ),
                )
                assert ui.frames[-1]["type"] == "room_error", override
            await hub.ui_message(
                ui,
                request(
                    "room_create",
                    title="No",
                    purpose="live",
                    agent=MEMBER,
                    shared_terminal=dict(machine="box", session="games"),
                ),
            )
            assert ui.frames[-1]["type"] == "room_error"
            await hub.ui_message(ui, P.frame("rooms_list"))
            assert ui.last("rooms_state")["rooms"] == []
            await hub.ui_message(ui, P.frame(P.TERM_OPEN, OPEN))
            assert ui.frames[-1]["type"] == P.TERM_ERROR
            for rows in (
                [GAMES, GAMES],
                [GAMES, dict(GAMES, name="GAMES")],
                [dict(GAMES, exited=True)],
                [dict(GAMES, exited=0)],
                [dict(GAMES, tabs=["Designer", "Designer"])],
                [dict(GAMES, room_tabs=[DESIGN, dict(OTHER, id=DESIGN["id"])])],
                [dict(GAMES, tabs=["Renamed"])],
                [dict(GAMES, room_tabs=[])],
                [],
            ):
                await connector(hub, conn, P.TERM_SESSIONS, sessions=rows)
                await hub.ui_message(ui, P.frame(P.TERM_OPEN_TAB, OPEN))
                assert ui.frames[-1]["type"] == P.TERM_ERROR, rows
            assert [f["type"] for f in conn.frames] == [P.TERM_REGISTERED]

    asyncio.run(check())


@pytest.mark.parametrize(
    "settings", [dict(room_tabs=1), dict(room_tabs=False), dict(backend="old")]
)
def test_unsupported_peer_keeps_only_standalone_open(tmp_path, settings):
    async def check():
        async with live(tmp_path / "db", **settings) as (hub, ui, _, conn):
            assert "room_tabs" not in conn.last(P.TERM_REGISTERED)
            machine = ui.last(P.TERM_MACHINES)["machines"][0]
            assert (
                "room_tabs" not in machine and "room_tabs" not in machine["sessions"][0]
            )
            await hub.ui_message(ui, P.frame(P.TERM_OPEN_TAB, OPEN))
            assert ui.frames[-1]["type"] == P.TERM_ERROR
            await hub.ui_message(
                ui, P.frame(P.TERM_OPEN, dict(machine="box", session="games"))
            )
            assert (
                conn.last(P.TERM_ATTACH)["stream"] == ui.last(P.TERM_OPENED)["stream"]
            )
            assert [f["type"] for f in conn.frames] == [
                P.TERM_REGISTERED,
                P.TERM_ATTACH,
            ]

    asyncio.run(check())


def test_relay_requires_exact_confirmation_and_revokes_on_rename(tmp_path):
    async def check():
        async with live(tmp_path / "db") as (hub, ui, other, conn):
            second = Socket()
            await connector(
                hub,
                second,
                P.TERM_REGISTER,
                machine="other",
                backend="zellij",
                room_tabs=True,
            )
            for frame, payload in (
                (P.TERM_OUTPUT, dict(data="before")),
                (P.TERM_TAB_READY, dict(session="games", tab=OTHER)),
                (P.TERM_TAB_READY, dict(session="elsewhere", tab=DESIGN)),
            ):
                await hub.ui_message(ui, P.frame(P.TERM_OPEN_TAB, OPEN))
                sid = conn.last(P.TERM_ATTACH_TAB)["stream"]
                await connector(hub, conn, frame, stream=sid, **payload)
                assert ui.frames[-1]["type"] == P.TERM_ERROR
                assert conn.last(P.TERM_DETACH)["stream"] == sid
                assert not hub.term.streams
            await hub.ui_message(ui, P.frame(P.TERM_OPEN_TAB, OPEN))
            attach = conn.last(P.TERM_ATTACH_TAB)
            sid = attach["stream"]
            assert attach["tab"] == DESIGN and attach["session"] == "games"
            ready = dict(stream=sid, session="games", tab=DESIGN)
            await connector(hub, second, P.TERM_TAB_READY, **ready)
            assert not any(
                f["type"] in (P.TERM_OPENED, P.TERM_OUTPUT) for f in ui.frames
            )
            before = len(conn.frames)
            await hub.ui_message(ui, P.frame(P.TERM_TYPING, dict(stream=sid, on=True)))
            await hub.ui_message(
                ui, P.frame(P.TERM_PHOTO, dict(stream=sid, request=uuid4().hex))
            )
            assert ui.last(P.TERM_PHOTO_FAILED)["code"] == "stale"
            await connector(hub, conn, P.TERM_TAB_READY, **ready)
            assert ui.last(P.TERM_OPENED) == dict(OPEN, stream=sid)
            await hub.ui_message(
                other, P.frame(P.TERM_TYPING, dict(stream=sid, on=True))
            )
            await hub.ui_message(
                ui, P.frame(P.TERM_INPUT, dict(stream=sid, data="blocked"))
            )
            assert len(conn.frames) == before
            await hub.ui_message(ui, P.frame(P.TERM_TYPING, dict(stream=sid, on=True)))
            await hub.ui_message(
                ui, P.frame(P.TERM_INPUT, dict(stream=sid, data="explicit"))
            )
            assert conn.last(P.TERM_INPUT) == dict(stream=sid, data="explicit")
            await connector(
                hub,
                conn,
                P.TERM_SESSIONS,
                sessions=[dict(GAMES, room_tabs=[OTHER], tabs=["Other", "Renamed"])],
            )
            assert (
                conn.last(P.TERM_DETACH)["stream"]
                == ui.last(P.TERM_CLOSED)["stream"]
                == sid
            )
            await hub.ui_message(
                ui, P.frame(P.TERM_INPUT, dict(stream=sid, data="late"))
            )
            assert conn.last(P.TERM_INPUT)["data"] == "explicit"
            assert not hub.term.streams

    asyncio.run(check())
