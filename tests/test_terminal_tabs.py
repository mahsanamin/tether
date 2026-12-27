"""Standalone tab identities, the scoped relay and isolated real Zellij viewers."""

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
import test_zellij_tabs as tabs
from test_new_terminal import Recorder
from test_room_tabs import MEMBER, connector, live
from test_rooms import request
from test_zellij_management import Sandbox
from test_zellij_management import sandbox as sandbox
from test_zellij_tabs import desktop as desktop

from cli import zellij_ipc as ipc
from cli.tether_term import Connector, Zellij
from cli.zellij_tabs import Directory, TabAttachment, Target
from server import protocol as P

FIRST = dict(name="Build", id="a" * 32)
SECOND = dict(name="Build", id="b" * 32)
OTHER = dict(name="Logs", id="c" * 32)
SPLIT = dict(name="Split")
SESSION = dict(
    name="games",
    exited=False,
    tabs=["Build", "Build", "Logs", "Split"],
    room_tabs=[OTHER],
    session_tabs=[FIRST, SECOND, OTHER, SPLIT],
)
OPEN = dict(machine="box", session="games", tab=SECOND, standalone=True)


def test_separate_scopes_and_exact_ready_before_input(tmp_path: Path) -> None:
    async def exercise() -> None:
        async with live(tmp_path / "db") as (hub, ui, other, conn):
            await connector(hub, conn, P.TERM_SESSIONS, sessions=[SESSION])
            [machine] = ui.last(P.TERM_MACHINES)["machines"]
            [row] = machine["sessions"]
            assert row["room_tabs"] == [OTHER]
            assert row["session_tabs"] == [FIRST, SECOND, OTHER, SPLIT]
            assert hub.term.has_tab("box", "games", OTHER)
            assert not hub.term.has_tab("box", "games", SECOND)
            await hub.ui_message(
                ui,
                request(
                    "room_create",
                    title="Bad pin",
                    purpose="live",
                    agent=dict(MEMBER, tab=SECOND),
                ),
            )
            assert ui.last("room_error")["code"] == "tab_unavailable"
            for kind, payload in (
                (P.TERM_OPEN, OPEN),
                (P.TERM_OPEN_TAB, dict(machine="box", session="games", tab=SECOND)),
                (P.TERM_OPEN_TAB, dict(OPEN, standalone=1)),
                (P.TERM_OPEN_TAB, dict(OPEN, tab=SPLIT)),
                (P.TERM_OPEN_TAB, dict(OPEN, tab=dict(SECOND, name="Logs"))),
                (P.TERM_OPEN_TAB, dict(OPEN, tab=dict(SECOND, position=1))),
                (P.TERM_OPEN_TAB, dict(OPEN, session="Games")),
            ):
                await hub.ui_message(ui, P.frame(kind, payload))
                assert ui.frames[-1]["type"] == P.TERM_ERROR
            assert [f["type"] for f in conn.frames] == [P.TERM_REGISTERED]

            # A reply for the other identically named tab cannot grant a stream.
            await hub.ui_message(ui, P.frame(P.TERM_OPEN_TAB, OPEN))
            sid = conn.last(P.TERM_ATTACH_TAB)["stream"]
            await connector(
                hub, conn, P.TERM_TAB_READY, stream=sid, session="games", tab=FIRST
            )
            assert ui.frames[-1]["type"] == P.TERM_ERROR
            assert conn.last(P.TERM_DETACH)["stream"] == sid

            await hub.ui_message(ui, P.frame(P.TERM_OPEN_TAB, OPEN))
            attach = conn.last(P.TERM_ATTACH_TAB)
            sid = attach["stream"]
            assert attach == dict(
                stream=sid,
                session="games",
                tab=SECOND,
                standalone=True,
                rows=30,
                cols=100,
            )
            typing = P.frame(P.TERM_TYPING, dict(stream=sid, on=True))
            send = P.frame(P.TERM_INPUT, dict(stream=sid, data="explicit"))
            before = len(conn.frames)
            await hub.ui_message(ui, typing)
            await hub.ui_message(ui, send)
            assert not hub.term.photos._live(hub.term.streams[sid])
            await connector(
                hub, conn, P.TERM_TAB_READY, stream=sid, session="games", tab=SECOND
            )
            assert ui.last(P.TERM_OPENED) == dict(
                stream=sid, machine="box", session="games", tab=SECOND
            )
            assert hub.term.photos._live(hub.term.streams[sid])
            await hub.ui_message(other, typing)
            await hub.ui_message(ui, send)
            assert len(conn.frames) == before
            await hub.ui_message(ui, typing)
            await hub.ui_message(ui, send)
            assert conn.last(P.TERM_INPUT) == send["payload"]

            # Reordering is harmless. Replacing the ID ends the old stream.
            moved = dict(SESSION, session_tabs=[SECOND, FIRST, OTHER, SPLIT])
            await connector(hub, conn, P.TERM_SESSIONS, sessions=[moved])
            assert sid in hub.term.streams and hub.term.streams[sid].typing
            changed = dict(
                SESSION,
                session_tabs=[FIRST, dict(SECOND, id=uuid4().hex), OTHER, SPLIT],
            )
            await connector(hub, conn, P.TERM_SESSIONS, sessions=[changed])
            assert ui.last(P.TERM_CLOSED)["stream"] == sid
            await hub.ui_message(ui, send)
            assert conn.frames[-1]["type"] == P.TERM_DETACH
            assert not hub.term.streams
            await hub.ui_message(ui, P.frame(P.TERM_OPEN_TAB, OPEN))
            assert ui.frames[-1]["type"] == P.TERM_ERROR

    asyncio.run(exercise())


def test_standalone_reports_must_be_complete_and_supported(tmp_path: Path) -> None:
    async def exercise() -> None:
        async with live(tmp_path / "db") as (hub, ui, _, conn):
            for rows in (
                [FIRST, FIRST, OTHER, SPLIT],
                [FIRST, SECOND, OTHER],
                [FIRST, OTHER, SECOND, SPLIT],
                [FIRST, SECOND, OTHER, dict(SPLIT, id=None)],
                [FIRST, SECOND, OTHER, dict(SPLIT, pane=2)],
                [FIRST, dict(SECOND, id="Z" * 32), OTHER, SPLIT],
                [FIRST, SECOND, OTHER, None],
                "invalid",
            ):
                report = dict(SESSION, session_tabs=rows)
                await connector(hub, conn, P.TERM_SESSIONS, sessions=[report])
                assert (
                    "session_tabs"
                    not in ui.last(P.TERM_MACHINES)["machines"][0]["sessions"][0]
                )
                await hub.ui_message(ui, P.frame(P.TERM_OPEN_TAB, OPEN))
                assert ui.frames[-1]["type"] == P.TERM_ERROR
                assert hub.term.has_tab("box", "games", OTHER)

            for sessions, error in (
                ([SESSION], "partial"),
                ([SESSION, dict(SESSION, name="GAMES")], None),
                ([SESSION, {}], None),
                ([dict(SESSION, exited=True)], None),
                ([dict(SESSION, name="room-" + "a" * 16)], None),
            ):
                await connector(
                    hub, conn, P.TERM_SESSIONS, sessions=sessions, error=error
                )
                assert all(
                    "session_tabs" not in s for s in hub.term.machines["box"].sessions
                )
                await hub.ui_message(ui, P.frame(P.TERM_OPEN_TAB, OPEN))
                assert ui.frames[-1]["type"] == P.TERM_ERROR
            assert [f["type"] for f in conn.frames] == [P.TERM_REGISTERED]
        async with live(tmp_path / "db", room_tabs=False) as (hub, ui, _, conn):
            await connector(hub, conn, P.TERM_SESSIONS, sessions=[SESSION])
            assert "session_tabs" not in hub.term.machines["box"].sessions[0]
            await hub.ui_message(ui, P.frame(P.TERM_OPEN_TAB, OPEN))
            assert ui.frames[-1]["type"] == P.TERM_ERROR

    asyncio.run(exercise())


def test_long_lists_keep_visual_order_and_drop_whole_oversize_sets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tab, pane = tabs.METADATA.split("panes {")
    tab = tab.split("tabs {")[1].rsplit("}", 1)[0]
    pane = pane.rsplit("}", 1)[0]
    count = 91
    names = ["Build" if i % 2 else f"Tab {i + 1}" for i in range(count)]
    metadata = (
        "tabs {"
        + "".join(
            tab.replace("position 0", f"position {i}")
            .replace("tab_id 7", f"tab_id {i}")
            .replace("Designer", names[i])
            for i in reversed(range(count))
        )
        + "}\npanes {"
        + "".join(
            pane.replace("id 3", f"id {i}").replace(
                "tab_position 0", f"tab_position {i}"
            )
            for i in range(count)
        )
        + "}"
    )
    directory = Directory(tmp_path, tmp_path, "games")

    def snapshot(text: str) -> None:
        monkeypatch.setattr(
            Directory, "metadata_for", lambda self, session: ("socket", "\n" + text)
        )

    snapshot(metadata)
    report = directory.report("games", list(reversed(names)))
    assert report["tabs"] == names
    assert "room_tabs" not in report
    [*_, last] = targets = directory.targets("games", names, standalone=True)
    assert last.pane == 90 and last.tab == report["session_tabs"][90]
    assert len({t.tab["id"] for t in targets}) == count
    assert not directory.targets("games", names)
    assert not directory.report("games", names[:-1])
    for malformed in (
        metadata.replace("tab_id 90\n", "tab_id 89\n"),
        metadata.replace("position 90\n", "position 89\n"),
        metadata.replace("        tab_id 90\n", ""),
    ):
        snapshot(malformed)
        assert not directory.report("games", names)
        assert not directory.targets("games", names, standalone=True)
    repeated = metadata.replace("        id 90\n", "        id 89\n")
    snapshot(repeated)
    rows = directory.report("games", names)["session_tabs"]
    assert rows[:-2] == report["session_tabs"][:-2]
    assert rows[-2:] == [dict(name=name) for name in names[-2:]]

    async def exercise() -> None:
        session = dict(name="games", exited=False, **report)
        async with live(tmp_path / "db") as (hub, ui, _, conn):
            await connector(hub, conn, P.TERM_SESSIONS, sessions=[session])
            await hub.ui_message(ui, P.frame(P.TERM_OPEN_TAB, dict(OPEN, tab=last.tab)))
            attach = conn.last(P.TERM_ATTACH_TAB)
            assert attach["tab"] == last.tab and attach["standalone"] is True
            await hub.ui_message(
                ui, P.frame(P.TERM_CLOSE, dict(stream=attach["stream"]))
            )
        c = Connector("", "studio", Zellij("unused"))
        c.ws = Recorder()
        c.room_tabs = True
        many = [dict(session, name=f"session{i}") for i in range(200)]
        await c._snapshot(many, None)
        assert len(json.dumps(c.ws.frames[0])) < 1024 * 1024
        assert len(c.sessions) == len(many)
        assert c.sessions[0]["session_tabs"] == report["session_tabs"]
        assert not c.sessions[-1]["tabs"]
        assert all(bool(s["tabs"]) == bool(P.session_tabs(s)) for s in c.sessions)

    asyncio.run(exercise())


def test_versioned_tab_id_and_legacy_list_limits(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    text = tabs.METADATA.replace("        tab_id 7\n", "")
    monkeypatch.setattr(
        Directory, "metadata_for", lambda self, session: ("socket", text)
    )
    assert not Directory(tmp_path, tmp_path, "games").report("games", ["Designer"])
    report = Directory(tmp_path, tmp_path).report("games", ["Designer"])
    assert report["session_tabs"] == report["room_tabs"]

    async def read(count: int) -> list[str]:
        reader = asyncio.StreamReader()
        reader.feed_data(
            b"\x92\x81\xa3Log\xdc" + count.to_bytes(2) + b"\xa1x" * count + ipc._CONTEXT
        )
        reader.feed_eof()
        return await ipc._receive(reader)

    assert asyncio.run(read(200)) == ["x"] * 200
    with pytest.raises(ValueError, match="Too many"):
        asyncio.run(read(201))
    monkeypatch.setattr(ipc, "LIMIT", 90)
    with pytest.raises(ValueError, match="Oversize"):
        asyncio.run(read(91))


def test_scoped_redraw_uses_native_height_until_the_next_paint(tmp_path: Path) -> None:
    directory = Directory(tmp_path, tmp_path)
    view = TabAttachment(directory, "games", FIRST, 32, 51, None, standalone=True)
    target = Target(FIRST, pane=1, top=1, bottom=1, rows=10, tab_id=None)
    delta = b"\x1b[?25l\x1b[16;2HTYPING\x1b[?25h\x1b[16;8H"
    clear = b"\x1b[?25l\x1b[2J"

    def paint(height: int) -> bytes:
        lines = ["OTHER_TAB"] + ["pane"] * (height - 2) + ["STATUS_BAR"]
        if height > 16:
            lines[15] = "PROMPT"
        return (
            clear
            + b"".join(
                f"\x1b[{row};1H{text}".encode() for row, text in enumerate(lines, 1)
            )
            + b"\x1b[?25h"
        )

    # A cursor position or an incomplete paint cannot expand the visible area.
    assert b"TYPING" not in view._content(target, clear + delta)
    assert b"TYPING" not in view._content(target, clear + b"\x1b[1;1H" + delta)
    # The other viewer caps the display at 24. Metadata still says 10.
    out = view._content(target, paint(24))
    assert b"PROMPT" in out and b"OTHER_TAB" not in out and b"STATUS_BAR" not in out
    assert view._content(target, delta) == delta
    # One socket read can contain a delta, another resize and a later delta.
    out = view._content(target, delta + paint(8) + delta)
    assert out.count(b"TYPING") == 1 and b"STATUS_BAR" not in out
    assert view._content(target, clear) == clear


@pytest.fixture
def prompt_below_keyboard(monkeypatch: pytest.MonkeyPatch) -> None:
    # Grow a short viewport with the prompt below row ten in the full redraw.
    text = tabs.LAYOUT.replace(
        "echo ACTUAL_DESIGNER", "echo row && " * 12 + "echo ACTUAL_DESIGNER"
    )
    monkeypatch.setattr(tabs, "LAYOUT", text)


@pytest.mark.usefixtures("prompt_below_keyboard")
@pytest.mark.parametrize("mirror", [False])
def test_standalone_resize_keeps_the_live_prompt_and_next_echo(
    desktop: Sandbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def exercise() -> None:
        conn, tab = await tabs.discover(desktop)
        sid = uuid4().hex
        params = dict(
            stream=sid, session="unrelated", tab=tab, standalone=True, rows=10, cols=51
        )
        try:
            await conn.handle(P.frame(P.TERM_ATTACH_TAB, params))
            await tabs.wait_for(conn, b"ACTUAL_DESIGNER")
            await conn.handle(P.frame(P.TERM_TYPING, dict(stream=sid, on=True)))
            await conn.handle(P.frame(P.TERM_INPUT, dict(stream=sid, data="VISIBLE")))
            await tabs.wait_for(conn, b"VISIBLE")
            if not conn.backend.tab_dirs["unrelated"].socket_id:
                # Reproduce the cache lag independently of its polling interval.
                original = Directory.targets

                def delayed(*args, **kwargs):
                    return [replace(t, rows=10) for t in original(*args, **kwargs)]

                monkeypatch.setattr(Directory, "targets", delayed)
                conn.ws.frames.clear()
            await conn.handle(
                P.frame(P.TERM_RESIZE, dict(stream=sid, rows=24, cols=51))
            )
            await tabs.wait_for(conn, b"VISIBLE")
            conn.ws.frames.clear()
            await conn.handle(P.frame(P.TERM_INPUT, dict(stream=sid, data="_NEXT")))
            await tabs.wait_for(conn, b"VISIBLE_NEXT")
            data = tabs.output(conn.ws)
            assert b"WRONG_PROCESS" not in data and b"Other" not in data
        finally:
            await conn._detach(sid)

    asyncio.run(exercise())


@pytest.fixture(params=[False, True])
def mirror(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> bool:
    # No tab or status bar. Keep an independent client on a third tab.
    layout = "layout {\n" + tabs.LAYOUT[tabs.LAYOUT.index('    tab name="Other"') :]
    layout = layout.replace('tab name="Other" focus=true', 'tab name="Designer"')
    monkeypatch.setattr(
        tabs,
        "LAYOUT",
        layout.rsplit("}", 1)[0]
        + """
    tab name="Desk" focus=true {
        pane command="/bin/sh" {
            args "-c" "echo DESK_VIEW && exec /bin/cat"
        }
    }
}
""",
    )
    return request.param


def test_switch_without_a_tab_strip_leaves_another_viewer_alone(
    desktop: Sandbox,
    mirror: bool,
) -> None:
    async def exercise() -> None:
        c = Connector("", "studio", Zellij(desktop.binary))
        c.ws = Recorder()
        c.room_tabs = True
        async with asyncio.timeout(8):
            while True:
                await c.publish_sessions()
                if (
                    c.sessions
                    and len([t for t in P.session_tabs(c.sessions[0]) if "id" in t])
                    == 3
                ):
                    break
                await asyncio.sleep(0.1)
        [session] = c.sessions
        first, second, desk = P.session_tabs(session)
        assert first["name"] == second["name"] == "Designer"
        assert first["id"] != second["id"]
        assert P.listed_tabs(session) == [desk]
        before = tabs.clients(desktop)
        assert len(before) == 1
        viewer = uuid4().hex
        whole = dict(session="unrelated", viewer=viewer, rows=27, cols=100)
        try:
            sid = uuid4().hex
            await c.handle(P.frame(P.TERM_ATTACH, dict(whole, stream=sid)))
            await tabs.wait_for(c, b"DESK_VIEW")
            await c._detach(sid)
            assert tabs.clients(desktop) == before
            for target, marker, wrong in (
                (second, b"ACTUAL_DESIGNER", b"WRONG_PROCESS"),
                (first, b"WRONG_PROCESS", b"ACTUAL_DESIGNER"),
            ):
                c.ws.frames.clear()
                sid = uuid4().hex
                params = dict(stream=sid, session="unrelated", tab=target)
                await c.handle(P.frame(P.TERM_ATTACH_TAB, params))
                assert c.ws.frames.pop()["type"] == P.TERM_CLOSED
                assert not c.streams
                sid = uuid4().hex
                params.update(stream=sid, standalone=True)
                await c.handle(P.frame(P.TERM_ATTACH_TAB, params))
                await c.handle(P.frame(P.TERM_TYPING, dict(stream=sid, on=True)))
                await c.handle(P.frame(P.TERM_INPUT, dict(stream=sid, data="EARLY")))
                if mirror and not c.backend.tab_dirs["unrelated"].socket_id:
                    await asyncio.wait_for(c.senders[sid], timeout=10)
                    [refused] = c.ws.frames
                    assert refused["type"] == P.TERM_CLOSED
                    assert "independent focus" in refused["payload"]["reason"]
                    assert tabs.clients(desktop) == before
                    continue
                await tabs.wait_for(c, marker)
                assert c.ws.frames[0] == dict(
                    type=P.TERM_TAB_READY,
                    payload=dict(stream=sid, session="unrelated", tab=target),
                )
                assert before.items() <= tabs.clients(desktop).items()
                assert not c.streams[sid].typing
                await c.handle(P.frame(P.TERM_TYPING, dict(stream=sid, on=True)))
                await c.handle(P.frame(P.TERM_INPUT, dict(stream=sid, data="ALLOWED")))
                await tabs.wait_for(c, b"ALLOWED")
                for other in (wrong, b"DESK_VIEW", b"EARLY"):
                    assert other not in tabs.output(c.ws)
                await c._detach(sid)
                assert tabs.clients(desktop) == before
            c.ws.frames.clear()
            sid = uuid4().hex
            await c.handle(P.frame(P.TERM_ATTACH, dict(whole, stream=sid)))
            await tabs.wait_for(c, b"DESK_VIEW")
            assert b"ALLOWED" not in tabs.output(c.ws)
            assert before.items() <= tabs.clients(desktop).items()
        finally:
            for sid in list(c.streams):
                await c._detach(sid)

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("is_held false", "is_held true", "held"),
        ("exited false", "exited true", "exited"),
        ("is_floating false", "is_floating true", "floating"),
        (
            "are_floating_panes_visible false",
            "are_floating_panes_visible true",
            "floating",
        ),
        (
            "selectable_floating_panes_count 0",
            "selectable_floating_panes_count 1",
            "floating",
        ),
        ("selectable_tiled_panes_count 1", "selectable_tiled_panes_count 2", "split"),
        ("is_sync_panes_active false", "is_sync_panes_active true", "synchronized"),
        ("is_plugin false", "is_plugin true", None),
        ("is_suppressed false", "is_suppressed true", None),
        ("selectable_tiled_panes_count 1", "selectable_tiled_panes_count ?", None),
    ],
)
def test_disabled_reason_requires_evidence_and_never_grants_access(
    tmp_path, monkeypatch, field, value, reason
):
    text = tabs.METADATA.replace(field, value)
    monkeypatch.setattr(Directory, "metadata_for", lambda *_: ("socket", text))
    directory = Directory(tmp_path, tmp_path, "games")
    report = directory.report("games", ["Designer"])
    assert report.get("tab_reasons", [None]) == [reason]
    assert report["session_tabs"] == [dict(name="Designer")]
    assert "room_tabs" not in report
    assert not directory.targets("games", ["Designer"], standalone=True)


def test_only_fixed_reasons_reach_matching_unverified_rows(tmp_path):
    async def exercise():
        async with live(tmp_path / "db") as (h, ui, _, conn):
            for hints, expected in (
                (["held", None, "split", "floating"], [None, None, None, "floating"]),
                (["held"], None),
                ([None, None, None, "arbitrary text"], None),
                ([None, None, None, ["held"]], None),
            ):
                session = dict(SESSION, tab_reasons=hints)
                await connector(h, conn, P.TERM_SESSIONS, sessions=[session])
                [machine] = ui.last(P.TERM_MACHINES)["machines"]
                [row] = machine["sessions"]
                assert row.get("tab_reasons") == expected
                assert row["session_tabs"] == SESSION["session_tabs"]

    asyncio.run(exercise())
