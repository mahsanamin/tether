"""Real isolated Zellij and a local fixture provider. Never use a host session."""

import asyncio
import shutil
from pathlib import Path
from uuid import uuid4

import pytest
import test_zellij_tabs as tabs
from test_new_terminal import Recorder
from test_room_runner import SESSION as RESUME
from test_room_runner import fixture_cli
from test_zellij_management import Sandbox
from test_zellij_management import sandbox as sandbox
from test_zellij_tabs import desktop as desktop

from cli import room_runner, zellij_agent_tab
from cli.tether_term import Connector, Zellij
from server import protocol as P

HELPER = shutil.which("a_c_zellij_tab")


@pytest.fixture
def mirror() -> bool:
    return False


def setup(box: Sandbox, monkeypatch: pytest.MonkeyPatch) -> Path:
    if not HELPER or box.run("--version").stdout.strip() not in (
        "zellij 0.46.1",
        "zellij 0.46.2",
    ):
        pytest.skip("Requires a_c_zellij_tab and Zellij 0.46.1 or 0.46.2")
    monkeypatch.setenv("PATH", f"{Path(HELPER).parent}:/usr/bin:/bin")
    project = box.root / "project"
    project.mkdir()
    binary = box.root / "fixture"
    monkeypatch.setattr(
        room_runner,
        "_provider",
        lambda name: room_runner.Provider("available", str(binary), native=True),
    )
    fixture_cli(
        binary,
        f"""from pathlib import Path
text = sys.stdin.read()
assert text.endswith("private request") and 'Reviewer' in text
assert 'private request' not in str(sys.argv)
assert '--sandbox' in sys.argv and 'read-only' in sys.argv
counter = Path("runs")
if counter.exists():
    assert sys.argv[-3:] == ['resume', '{RESUME}', '-']
else:
    assert 'resume' not in sys.argv
with counter.open("a") as out:
    out.write("x")
print(json.dumps(dict(type="thread.started", thread_id="{RESUME}")))
item = dict(type="command_execution", command="check-status")
print(json.dumps(dict(type="item.started", item=item)), flush=True)
while not Path('finish').exists():
    time.sleep(.02)
answer = dict(type="agent_message", text="final response")
print(json.dumps(dict(type="item.completed", item=answer)))
print(json.dumps(dict(type="turn.completed")))
""",
    )
    return project


async def connect(box: Sandbox, project: Path) -> Connector:
    c = Connector(
        "ws://fixture", "box", Zellij(box.binary), {"demo": project}, allow_tabs=True
    )
    c.ws = Recorder()
    c.room_tabs = c.create_tabs = True
    c.agent_tabs = await c.displays.supported()
    assert c.agent_tabs
    # A detached session can list its layout with no independently
    # attachable room target. It need only be eligible for a new tab.
    async with asyncio.timeout(30):
        while True:
            await c.publish_sessions()
            if c.sessions and c.sessions[0].get("session_tabs"):
                return c
            await asyncio.sleep(0.05)


def create() -> dict:
    return dict(
        session="unrelated",
        name="Designer",
        project="demo",
        provider="codex",
        request=uuid4().hex,
        agent_id=str(uuid4()),
    )


async def provision(c: Connector, p: dict) -> dict:
    frame = P.frame(P.ROOM_TAB_CREATE, p)
    await c.handle(frame)
    await c.handle(frame)
    assert c.creating, c.ws.frames
    await c.creating
    await c.handle(frame)
    assert c.ws.frames[-1]["type"] == P.TERM_SESSIONS, c.ws.frames
    listing = c.ws.frames[-1]["payload"]
    [row] = listing["sessions"]
    tab_id = listing["agent_displays"][p["request"]]
    [tab] = [t for t in P.listed_tabs(row) if t["id"] == tab_id]
    return dict(request=p["request"], tab=tab, session=p["session"])


async def release(c: Connector, target: dict, original: list[str]) -> None:
    await c.handle(P.frame(P.ROOM_TAB_RELEASE, dict(request=target["request"])))
    async with asyncio.timeout(20):
        while True:
            await c.publish_sessions()
            if c.sessions and c.sessions[0]["tabs"] == original:
                break
            await asyncio.sleep(0.08)
    assert not (c.displays.root / target["request"]).exists()


def test_real_agent_tab_reuses_one_display_across_turns_and_restart(
    desktop: Sandbox,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = setup(desktop, monkeypatch)

    async def exercise() -> None:
        c = await connect(desktop, project)
        original = c.sessions[0]["tabs"]
        viewers = tabs.clients(desktop)
        p = create()
        target = await provision(c, p)
        assert target["tab"]["name"] == "Designer-2"
        assert c.sessions[0]["tabs"] == [*original, "Designer-2"]
        assert tabs.clients(desktop) == viewers
        assert not (project / "runs").exists()
        assert desktop.live() == {"unrelated"}
        for count in (1, 2):
            if count == 2:
                c = await connect(desktop, project)
                assert c.displays.ids == {p["request"]: target["tab"]["id"]}
            sid = uuid4().hex
            await c.handle(
                P.frame(
                    P.TERM_ATTACH_TAB,
                    dict(stream=sid, session=p["session"], tab=target["tab"]),
                )
            )
            try:
                await tabs.wait_for(c, b"Ready for messages.")
                await c.handle(P.frame(P.TERM_TYPING, dict(stream=sid, on=True)))
                assert not c.streams[sid].typing
                payload = dict(
                    agent_id=p["agent_id"],
                    agent_tab=target,
                    run_id=str(uuid4()),
                    project="demo",
                    provider="codex",
                    text="private request",
                    role="Reviewer",
                    permission="read-only",
                    resume_id=RESUME if count == 2 else None,
                )
                await c.handle(P.frame("room_run", payload))
                run = c.runner.active[p["agent_id"]][1]
                if count == 1:
                    await tabs.wait_for(c, b"check-status")
                    assert not run.done()
                    (project / "finish").touch()
                await run
                await tabs.wait_for(c, b"final response")
                events = [
                    f["payload"] for f in c.ws.frames if f["type"] == "room_event"
                ]
                assert [e["state"] for e in events] == ["working", "idle"], events
                assert all(e["session"] is None for e in events)
                assert events[-1]["resume_id"] == RESUME
                assert (project / "runs").read_text() == "x" * count
                screen = tabs.output(c.ws)
                assert (
                    b"private request" not in screen
                    and b"ACTUAL_DESIGNER" not in screen
                )
                assert desktop.live() == {"unrelated"}
                assert tabs.clients(desktop) == viewers
            finally:
                await c.runner.disconnect()
                await c._detach(sid)
        await release(c, target, original)
        assert tabs.clients(desktop) == viewers

    asyncio.run(exercise())


def test_real_detached_session_and_removal(
    sandbox: Sandbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = setup(sandbox, monkeypatch)
    sandbox.run("attach", "--create-background", "unrelated").check_returncode()
    sandbox.wait_for("unrelated", present=True)

    async def exercise() -> None:
        c = await connect(sandbox, project)
        original = c.sessions[0]["tabs"]
        p = create()
        target = await provision(c, p)
        assert target["tab"]["name"] == "Designer"
        assert tabs.clients(sandbox) == {}
        await release(c, target, original)
        assert sandbox.live() == {"unrelated"}

    asyncio.run(exercise())


@pytest.mark.parametrize("replace", [False, True])
def test_helper_cannot_create_a_gone_session_or_target_its_replacement(
    sandbox: Sandbox, monkeypatch: pytest.MonkeyPatch, replace: bool
) -> None:
    project = setup(sandbox, monkeypatch)
    sandbox.run("attach", "--create-background", "unrelated").check_returncode()
    sandbox.wait_for("unrelated", present=True)
    launch = zellij_agent_tab.launch

    async def swap(*args: object) -> None:
        # The original socket and pane list passed the connector's preflight.
        sandbox.run("kill-session", "unrelated").check_returncode()
        sandbox.wait_for("unrelated", present=False)
        if replace:
            sandbox.run("attach", "--create-background", "unrelated").check_returncode()
            sandbox.wait_for("unrelated", present=True)
        await launch(*args)

    monkeypatch.setattr(zellij_agent_tab, "launch", swap)

    async def exercise() -> None:
        c = await connect(sandbox, project)
        p = create()
        await c.handle(P.frame(P.ROOM_TAB_CREATE, p))
        await c.creating
        result = c.ws.frames[-1]
        assert result["type"] == P.ROOM_TAB_FAILED
        assert result["payload"] == dict(request=p["request"], code="unconfirmed")
        assert not (c.displays.root / p["request"]).exists()
        assert sandbox.live() == ({"unrelated"} if replace else set())
        if replace:
            names = sandbox.run("-s", "unrelated", "action", "query-tab-names")
            assert names.stdout.splitlines() == ["Tab #1"]

    asyncio.run(exercise())
