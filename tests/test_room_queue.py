"""Follow-ups sent to a busy agent wait, run once and keep their own history."""

import asyncio
from collections import deque
from pathlib import Path
from types import SimpleNamespace

from cli.room_runner import RoomRunner
from server import room_queue
from tests.test_rooms import ADD, Socket, peers, request, setup


def agent_in(ui, aid):
    return next(a for a in ui.room["agents"] if a["id"] == aid)


def queued(ui, aid):
    return [e["text"] for e in agent_in(ui, aid).get("queue", [])]


def runs(connector):
    return [f["payload"] for f in connector.frames if f["type"] == "room_run"]


async def say(hub, ui, ids, text, **extra):
    frame = request("room_send", **ids, text=text, **extra)
    await hub.ui_message(ui, frame)
    return frame


async def finish(hub, connector, run, text="", state="idle", **extra):
    event = dict(agent_id=run["agent_id"], run_id=run["run_id"], state=state, **extra)
    if state == "idle":
        event["text"] = text
    await hub.rooms.event(connector, event)


async def refused(hub, ui, kind, code=None, **data):
    await hub.ui_message(ui, request(kind, **data))
    assert ui.frames[-1]["type"] == "room_error", ui.frames[-1]
    if code:
        assert ui.frames[-1]["payload"]["code"] == code


def test_follow_ups_run_once_in_order_without_future_messages(tmp_path: Path):
    async def check():
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            aid = ids["agent_id"]
            await say(hub, ui, ids, "one")
            two = await say(hub, ui, ids, "two")
            assert ui.frames[-2]["type"] == "room_ack"
            await say(hub, ui, ids, "three")
            await hub.ui_message(other, two)  # a retry adds nothing
            assert queued(ui, aid) == ["two", "three"]
            assert [m["text"] for m in ui.room["messages"]] == ["one", "two", "three"]
            assert "context" not in str(agent_in(ui, aid))
            assert len(runs(connector)) == 1

            first = runs(connector)[0]
            await finish(hub, connector, first, "R1", resume_id="resume-1")
            second = runs(connector)[1]
            assert second["text"] == "two" and second["resume_id"] == "resume-1"
            assert [m["text"] for m in second["context"]] == ["one", "R1"]
            assert agent_in(ui, aid)["state"] == "working"
            assert queued(ui, aid) == ["three"]
            await finish(hub, connector, first, "late")  # a stale result
            assert len(runs(connector)) == 2

            await finish(hub, connector, second, "R2")
            third = runs(connector)[2]
            assert third["text"] == "three"
            assert [m["text"] for m in third["context"]] == ["one", "R1", "two", "R2"]
            await finish(hub, connector, third, "R3")
            assert len(runs(connector)) == 3 and not queued(ui, aid)
            assert agent_in(ui, aid)["state"] == "idle"

    asyncio.run(check())


def test_history_snapshot_outlives_the_bounded_room(tmp_path: Path):
    async def check():
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            await say(hub, ui, ids, "one")
            await say(hub, ui, ids, "two")
            for i in range(110):
                await hub.ui_message(
                    ui,
                    request("room_note", room_id=ids["room_id"], text=f"later {i}"),
                )
            await finish(hub, connector, runs(connector)[0], "R1")
            second = runs(connector)[1]
            assert second["text"] == "two"
            assert [m["text"] for m in second["context"]] == ["one", "R1"]

    asyncio.run(check())


def test_group_mention_queues_busy_agents_and_runs_free_ones(tmp_path: Path):
    async def check():
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            add = request(
                "room_agent_add", room_id=ids["room_id"], **{**ADD, "name": "Green"}
            )
            await hub.ui_message(ui, add)
            green = ui.room["agents"][1]["id"]
            await say(hub, ui, ids, "one")
            await hub.ui_message(
                ui,
                request(
                    "room_send_many",
                    room_id=ids["room_id"],
                    recipient_ids=[ids["agent_id"], green],
                    text="both",
                ),
            )
            assert [r["agent_id"] for r in runs(connector)] == [ids["agent_id"], green]
            assert queued(ui, ids["agent_id"]) == ["both"] and not queued(ui, green)
            await finish(hub, connector, runs(connector)[1], "green reply")
            await finish(hub, connector, runs(connector)[0], "R1")
            follow = runs(connector)[2]
            assert follow["agent_id"] == ids["agent_id"] and follow["text"] == "both"
            # The other recipient's answer to the same post is not history.
            assert [m["text"] for m in follow["context"]] == ["one", "R1"]

    asyncio.run(check())


def test_question_waits_for_an_explicit_answer(tmp_path: Path):
    async def check():
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            aid = ids["agent_id"]
            await say(hub, ui, ids, "one")
            await say(hub, ui, ids, "two")
            await finish(hub, connector, runs(connector)[0], "Which?", needs_input=True)
            assert agent_in(ui, aid)["state"] == "question"
            await say(hub, ui, ids, "three")
            assert queued(ui, aid) == ["two", "three"] and len(runs(connector)) == 1
            await refused(hub, ui, "room_queue_run", "agent_question", **ids)
            question = agent_in(ui, aid)["question_id"]
            await hub.ui_message(
                ui,
                request("room_answer", **ids, question_id=question, text="Left"),
            )
            answer = runs(connector)[1]
            assert [m["text"] for m in answer["context"]] == ["one", "Which?"]
            await finish(hub, connector, answer, "Done")
            second = runs(connector)[2]
            assert second["text"] == "two"
            assert [m["text"] for m in second["context"]] == [
                "one",
                "Which?",
                "Left",
                "Done",
            ]

    asyncio.run(check())


def test_failure_holds_until_released_and_entries_can_be_removed(tmp_path: Path):
    async def check():
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            aid = ids["agent_id"]
            await say(hub, ui, ids, "one")
            await say(hub, ui, ids, "two")
            await say(hub, ui, ids, "three")
            await finish(hub, connector, runs(connector)[0], state="error")
            assert agent_in(ui, aid)["queue_hold"] and len(runs(connector)) == 1
            await say(hub, ui, ids, "four")
            assert queued(ui, aid) == ["two", "three", "four"]

            # Held messages keep the settings they were sent under.
            for kind, extra in (
                ("room_agent_update", dict(role="Admin")),
                ("room_agent_remove", {}),
            ):
                await refused(hub, ui, kind, "agent_queued", **ids, **extra)
            two = ui.room["messages"][1]["id"]
            await hub.ui_message(
                ui, request("room_queue_remove", **ids, message_id=two)
            )
            assert queued(ui, aid) == ["three", "four"]
            assert ui.room["messages"][1]["withdrawn"] == [aid]
            await refused(
                hub, ui, "room_queue_remove", "stale_request", **ids, message_id=two
            )
            run_next = request("room_queue_run", **ids)
            await hub.ui_message(ui, run_next)
            await hub.ui_message(other, run_next)
            assert len(runs(connector)) == 2
            released = runs(connector)[1]
            assert released["text"] == "three"
            assert "two" not in [m["text"] for m in released["context"]]
            assert "queue_hold" not in agent_in(ui, aid)

    asyncio.run(check())


def test_stop_disconnect_and_restart_never_replay(tmp_path: Path):
    async def check():
        path = tmp_path / "db"
        async with peers(path) as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            aid = ids["agent_id"]
            await say(hub, ui, ids, "one")
            await say(hub, ui, ids, "two")
            await hub.ui_message(ui, request("room_agent_stop", **ids))
            assert agent_in(ui, aid)["queue_hold"]
            await refused(hub, ui, "room_queue_run", **ids)
            await refused(hub, ui, "room_send", **ids, text="stopped")
            await hub.ui_message(ui, request("room_agent_start", **ids))
            assert len(runs(connector)) == 1 and queued(ui, aid) == ["two"]
            await hub.ui_message(ui, request("room_queue_run", **ids))
            await say(hub, ui, ids, "three")
            await hub.rooms.disconnect(connector)
            assert agent_in(ui, aid)["queue_hold"]
            assert queued(ui, aid) == ["three"]
        async with peers(path) as (hub, ui, other, connector):
            await hub.ui_message(ui, dict(type="rooms_list"))
            assert queued(ui, aid) == ["three"] and not connector.frames
            await hub.ui_message(ui, request("room_queue_run", **ids))
            await say(hub, ui, ids, "four")
        # A restart during a run holds what was waiting behind it.
        async with peers(path) as (hub, ui, other, connector):
            await hub.ui_message(ui, dict(type="rooms_list"))
            assert queued(ui, aid) == ["four"] and agent_in(ui, aid)["queue_hold"]
            assert not connector.frames

    asyncio.run(check())


def test_pause_resume_continues_and_refuses_new_messages(tmp_path: Path):
    async def check():
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            aid = ids["agent_id"]
            await say(hub, ui, ids, "one")
            await say(hub, ui, ids, "two")
            await hub.ui_message(ui, request("room_agent_pause", **ids))
            await refused(hub, ui, "room_send", "agent_paused", **ids, text="no")
            await finish(hub, connector, runs(connector)[0], "R1")
            assert len(runs(connector)) == 1 and queued(ui, aid) == ["two"]
            assert "queue_hold" not in agent_in(ui, aid)
            await refused(
                hub,
                ui,
                "room_agent_permission",
                "agent_queued",
                **ids,
                permission="workspace-write",
                expected_permission="read-only",
                confirmed=True,
            )
            await hub.ui_message(ui, request("room_agent_resume", **ids))
            assert runs(connector)[1]["text"] == "two"

    asyncio.run(check())


def test_unconfirmed_delivery_is_not_repeated(tmp_path: Path):
    async def check():
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            aid = ids["agent_id"]
            await say(hub, ui, ids, "one")
            await say(hub, ui, ids, "two")
            await say(hub, ui, ids, "three")
            connector.timeout_after_receipt = True
            await finish(hub, connector, runs(connector)[0], "R1")
            connector.timeout_after_receipt = False
            assert agent_in(ui, aid)["state"] == "unconfirmed"
            assert queued(ui, aid) == ["three"]
            await refused(hub, ui, "room_queue_run", **ids)
            await refused(hub, ui, "room_send", **ids, text="more")
            # The result proves delivery, so the next one may follow.
            await finish(hub, connector, runs(connector)[1], "R2")
            assert [r["text"] for r in runs(connector)] == ["one", "two", "three"]

    asyncio.run(check())


def test_unavailable_machine_keeps_the_entry(tmp_path: Path):
    async def check():
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            await say(hub, ui, ids, "one")
            await say(hub, ui, ids, "two")
            hub.term.machines["box"].projects = []
            await finish(hub, connector, runs(connector)[0], "R1")
            assert queued(ui, ids["agent_id"]) == ["two"]
            assert agent_in(ui, ids["agent_id"])["queue_hold"]
            await refused(hub, ui, "room_queue_run", **ids)
            assert queued(ui, ids["agent_id"]) == ["two"]

    asyncio.run(check())


def test_queue_is_bounded(tmp_path: Path):
    async def check():
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            for i in range(21):
                await say(hub, ui, ids, str(i))
            await refused(hub, ui, "room_send", "queue_full", **ids, text="extra")
            assert len(ui.room["messages"]) == 21

    asyncio.run(check())


def test_connector_accepts_the_next_turn_while_reporting(monkeypatch) -> None:
    async def check() -> None:
        sent, release = [], asyncio.Event()

        async def send(kind: str, data: dict) -> None:
            sent.append(data)
            if data["run_id"] == "one":
                await release.wait()

        monkeypatch.setattr(RoomRunner, "__init__", lambda self: None)
        runner = RoomRunner()
        runner.send, runner.projects = send, {}
        runner.active, runner.seen, runner.reporting = {}, deque(), set()

        def frame(run: str) -> dict:
            return dict(
                type="room_run",
                payload=dict(agent_id="a", run_id=run, project="demo"),
            )

        # An unlisted project fails at once, then blocks while reporting.
        await runner.handle(frame("one"))
        async with asyncio.timeout(5):
            while not sent:
                await asyncio.sleep(0)
            await runner.handle(frame("two"))
            while len(sent) < 2:
                await asyncio.sleep(0)
        assert [e["run_id"] for e in sent] == ["one", "two"]
        assert "busy" not in sent[1]["error"]
        release.set()
        await runner.disconnect()

    asyncio.run(check())


async def held_after_disconnect(hub, ui, connector, count=20):
    """A full held queue on an agent whose machine has come back."""
    ids = await setup(hub, ui)
    await say(hub, ui, ids, "running")
    for i in range(count):
        await say(hub, ui, ids, f"old {i}")
    hub.term.machines.pop("box")
    await hub.rooms.disconnect(connector)
    back = Socket()
    hub.term.machines["box"] = SimpleNamespace(
        ws=back, projects=["demo"], providers=["codex"]
    )
    return ids, back


def test_send_now_starts_beside_a_full_held_queue(tmp_path: Path):
    async def check():
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids, back = await held_after_disconnect(hub, ui, connector)
            aid = ids["agent_id"]
            old = [f"old {i}" for i in range(20)]
            held = agent_in(ui, aid)
            assert held["state"] == "offline" and held["queue_hold"]
            assert queued(ui, aid) == old and not runs(back)

            # A plain send, as an older client makes it, never becomes #21.
            await refused(hub, ui, "room_send", "queue_full", **ids, text="fresh")
            assert "(20 waiting)" in ui.frames[-1]["payload"]["message"]
            assert "Send now" in ui.frames[-1]["payload"]["message"]
            assert queued(ui, aid) == old and not runs(back)

            fresh = await say(hub, ui, ids, "fresh", send_now=True)
            await hub.ui_message(other, fresh)  # a retry runs nothing more
            [run] = runs(back)
            assert run["text"] == "fresh"
            assert [m["text"] for m in run["context"]] == ["running"]
            assert queued(ui, aid) == old and agent_in(ui, aid)["queue_hold"]

            await refused(
                hub, ui, "room_send", "agent_busy", **ids, text="x", send_now=True
            )
            # The successful turn ends the hold and keeps FIFO order.
            await finish(hub, back, run, "done")
            assert runs(back)[-1]["text"] == "old 0"
            assert "queue_hold" not in agent_in(ui, aid)
            assert "fresh" not in [m["text"] for m in runs(back)[-1]["context"]]
            await finish(hub, back, runs(back)[-1], "R0")
            assert runs(back)[-1]["text"] == "old 1"

    asyncio.run(check())


def test_send_now_respects_every_other_gate(tmp_path: Path):
    async def check():
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids, back = await held_after_disconnect(hub, ui, connector, 2)
            aid = ids["agent_id"]
            # A real failure: resuming or reconnecting alone must not run these.
            hub.rooms.rooms[0]["agents"][0]["queue_hold"] = room_queue.FAILED

            async def no(code=None, value=True):
                await refused(
                    hub, ui, "room_send", code, **ids, text="x", send_now=value
                )
                assert queued(ui, aid) == ["old 0", "old 1"] and not runs(back)

            await no("invalid_request", "yes")
            await no("invalid_request", False)
            await hub.ui_message(ui, request("room_agent_pause", **ids))
            await no("agent_paused")
            await hub.ui_message(ui, request("room_agent_resume", **ids))
            assert not runs(back)
            await hub.ui_message(ui, request("room_agent_stop", **ids))
            await no()
            await hub.ui_message(ui, request("room_agent_start", **ids))

            stored = hub.rooms.rooms[0]["agents"][0]
            stored.update(state="unconfirmed")
            await no()
            stored.update(state="question", question="Which?", question_id="q" * 36)
            await no("agent_question")
            stored.update(state="idle", question=None, question_id=None)
            hub.term.machines.pop("box")
            await no()

    asyncio.run(check())


def test_send_now_to_several_agents_is_all_or_nothing(tmp_path: Path):
    async def check():
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids, back = await held_after_disconnect(hub, ui, connector)
            aid, room_id = ids["agent_id"], ids["room_id"]
            # A real failure: resuming or reconnecting alone must not run these.
            hub.rooms.rooms[0]["agents"][0]["queue_hold"] = room_queue.FAILED
            add = request("room_agent_add", room_id=room_id, **{**ADD, "name": "G"})
            await hub.ui_message(ui, add)
            green = ui.room["agents"][1]["id"]
            both = dict(room_id=room_id, recipient_ids=[green, aid], text="both")
            posts = len(ui.room["messages"])

            await refused(hub, ui, "room_send_many", "queue_full", **both)
            await hub.ui_message(ui, request("room_agent_pause", **ids))
            await refused(
                hub, ui, "room_send_many", "agent_paused", **both, send_now=True
            )
            assert not runs(back) and len(ui.room["messages"]) == posts
            await hub.ui_message(ui, request("room_agent_resume", **ids))

            await hub.ui_message(ui, request("room_send_many", **both, send_now=True))
            assert [r["agent_id"] for r in runs(back)] == [green, aid]
            assert len(queued(ui, aid)) == 20 and not queued(ui, green)
            context = [m["text"] for m in runs(back)[1]["context"]]
            assert not any(t.startswith("old ") for t in context)

    asyncio.run(check())
