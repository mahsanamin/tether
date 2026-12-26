"""Only a live standalone viewer can request and confirm one new shell tab."""

import asyncio
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_new_terminal import _next
from test_room_tabs import connector, live
from test_rooms import Socket
from test_terminal_tabs import FIRST, OPEN, OTHER, SECOND, SESSION, SPLIT

from server import protocol as P
from server import terminals
from server.main import app, hub

BASE = dict(machine="box", session="games")
NEW = dict(id="d" * 32, name="Shell abc123")
AFTER = dict(
    SESSION,
    tabs=["Build", NEW["name"], "Build", "Logs", "Split"],
    session_tabs=[FIRST, NEW, SECOND, OTHER, SPLIT],
)


def ask(sid: str, **changes: object) -> dict:
    return dict(BASE, request=uuid4().hex, stream=sid) | changes


async def viewer(h, ui, conn, **options):
    await connector(h, conn, P.TERM_SESSIONS, sessions=[SESSION])
    await h.ui_message(ui, P.frame(P.TERM_OPEN, dict(BASE, **options)))
    return ui.last(P.TERM_OPENED)["stream"]


def test_tab_only_permission_through_websockets_and_exact_reopen() -> None:
    with (
        TestClient(app) as client,
        client.websocket_connect("/ws/ui") as ui,
        client.websocket_connect("/ws/terminal") as conn,
    ):
        hello = dict(
            machine="box",
            backend="zellij",
            room_tabs=True,
            create_tabs=True,
            create=False,
        )
        conn.send_json(P.frame(P.TERM_REGISTER, hello))
        assert conn.receive_json()["payload"]["create_tabs"] is True
        conn.send_json(P.frame(P.TERM_SESSIONS, dict(sessions=[SESSION])))
        while True:
            [m] = _next(ui, P.TERM_MACHINES)["payload"]["machines"]
            if m["reported"]:
                break
        assert m["create_tabs"] and not m["create"] and not m["manage"]
        ui.send_json(P.frame(P.TERM_CREATE, dict(machine="box", request=uuid4().hex)))
        assert _next(ui, P.TERM_CREATE_FAILED)["payload"]["code"] == "refused"
        ui.send_json(P.frame(P.TERM_OPEN, dict(BASE, viewer=uuid4().hex)))
        sid = _next(ui, P.TERM_OPENED)["payload"]["stream"]
        assert conn.receive_json()["payload"]["stream"] == sid
        payload = ask(sid)
        frame = P.frame(P.TERM_CREATE_TAB, payload)
        ui.send_json(frame)
        ui.send_json(frame)
        sent = conn.receive_json()
        assert sent["type"] == P.TERM_CREATE_TAB
        job = sent["payload"]
        assert job == dict(payload, request=job["request"])
        assert P.opaque_id(job["request"]) and job["request"] != payload["request"]
        conn.send_json(
            P.frame(P.TERM_SESSIONS, dict(sessions=[AFTER], tab_request=job["request"]))
        )
        conn.send_json(P.frame(P.TERM_TAB_CREATED, dict(job, tab=NEW)))
        [m] = _next(ui, P.TERM_MACHINES, P.TERM_TAB_CREATED)["payload"]["machines"]
        assert m["sessions"][0]["session_tabs"][1] == NEW
        assert _next(ui, P.TERM_TAB_CREATED)["payload"] == dict(payload, tab=NEW)
        assert list(hub.term.streams) == [sid]
        ui.send_json(frame)  # no replay after success
        ui.send_json(P.frame(P.TERM_CLOSE, dict(stream=sid)))
        assert conn.receive_json()["type"] == P.TERM_DETACH
        ui.send_json(P.frame(P.TERM_OPEN_TAB, dict(OPEN, tab=NEW)))
        attach = conn.receive_json()
        assert attach["type"] == P.TERM_ATTACH_TAB
        target = attach["payload"]
        assert target["standalone"] is True and target["tab"] == NEW
        sid = target["stream"]
        assert hub.term.streams[sid].opening and not hub.term.streams[sid].typing
        conn.send_json(
            P.frame(P.TERM_TAB_READY, dict(stream=sid, session="games", tab=NEW))
        )
        assert _next(ui, P.TERM_OPENED)["payload"] == dict(BASE, stream=sid, tab=NEW)
        assert not hub.term.streams[sid].typing


@pytest.mark.parametrize(
    ("settings", "allowed"),
    [
        ({}, False),
        (dict(create=True), False),
        (dict(create_tabs=1), False),
        (dict(create_tabs=True, room_tabs=False), False),
        (dict(create_tabs=True, backend="other"), False),
        (dict(create_tabs=True, transport="ssh", create=False), False),
        (dict(create_tabs=True, transport="ssh", create=1), False),
        (dict(create_tabs=True, pair_id=uuid4().hex), False),
        (dict(create_tabs=True, transport="ssh", create=True), True),
        (dict(create_tabs=True, create=False), True),
    ],
)
def test_creation_requires_explicit_negotiation(tmp_path, settings, allowed):
    async def exercise():
        async with live(tmp_path / "db", **settings) as (h, ui, _, conn):
            sid = await viewer(h, ui, conn, viewer=uuid4().hex)
            [m] = ui.last(P.TERM_MACHINES)["machines"]
            assert m.get("create_tabs", False) is allowed
            assert conn.last(P.TERM_REGISTERED).get("create_tabs", False) is allowed
            await h.ui_message(ui, P.frame(P.TERM_CREATE_TAB, ask(sid)))
            assert bool(h.term.creations) is allowed
            if not allowed:
                assert ui.last(P.TERM_TAB_CREATE_FAILED)["code"] == "refused"
                assert conn.frames[-1]["type"] == P.TERM_ATTACH
            await h.term.ui_disconnect(ui)

    asyncio.run(exercise())


def test_only_the_owner_of_a_ready_standalone_stream_can_create(tmp_path: Path):
    async def exercise():
        async with live(tmp_path / "db", create_tabs=True) as (h, ui, other, conn):
            # Room, photo and progress viewers have no standalone viewer token.
            for options in (
                {},
                dict(
                    photo_epoch=h.term.machines["box"].photo_epoch, viewer=uuid4().hex
                ),
            ):
                sid = await viewer(h, ui, conn, **options)
                assert "viewer" not in conn.last(P.TERM_ATTACH)
                await h.ui_message(ui, P.frame(P.TERM_CREATE_TAB, ask(sid)))
                assert ui.last(P.TERM_TAB_CREATE_FAILED)["code"] == "stale"
                await h.ui_message(ui, P.frame(P.TERM_CLOSE, dict(stream=sid)))

            for scoped in (dict(BASE, tab=OTHER), OPEN):
                await h.ui_message(ui, P.frame(P.TERM_OPEN_TAB, scoped))
                sid = conn.last(P.TERM_ATTACH_TAB)["stream"]
                await h.ui_message(ui, P.frame(P.TERM_CREATE_TAB, ask(sid)))
                assert not h.term.creations
                await connector(
                    h,
                    conn,
                    P.TERM_TAB_READY,
                    stream=sid,
                    session="games",
                    tab=scoped["tab"],
                )
                if scoped is not OPEN:
                    await h.ui_message(ui, P.frame(P.TERM_CREATE_TAB, ask(sid)))
                    assert not h.term.creations
                    await h.ui_message(ui, P.frame(P.TERM_CLOSE, dict(stream=sid)))
            before = len(conn.frames)
            await h.ui_message(other, P.frame(P.TERM_CREATE_TAB, ask(sid)))
            assert other.last(P.TERM_TAB_CREATE_FAILED)["code"] == "stale"
            for override in (
                dict(command="id"),
                dict(cwd="/"),
                dict(name="user"),
                dict(data="key"),
                dict(position=1),
                dict(tab=FIRST),
                dict(machine="other"),
                dict(session="Games"),
                dict(stream=uuid4().hex),
                dict(session="../"),
                dict(session="room-" + "a" * 16),
                dict(session=["games"]),
                dict(stream=[]),
            ):
                await h.ui_message(ui, P.frame(P.TERM_CREATE_TAB, ask(sid, **override)))
                assert ui.frames[-1]["type"] == P.TERM_TAB_CREATE_FAILED
            h.term._has_progress = lambda *_: True
            await h.ui_message(ui, P.frame(P.TERM_CREATE_TAB, ask(sid)))
            h.term._has_progress = None
            assert len(conn.frames) == before and not h.term.creations
            await h.ui_message(ui, P.frame(P.TERM_TYPING, dict(stream=sid, on=True)))
            payload = ask(sid)
            await h.ui_message(ui, P.frame(P.TERM_CREATE_TAB, payload))
            rid = conn.last(P.TERM_CREATE_TAB)["request"]
            await h.ui_message(ui, P.frame(P.TERM_CREATE_TAB, ask(sid)))
            assert ui.last(P.TERM_TAB_CREATE_FAILED)["code"] == "busy"
            await connector(h, conn, P.TERM_SESSIONS, sessions=[AFTER], tab_request=rid)
            await connector(
                h, conn, P.TERM_TAB_CREATED, **dict(payload, request=rid, tab=NEW)
            )
            assert ui.last(P.TERM_TAB_CREATED) == dict(payload, tab=NEW)
            assert h.term.streams[sid].typing
            assert all(f["type"] != P.TERM_TAB_CREATED for f in other.frames)
            assert len(conn.frames) == before + 2  # explicit typing and one create

    asyncio.run(exercise())


def test_require_new_id_and_exact_fresh_receipt_from_one_connector(tmp_path: Path):
    async def exercise():
        async with live(tmp_path / "db", create_tabs=True) as (h, ui, _, conn):
            sid = await viewer(h, ui, conn, viewer=uuid4().hex)
            stranger = Socket()
            await connector(h, stranger, P.TERM_REGISTER, machine="other")
            for case in (
                "missing",
                "untagged",
                "old",
                "renamed",
                "stream",
                "extra",
                "stale",
                "progress",
                "message",
                "partial",
                "wrong machine",
            ):
                await connector(h, conn, P.TERM_SESSIONS, sessions=[SESSION])
                payload = ask(sid)
                await h.ui_message(ui, P.frame(P.TERM_CREATE_TAB, payload))
                job = conn.last(P.TERM_CREATE_TAB)
                rid = job["request"]
                done = dict(job, tab=NEW)
                await connector(h, stranger, P.TERM_TAB_CREATED, **done)
                await connector(h, conn, P.TERM_CREATED, request=rid, session="games")
                assert rid in h.term.creations
                if case != "missing":
                    await connector(
                        h,
                        conn,
                        P.TERM_SESSIONS,
                        sessions=[AFTER],
                        tab_request=None if case == "untagged" else rid,
                        error="partial" if case == "partial" else None,
                    )
                if case == "old":
                    done["tab"] = SECOND
                if case == "renamed":
                    done["tab"] = dict(NEW, name="Other")
                if case == "stream":
                    done["stream"] = uuid4().hex
                if case == "wrong machine":
                    done["machine"] = "other"
                if case == "extra":
                    done["command"] = "ignored"
                if case == "stale":
                    await connector(h, conn, P.TERM_SESSIONS, sessions=[SESSION])
                if case == "progress":
                    h.term._has_progress = lambda *_: True
                if case == "message":
                    await connector(
                        h,
                        conn,
                        P.TERM_TAB_CREATE_FAILED,
                        request=rid,
                        code="refused",
                        message="untrusted",
                    )
                await connector(h, conn, P.TERM_TAB_CREATED, **done)
                h.term._has_progress = None
                assert not h.term.creations
                assert ui.last(P.TERM_TAB_CREATE_FAILED) == dict(
                    payload,
                    code="unconfirmed",
                    message=terminals.TAB_MESSAGES["unconfirmed"],
                )
                await h.ui_message(ui, P.frame(P.TERM_CREATE_TAB, payload))
                assert not h.term.creations
            assert not any(f["type"] == P.TERM_TAB_CREATED for f in ui.frames)

    asyncio.run(exercise())


@pytest.mark.parametrize("event", ["close", "timeout", "disconnect"])
def test_interruption_is_unconfirmed_and_never_retried(tmp_path, monkeypatch, event):
    async def exercise():
        async with live(tmp_path / "db", create_tabs=True) as (h, ui, _, conn):
            sid = await viewer(h, ui, conn, viewer=uuid4().hex)
            payload = ask(sid)
            if event == "timeout":
                monkeypatch.setattr(terminals, "CREATE_SECONDS", 0)
            await h.ui_message(ui, P.frame(P.TERM_CREATE_TAB, payload))
            job = conn.last(P.TERM_CREATE_TAB)
            if event == "close":
                await h.ui_message(ui, P.frame(P.TERM_CLOSE, dict(stream=sid)))
            elif event == "disconnect":
                await h.term.connector_disconnect(conn)
            else:
                await h.term.creations[job["request"]].timer
            assert ui.last(P.TERM_TAB_CREATE_FAILED)["code"] == "unconfirmed"
            assert not h.term.creations
            await connector(h, conn, P.TERM_TAB_CREATED, **dict(job, tab=NEW))
            await h.ui_message(ui, P.frame(P.TERM_CREATE_TAB, payload))
            assert not h.term.creations
            assert sum(f["type"] == P.TERM_CREATE_TAB for f in conn.frames) == 1
            assert not any(f["type"] == P.TERM_TAB_CREATED for f in ui.frames)

    asyncio.run(exercise())
