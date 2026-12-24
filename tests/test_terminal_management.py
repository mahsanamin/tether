"""Operator-only management across the WebSocket relay and room records."""

import asyncio
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_rooms import ADD, Socket, peers, request

from server import main
from server import protocol as P
from server import terminal_management as management
from server.hub import Hub

NAME = "term-0123abcd"
ID = "a" * 32
OWNED = dict(name=NAME, exited=False, manage_id=ID)
OTHER = dict(name="notes", exited=False)
RENAMED = dict(name="build", exited=False, manage_id="b" * 32)
PAIR = dict(machine="box", session=NAME)


def operation(generation: str, /, *, rename: bool = False, **changes: object) -> dict:
    target = dict(session=NAME, manage_id=ID)
    p = dict(
        request=uuid4().hex,
        machine="box",
        generation=generation,
        action="end",
        **target,
        confirm=target,
    )
    if rename:
        p.update(action="rename", new_name="build")
    return p | changes


def test_only_authenticated_requester_gets_result_on_current_socket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hub = Hub(main.db)
    hub.auth_token = "fixture"
    monkeypatch.setattr(main, "hub", hub)
    with (
        TestClient(main.app) as client,
        client.websocket_connect("/ws/terminal") as box,
        client.websocket_connect("/ws/ui") as ui,
        client.websocket_connect("/ws/ui") as other,
    ):
        box.send_json(
            P.frame(
                P.TERM_REGISTER,
                dict(machine="box", token="fixture", create=True, manage=True),
            )
        )
        reg = box.receive_json()["payload"]
        generation = reg["generation"]
        assert reg["ok"] and P.opaque_id(generation)
        box.send_json(P.frame(P.TERM_SESSIONS, {"sessions": [OWNED, OTHER]}))
        change = operation(generation, rename=True)
        ui.send_json(P.frame(P.TERM_MANAGE, change))  # before hello
        for browser in (ui, other):
            browser.send_json(P.frame(P.HELLO, {"token": "fixture"}))
            m = browser.receive_json()["payload"]["terminals"]["machines"][0]
            if not m["reported"]:
                m = browser.receive_json()["payload"]["machines"][0]
            assert m["manage"] is True and m["generation"] == generation
            assert m["sessions"][0]["manage_id"] == ID
            assert "manage_id" not in m["sessions"][1]
        ui.send_json(P.frame(P.TERM_MANAGE, change))
        received = box.receive_json()
        assert received["type"] == P.TERM_MANAGE
        rid = received["payload"]["request"]
        assert rid != change["request"] and received["payload"] == dict(
            change, request=rid
        )
        box.send_json(
            P.frame(
                P.TERM_SESSIONS, dict(sessions=[RENAMED, OTHER], managed_request=rid)
            )
        )
        box.send_json(P.frame(P.TERM_MANAGED, P.manage_result(received["payload"])))
        for browser in (ui, other):
            refreshed = browser.receive_json()
            assert refreshed["type"] == P.TERM_MACHINES
            m = refreshed["payload"]["machines"][0]
            assert m["sessions"][0]["manage_id"] == RENAMED["manage_id"]
            assert rid not in str(refreshed)
        answer = ui.receive_json()
        assert answer["type"] == P.TERM_MANAGED
        assert answer["payload"] == P.manage_result(change)
        other.send_json(P.frame(P.TERM_LIST))
        assert other.receive_json()["type"] == P.TERM_MACHINES


async def report(hub: Hub, ws: Socket, kind: str, **p: object) -> None:
    await hub.term.connector_message(ws, P.frame(kind, p), lambda _: True)


async def join(hub: Hub, ws: Socket, name: str = "box", **flags: object) -> str:
    hub.term.machines.pop(name, None)  # replace the room fixture's placeholder
    hello = dict(
        machine=name, projects=["demo"], providers=["codex"], create=True, manage=True
    )
    await report(hub, ws, P.TERM_REGISTER, **(hello | flags))
    await report(hub, ws, P.TERM_SESSIONS, sessions=[OWNED, OTHER])
    return ws.last(P.TERM_REGISTERED).get("generation", "")


def sent(ws: Socket, kind: str) -> list[dict]:
    return [f["payload"] for f in ws.frames if f["type"] == kind]


@pytest.mark.parametrize("rename", [True, False])
def test_retire_matching_streams_and_shortcuts_only(
    tmp_path: Path, rename: bool
) -> None:
    async def check() -> None:
        path = tmp_path / "db"
        async with peers(path) as (hub, ui, other, box):
            lab = Socket()
            generation = await join(hub, box)
            await join(hub, lab, "lab")
            await hub.ui_message(
                ui,
                request(
                    "room_create",
                    title="Live",
                    purpose="live",
                    shared_terminal=PAIR,
                    agent=dict(ADD, terminal=NAME),
                ),
            )
            ids = ui.last("room_ack")
            room_id = ids["room_id"]
            await hub.ui_message(
                ui,
                request(
                    "room_agent_add",
                    room_id=room_id,
                    **dict(ADD, name="Kept", terminal="notes"),
                ),
            )
            await hub.ui_message(
                ui,
                request(
                    "room_terminal_link",
                    room_id=room_id,
                    expected_revision=0,
                    machine="lab",
                    session=NAME,
                ),
            )
            for browser, name in ((ui, "box"), (other, "box"), (ui, "lab")):
                await hub.term.ui_message(
                    browser, P.TERM_OPEN, dict(PAIR, machine=name)
                )
                sid = browser.last(P.TERM_OPENED)["stream"]
                await hub.term.ui_message(
                    browser, P.TERM_TYPING, dict(stream=sid, on=True)
                )
            old = other.last(P.TERM_OPENED)["stream"]
            kept = ui.last(P.TERM_OPENED)["stream"]
            change = operation(generation, rename=rename)
            await hub.term.ui_message(ui, P.TERM_MANAGE, change)
            relayed = box.last(P.TERM_MANAGE)
            assert len(sent(box, P.TERM_DETACH)) == 2
            assert not sent(lab, P.TERM_MANAGE) and not sent(lab, P.TERM_DETACH)
            assert list(hub.term.streams) == [kept] and hub.term.streams[kept].typing
            assert ui.room == other.room and ui.room["revision"] == 2
            assert ui.room["live_source"] == PAIR
            assert ui.room["terminals"] == [dict(PAIR, machine="lab")]
            assert [a["terminal"] for a in ui.room["agents"]] == [None, "notes"]
            saved = ui.room
            await hub.term.ui_message(other, P.TERM_OPEN, PAIR)
            assert other.frames[-1]["type"] == P.TERM_ERROR
            await hub.ui_message(
                other,
                request(
                    "room_agent_terminal",
                    room_id=room_id,
                    agent_id=ids["agent_id"],
                    terminal=NAME,
                ),
            )
            assert other.last("room_error")["code"] == "terminal_unavailable"
            await report(hub, lab, P.TERM_MANAGED, **P.manage_result(relayed))
            assert not sent(ui, P.TERM_MANAGED)
            updated = [OTHER, RENAMED] if rename else [OTHER]
            await report(
                hub,
                box,
                P.TERM_SESSIONS,
                sessions=updated,
                managed_request=relayed["request"],
            )
            await report(hub, box, P.TERM_MANAGED, **P.manage_result(relayed))
            assert sent(ui, P.TERM_MANAGED) == [P.manage_result(change)]
            # Replacement has the public name alone. Old stream and ID are dead.
            await report(
                hub,
                box,
                P.TERM_SESSIONS,
                sessions=[*updated, dict(name=NAME, exited=False)],
            )
            await hub.term.ui_message(other, P.TERM_TYPING, dict(stream=old, on=True))
            await hub.term.ui_message(
                other, P.TERM_INPUT, dict(stream=old, data="lost")
            )
            await hub.term.ui_message(other, P.TERM_OPEN, dict(PAIR, manage_id=ID))
            assert other.frames[-1]["type"] == P.TERM_ERROR
            assert not sent(box, P.TERM_INPUT) and not sent(other, P.TERM_MANAGED)
            await hub.term.ui_message(
                ui, P.TERM_INPUT, dict(stream=kept, data="still live")
            )
            assert lab.last(P.TERM_INPUT)["data"] == "still live"
        async with peers(path) as (hub, ui, _, _box):
            await hub.ui_message(ui, request("rooms_list"))
            assert ui.room == saved

    asyncio.run(check())


def test_bad_snapshots_confirmations_progress_and_names_never_dispatch(
    tmp_path: Path,
) -> None:
    async def check() -> None:
        async with peers(tmp_path / "db") as (hub, ui, _, box):
            generation = await join(hub, box)
            for extra in (
                {"confirm": True},
                {"confirm": {"session": NAME}},
                {"confirm": {"session": NAME, "manage_id": "f" * 32}},
                {"action": "kill"},
                {"command": "id"},
                {"stream": "foo"},
                {"machine": "other"},
                {"generation": "b" * 32},
                {"manage_id": "b" * 32},
                {"session": NAME[:-1]},
                {"session": "room-" + "1" * 16},
            ):
                await hub.term.ui_message(
                    ui, P.TERM_MANAGE, operation(generation, **extra)
                )
                assert ui.frames[-1]["type"] == P.TERM_MANAGE_FAILED
            for new in (
                "notes",
                "NOTES",
                "n\n",
                "ok;id",
                "help",
                "options",
                "--all",
                "web_server_bus",
                "room-progress",
                "TERM-4567abcd",
                "a" * 33,
                ".",
                "..",
                "/root",
                "a b",
                "a.b",
                "x\x00",
                "",
                None,
                [],
            ):
                p = operation(generation, rename=True, new_name=new)
                await hub.term.ui_message(ui, P.TERM_MANAGE, p)
                assert ui.last(P.TERM_MANAGE_FAILED)["request"] == p["request"]
            hub.term._has_progress = lambda m, n: n == NAME
            await hub.term.ui_message(ui, P.TERM_MANAGE, operation(generation))
            hub.term._has_progress = None
            for snapshot in (
                {"sessions": [OWNED], "error": "offline"},
                {"sessions": [OWNED, {}]},
                {"sessions": [OWNED] + [OTHER] * 200},
                {"sessions": [OWNED, dict(OTHER, manage_id=ID)]},
                {"sessions": [OWNED, dict(OTHER, name=NAME.upper())]},
                {"sessions": [dict(OWNED, exited=True)]},
                {"sessions": [dict(OWNED, manage_id=True)]},
                {"sessions": [OTHER]},
                {"sessions": [OWNED]},  # cannot resurrect the retired identity
            ):
                await report(hub, box, P.TERM_SESSIONS, **snapshot)
                await hub.term.ui_message(ui, P.TERM_MANAGE, operation(generation))
                assert ui.frames[-1]["type"] == P.TERM_MANAGE_FAILED
            assert not sent(box, P.TERM_MANAGE)

    asyncio.run(check())


@pytest.mark.parametrize("disconnect", [False, True])
def test_external_identity_loss_clears_only_affected_shortcuts(
    tmp_path: Path, disconnect: bool
) -> None:
    async def check() -> None:
        async with peers(tmp_path / "db") as (hub, ui, _, box):
            generation = await join(hub, box)
            await hub.ui_message(
                ui,
                request(
                    "room_create",
                    title="Live",
                    purpose="live",
                    shared_terminal=PAIR,
                    agent=dict(ADD, terminal=NAME),
                ),
            )
            await hub.ui_message(
                ui,
                request(
                    "room_agent_add",
                    room_id=ui.last("room_ack")["room_id"],
                    **dict(ADD, name="Kept", terminal="notes"),
                ),
            )
            await hub.term.ui_message(ui, P.TERM_OPEN, PAIR)
            stream = ui.last(P.TERM_OPENED)["stream"]
            await hub.term.ui_message(ui, P.TERM_TYPING, dict(stream=stream, on=True))
            if disconnect:
                await hub.term.connector_disconnect(box)
                box = Socket()
                assert await join(hub, box, manage=False) != generation
            else:
                await report(
                    hub,
                    box,
                    P.TERM_SESSIONS,
                    sessions=[dict(name=NAME, exited=False), OTHER],
                )
            assert ui.last(P.TERM_CLOSED)["stream"] == stream
            assert not ui.room["terminals"] and ui.room["revision"] == 1
            assert [a["terminal"] for a in ui.room["agents"]] == [None, "notes"]
            await hub.term.ui_message(ui, P.TERM_INPUT, dict(stream=stream, data="x"))
            await hub.term.ui_message(
                ui, P.TERM_OPEN, dict(PAIR, generation=generation, manage_id=ID)
            )
            assert ui.frames[-1]["type"] == P.TERM_ERROR
            assert not sent(box, P.TERM_INPUT)

    asyncio.run(check())


@pytest.mark.parametrize("destination", ["notes", "Notes"])
def test_offline_destination_shortcut_prevents_rename(
    tmp_path: Path, destination: str
) -> None:
    async def check() -> None:
        async with peers(tmp_path / "db") as (hub, ui, _, box):
            generation = await join(hub, box)
            await hub.ui_message(
                ui,
                request(
                    "room_create",
                    title="Shared",
                    shared_terminal=dict(machine="box", session="notes"),
                    agent=dict(ADD, terminal=NAME),
                ),
            )
            await report(hub, box, P.TERM_SESSIONS, sessions=[OWNED])
            await hub.term.ui_message(
                ui,
                P.TERM_MANAGE,
                operation(generation, rename=True, new_name=destination),
            )
            assert ui.last(P.TERM_MANAGE_FAILED)["code"] == "conflict"
            assert ui.room["agents"][0]["terminal"] == NAME
            assert ui.room["terminals"] == [dict(machine="box", session="notes")]
            assert not sent(box, P.TERM_MANAGE)

    asyncio.run(check())


@pytest.mark.parametrize(
    "listing",
    [
        [OTHER],
        [dict(RENAMED, exited=True)],
        [dict(RENAMED, manage_id=ID)],
        [dict(RENAMED, name="Build")],
        [OWNED, RENAMED],
        [RENAMED, dict(OTHER, name="BUILD")],
    ],
)
def test_tag_alone_cannot_confirm_a_rename(tmp_path: Path, listing: list[dict]) -> None:
    async def check() -> None:
        async with peers(tmp_path / "db") as (hub, ui, _, box):
            generation = await join(hub, box)
            change = operation(generation, rename=True)
            await hub.term.ui_message(ui, P.TERM_MANAGE, change)
            relayed = box.last(P.TERM_MANAGE)
            await report(
                hub,
                box,
                P.TERM_SESSIONS,
                sessions=listing,
                managed_request=relayed["request"],
            )
            await report(hub, box, P.TERM_MANAGED, **P.manage_result(relayed))
            assert ui.last(P.TERM_MANAGE_FAILED)["code"] == "unconfirmed"
            assert not sent(ui, P.TERM_MANAGED)

    asyncio.run(check())


def test_timeout_disconnect_replay_and_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(management, "MANAGE_SECONDS", 0.05)

    async def check() -> None:
        async with peers(tmp_path / "db") as (hub, ui, other, box):
            generation = await join(hub, box)
            change = operation(generation)
            await hub.term.ui_message(ui, P.TERM_MANAGE, change)
            relayed = box.last(P.TERM_MANAGE)
            await hub.term.ui_message(ui, P.TERM_MANAGE, change)
            await hub.term.ui_message(other, P.TERM_MANAGE, operation(generation))
            assert other.last(P.TERM_MANAGE_FAILED)["code"] == "busy"
            await hub.term.ui_message(
                other, P.TERM_CREATE, dict(machine="box", request=uuid4().hex)
            )
            assert other.last(P.TERM_CREATE_FAILED)["code"] == "busy"
            pending = hub.term.management.pending[box]
            await pending.timer
            assert ui.last(P.TERM_MANAGE_FAILED)["code"] == "unconfirmed"
            await hub.term.ui_message(other, P.TERM_MANAGE, operation(generation))
            assert other.last(P.TERM_MANAGE_FAILED)["code"] == "busy"
            await report(
                hub,
                box,
                P.TERM_SESSIONS,
                sessions=[OTHER],
                managed_request=relayed["request"],
            )
            await report(hub, box, P.TERM_MANAGED, **P.manage_result(relayed))
            await hub.term.ui_message(ui, P.TERM_MANAGE, change)
            assert len(sent(box, P.TERM_MANAGE)) == 1
            assert not sent(ui, P.TERM_MANAGED) and not hub.term.management.pending
            await report(
                hub, box, P.TERM_SESSIONS, sessions=[dict(OWNED, manage_id="c" * 32)]
            )
            replacement = operation(
                generation,
                manage_id="c" * 32,
                confirm=dict(session=NAME, manage_id="c" * 32),
            )
            await hub.term.ui_message(ui, P.TERM_MANAGE, replacement)
            await hub.term.connector_disconnect(box)
            assert ui.last(P.TERM_MANAGE_FAILED)["request"] == replacement["request"]
            assert ui.last(P.TERM_MANAGE_FAILED)["code"] == "unconfirmed"
            new = Socket()
            assert await join(hub, new) != generation
            await hub.term.ui_message(ui, P.TERM_MANAGE, change)
            assert ui.last(P.TERM_MANAGE_FAILED)["code"] == "stale"
            assert not sent(new, P.TERM_MANAGE)

    asyncio.run(check())


def test_missing_capability_and_out_of_order_result(tmp_path: Path) -> None:
    async def check() -> None:
        async with peers(tmp_path / "db") as (hub, ui, other, box):
            for flags in (dict(create=False), dict(manage=False), dict(manage=1)):
                assert not await join(hub, box, **flags)
                assert "manage_id" not in hub.term.machines["box"].sessions[0]
                await hub.term.ui_message(ui, P.TERM_MANAGE, operation("a" * 32))
                assert ui.last(P.TERM_MANAGE_FAILED)["code"] == "refused"
                await hub.term.connector_disconnect(box)
            generation = await join(hub, box)
            change = operation(generation)
            await hub.term.ui_message(ui, P.TERM_MANAGE, change)
            relayed = box.last(P.TERM_MANAGE)
            await report(hub, box, P.TERM_MANAGED, **P.manage_result(relayed))
            assert ui.last(P.TERM_MANAGE_FAILED)["code"] == "unconfirmed"
            await report(
                hub,
                box,
                P.TERM_SESSIONS,
                sessions=[OWNED],
                managed_request=relayed["request"],
            )
            await hub.term.ui_message(other, P.TERM_MANAGE, operation(generation))
            details = box.last(P.TERM_MANAGE)
            await hub.ui_disconnect(other)
            await report(
                hub,
                box,
                P.TERM_SESSIONS,
                sessions=[],
                managed_request=details["request"],
            )
            await report(hub, box, P.TERM_MANAGED, **P.manage_result(details))
            assert not sent(other, P.TERM_MANAGED) and not sent(ui, P.TERM_MANAGED)
            assert not hub.term.management.pending

    asyncio.run(check())
