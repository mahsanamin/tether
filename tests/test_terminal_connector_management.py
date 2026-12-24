"""Independent connector checks, including old relays and SSH negotiation."""

import argparse
import asyncio
import json
import shlex
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from test_new_terminal import Recorder
from test_terminal_management import ID, NAME, OTHER, OWNED, operation

from cli import ssh
from cli import tether_term as term
from server import protocol as P

GEN = "d" * 32


@pytest.mark.parametrize(
    ("create", "manage", "accepted"),
    [(True, False, True), (False, True, True), (True, True, False), (True, True, True)],
)
def test_flags_and_registration_required(
    create: bool, manage: bool, accepted: bool
) -> None:
    async def exercise() -> None:
        z = term.Zellij("unused")
        z.sessions = AsyncMock(return_value=([OTHER.copy()], None))
        z.create = AsyncMock(return_value=NAME)
        z.manage = AsyncMock()
        conn = term.Connector("", "box", z, allow_create=create, allow_manage=manage)

        class Peer(Recorder):
            async def recv(self) -> str:
                reply = {"ok": True}
                if accepted:
                    reply["generation"] = GEN
                return json.dumps(P.frame(P.TERM_REGISTERED, reply))

            async def __aiter__(self) -> AsyncIterator[str]:
                yield json.dumps(P.frame(P.TERM_CREATE, dict(request=uuid4().hex)))
                if create:
                    await conn.creating
                yield json.dumps(P.frame(P.TERM_MANAGE, operation(GEN)))

        peer = Peer()
        await conn.serve(peer)
        offered = peer.frames[0]["payload"]
        assert offered["create"] is create and offered["manage"] is (create and manage)
        enabled = create and manage and accepted
        if create:
            z.create.assert_awaited_once_with(manage=enabled)
            assert peer.answers()[0]["type"] == P.TERM_CREATED
        assert peer.frames[-1]["payload"]["code"] == ("stale" if enabled else "refused")
        assert "manage_id" not in str(
            [f for f in peer.frames if f["type"] == P.TERM_SESSIONS]
        )
        z.manage.assert_not_awaited()
        assert not conn.generation and not conn.known and not z.owned

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("allow", "offer", "expected"),
    [(False, True, False), (True, None, False), (True, 1, False), (True, True, True)],
)
def test_ssh_needs_both_sides(allow: bool, offer: object, expected: bool) -> None:
    args = argparse.Namespace(
        machine="box",
        url="ws://unused",
        host="host",
        remote_bin="tether-term",
        project=[],
        allow_new_terminals=True,
        allow_manage_terminals=allow,
    )
    bridge = ssh.Bridge(args)
    remote = dict(machine="box", projects=[], create=True, manage=offer)
    assert ("--allow-manage-terminals" in shlex.split(bridge.argv[-1])) is allow
    assert (
        bridge._registration(P.frame(P.TERM_REGISTER, remote))["payload"]["manage"]
        is expected
    )
    remote["create"] = False
    assert not bridge._registration(P.frame(P.TERM_REGISTER, remote))["payload"][
        "manage"
    ]


def test_connector_rejects_unsafe_requests_before_backend_io() -> None:
    async def exercise() -> None:
        backend = term.Zellij("unused")
        backend.manage = AsyncMock()
        conn = term.Connector("", "box", backend, allow_create=True, allow_manage=True)
        conn.ws = Recorder()
        conn.generation = GEN
        conn.sessions = [OWNED.copy(), OTHER.copy()]
        for changes in (
            {"machine": "elsewhere"},
            {"command": "id"},
            {"confirm": None},
            {"action": "kill"},
            {"generation": "f" * 32},
            {"manage_id": "0" * 32},
            {"confirm": dict(session=NAME[:-1], manage_id=ID)},
            {"session": "room-" + "1" * 16},
            {"session": "--help"},
            {"session": ".."},
            {"action": "rename", "new_name": "notes"},
            {"action": "rename", "new_name": "-f"},
            {"action": "rename", "new_name": "test\nid"},
            {"action": "rename", "new_name": "room-mine"},
            {"action": "rename", "new_name": "term-12345678"},
            {"action": "rename", "new_name": "ok;id"},
        ):
            p = operation(GEN, **changes)
            await conn.handle(P.frame(P.TERM_MANAGE, p))
            assert conn.ws.frames[-1]["type"] == P.TERM_MANAGE_FAILED
            assert conn.ws.frames[-1]["payload"]["request"] == p["request"]
        assert not conn.managing
        backend.manage.assert_not_awaited()

    asyncio.run(exercise())


def test_slow_poll_and_timeout_cannot_reauthorize_or_repeat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(term, "MANAGE_SECONDS", 0.03)

    async def exercise() -> None:
        polling = asyncio.Event()
        release = asyncio.Event()

        async def poll() -> tuple[list[dict], None]:
            polling.set()
            await release.wait()
            return [OWNED.copy()], None

        async def hangs(_p: dict) -> None:
            await asyncio.Future()

        backend = term.Zellij("unused")
        backend.sessions = poll
        backend.manage = AsyncMock(side_effect=hangs)
        backend._listed = AsyncMock(return_value=[OTHER.copy()])
        conn = term.Connector("", "box", backend, allow_create=True, allow_manage=True)
        conn.ws = Recorder()
        conn.generation = GEN
        conn.sessions = [OWNED.copy()]
        task = asyncio.create_task(conn.publish_sessions())
        await polling.wait()
        change = P.frame(P.TERM_MANAGE, operation(GEN))
        await conn.handle(change)
        await conn.handle(change)
        await conn.handle(P.frame(P.TERM_MANAGE, operation(GEN)))
        await conn.handle(P.frame(P.TERM_CREATE, dict(request=uuid4().hex)))
        assert [f["payload"]["code"] for f in conn.ws.frames] == ["busy", "busy"]
        await conn.managing
        release.set()
        await task
        await conn.handle(change)
        backend.manage.assert_awaited_once()
        listing, result = conn.ws.frames[-2:]
        assert listing["type"] == P.TERM_SESSIONS and listing["payload"][
            "sessions"
        ] == [OTHER]
        assert result["payload"] == dict(
            code="unconfirmed", request=change["payload"]["request"]
        )
        assert conn.known == {"notes"} and not conn.changing

    asyncio.run(exercise())


def test_listing_never_treats_a_prefix_as_an_exact_name() -> None:
    raw = "".join(
        f"{n} [Created 1s ago]\n"
        for n in ("two names", "--help", "..", "a/b", "EXITED")
    )
    assert term.parse_list_sessions(raw + "plain\n") == [
        dict(name="EXITED", exited=False, created="1s"),
        dict(name="plain", exited=False, created=""),
    ]
