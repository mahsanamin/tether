"""Run the connector and relay together. Only Zellij and the providers are fixtures."""

import asyncio
import json
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from test_mcp import TOKEN, tether
from test_room_runner import SESSION, fixture_cli
from test_room_runner import harness as harness
from test_rooms import request
from websockets.asyncio.client import connect

from cli import tether_term
from server.db import Database


@pytest.mark.parametrize("provider", ["codex", "claude"])
@pytest.mark.parametrize("appearance", [False, True])
def test_question_and_git_prompt_round_trip(
    harness: tuple,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    appearance: bool,
) -> None:
    # Return a flagged final answer, then an ordinary question containing
    # the same marker in prose. The second turn must resume via stdin.
    fixture_cli(
        tmp_path / provider,
        f"""
prompt = sys.stdin.read()
assert "[NEEDS_INPUT]" in prompt
assert "[APPEARANCE]" in prompt
if {SESSION!r} in sys.argv:
    assert prompt.endswith("Blue")
    text = "Done. Is [NEEDS_INPUT] a marker?"
    fields = dict(color="blue")
else:
    assert prompt.endswith("Choose")
    text = "[NEEDS_INPUT] Which color?"
    fields = dict(icon="flask", color="teal")
if {appearance!r}:
    text = "[APPEARANCE] " + json.dumps(fields) + "\\n" + text
if {provider!r} == "codex":
    print(json.dumps(dict(type="thread.started", thread_id={SESSION!r})))
    item = dict(type="agent_message", text=text)
    print(json.dumps(dict(type="item.completed", item=item)))
    print(json.dumps(dict(type="turn.completed")))
else:
    result = dict(type="result", subtype="success", session_id={SESSION!r})
    print(json.dumps(dict(result, result=text)))
""",
    )
    monkeypatch.setattr(tether_term, "TOKEN", TOKEN)

    async def exercise(path: Path) -> None:
        async with (
            tether(Database(tmp_path / "rooms.db"), monkeypatch) as url,
            connect(url, proxy=None) as ui,
            asyncio.timeout(10),
        ):

            async def receive(kind: str) -> dict:
                while True:
                    frame = json.loads(await ui.recv())
                    assert frame["type"] not in ("room_error", "term_error"), frame
                    if frame["type"] == kind:
                        return frame["payload"]

            async def result() -> dict:
                while True:
                    room = (await receive("rooms_state"))["rooms"][0]
                    if room["agents"][0]["state"] != "working":
                        return room

            await ui.send(json.dumps({"type": "hello", "payload": {"token": TOKEN}}))
            assert not (await receive("welcome"))["terminals"]["machines"]
            backend = tether_term.Zellij("zellij")
            backend.sessions = AsyncMock(
                return_value=([dict(name="build", exited=False)], None)
            )
            connector = tether_term.Connector(
                url.removesuffix("ui") + "terminal",
                "desk",
                backend,
                harness[0].projects,
            )
            task = asyncio.create_task(connector.run(path))
            try:
                while True:
                    machine = (await receive("term_machines"))["machines"][0]
                    if machine["reported"] and machine["monitored"]:
                        break
                agent = dict(
                    name="Blue", machine="desk", provider=provider, project="demo"
                )
                await ui.send(
                    json.dumps(request("room_create", title="Demo", agent=agent))
                )
                ack = await receive("room_ack")
                ids = dict(room_id=ack["room_id"], agent_id=ack["agent_id"])
                await ui.send(json.dumps(request("room_send", **ids, text="Choose")))
                await receive("room_ack")
                room = await result()
                ask = room["agents"][0]
                assert ask["state"] == "question" and ask["question"] == "Which color?"
                assert ask["question_id"] == room["messages"][-1]["id"]
                if appearance:
                    assert ask["icon"] == "flask" and ask["color"] == "teal"

                # A different channel asks at the same time. Only the waiting
                # socket may get the answer, even without an attached terminal.
                reader, writer = await asyncio.open_unix_connection(path)
                writer.write(b'{"kind":"commit","session":"build","pane":"7"}\n')
                while True:
                    machine = (await receive("term_machines"))["machines"][0]
                    if machine["prompts"]:
                        break
                (prompt,) = machine["prompts"]
                assert prompt["choices"] == ["Write subject", "Cancel"]
                reply = dict(
                    machine="desk",
                    session="build",
                    pane="7",
                    generation=prompt["generation"],
                    answer="Cancel",
                )
                await ui.send(json.dumps({"type": "term_answer", "payload": reply}))
                assert await reader.readline() == b'"Cancel"\n'
                writer.close()
                await writer.wait_closed()
                while (await receive("term_machines"))["machines"][0]["prompts"]:
                    pass
                answer = request(
                    "room_answer", **ids, question_id=ask["question_id"], text="Blue"
                )
                await ui.send(json.dumps(answer))
                await receive("room_ack")
                room = await result()
                assert room["agents"][0]["state"] == "idle"
                assert room["agents"][0]["question_id"] is None
                if appearance:
                    assert room["agents"][0]["icon"] == "flask"
                    assert room["agents"][0]["color"] == "blue"
                else:
                    assert not {"icon", "color"} & room["agents"][0].keys()
                assert [m["text"] for m in room["messages"]] == [
                    "Choose",
                    "Which color?",
                    "Blue",
                    "Done. Is [NEEDS_INPUT] a marker?",
                ]
                assert not connector.streams
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    with tempfile.TemporaryDirectory(dir="/tmp") as private:
        asyncio.run(exercise(Path(private) / "editor"))
