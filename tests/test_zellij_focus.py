"""Standalone focus with real CLI clients, a disposable home and a second viewer."""

import asyncio
from dataclasses import replace
from uuid import uuid4

import pytest
import test_zellij_tabs as tabs
from test_new_terminal import Recorder
from test_zellij_management import Sandbox
from test_zellij_management import sandbox as sandbox
from test_zellij_tabs import desktop as desktop

from cli import zellij_focus
from cli.tether_term import Connector, Zellij
from server import protocol as P


@pytest.fixture(autouse=True)
def last_tab(monkeypatch: pytest.MonkeyPatch) -> None:
    # The two Designer tabs have different processes and the same title.
    layout = tabs.LAYOUT.replace('tab name="Other" focus=true', 'tab name="Designer"')
    monkeypatch.setattr(
        tabs,
        "LAYOUT",
        layout.rsplit("}", 1)[0]
        + """
    tab name="Last" focus=true {
        pane command="/bin/sh" {
            args "-c" "echo LAST_SCREEN && exec /bin/cat"
        }
    }
}
""",
    )


def opening(viewer: str) -> dict:
    return dict(
        stream=uuid4().hex, session="unrelated", viewer=viewer, cols=100, rows=27
    )


async def send(conn: Connector, p: dict, data: str) -> None:
    await conn.handle(P.frame(P.TERM_INPUT, dict(stream=p["stream"], data=data)))


async def detach(conn: Connector, p: dict) -> None:
    att = conn.streams[p["stream"]]
    frames = len(conn.ws.frames)
    await conn.handle(P.frame(P.TERM_DETACH, dict(stream=p["stream"])))
    assert p["stream"] not in conn.streams
    assert len(conn.ws.frames) == frames
    assert att.proc.returncode == 0
    assert att.forward is None or att.forward.done()


async def select(conn: Connector, viewer: str, col: int) -> None:
    p = opening(viewer)
    conn.ws.frames.clear()
    await conn.handle(P.frame(P.TERM_ATTACH, p))
    await tabs.wait_for(conn, b"LAST_SCREEN")
    await tabs.wait_for(conn, b"Designer")
    await conn.handle(P.frame(P.TERM_TYPING, dict(stream=p["stream"], on=True)))
    # Real xterm SGR click in the fixture's 100-column tab bar. Immediately
    # hide without waiting for an output frame, as on a fast app switch.
    for event in ("M", "m"):
        await send(conn, p, f"\x1b[<0;{col};1{event}")
    await detach(conn, p)


@pytest.mark.parametrize("mirror", [False])
def test_detach_and_return_to_the_viewers_actual_tab(
    desktop: Sandbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def exercise() -> None:
        conn = Connector("", "studio", Zellij(desktop.binary))
        conn.ws = Recorder()
        first, second = uuid4().hex, uuid4().hex
        await conn.publish_sessions()
        original = tabs.clients(desktop)
        assert len(original) == 1
        # A fresh 0.46 session can answer list-sessions before its first
        # metadata write. Do not wait for another periodic session report.
        conn.backend.tab_dirs.clear()
        try:
            await select(conn, first, 37)  # second Designer
            assert tabs.clients(desktop) == original
            await select(conn, second, 21)  # first Designer
            assert tabs.clients(desktop) == original
            p = opening(first)
            conn.ws.frames.clear()
            verify = zellij_focus._own_client

            async def while_opening(*args: object) -> int:
                # Even if the browser already requested typing, nothing can
                # reach the inherited pane before the new focus is confirmed.
                await conn.handle(
                    P.frame(P.TERM_TYPING, dict(stream=p["stream"], on=True))
                )
                await send(conn, p, "TOO_EARLY")
                assert p["stream"] not in conn.streams
                return await verify(*args)

            with monkeypatch.context() as patch:
                patch.setattr(zellij_focus, "_own_client", while_opening)
                await conn.handle(P.frame(P.TERM_ATTACH, p))
            await tabs.wait_for(conn, b"ACTUAL_DESIGNER")
            assert b"LAST_SCREEN" not in tabs.output(conn.ws)
            assert original.items() <= tabs.clients(desktop).items()
            assert not conn.streams[p["stream"]].typing
            await send(conn, p, "VIEW_ONLY")
            await conn.handle(P.frame(P.TERM_TYPING, dict(stream=p["stream"], on=True)))
            await send(conn, p, "ALLOWED")
            await tabs.wait_for(conn, b"ALLOWED")
            assert b"TOO_EARLY" not in tabs.output(conn.ws)
            assert b"VIEW_ONLY" not in tabs.output(conn.ws)
            # The returning PTY still honors the user's native tab bindings.
            await send(conn, p, "\x14")
            await asyncio.sleep(0.12)  # let the CLI enter tab mode before the digit
            await send(conn, p, "1")
            await tabs.wait_for(conn, b"WRONG_PROCESS")
            await detach(conn, p)
            assert tabs.clients(desktop) == original
            for viewer in (first, second):
                p = opening(viewer)
                conn.ws.frames.clear()
                await conn.handle(P.frame(P.TERM_ATTACH, p))
                await tabs.wait_for(conn, b"WRONG_PROCESS")
                assert b"LAST_SCREEN" not in tabs.output(conn.ws)
                assert b"ACTUAL_DESIGNER" not in tabs.output(conn.ws)
                await detach(conn, p)
                assert tabs.clients(desktop) == original

            # Lose the proven client between native attach and the final
            # check. Even a real, drawing child must be closed privately.
            async def mismatched_client(*args: object) -> int:
                return await verify(*args) + 1

            monkeypatch.setattr(zellij_focus, "_own_client", mismatched_client)
            p = opening(first)
            conn.ws.frames.clear()
            await conn.handle(P.frame(P.TERM_ATTACH, p))
            [closed] = conn.ws.frames
            assert closed["type"] == P.TERM_CLOSED
            assert not conn.streams and tabs.clients(desktop) == original
        finally:
            for sid in list(conn.streams):
                await conn._detach(sid)

    asyncio.run(exercise())


@pytest.mark.parametrize("binary", tabs.BINARIES)
def test_solo_repeated_title_and_closed_tab_during_exit(
    sandbox: Sandbox, binary: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    if binary:
        sandbox.binary = binary
    version = sandbox.run("--version").stdout.strip()
    if version not in ("zellij 0.43.1", "zellij 0.46.1", "zellij 0.46.2"):
        pytest.skip("Requires Zellij 0.43.1, 0.46.1 or 0.46.2")
    layout = sandbox.root / "solo.kdl"
    retire = sandbox.root / "retire"
    layout.write_text(
        tabs.LAYOUT.replace(
            'pane command="/bin/sh" {\n'
            '            args "-c" "echo ACTUAL_DESIGNER && exec /bin/cat"',
            'pane command="/bin/sh" close_on_exit=true {\n'
            '            args "-c" "echo ACTUAL_DESIGNER && '
            f'while [ ! -f {retire} ]; do sleep 0.05; done"',
        )
    )
    with (sandbox.root / "cfg/config.kdl").open("a") as config:
        config.write(f'default_layout "{layout}"\n')
        if version in ("zellij 0.46.1", "zellij 0.46.2"):
            config.write("show_setup_screen false\n")
    sandbox.run("attach", "--create-background", "unrelated").check_returncode()
    sandbox.wait_for("unrelated", present=True)

    async def exercise() -> None:
        conn = Connector("", "studio", Zellij(sandbox.binary))
        conn.ws = Recorder()
        viewer = uuid4().hex
        await conn.publish_sessions()
        assert not tabs.clients(sandbox)
        p = opening(viewer)
        await conn.handle(P.frame(P.TERM_ATTACH, p))
        await tabs.wait_for(conn, b"Designer")
        await conn.handle(P.frame(P.TERM_TYPING, dict(stream=p["stream"], on=True)))
        for event in ("M", "m"):
            await send(conn, p, f"\x1b[<0;37;1{event}")
        await detach(conn, p)
        assert not tabs.clients(sandbox)
        p = opening(viewer)
        conn.ws.frames.clear()
        await conn.handle(P.frame(P.TERM_ATTACH, p))
        await tabs.wait_for(conn, b"ACTUAL_DESIGNER")
        att = conn.streams[p["stream"]]
        stop = att.stop

        async def close_during_exit() -> None:
            # Finish the selected process after the client leaves but before
            # stop returns to capture. The other Designer is still live.
            await stop()
            retire.touch()
            async with asyncio.timeout(4):
                while True:
                    names = await asyncio.to_thread(
                        sandbox.run, "-s", "unrelated", "action", "query-tab-names"
                    )
                    if sorted(names.stdout.splitlines()) == ["Designer", "Last"]:
                        break
                    await asyncio.sleep(0.05)

        monkeypatch.setattr(att, "stop", close_during_exit)
        await detach(conn, p)
        assert conn.focus[viewer, "unrelated"].pane == 1
        p = opening(viewer)
        conn.ws.frames.clear()
        await conn.handle(P.frame(P.TERM_ATTACH, p))
        await conn.handle(P.frame(P.TERM_TYPING, dict(stream=p["stream"], on=True)))
        await send(conn, p, "BLOCKED")
        [closed] = conn.ws.frames
        assert closed["type"] == P.TERM_CLOSED
        assert not conn.streams and not tabs.clients(sandbox)

    asyncio.run(exercise())


@pytest.mark.parametrize("mirror", [True])
def test_unknown_independence_or_changed_target_never_redirects(
    desktop: Sandbox,
) -> None:
    async def exercise() -> None:
        conn = Connector("", "studio", Zellij(desktop.binary))
        conn.ws = Recorder()
        viewer = uuid4().hex
        await conn.publish_sessions()
        original = tabs.clients(desktop)
        p = opening(viewer)
        await conn.handle(P.frame(P.TERM_ATTACH, p))
        await tabs.wait_for(conn, b"LAST_SCREEN")
        await detach(conn, p)
        key = (viewer, "unrelated")
        saved = conn.focus[key]
        assert not saved.independent
        for invalid in (
            None,  # unconfirmed capture
            replace(saved, identity="replaced"),
            replace(saved, tab=("Renamed", saved.tab[1])),
            replace(saved, pane=2**30),
            # Another tab exists but the session has not proved independent focus.
            replace(
                saved, pane=1, tab=("Designer", 1 if saved.tab[1] is not None else None)
            ),
        ):
            conn.focus[key] = invalid
            p = opening(viewer)
            conn.ws.frames.clear()
            await conn.handle(P.frame(P.TERM_ATTACH, p))
            await conn.handle(P.frame(P.TERM_TYPING, dict(stream=p["stream"], on=True)))
            await send(conn, p, "BLOCKED")
            assert key not in conn.focus and not conn.streams
            [closed] = conn.ws.frames
            assert closed["type"] == P.TERM_CLOSED
            assert tabs.clients(desktop) == original

    asyncio.run(exercise())
