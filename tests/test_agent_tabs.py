"""Agent display requests over the owner and terminal sockets and real SQLite."""

import asyncio
import json
from pathlib import Path
from uuid import uuid4

import pytest
from test_new_terminal import _next
from test_room_members import TOKEN, call, change, owner, server, snapshot
from test_room_tabs import GAMES, OTHER, connector, live
from test_rooms import ADD, Socket, request

from server import agent_tabs
from server import protocol as P

OFFER = dict(create_tabs=True, agent_tabs=True)
START = dict(GAMES, session_tabs=GAMES["room_tabs"])
AGENT = dict(ADD, zellij_session="games", role="Reviewer")
TAB = dict(name=ADD["name"], id="f" * 32)
READY = dict(
    START,
    tabs=[*START["tabs"], TAB["name"]],
    room_tabs=[*START["room_tabs"], TAB],
    session_tabs=[*START["session_tabs"], TAB],
)


def test_create_receipt_private_binding_and_turn_over_websockets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with (
        server(monkeypatch) as client,
        owner(client) as ui,
        client.websocket_connect("/ws/terminal") as conn,
    ):
        hello = dict(
            token=TOKEN,
            machine="box",
            backend="zellij",
            room_tabs=True,
            agent_options=True,
            providers=["codex"],
            projects=["demo"],
            **OFFER,
        )
        conn.send_json(P.frame(P.TERM_REGISTER, hello))
        assert conn.receive_json()["payload"]["agent_tabs"] is True
        conn.send_json(P.frame(P.TERM_SESSIONS, dict(sessions=[START])))
        while True:
            [machine] = _next(ui, P.TERM_MACHINES)["payload"]["machines"]
            if machine["reported"]:
                break
        assert machine["agent_tabs"] and not machine["create"]
        create = request("room_create", title="Demo", agent=AGENT)
        ack = call(ui, create, ui=True)
        assert call(ui, create, ui=True) == ack
        rid = ack["room_id"]
        ids = dict(room_id=rid, agent_id=ack["agent_id"])
        sent = conn.receive_json()
        assert sent["type"] == P.ROOM_TAB_CREATE
        key = sent["payload"]["request"]
        assert P.opaque_id(key)
        assert sent["payload"] == dict(
            request=key,
            agent_id=ids["agent_id"],
            session="games",
            name="Blue",
            project="demo",
            provider="codex",
        )
        pending = snapshot(ui, rid)["agents"][0]
        assert pending["zellij_session"] == "games" and "tab" not in pending
        assert key not in json.dumps(pending)
        change(ui, "room_send", **ids, text="early", error="tab_pending")
        conn.send_json(
            P.frame(
                P.TERM_SESSIONS,
                dict(
                    sessions=[READY],
                    agent_displays={key: TAB["id"]},
                ),
            )
        )
        public = _next(ui, P.TERM_MACHINES)
        assert key not in json.dumps(public)
        [agent] = _next(ui, "rooms_state")["payload"]["rooms"][0]["agents"]
        assert agent == dict(pending, terminal="games", tab=TAB)
        assert agent == snapshot(ui, rid)["agents"][0]
        change(ui, "room_send", **ids, text="do work")
        run = conn.receive_json()
        assert run["type"] == "room_run"
        p = run["payload"]
        assert p["agent_tab"] == dict(request=key, session="games", tab=TAB)
        assert p["role"] == "Reviewer" and p["text"] == "do work"
        assert p["project"] == "demo" and p["permission"] == "read-only"
        conn.send_json(
            P.frame(
                "room_event",
                dict(
                    agent_id=ids["agent_id"],
                    run_id=p["run_id"],
                    state="idle",
                    text="answer",
                    resume_id="private",
                ),
            )
        )
        while True:
            saved = _next(ui, "rooms_state")["payload"]["rooms"][0]
            if saved["agents"][0]["state"] == "idle":
                break
        assert saved["agents"][0] == dict(agent, question=None, question_id=None)
        assert saved["messages"][-1]["text"] == "answer"
        change(ui, "room_agent_remove", **ids)
        assert conn.receive_json()["payload"] == dict(request=key)
        assert not snapshot(ui, rid)["agents"]


@pytest.mark.parametrize(
    "settings",
    [
        {},
        {"agent_tabs": True},
        {"create_tabs": True},
        dict(OFFER, agent_tabs=1),
        dict(OFFER, transport="ssh", create=True),
        dict(OFFER, room_tabs=False),
        dict(OFFER, pair_id=uuid4().hex, create=True),
    ],
)
def test_legacy_and_unnegotiated_peers_keep_legacy_pins(
    tmp_path: Path, settings: dict
) -> None:
    async def exercise() -> None:
        async with live(tmp_path / "db", **settings) as (h, ui, _, conn):
            assert not conn.last(P.TERM_REGISTERED).get("agent_tabs")
            await h.ui_message(ui, request("room_create", title="Test", agent=AGENT))
            assert ui.last("room_error")["code"] == "tab_unavailable"
            assert not h.rooms.rooms
            await h.ui_message(ui, request("room_create", title="Test", agent=ADD))
            assert ui.room["agents"][0]["name"] == ADD["name"]
            assert [frame["type"] for frame in conn.frames] == [P.TERM_REGISTERED]

    asyncio.run(exercise())


def test_exact_binding_restart_unavailable_and_offline_delete(tmp_path: Path) -> None:
    async def exercise() -> None:
        path = tmp_path / "db"
        async with live(path, **OFFER) as (h, ui, _, conn):
            await connector(h, conn, P.TERM_SESSIONS, sessions=[START])
            await h.ui_message(ui, request("room_create", title="Title"))
            await h.ui_message(
                ui, request("room_agent_add", room_id=ui.room["id"], **AGENT)
            )
            job = conn.last(P.ROOM_TAB_CREATE)
            key = job["request"]
            ids = dict(room_id=ui.room["id"], agent_id=job["agent_id"])
            await connector(h, Socket(), P.ROOM_TAB_FAILED, request=key, code="busy")
            assert "tab_error" not in ui.room["agents"][0]
            await connector(h, conn, P.TERM_SESSIONS, sessions=[READY])
            assert "tab" not in ui.room["agents"][0]
            report = dict(sessions=[READY], agent_displays={key: TAB["id"]})
            await connector(h, conn, P.TERM_SESSIONS, **report)
            [saved] = ui.room["agents"]
            assert saved["tab"] == TAB
            await h.ui_message(ui, request("room_agent_update", **ids, role="Reviewer"))
            assert conn.frames[-1]["type"] == P.ROOM_TAB_CREATE
        async with live(path, **OFFER) as (h, ui, _, conn):
            await connector(h, conn, P.TERM_SESSIONS, **report)
            await h.ui_message(ui, P.frame("rooms_list"))
            assert ui.room["agents"] == [saved]
            assert [f["type"] for f in conn.frames] == [P.TERM_REGISTERED]
            replacement = dict(TAB, id=uuid4().hex)
            replaced = dict(
                READY,
                room_tabs=[*START["room_tabs"], replacement],
                session_tabs=[*START["session_tabs"], replacement],
            )
            await connector(
                h,
                conn,
                P.TERM_SESSIONS,
                sessions=[replaced],
                agent_displays={key: replacement["id"]},
            )
            assert ui.room["agents"][0]["tab_error"]
            assert ui.room["agents"][0]["tab"] == TAB
            await h.ui_message(ui, request("room_send", **ids, text="no"))
            assert ui.last("room_error")["code"] == "tab_unavailable"
            assert not ui.room["messages"]
            await connector(h, conn, P.TERM_SESSIONS, **report)
            assert ui.room["agents"] == [saved]
            await h.term.connector_disconnect(conn)
            await h.ui_message(ui, request("room_delete", room_id=ids["room_id"]))
            assert ui.last("rooms_state")["rooms"] == []
        async with live(path, **OFFER) as (h, _, _, conn):
            await connector(h, conn, P.TERM_SESSIONS, **report)
            assert conn.last(P.ROOM_TAB_RELEASE) == {"request": key}

    asyncio.run(exercise())


def test_failure_retry_repin_and_cleanup(tmp_path: Path) -> None:
    async def exercise() -> None:
        async with live(tmp_path / "db", **OFFER) as (h, ui, _, conn):
            await connector(h, conn, P.TERM_SESSIONS, sessions=[START])
            await h.ui_message(ui, request("room_create", title="Demo", agent=ADD))
            ids = dict(room_id=ui.room["id"], agent_id=ui.room["agents"][0]["id"])
            for bad in (None, [], 1, "--help", "other", "Games", "room-" + "a" * 16):
                await h.ui_message(
                    ui, request("room_agent_update", **ids, zellij_session=bad)
                )
                assert ui.frames[-1]["type"] == "room_error"
            assert len(conn.frames) == 1
            edit = dict(**ids, zellij_session="games")
            await h.ui_message(ui, request("room_agent_update", **edit))
            key = conn.last(P.ROOM_TAB_CREATE)["request"]
            await connector(h, conn, P.ROOM_TAB_FAILED, request=key, code="busy")
            assert (
                ui.room["agents"][0]["tab_error"] and "tab" not in ui.room["agents"][0]
            )
            await h.ui_message(ui, request("room_agent_update", **edit))
            second = conn.last(P.ROOM_TAB_CREATE)["request"]
            assert second != key and "tab_error" not in ui.room["agents"][0]
            await connector(
                h,
                conn,
                P.TERM_SESSIONS,
                sessions=[READY],
                agent_displays={second: TAB["id"]},
            )
            assert ui.room["agents"][0]["tab"] == TAB
            await h.ui_message(
                ui, request("room_agent_update", **ids, terminal="games", tab=OTHER)
            )
            assert conn.last(P.ROOM_TAB_RELEASE) == dict(request=second)
            [agent] = ui.room["agents"]
            assert "zellij_session" not in agent and agent["tab"] == OTHER
            await h.ui_message(ui, request("room_agent_update", **edit))
            third = conn.last(P.ROOM_TAB_CREATE)["request"]
            await h.ui_message(
                ui, request("room_agent_update", **ids, zellij_session="")
            )
            assert conn.last(P.ROOM_TAB_RELEASE) == dict(request=third)
            assert "tab" not in ui.room["agents"][0]
            assert not h.rooms.tabs.pending

    asyncio.run(exercise())


@pytest.mark.parametrize("cause", ["timeout", "disconnect", "old", "different"])
def test_unconfirmed_setup_never_binds_by_title(
    tmp_path: Path,
    cause: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def exercise() -> None:
        async with live(tmp_path / "db", **OFFER) as (h, ui, _, conn):
            if cause == "timeout":
                monkeypatch.setattr(agent_tabs, "TIMEOUT", 0)
            await connector(h, conn, P.TERM_SESSIONS, sessions=[START])
            frame = request("room_create", title="Demo", agent=AGENT)
            await h.ui_message(ui, frame)
            key = conn.last(P.ROOM_TAB_CREATE)["request"]
            if cause == "timeout":
                async with asyncio.timeout(2):
                    while not ui.room["agents"][0].get("tab_error"):
                        await asyncio.sleep(0.01)
            elif cause == "disconnect":
                await h.rooms.disconnect(conn)
            else:
                bad = (
                    dict(TAB, id=OTHER["id"])
                    if cause == "old"
                    else dict(TAB, name="different")
                )
                row = dict(
                    START, tabs=[bad["name"]], room_tabs=[bad], session_tabs=[bad]
                )
                await connector(
                    h,
                    conn,
                    P.TERM_SESSIONS,
                    sessions=[row],
                    agent_displays={key: bad["id"]},
                )
            await h.ui_message(ui, frame)
            await connector(
                h,
                conn,
                P.TERM_SESSIONS,
                sessions=[READY],
                agent_displays={key: TAB["id"]},
            )
            assert len([f for f in conn.frames if f["type"] == P.ROOM_TAB_CREATE]) == 1
            assert "tab" not in ui.room["agents"][0]
            assert ui.room["agents"][0]["tab_error"]
            assert not h.rooms.tabs.pending

    asyncio.run(exercise())
