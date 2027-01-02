"""Waiting messages continue on their own once their connector is ready again."""

import asyncio
from pathlib import Path

from server import protocol as P
from server import room_queue
from tests.test_agent_tabs import AGENT, OFFER, READY, START, TAB
from tests.test_room_queue import agent_in, finish, queued, runs, say
from tests.test_room_tabs import connector, live
from tests.test_rooms import Socket, peers, request, setup


async def register(hub, ws=None, projects=("demo",)):
    """A connector registers the way a real one does. No browser takes part."""
    ws = ws or Socket()
    hub.term.machines.pop("box", None)
    payload = dict(machine="box", projects=list(projects), providers=["codex"])
    frame = dict(type=P.TERM_REGISTER, payload=payload)
    await hub.term.connector_message(ws, frame, lambda token: True)
    return ws


async def drop(hub, ws):
    """The order the terminal socket handler uses."""
    await hub.rooms.disconnect(ws)
    if ws in hub.term.by_ws:
        await hub.term.connector_disconnect(ws)
    else:
        hub.term.machines.pop("box", None)


def stored(hub):
    return hub.rooms.rooms[0]["agents"][0]


async def waiting(hub, ui, connector, *texts):
    """One running turn with follow-ups behind it, then a lost connection."""
    ids = await setup(hub, ui)
    await say(hub, ui, ids, "running")
    for text in texts:
        await say(hub, ui, ids, text)
    await drop(hub, connector)
    return ids


def test_reconnect_continues_in_order_without_replay(tmp_path: Path):
    async def check():
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids = await waiting(hub, ui, connector, "two", "three")
            aid = ids["agent_id"]
            assert agent_in(ui, aid)["queue_away"]
            back = await register(hub)
            [second] = runs(back)
            assert second["text"] == "two" and queued(ui, aid) == ["three"]
            assert "queue_hold" not in agent_in(ui, aid)
            # Repeated readiness sends nothing more.
            await hub.rooms.ready(hub.term.machines["box"])
            report = dict(type=P.TERM_SESSIONS, payload=dict(sessions=[]))
            await hub.term.connector_message(back, report, lambda token: True)
            assert len(runs(back)) == 1
            await finish(hub, back, second, "R2")
            assert [r["text"] for r in runs(back)] == ["two", "three"]

    asyncio.run(check())


def test_restart_recovers_saved_disconnect_hold_without_a_browser(tmp_path: Path):
    """The saved shape: idle after a successful Send now, still held."""

    async def check():
        path = tmp_path / "db"
        texts = [f"old {i}" for i in range(20)]
        async with peers(path) as (hub, ui, other, connector):
            await waiting(hub, ui, connector, *texts)
            stored(hub).update(state="idle", error=None)
            await hub.rooms._save(hub.rooms.rooms[0])
        async with peers(path) as (hub, ui, other, connector):
            hub.ui = {}
            back = await register(hub)
            assert [r["text"] for r in runs(back)] == ["old 0"]
            assert [e["text"] for e in stored(hub)["queue"]] == texts[1:]
            await finish(hub, back, runs(back)[0], "R0")
            assert runs(back)[-1]["text"] == "old 1"
        # Interrupted mid run: that turn is not sent again, the next one is.
        async with peers(path) as (hub, ui, other, connector):
            back = await register(hub)
            assert [r["text"] for r in runs(back)] == ["old 2"]

    asyncio.run(check())


def test_success_continues_after_a_failed_turn(tmp_path: Path):
    async def check():
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            aid = ids["agent_id"]
            await say(hub, ui, ids, "one")
            await say(hub, ui, ids, "two")
            await finish(hub, connector, runs(connector)[0], state="error")
            await drop(hub, connector)
            back = await register(hub)
            assert not runs(back)  # a real failure still waits
            assert agent_in(ui, aid)["queue_hold"] == room_queue.FAILED
            await say(hub, ui, ids, "fresh", send_now=True)
            await finish(hub, back, runs(back)[0], "ok")
            assert [r["text"] for r in runs(back)] == ["fresh", "two"]

    asyncio.run(check())


def test_owner_stops_are_never_continued(tmp_path: Path):
    async def check():
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            aid = ids["agent_id"]
            await say(hub, ui, ids, "one")
            await say(hub, ui, ids, "two")
            await hub.ui_message(ui, request("room_agent_stop", **ids))
            await drop(hub, connector)  # lost before it confirmed the stop
            back = await register(hub)
            assert agent_in(ui, aid)["queue_hold"] == room_queue.STOPPED
            await hub.ui_message(ui, request("room_agent_start", **ids))
            await say(hub, ui, ids, "fresh", send_now=True)
            await finish(hub, back, runs(back)[0], "ok")
            assert [r["text"] for r in runs(back)] == ["fresh"]
            assert queued(ui, aid) == ["two"]

    asyncio.run(check())


def test_pause_question_closed_and_unconfirmed_wait(tmp_path: Path):
    async def check():
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids = await waiting(hub, ui, connector, "two")
            aid = ids["agent_id"]
            await hub.ui_message(ui, request("room_agent_pause", **ids))
            back = await register(hub)
            assert not runs(back) and queued(ui, aid) == ["two"]
            machine = hub.term.machines["box"]
            agent = stored(hub)
            agent["paused"] = False
            for state in ("unconfirmed", "stopped", "question", "working"):
                agent["state"] = state
                await hub.rooms.ready(machine)
            agent["state"] = "offline"
            hub.rooms.rooms[0]["status"] = "closed"
            await hub.rooms.ready(machine)
            assert not runs(back) and queued(ui, aid) == ["two"]
            hub.rooms.rooms[0]["status"] = "open"
            agent["paused"] = True
            await hub.ui_message(ui, request("room_agent_resume", **ids))
            assert [r["text"] for r in runs(back)] == ["two"]

    asyncio.run(check())


def test_unavailable_target_waits_for_a_matching_connector(tmp_path: Path):
    async def check():
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids = await waiting(hub, ui, connector, "two")
            aid = ids["agent_id"]
            wrong = await register(hub, projects=("else",))
            assert not runs(wrong) and queued(ui, aid) == ["two"]
            assert agent_in(ui, aid)["queue_hold"] == room_queue.OFFLINE
            stale = hub.term.machines["box"]
            await drop(hub, wrong)
            back = Socket()
            await hub.rooms.ready(stale)  # a departed registration proves nothing
            assert not runs(wrong)
            await register(hub, back)
            assert [r["text"] for r in runs(back)] == ["two"]

    asyncio.run(check())


def test_uncertain_delivery_of_a_recovered_entry_is_not_repeated(tmp_path: Path):
    async def check():
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids = await waiting(hub, ui, connector, "two", "three")
            aid = ids["agent_id"]
            back = Socket()
            real = back.send_text

            async def lose_run(data):
                await real(data)
                if '"room_run"' in data:
                    raise TimeoutError

            back.send_text = lose_run
            await register(hub, back)
            assert agent_in(ui, aid)["state"] == "unconfirmed"
            await hub.rooms.ready(hub.term.machines["box"])
            await drop(hub, back)
            again = await register(hub)
            assert not runs(again) and queued(ui, aid) == ["three"]

    asyncio.run(check())


def test_agent_tab_queue_waits_for_its_verified_display(tmp_path: Path):
    """A restart recovers a held tab agent only once the same tab is proven."""

    async def check():
        path = tmp_path / "db"
        report = dict(sessions=[READY], agent_displays={})

        def sent(conn):
            return [f["payload"] for f in conn.frames if f["type"] == "room_run"]

        async with live(path, **OFFER) as (hub, ui, _, conn):
            await connector(hub, conn, P.TERM_SESSIONS, sessions=[START])
            await hub.ui_message(ui, request("room_create", title="Demo"))
            add = request("room_agent_add", room_id=ui.room["id"], **AGENT)
            await hub.ui_message(ui, add)
            job = conn.last(P.ROOM_TAB_CREATE)
            ids = dict(room_id=ui.room["id"], agent_id=job["agent_id"])
            report["agent_displays"] = {job["request"]: TAB["id"]}
            await connector(hub, conn, P.TERM_SESSIONS, **report)
            await hub.ui_message(
                ui,
                request(
                    "room_agent_permission",
                    **ids,
                    permission="workspace-write",
                    expected_permission="read-only",
                    confirmed=True,
                ),
            )
            await say(hub, ui, ids, "one")
            await say(hub, ui, ids, "two")
            await say(hub, ui, ids, "three")
            await hub.rooms.disconnect(conn)
            stored(hub).update(state="idle", error=None)
            await hub.rooms._save(hub.rooms.rooms[0])
        async with live(path, **OFFER) as (hub, ui, _, conn):
            # live() has already reported an inventory without the agent tab.
            for partial in (
                dict(sessions=[]),
                dict(sessions=[READY], error="zellij unavailable"),
                dict(sessions=[READY]),
                dict(report, agent_displays={job["request"]: "0" * 32}),
            ):
                await connector(hub, conn, P.TERM_SESSIONS, **partial)
                assert not sent(conn), partial
            assert stored(hub)["queue_hold"] == room_queue.OFFLINE
            await connector(hub, conn, P.TERM_SESSIONS, **report)
            await connector(hub, conn, P.TERM_SESSIONS, **report)
            [run] = sent(conn)
            assert run["text"] == "two" and run["permission"] == "workspace-write"
            assert run["agent_tab"]["tab"] == TAB
            assert [e["text"] for e in stored(hub)["queue"]] == ["three"]

    asyncio.run(check())
