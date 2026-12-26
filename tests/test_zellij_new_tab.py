"""Native creation and exact reattachment in disposable Zellij sessions."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import test_zellij_tabs as tabs
from test_new_tab import AFTER, NEW, SESSION, ask
from test_new_terminal import Recorder
from test_zellij_management import Sandbox
from test_zellij_management import sandbox as sandbox
from test_zellij_tabs import contract as contract
from test_zellij_tabs import desktop as desktop

from cli import tether_term, zellij_new_tab
from cli import zellij_contract as modern
from cli import zellij_ipc as legacy
from cli.tether_term import Attachment, Connector, Zellij
from cli.zellij_new_tab import Source, Unconfirmed
from cli.zellij_tabs import Directory, TabAttachment
from server import protocol as P


@pytest.fixture
def mirror(sandbox: Sandbox) -> bool:
    # Distinguish the configured default shell from either existing program
    # without typing into any of the terminals.
    shell = sandbox.root / "shell"
    shell.write_text("#!/bin/sh\necho NEW_DEFAULT_SHELL\nexec /bin/sh\n")
    shell.chmod(0o700)
    config = sandbox.root / "cfg/config.kdl"
    config.write_text(config.read_text().replace('"/bin/sh"', f'"{shell}"'))
    return False


def test_real_new_tab_keeps_desktop_focus_and_opens_only_its_shell(
    desktop: Sandbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def exercise() -> None:
        c = Connector("", "box", Zellij(desktop.binary), allow_tabs=True)
        c.ws = Recorder()
        c.room_tabs = c.create_tabs = True
        async with asyncio.timeout(10):
            while True:
                await c.publish_sessions()
                if c.sessions and len(P.listed_tabs(c.sessions[0])) == 2:
                    break
                await asyncio.sleep(0.1)
        original = tabs.clients(desktop)
        assert len(original) == 1
        session = "unrelated"

        def forbidden(*args: object, **kwargs: object) -> None:
            pytest.fail("Tab creation attempted keystrokes or a child process")

        for kind in (Attachment, legacy.Client, modern.PaneClient):
            monkeypatch.setattr(kind, "write", forbidden)

        sid = uuid4().hex
        try:
            await c.handle(
                P.frame(
                    P.TERM_ATTACH,
                    dict(
                        session=session,
                        stream=sid,
                        viewer=uuid4().hex,
                        rows=27,
                        cols=100,
                    ),
                )
            )
            await tabs.wait_for(c, b"WRONG_PROCESS")
            # First from a whole session, then from the verified shell tab.
            for count in (3, 4):
                before = tabs.clients(desktop)
                assert original.items() <= before.items()
                c.ws.frames.clear()
                request = dict(
                    request=uuid4().hex, machine="box", session=session, stream=sid
                )
                frame = P.frame(P.TERM_CREATE_TAB, request)
                with monkeypatch.context() as m:
                    m.setattr(asyncio, "create_subprocess_exec", forbidden)
                    await c.handle(frame)
                    await c.handle(frame)
                    assert c.creating, c.ws.frames
                    await c.creating
                    await c.handle(frame)
                changes = [f for f in c.ws.frames if f["type"] != P.TERM_OUTPUT]
                assert [f["type"] for f in changes] == [
                    P.TERM_SESSIONS,
                    P.TERM_TAB_CREATED,
                ], changes
                listing, done = [f["payload"] for f in changes]
                assert listing["tab_request"] == request["request"]
                [row] = listing["sessions"]
                assert len(row["tabs"]) == count
                assert done == dict(request, tab=done["tab"])
                assert done["tab"] in P.session_tabs(row)
                assert tabs.clients(desktop) == before
                assert c.streams[sid].live() and not c.streams[sid].typing
                await c._detach(sid)
                assert tabs.clients(desktop) == original
                c.ws.frames.clear()
                sid = uuid4().hex
                target = dict(session=session, stream=sid, tab=done["tab"])
                await c.handle(
                    P.frame(P.TERM_ATTACH_TAB, dict(target, standalone=True))
                )
                await tabs.wait_for(c, b"NEW_DEFAULT_SHELL")
                assert c.ws.frames[0] == dict(type=P.TERM_TAB_READY, payload=target)
                assert not c.streams[sid].typing
                assert b"WRONG_PROCESS" not in tabs.output(c.ws)
                assert b"ACTUAL_DESIGNER" not in tabs.output(c.ws)
                assert original.items() <= tabs.clients(desktop).items()
        finally:
            for stream in list(c.streams):
                await c._detach(stream)
        assert tabs.clients(desktop) == original

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("flags", "stdio", "ack", "sessions", "tabs_allowed"),
    [
        ([], False, True, False, False),
        (["--allow-new-tabs"], False, True, False, True),
        (["--allow-new-terminals"], False, True, True, True),
        (["--allow-new-tabs"], True, True, False, False),
        (["--allow-new-terminals"], True, True, True, True),
        (["--allow-new-terminals"], False, None, True, False),
        (["--allow-new-terminals"], False, 1, True, False),
    ],
)
def test_local_flags_and_remote_handshake(
    monkeypatch, flags, stdio, ack, sessions, tabs_allowed
):
    async def run(c, _):
        class Transport(Recorder):
            async def recv(self):
                return json.dumps(
                    P.frame(
                        P.TERM_REGISTERED,
                        dict(ok=True, room_tabs=True, create_tabs=ack),
                    )
                )

            async def __aiter__(self):
                assert c.create_tabs is tabs_allowed
                yield json.dumps(P.frame(P.TERM_LIST, {}))

        c.poll_sessions = AsyncMock()
        transport = Transport()
        await c.serve(transport, stdio=stdio)
        [registration] = transport.frames
        hello = registration["payload"]
        assert hello["create"] is sessions and not hello["manage"]
        assert hello["create_tabs"] is (sessions or (bool(flags) and not stdio))
        assert not c.create_tabs

    monkeypatch.setattr(Connector, "run", run)
    monkeypatch.setattr("sys.argv", ["tether-term", "--zellij", "/bin/sh", *flags])
    tether_term.main()


def test_connector_refuses_non_standalone_unavailable_or_unsafe_requests(tmp_path):
    async def exercise():
        c = Connector("", "box", Zellij("unused"), allow_tabs=True)
        c.ws = Recorder()
        c.room_tabs = c.create_tabs = True
        c.sessions, c.known = [SESSION], {"games"}
        sid = uuid4().hex
        att = TabAttachment(
            Directory(tmp_path, tmp_path),
            "games",
            SESSION["room_tabs"][0],
            30,
            100,
            None,
        )
        c.streams[sid] = att
        att.ready = True

        async def deny(code="stale", **changes):
            frame = P.frame(P.TERM_CREATE_TAB, ask(sid, **changes))
            await c.handle(frame)
            await c.handle(frame)
            [response] = c.ws.frames
            c.ws.frames.clear()
            assert response == dict(
                type=P.TERM_TAB_CREATE_FAILED,
                payload=dict(request=frame["payload"]["request"], code=code),
            )
            assert c.creating is None

        await deny()  # scoped Room attachment
        att.standalone = True
        await deny("unavailable")  # no original socket binding
        att.tab_source = SimpleNamespace(create=AsyncMock())
        for flag in ("allow_tabs", "create_tabs", "room_tabs"):
            setattr(c, flag, False)
            await deny("refused")
            setattr(c, flag, True)
        for change in (
            dict(name="chosen"),
            dict(command="id"),
            dict(data="input"),
            dict(cwd="/"),
            dict(position=1),
            dict(session="room-" + "1" * 16),
            dict(machine="wrong"),
            dict(stream=uuid4().hex),
            dict(tab=NEW),
            dict(session="Games"),
        ):
            await deny(**change)
        att.ready = False
        await deny()
        att.ready, att.progress = True, True
        await deny()
        att.progress = False
        c.changing.add("games")
        await deny()
        c.changing.clear()
        c.sessions = [SESSION, dict(SESSION, name="GAMES")]
        await deny()
        c.sessions = [dict(SESSION, exited=True)]
        await deny()
        att.tab_source.create.assert_not_awaited()

    asyncio.run(exercise())


def test_lost_confirmation_and_slow_previous_poll_never_repeat_a_create(monkeypatch):
    async def exercise():
        c = Connector("", "box", Zellij("unused"), allow_create=True)
        c.ws = Recorder()
        c.room_tabs = c.create_tabs = True
        c.sessions, c.known = [SESSION], {"games"}
        sid = uuid4().hex
        started, finish = asyncio.Event(), asyncio.Event()

        async def old_poll():
            started.set()
            await finish.wait()
            return [dict(SESSION)], None

        c.backend.sessions = old_poll
        poll = asyncio.create_task(c.publish_sessions())
        await started.wait()
        create = AsyncMock(return_value=(AFTER, NEW))
        c.streams[sid] = SimpleNamespace(
            viewer=uuid4().hex,
            live=lambda: True,
            session="games",
            instance=None,
            progress=False,
            tab_source=SimpleNamespace(create=create),
        )
        frame = P.frame(P.TERM_CREATE_TAB, ask(sid))
        await c.handle(frame)
        await c.handle(frame)
        await c.handle(P.frame(P.TERM_CREATE, dict(request=uuid4().hex)))
        assert c.ws.frames[-1]["payload"]["code"] == "busy"
        await c.creating
        await c.handle(frame)
        finish.set()
        await poll
        assert c.sessions == [AFTER]
        assert c.ws.frames[-1]["type"] == P.TERM_TAB_CREATED
        create.assert_awaited_once()

        async def stalled(*_):
            await asyncio.Event().wait()

        monkeypatch.setattr(zellij_new_tab, "VERIFY_SECONDS", 0.03)
        for error, code in (
            (Unconfirmed, "unconfirmed"),
            (ValueError, "unavailable"),
            (stalled, "unconfirmed"),
        ):
            create.reset_mock()
            create.side_effect = error
            frame = P.frame(P.TERM_CREATE_TAB, ask(sid))
            await c.handle(frame)
            await c.creating
            await c.handle(frame)
            create.assert_awaited_once()
            assert c.ws.frames[-1]["type"] == P.TERM_TAB_CREATE_FAILED
            assert c.ws.frames[-1]["payload"]["code"] == code

    asyncio.run(exercise())


def test_socket_replacement_cannot_redirect_a_request(contract: Directory, monkeypatch):
    with tabs.listener(contract, tabs.GENERATED) as file:
        directory = contract.bind(tabs.LIVE)["games"]
        origin = Source.capture(directory, "games")
        assert origin
        row = dict(tabs.LIVE[0], **directory.report("games", ["Designer"]))
        # Replace the public listener and reproduce the same display metadata.
        (directory.sockets / tabs.GENERATED).unlink()
        file.unlink()
        file.parent.rmdir()
        with tabs.listener(contract, tabs.GENERATED):
            monkeypatch.setattr(Directory, "client", lambda *_: pytest.fail("rebound"))
            with pytest.raises(ValueError, match="Stale socket"):
                asyncio.run(origin.create([row], lambda: True))


@pytest.mark.parametrize(
    "case",
    [
        "stale",
        "gone",
        "duplicate",
        "existing pane",
        "existing id",
        "wrong receipt",
        "bad metadata",
        "lost acknowledgement",
        "changed socket",
        "verified",
    ],
)
def test_native_confirmation_uses_new_pane_and_exact_name_and_id(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    directory = Directory(tmp_path, tmp_path, "games")
    source = Source(directory, "games", "original")
    old = tabs.METADATA
    snapshot = ["original", old]
    monkeypatch.setattr(Directory, "bind", lambda *_: {"games": directory})
    monkeypatch.setattr(Directory, "metadata_for", lambda *_: tuple(snapshot))
    row = dict(tabs.LIVE[0], **directory.report("games", ["Designer"]))
    if case == "stale":
        row["session_tabs"][0]["id"] = uuid4().hex

    class Native(modern.PaneClient):
        count = 0
        name = ""

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def names(self):
            if not self.name:
                return ["Designer"]
            if case == "duplicate":
                return [self.name, self.name]
            if case == "bad metadata":
                snapshot[1] = ""
                return [self.name]
            # The old tab has closed. A recycled pane or tab ID is still unsafe.
            snapshot[1] = (
                old.replace("Designer", self.name)
                .replace("id 3", "id 4")
                .replace("tab_id 7", "tab_id 8")
            )
            if case == "changed socket":
                snapshot[0] = "replacement"
            if case == "existing pane":
                snapshot[1] = snapshot[1].replace("id 4", "id 3")
            if case == "existing id":
                snapshot[1] = snapshot[1].replace("tab_id 8", "tab_id 7")
            return [self.name]

        async def new_tab(self, name):
            self.name = name
            self.count += 1
            if case == "lost acknowledgement":
                raise OSError
            return (8, 44 if case == "wrong receipt" else 4)

    client = Native(tmp_path / "games")
    client.verify = AsyncMock()
    monkeypatch.setattr(Directory, "client", lambda *_: client)

    def live():
        return case != "gone" and snapshot[1] != ""

    async def exercise():
        async with asyncio.timeout(2):
            if case in ("stale", "gone"):
                with pytest.raises(ValueError):
                    await source.create([row], live)
                assert client.count == 0
                return
            if case == "verified":
                report, tab = await source.create([row], live)
                assert tab["name"] == client.name and tab in report["session_tabs"]
                client.verify.assert_awaited_once_with(
                    client.name, 8, 4, standalone=True
                )
            else:
                with pytest.raises(Unconfirmed):
                    await source.create([row], live)
                client.verify.assert_not_awaited()
            assert client.count == 1

    asyncio.run(exercise())
