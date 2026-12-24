"""Only the owner sees structured measurements from an accepted agent reply."""

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from test_room_members import (
    AGENT,
    MEMBER,
    call,
    change,
    frame,
    invite,
    owner,
    register,
    server,
    snapshot,
)
from test_room_members_controls import agent_update
from test_room_runner import REQUEST, SESSION, fixture_cli
from test_room_runner import harness as harness
from test_rooms import Socket, peers, request, setup

from cli.room_runner import _prompt
from server.protocol import room_usage

CODEX = dict(
    input_tokens=80, output_tokens=10, cached_input_tokens=60, reasoning_output_tokens=0
)
CLAUDE = dict(
    input_tokens=0,
    output_tokens=25,
    cache_read_input_tokens=40,
    cache_creation_input_tokens=15,
    cache_creation=dict(ephemeral_5m_input_tokens=10, ephemeral_1h_input_tokens=5),
)


@pytest.mark.parametrize("provider", ["codex", "claude"])
def test_only_use_the_final_cli_event(
    harness: tuple, tmp_path: Path, provider: str
) -> None:
    runner, events = harness
    fake = dict(input_tokens=999, account="private")
    if provider == "codex":
        lines = [
            dict(type="thread.started", thread_id=SESSION),
            dict(
                type="item.completed",
                item=dict(type="agent_message", text="final", usage=fake),
                usage=fake,
            ),
            dict(type="turn.completed", usage=dict(CODEX, cache_read_input_tokens=1)),
        ]
        expected = CODEX
    else:
        lines = [
            dict(type="assistant", message=dict(content=[], usage=fake)),
            dict(
                type="result",
                subtype="success",
                session_id=SESSION,
                result=" [NEEDS_INPUT] final",
                usage=dict(CLAUDE, cached_input_tokens=1),
            ),
        ]
        expected = dict(CLAUDE, estimated_cost_usd=0.025)
    final = lines[-1]
    final["total_cost_usd"] = 0.025
    final["usage"].update(account="private", estimated_cost_usd=999)
    stderr = json.dumps(dict(final, usage=fake, total_cost_usd=999))

    async def turn(run_id: str, resume_id: str | None) -> dict:
        fixture_cli(
            tmp_path / provider,
            "sys.stdin.read()\n"
            f"print({stderr!r}, file=sys.stderr)\n"
            f"print({chr(10).join(map(json.dumps, lines))!r})",
        )
        payload = dict(REQUEST, provider=provider, run_id=run_id, resume_id=resume_id)
        await runner.handle(dict(type="room_run", payload=payload))
        await runner.active["agent"][1]
        assert events[-2]["state"] == "working" and "usage" not in events[-2]
        assert events[-1]["state"] == "idle" and events[-1]["text"] == "final"
        assert bool(events[-1].get("needs_input")) == (provider == "claude")
        return events[-1]

    assert asyncio.run(turn("first", None))["usage"] == expected
    if provider == "claude":
        assert asyncio.run(turn("resume", SESSION))["usage"] == CLAUDE
    final.update(usage=["private"], total_cost_usd="1.5")
    assert "usage" not in asyncio.run(turn("empty", None))
    assert "private" not in str(events)


@pytest.mark.parametrize(
    "bad", [None, True, -1, "42", [], {}, 10**100, float("inf"), float("nan")]
)
def test_invalid_fields_do_not_hide_valid_zeroes(bad: object) -> None:
    raw = dict(
        input_tokens=bad,
        output_tokens=0,
        cache_creation=dict(ephemeral_1h_input_tokens=bad, ephemeral_5m_input_tokens=0),
    )
    assert room_usage("claude", raw, cost_usd=bad) == dict(
        output_tokens=0, cache_creation=dict(ephemeral_5m_input_tokens=0)
    )
    assert room_usage("codex", raw, cost_usd=0) == {"output_tokens": 0}


def test_limits_are_per_field_and_estimates_are_claude_only() -> None:
    data = dict(input_tokens=1_000_000_000, output_tokens=1_000_000_001)
    assert room_usage("claude", data, cost_usd=1_000_000) == dict(
        input_tokens=1_000_000_000, estimated_cost_usd=1_000_000
    )
    assert room_usage("codex", data, cost_usd=42) == dict(input_tokens=1_000_000_000)
    assert room_usage("claude", {"remaining": 1}, cost_usd=1_000_001) == {}
    assert room_usage("claude", {"input_tokens": 0.5}, cost_usd=0) == {
        "estimated_cost_usd": 0
    }


def test_owner_question_reload_and_member_privacy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with (
        server(monkeypatch) as client,
        owner(client) as ui,
        client.websocket_connect("/ws/terminal") as connector,
    ):
        register(connector)
        agent = dict(AGENT, provider="claude", usage=CODEX)
        ack = change(ui, "room_create", title="Demo", agent=agent)
        room = ack["room_id"]
        ids = dict(room_id=room, agent_id=ack["agent_id"])
        creds = invite(ui, room)
        assert "usage" not in snapshot(ui, room)["agents"][0]
        change(ui, "room_send", **ids, text="Check")
        run = connector.receive_json()["payload"]
        raw = dict(
            CLAUDE,
            estimated_cost_usd=0.125,
            message_id="fake",
            at="fake",
            cached_input_tokens=999,
            cache_creation=dict(CLAUDE["cache_creation"], account="private"),
        )
        connector.send_json(
            frame(
                "room_event",
                **ids,
                run_id=run["run_id"],
                state="idle",
                needs_input=True,
                text="Which?",
                resume_id=SESSION,
                usage=raw,
            )
        )
        agent = agent_update(ui, "question")
        messages = snapshot(ui, room)["messages"]
        reply = messages[-1]
        assert agent["question_id"] == reply["id"]
        assert datetime.fromisoformat(reply["at"]).tzinfo == UTC
        assert agent["usage"] == dict(
            CLAUDE, estimated_cost_usd=0.125, message_id=reply["id"], at=reply["at"]
        )
        assert "usage" not in str(messages)

    with (
        server(monkeypatch) as client,
        owner(client) as ui,
        client.websocket_connect(MEMBER) as member,
        client.websocket_connect("/ws/terminal") as connector,
    ):
        register(connector)
        assert snapshot(ui, room)["agents"] == [agent]
        join = call(member, frame("room_join", **creds))
        roster = call(member, frame("room_agents"))
        read = call(member, frame("room_read"))
        assert read["messages"][-1]["text"] == "Which?"
        assert roster["agents"] == join["agents"]
        for result in (join, roster, read):
            assert all(k not in str(result) for k in ("usage", "tokens", "cost_usd"))
        change(ui, "room_answer", **ids, question_id=reply["id"], text="First")
        run = connector.receive_json()["payload"]
        assert "usage" not in run and b"tokens" not in _prompt(run)
        assert run["resume_id"] == SESSION
        connector.send_json(
            frame(
                "room_event",
                **ids,
                run_id=run["run_id"],
                state="idle",
                text="OK",
                usage=dict(input_tokens=True, output_tokens=0, estimated_cost_usd=12),
            )
        )
        usage = agent_update(ui, "idle")["usage"]
        assert usage.keys() == {"message_id", "at", "output_tokens"}
        assert usage["message_id"] != reply["id"] and usage["output_tokens"] == 0


def test_only_the_selected_run_can_replace_usage(tmp_path: Path) -> None:
    async def check() -> None:
        async with peers(tmp_path / "db") as (hub, ui, other, connector):
            ids = await setup(hub, ui)
            send = request("room_send", **ids, text="Check")
            await hub.ui_message(ui, send)
            run = connector.last("room_run")
            final = dict(**run, state="idle", usage=CODEX)
            await hub.rooms.event(connector, final)
            saved = other.room["agents"][0]["usage"]
            assert saved["input_tokens"] == 80
            await hub.ui_message(ui, send)
            assert len(connector.frames) == 1
            green_settings = dict(AGENT, room_id=ids["room_id"], name="Green")
            await hub.ui_message(ui, request("room_agent_add", **green_settings))
            green = dict(ids, agent_id=ui.room["agents"][1]["id"])
            await hub.ui_message(ui, request("room_send", **green, text="Other agent"))
            second = connector.last("room_run")
            assert "usage" not in str(second)
            await hub.rooms.event(connector, dict(final, agent_id=green["agent_id"]))
            assert "usage" not in ui.room["agents"][1]
            await hub.rooms.event(connector, dict(second, state="idle", usage=CODEX))
            blue, other_agent = ui.room["agents"]
            assert blue["usage"] == saved
            assert other_agent["usage"]["message_id"] != saved["message_id"]
            for state in ("error", "stopped", "idle"):
                await hub.ui_message(ui, request("room_send", **ids, text="Next"))
                run = connector.last("room_run")
                assert "usage" not in str(run)
                spoof = dict(run, state="idle", usage={"input_tokens": 999})
                await hub.rooms.event(Socket(), spoof)
                await hub.rooms.event(connector, dict(final, usage={}))
                await hub.rooms.event(connector, dict(spoof, state="working"))
                assert ui.room["agents"][0]["usage"] == saved
                if state == "stopped":
                    await hub.ui_message(ui, request("room_agent_stop", **ids))
                    await hub.rooms.event(connector, spoof)
                    await hub.ui_message(ui, request("room_agent_start", **ids))
                else:
                    await hub.rooms.event(connector, dict(spoof, state=state, text=" "))
                assert other.room["agents"][0]["usage"] == saved
            await hub.ui_message(ui, request("room_send", **ids, text="Old client"))
            await hub.rooms.event(
                connector, dict(connector.last("room_run"), state="idle")
            )
            assert "usage" not in other.room["agents"][0]
            assert other.room["agents"][1]["usage"] == other_agent["usage"]
            await hub.ui_message(ui, request("room_agent_remove", **green))
            await hub.ui_message(ui, request("room_agent_add", **green_settings))
            await hub.rooms.event(connector, dict(second, state="idle", usage=CODEX))
            replacement = ui.room["agents"][1]
            assert replacement["id"] != green["agent_id"] and "usage" not in replacement

    asyncio.run(check())
