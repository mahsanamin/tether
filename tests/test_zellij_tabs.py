"""Exercise both native protocols in fresh homes. Never attach to a host session."""

import asyncio
import base64
import json
import os
import select
import threading
from collections.abc import Iterator
from uuid import uuid4

import pytest
from test_new_terminal import Recorder
from test_zellij_management import Sandbox
from test_zellij_management import sandbox as sandbox

from cli import tether_term as term
from server import protocol as P

# An additional version can be tested without replacing the installed binary.
BINARIES = [None]
if binary := os.environ.get("TETHER_TEST_ZELLIJ"):
    BINARIES.append(binary)

LAYOUT = """layout {
    default_tab_template {
        pane size=1 borderless=true {
            plugin location="zellij:tab-bar"
        }
        children
        pane size=1 borderless=true {
            plugin location="zellij:status-bar"
        }
    }
    tab name="Other" focus=true {
        pane command="/bin/sh" {
            args "-c" "echo WRONG_PROCESS && exec /bin/cat"
        }
    }
    tab name="Designer" {
        pane command="/bin/sh" {
            args "-c" "echo ACTUAL_DESIGNER && exec /bin/cat"
        }
    }
}
"""


@pytest.fixture(params=BINARIES)
def desktop(
    sandbox: Sandbox, request: pytest.FixtureRequest, mirror: bool
) -> Iterator[Sandbox]:
    box = sandbox
    if request.param:
        box.binary = request.param
    version = box.run("--version").stdout.strip()
    if version not in ("zellij 0.43.1", "zellij 0.46.2"):
        pytest.skip("Requires Zellij 0.43.1 or 0.46.2")
    layout = box.root / "room.kdl"
    layout.write_text(LAYOUT)
    config = box.root / "cfg/config.kdl"
    with config.open("a") as file:
        if version == "zellij 0.46.2":
            file.write("show_setup_screen false\n")
        if mirror:
            file.write("mirror_session true\n")
    other = term.Attachment(
        [box.binary, "-s", "unrelated", "-n", str(layout)], 27, 100, term.session_env()
    )
    # Act like a real desktop viewer. Backpressure on an unread PTY can
    # stall the native client during an attach or a layout change.
    done = threading.Event()

    def drain() -> None:
        while not done.is_set():
            readable, _, _ = select.select([other.master], [], [], 0.1)
            try:
                if readable and not os.read(other.master, 65536):
                    return
            except OSError:  # Linux signals PTY EOF with EIO.
                return

    viewer = threading.Thread(target=drain)
    viewer.start()
    try:
        box.wait_for("unrelated", present=True)
        assert other.live()
        yield box
    finally:
        done.set()
        viewer.join()
        other.close()


def clients(box: Sandbox) -> dict[str, str]:
    result = box.run("-s", "unrelated", "action", "list-clients")
    result.check_returncode()
    return dict(line.split()[:2] for line in result.stdout.splitlines()[1:])


def output(peer: Recorder) -> bytes:
    return b"".join(
        base64.b64decode(f["payload"]["data"])
        for f in peer.frames
        if f["type"] == P.TERM_OUTPUT
    )


async def discover(box: Sandbox) -> tuple[term.Connector, dict]:
    conn = term.Connector("unused", "box", term.Zellij(box.binary))
    conn.ws = Recorder()
    conn.room_tabs = True
    for _ in range(30):
        await conn.publish_sessions()
        if conn.sessions and conn.sessions[0].get("room_tabs"):
            break
        await asyncio.sleep(0.1)
    [session] = conn.sessions
    assert sorted(session["tabs"]) == ["Designer", "Other"]
    tabs = P.listed_tabs(session)
    assert sorted(t["name"] for t in tabs) == ["Designer", "Other"], session
    return conn, next(t for t in tabs if t["name"] == "Designer")


async def wait_for(conn: term.Connector, marker: bytes) -> None:
    # Allow the entire eight-second verification budget and the final close
    # frame so failures report the connector's reason.
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 10
    while loop.time() < deadline:
        if marker in output(conn.ws):
            return
        if conn.ws.frames and conn.ws.frames[-1]["type"] == P.TERM_CLOSED:
            break
        await asyncio.sleep(0.04)
    pytest.fail(str([(x["type"], x["payload"].get("reason")) for x in conn.ws.frames]))


@pytest.mark.parametrize("mirror", [False, True])
def test_actual_tab_input_and_independent_focus(
    desktop: Sandbox, monkeypatch: pytest.MonkeyPatch, mirror: bool
) -> None:
    async def exercise() -> None:
        conn, tab = await discover(desktop)
        conn.ws.frames.clear()
        before = clients(desktop)
        assert len(before) == 1
        sid = uuid4().hex
        try:
            await conn.handle(
                P.frame(
                    P.TERM_ATTACH_TAB, dict(stream=sid, session="unrelated", tab=tab)
                )
            )
            if mirror and not conn.backend.tab_dirs["unrelated"].socket_id:
                await asyncio.wait_for(conn.senders[sid], timeout=10)
                [refusal] = conn.ws.frames
                assert refusal["type"] == P.TERM_CLOSED
                assert "independent focus" in refusal["payload"]["reason"]
                assert clients(desktop) == before
                return
            await wait_for(conn, b"ACTUAL_DESIGNER")
            assert conn.ws.frames[0] == dict(
                type=P.TERM_TAB_READY,
                payload=dict(stream=sid, session="unrelated", tab=tab),
            )
            assert before.items() <= clients(desktop).items()
            assert b"WRONG_PROCESS" not in output(conn.ws)
            assert b"Other" not in output(conn.ws)
            assert b"Designer" not in output(conn.ws)
            att = conn.streams[sid]
            for rows in (0, -1, "40", True, 2**64):
                await conn.handle(P.frame(P.TERM_RESIZE, dict(stream=sid, rows=rows)))
            assert (att.rows, att.cols) == (30, 100)
            await conn.handle(P.frame(P.TERM_INPUT, dict(stream=sid, data="FORBIDDEN")))
            with monkeypatch.context() as m:
                # The literal text must never be a command-line argument.
                def forbidden(*args, **kwargs):
                    pytest.fail("A focused keystroke launched a subprocess")

                m.setattr(term.subprocess, "Popen", forbidden)
                await conn.handle(P.frame(P.TERM_TYPING, dict(stream=sid, on=True)))
                await conn.handle(
                    P.frame(P.TERM_INPUT, dict(stream=sid, data="EXPLICIT"))
                )
                await wait_for(conn, b"EXPLICIT")
            assert b"FORBIDDEN" not in output(conn.ws)
            assert before.items() <= clients(desktop).items()
        finally:
            await conn._detach(sid)
        assert clients(desktop) == before
        fresh, rediscovered = await discover(desktop)
        assert tab == rediscovered
        # Also open the desktop's own tab with a fresh connector. The first
        # pane can have ID zero, including in a protobuf oneof on 0.46.2.
        first = next(
            t for t in P.listed_tabs(fresh.sessions[0]) if t["name"] == "Other"
        )
        sid = uuid4().hex
        fresh.ws.frames.clear()
        try:
            await fresh.handle(
                P.frame(
                    P.TERM_ATTACH_TAB, dict(stream=sid, session="unrelated", tab=first)
                )
            )
            await wait_for(fresh, b"WRONG_PROCESS")
            assert fresh.ws.frames[0]["payload"]["tab"] == first
            assert not fresh.streams[sid].typing
            assert b"ACTUAL_DESIGNER" not in output(fresh.ws)
            assert b"Designer" not in output(fresh.ws)
            assert before.items() <= clients(desktop).items()
        finally:
            await fresh._detach(sid)

    asyncio.run(exercise())


def test_tab_discovery_requires_complete_unambiguous_metadata():
    from cli.zellij_tabs import Directory, _targets

    assert Directory.detect("zellij 0.46.1", "[CACHE DIR]: /tmp") is None
    text = """name "games"
tabs {
    tab {
        name "Designer"
        position 0
        is_sync_panes_active false
        are_floating_panes_visible false
        selectable_tiled_panes_count 1
        selectable_floating_panes_count 0
        display_area_rows 30
    }
}
panes {
    pane {
        id 3
        tab_position 0
        is_selectable true
        is_plugin false
        is_suppressed false
        is_floating false
        exited false
        is_held false
        pane_y 1
        pane_rows 28
    }
}
"""
    names = ["Designer"]
    [target] = _targets(text, "original", names)
    assert target.pane == 3
    assert _targets(text, "original", names) == [target]
    assert _targets(text, "replacement", names)[0].tab != target.tab
    assert (
        _targets(text.replace("id 3", "id 7"), "original", names)[0].tab != target.tab
    )
    assert not _targets(text, "original", ["Renamed"])
    assert not _targets(text, "original", names * 2)
    for key in (
        "is_sync_panes_active",
        "are_floating_panes_visible",
        "is_plugin",
        "is_suppressed",
        "is_floating",
        "exited",
        "is_held",
    ):
        assert not _targets(
            text.replace(f"{key} false", f"{key} true"), "original", names
        )


def test_oversize_tab_report_keeps_whole_lists_and_all_session_names():
    async def exercise():
        conn = term.Connector("unused", "box", term.Zellij("unused"))
        conn.ws = Recorder()
        conn.room_tabs = True
        tabs = [dict(id=uuid4().hex, name="文" * 76 + str(i)) for i in range(50)]
        names = [t["name"] for t in tabs]
        sessions = [
            dict(name=f"s{i}", exited=False, tabs=names, room_tabs=tabs)
            for i in range(30)
        ]
        await conn._snapshot(sessions, None)
        [frame] = conn.ws.frames
        assert len(json.dumps(frame)) < 1024 * 1024
        result = frame["payload"]["sessions"]
        assert [s["name"] for s in result] == [f"s{i}" for i in range(30)]
        assert result[0]["room_tabs"] == tabs
        assert result[-1]["tabs"] == []
        for s in result:
            assert (s["tabs"], P.listed_tabs(s)) in [(names, tabs), ([], [])]

    asyncio.run(exercise())


def test_attention_between_write_and_echo(tmp_path) -> None:
    """Ignore session-wide 0.46.2 notices, never a different pane or closure."""
    from cli import zellij_contract as wire

    async def exercise() -> None:
        reader = asyncio.StreamReader()
        client = wire.PaneClient(tmp_path / "unused")
        client.pane = b"\x08\x03"
        attention = wire._message(23, b"\x0a\x06\x08\x01\x12\x02\x08\x01")
        echo = wire._field(1, client.pane) + wire._field(2, b"approved")
        wrong = wire._field(1, b"\x08\x02") + wire._field(2, b"unrelated")
        reader.feed_data(attention + wire._message(14, echo) + wire._message(14, wrong))
        reader.feed_data(wire._message(15, wire._field(1, client.pane)))
        assert await client.receive(reader) is None
        assert (await client.receive(reader)).endswith(b"approved")
        with pytest.raises(ValueError):
            await client.receive(reader)
        with pytest.raises(ValueError):
            await client.receive(reader)

    asyncio.run(exercise())


def test_first_render_can_precede_the_probe_or_selected_client():
    from unittest.mock import AsyncMock

    from cli.zellij_tabs import TabUnavailable, _own_client

    async def exercise():
        before = {1: 0}
        client = AsyncMock()
        for pane in (0, 3):  # probe on the existing pane, then selected tab
            client.clients.side_effect = [before, before, {1: 0, 2: pane}]
            async with asyncio.timeout(8):
                assert await _own_client(client, before, pane) == 2
        for change in (
            {},
            {1: 4},
            {2: 3},
            {1: 4, 2: 3},
            {1: 0, 2: 0},
            {1: 0, 2: 3, 4: 3},
        ):
            client.clients.reset_mock()
            client.clients.side_effect = [change, {1: 0, 2: 3}]
            with pytest.raises(TabUnavailable):
                await _own_client(client, before, 3)
            assert client.clients.await_count == 1
        client.clients.side_effect = None
        client.clients.return_value = before
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.12):
                await _own_client(client, before, 3)

    asyncio.run(exercise())


def test_only_the_verified_probe_may_linger():
    from unittest.mock import AsyncMock

    from cli.zellij_tabs import TabUnavailable, _probe_left

    async def exercise():
        before = {1: 0}
        pending = {1: 0, 3: 0}
        client = AsyncMock()
        client.clients.side_effect = [pending, pending, before]
        await _probe_left(client, before, 3, 0)
        assert client.clients.await_count == 3
        for change in (
            {},
            {1: 1},
            {1: 1, 3: 0},
            {1: 0, 3: 1},
            {1: 0, 4: 0},
            {**pending, 4: 0},
        ):
            client.clients.reset_mock()
            client.clients.side_effect = [change, before]
            with pytest.raises(TabUnavailable):
                await _probe_left(client, before, 3, 0)
            assert client.clients.await_count == 1
        client.clients.side_effect = None
        client.clients.return_value = pending
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.12):
                await _probe_left(client, before, 3, 0)

    asyncio.run(exercise())


def test_slow_first_client_list_uses_the_attachment_deadline(tmp_path):
    from unittest.mock import AsyncMock, Mock

    from cli.zellij_ipc import Client
    from cli.zellij_tabs import _probe_left

    async def exercise():
        client = Client(tmp_path / "unused")
        client.writer = Mock(drain=AsyncMock())
        report = "CLIENT_ID ZELLIJ_PANE_ID RUNNING_COMMAND\n1 terminal_0 cat"
        # Slower than both former sub-deadlines. A valid first answer still
        # has to pass the exact client-map check before the attach can begin.
        asyncio.get_running_loop().call_later(2.1, client._answers.put_nowait, [report])
        async with asyncio.timeout(8):
            await _probe_left(client, {1: 0}, 3, 0)
        client.writer.write.assert_called_once()

    asyncio.run(exercise())
