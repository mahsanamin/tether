"""Join chat suggestions use only the exact live pane. No real sessions."""

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock, call

import pytest
from test_new_terminal import Recorder
from test_room_ssh import Finished, run_bridge
from test_room_tabs import DESIGN, GAMES, MEMBER, OTHER, connector, live
from test_rooms import request
from test_zellij_tabs import GENERATED, METADATA, listener
from test_zellij_tabs import contract as contract

from cli import ssh
from cli import zellij_contract as modern
from cli.tether_term import Connector, Zellij
from cli.zellij_tabs import Directory
from server import protocol as P

CLAUDE = dict(app="claude-code", state="Done", msg="private")
CODEX = dict(app="codex", state="Working")
TAB = dict(
    tab_id=7,
    name="Designer",
    is_sync_panes_active=False,
    are_floating_panes_visible=False,
)
PANE = dict(
    tab_id=7,
    tab_name="Designer",
    id=3,
    is_plugin=False,
    is_selectable=True,
    exited=False,
    is_held=False,
    is_suppressed=False,
    is_floating=False,
    is_collapsed=False,
    pane_command="/private/bin/claude --resume private",
    command_state={"phase": "Running"},
    program_status=[CLAUDE],
)


@pytest.mark.parametrize(
    ("command", "statuses", "expected"),
    [
        ("claude", [CLAUDE], "claude"),
        (
            "claude",
            [dict(CLAUDE, id="a"), dict(CLAUDE, id=None), dict(CLAUDE, id="b")],
            "claude",
        ),
        ("bash", [CODEX, dict(CODEX, id="worker")], "codex"),
        ("claude", [CLAUDE, dict(CODEX, id="worker")], None),
        ("claude", [CLAUDE, CLAUDE], None),
        ("claude", [dict(CLAUDE, id="a"), dict(CLAUDE, id="b")], None),
        ("claude", [CLAUDE, None], None),
        ("/opt/bin/claude --resume private", [], "claude"),
        ("codex --model private", [], "codex"),
        ("/bin/bash -c private", [CODEX], "codex"),
        ("bash", [dict(CODEX, state="Idle")], "codex"),
        ("bash -lc 'exec codex'", [], None),
        ("/bin/sh -c /bin/claude", [], None),
        ("/bin/sh\t-c\t/bin/claude", [], None),
        ("env codex", [], None),
        ("claude-wrapper", [], None),
        ("codex", [CLAUDE], None),
        ("bash", [CLAUDE, CODEX], None),
        ("bash", [dict(CODEX, state="Exited")], None),
        ("bash", [dict(CODEX, app="codex-other")], None),
        ("claude", {"app": "claude-code"}, None),
        ("claude", [None], None),
        (None, [], None),
    ],
)
def test_only_current_executable_or_unambiguous_program(
    command: str | None, statuses: object, expected: str | None
) -> None:
    row = dict(
        PANE,
        pane_command=command,
        program_status=statuses,
        title="Codex",
        terminal_command="claude",
        content="codex",
        command_state=dict(phase="Running", running={"command": "codex"}),
    )
    assert modern.pane_provider(row) == expected
    for phase in ("AtPrompt", "Typing", "Finished", None):
        row["command_state"] = {"phase": phase}
        assert modern.pane_provider(row) is None


def test_native_listing_and_refresh(
    contract: Directory, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def exercise() -> None:
        backend = Zellij("unused")
        backend.directory, backend.detected = contract, True
        backend._listed = AsyncMock(
            side_effect=lambda: [dict(name="games", exited=False)]
        )
        backend._run = AsyncMock(return_value="Designer\n")
        conn = Connector("", "studio", backend)
        conn.ws, conn.room_tabs = Recorder(), True
        client = modern.PaneClient(contract.sockets / GENERATED)
        monkeypatch.setattr(
            modern.PaneClient, "__aenter__", AsyncMock(return_value=client)
        )
        monkeypatch.setattr(
            modern.PaneClient, "__aexit__", AsyncMock(return_value=False)
        )

        async def poll(*panes: dict, tab: dict = TAB) -> dict:
            client._list = AsyncMock(side_effect=[[tab], list(panes)])
            await conn.publish_sessions()
            [row] = conn.ws.frames[-1]["payload"]["sessions"]
            assert "private" not in json.dumps(row)
            return row

        with listener(contract, GENERATED) as metadata:
            row = await poll(PANE)
            [target] = row["room_tabs"]
            assert row["session_tabs"] == [target] and P.valid_tab(target)
            assert row["tab_providers"] == {target["id"]: "claude"}
            assert client._list.await_args_list == [call(104), call(98)]
            wrapped = dict(PANE, pane_command="bash", program_status=[CODEX])
            assert (await poll(wrapped))["tab_providers"] == {target["id"]: "codex"}
            for changes in (
                {"id": 4},
                {"tab_id": 8},
                {"tab_name": "Other"},
                {"is_plugin": True},
                {"exited": True},
                {"is_held": True},
                {"is_suppressed": True},
                {"is_floating": True},
                {"is_collapsed": True},
                {"is_selectable": False},
            ):
                assert "tab_providers" not in await poll(dict(PANE, **changes))
            assert "tab_providers" not in await poll(PANE, dict(PANE, id=4))
            assert "tab_providers" not in await poll(PANE, dict(PANE, tab_id=8))
            assert "tab_providers" not in await poll(
                PANE, tab=dict(TAB, is_sync_panes_active=True)
            )
            assert "tab_providers" not in await poll(PANE, tab=dict(TAB, name="Wrong"))
            await poll(PANE)
            client._list = AsyncMock(side_effect=TimeoutError)
            await conn.publish_sessions()
            [row] = conn.ws.frames[-1]["payload"]["sessions"]
            assert "tab_providers" not in row and row["room_tabs"] == [target]
            with monkeypatch.context() as patch:
                changed = [("first", METADATA), ("replacement", METADATA)]
                patch.setattr(Directory, "metadata_for", lambda *_: changed.pop(0))
                assert "tab_providers" not in await poll(PANE)
            conn.room_tabs = False
            assert "tab_providers" not in await poll(PANE)
            metadata.write_text(METADATA.replace("is_held false", "is_held true"))
            conn.room_tabs = True
            assert "tab_providers" not in await poll(PANE)
            client._list.assert_not_awaited()

    asyncio.run(exercise())


def test_legacy_metadata_cannot_identify_a_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = METADATA.replace("id 3", 'id 3\n        terminal_command "claude"')
    monkeypatch.setattr(Directory, "metadata_for", lambda *_: ("socket", text))
    directory = Directory(tmp_path, tmp_path)
    report = asyncio.run(directory.live_report("games", ["Designer"]))
    assert report["room_tabs"] and "tab_providers" not in report


@pytest.mark.parametrize("transport", ["local", "ssh"])
def test_relay_filters_hints_without_changing_authority(
    tmp_path: Path, transport: str
) -> None:
    async def exercise() -> None:
        async with live(
            tmp_path / "db", transport=transport, projects=[], providers=[]
        ) as (hub, ui, _, conn):
            valid = {DESIGN["id"]: "claude"}
            hints = {
                **valid,
                "f" * 32: "codex",
                OTHER["id"]: ["codex"],
                "private": "claude",
            }
            row = dict(
                GAMES,
                tab_providers=hints,
                pane_command="private",
                program_status=[CLAUDE],
            )
            await connector(hub, conn, P.TERM_SESSIONS, sessions=[row])
            [machine] = ui.last(P.TERM_MACHINES)["machines"]
            assert machine["providers"] == []
            assert machine["sessions"] == [dict(GAMES, created="", tab_providers=valid)]
            await hub.ui_message(
                ui, request("room_create", title="Room", purpose="live", agent=MEMBER)
            )
            assert ui.room["agents"][0]["tab"] == DESIGN
            assert "tab_providers" not in json.dumps(ui.room)
            assert [f["type"] for f in conn.frames] == [P.TERM_REGISTERED]
            for changed in (
                GAMES,
                dict(row, tab_providers="private"),
                dict(row, tab_providers={DESIGN["id"]: "/private/bin/claude"}),
                dict(row, room_tabs=[OTHER]),
                dict(row, session_tabs=[OTHER, dict(DESIGN, id="a" * 32)]),
                dict(row, exited=True),
                dict(row, room_tabs=[DESIGN, DESIGN]),
            ):
                await connector(hub, conn, P.TERM_SESSIONS, sessions=[changed])
                [updated] = ui.last(P.TERM_MACHINES)["machines"][0]["sessions"]
                assert "tab_providers" not in updated

    asyncio.run(exercise())


def test_ssh_preserves_optional_metadata_for_room_tabs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    current = dict(GAMES, tab_providers={DESIGN["id"]: "claude"})

    async def frames(self: ssh.Pipe) -> AsyncIterator[str]:
        for session in (current, GAMES):
            yield json.dumps(P.frame(P.TERM_SESSIONS, {"sessions": [session]}))

    monkeypatch.setattr(ssh.Pipe, "__aiter__", frames)
    reply = dict(type=P.TERM_REGISTERED, payload=dict(ok=True, room_tabs=True))
    error, _, sockets, _ = run_bridge(
        monkeypatch, [reply], extra=dict(backend="zellij", room_tabs=True)
    )
    assert isinstance(error, Finished)
    _, new, old = sockets[0].sent
    assert new["payload"]["sessions"] == [current]
    assert old["payload"]["sessions"] == [GAMES]
