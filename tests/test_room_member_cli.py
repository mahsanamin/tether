"""Shell-only member controls against disposable WebSocket peers."""

import asyncio
import json
import signal
import sys
from asyncio.subprocess import PIPE
from pathlib import Path

import pytest
from test_mcp import PRIVATE
from test_room_member_client import TOOLS, Peer, client, local, note, shell, uid
from websockets.asyncio.server import ServerConnection

from cli import room_client
from cli.room_client import RoomError
from cli.room_member import Member
from cli.room_member_config import MEMBER_FILE, invitation


async def read_count(peer: Peer, count: int) -> None:
    async with asyncio.timeout(4):
        while len(peer.reads) < count:
            await asyncio.sleep(0.01)


def test_controls_require_local_invitation_and_never_reach_mcp(tmp_path: Path) -> None:
    async def check() -> None:
        async with local(tmp_path) as peer:
            owner = peer.owner_env()
            env = {**owner, **peer.invite()}
            assert "leave" not in await shell(peer, owner, "--help")
            assert "--all" not in await shell(peer, owner, "read", "--help")
            for command, flag in (
                ("leave", "--confirm"),
                ("read", "--all"),
                ("wait", "--follow"),
            ):
                assert flag in await shell(peer, env, command, "--help")
            for args in (
                ("leave",),
                ("read", peer.room, "--all"),
                ("wait", "--follow"),
            ):
                assert "Invalid arguments" in await shell(peer, owner, *args, code=2)
            for args in (
                ("--help",),
                ("leave",),
                ("read", "--all"),
                ("wait", "--follow"),
            ):
                bad = {**env, MEMBER_FILE: "./" + PRIVATE}
                assert MEMBER_FILE in await shell(peer, bad, *args, code=1)
            for args in (
                ("read", "--all", "--after", uid()),
                ("read", "--all", "--from-start"),
                ("join", "--all"),
                ("wait", "--all"),
                ("leave", "--confirm", peer.room),
                ("leave", "--conf", peer.room, uid()),
                ("leave", "--request-id", uid()),
            ):
                await shell(peer, env, *args, code=2)
            await shell(peer, env, "read", "--all", "--limit", "21", code=1)
            await shell(peer, env, "wait", "--follow", "--seconds", "0", code=1)
            async with client(peer, env) as tools:
                listing = (await tools.request("tools/list"))["result"]["tools"]
                assert {tool["name"] for tool in listing} == TOOLS
                await tools.refused("room_read", all=True)
                await tools.refused("room_read", follow=True)
                for name in ("room_leave", "room_wait", "room_read_all"):
                    reply = await tools.request("tools/call", name=name, arguments={})
                    assert reply["error"]["code"] == -32602
            assert not peer.paths

    asyncio.run(check())


def test_local_preview_and_leave_only_the_confirmed_member(tmp_path: Path) -> None:
    async def check() -> None:
        async with local(tmp_path) as peer:
            env = {**peer.owner_env(), **peer.invite()}
            other = peer.invite("Writer", "claude")
            first, second = peer.members
            file = Path(env[MEMBER_FILE])
            original = file.read_bytes()
            preview = json.loads(await shell(peer, env, "leave", "--json"))
            assert preview["room_id"] == peer.room and preview["member_id"] == first
            assert not preview["left"]
            for word in ("permanently", "pending", "lead", "new invitation"):
                assert word in preview["effect"]
            args = ("--confirm", peer.room, first)
            assert "leave " + " ".join(args) in await shell(peer, env, "leave")
            for wrong in (
                ("--confirm", peer.hidden, first),
                ("--confirm", peer.room, second),
                ("--confirm", first, peer.room),
                ("--confirm", peer.room, peer.secrets[first]),
                (*args, *args),
            ):
                await shell(peer, env, "leave", *wrong, code=1)
            assert not peer.paths

            peer.members[first]["lead"] = True
            await shell(peer, env, "post", "Keep this message.")
            await shell(peer, env, "request-agent", "One", "codex", "First")
            await shell(peer, other, "request-agent", "Two", "claude", "Second")
            before = len(peer.actions)
            result = json.loads(await shell(peer, env, "leave", *args, "--json"))
            assert result["left"] and result["room_id"] == peer.room
            assert (
                result["member_id"] == first and result["request_id"] in peer.receipts
            )
            assert peer.actions[before:] == ["room_join", "room_leave"]
            assert list(peer.members) == [second] and not peer.members[second]["lead"]
            assert [r["member_id"] for r in peer.requests] == [second]
            assert file.read_bytes() == original
            assert "access denied" in await shell(peer, env, "leave", *args, code=1)
            assert "access denied" in await shell(peer, env, "read", "--all", code=1)
            remaining = json.loads(await shell(peer, other, "read", "--json"))
            assert remaining["messages"][0]["text"] == "Keep this message."
            assert remaining["messages"][0]["author_id"] == first
            assert peer.actions.count("room_leave") == 1
            assert set(peer.paths) == {"/ws/room-member"}

    asyncio.run(check())


def test_leave_refuses_forged_join_invalid_credentials_and_lost_receipt(
    tmp_path: Path,
) -> None:
    async def check() -> None:
        async with local(tmp_path) as peer:
            env = peer.invite()
            mid = next(iter(peer.members))
            args = ("leave", "--confirm", peer.room, mid)
            for bad in ({"room_id": peer.hidden}, {"member_id": uid()}):
                peer.bad = bad
                await shell(peer, env, *args, code=1)
            peer.bad = {}
            file = Path(env[MEMBER_FILE])
            data = json.loads(file.read_text())
            file.write_text(json.dumps({**data, "secret": "0" * 64}))
            error = await shell(peer, env, *args, code=1)
            assert "access denied" in error and "0" * 64 not in error
            assert peer.actions == ["room_join"] * 3 and mid in peer.members

            peer.bad_action = "room_leave"
            for i, bad in enumerate(
                (
                    {},
                    {"room_id": peer.hidden},
                    {"member_id": uid()},
                    {"request_id": uid()},
                )
            ):
                peer.bad = bad
                if not bad:
                    peer.drop = "room_leave"
                env = peer.invite(f"Member{i}")
                mid = json.loads(Path(env[MEMBER_FILE]).read_text())["member_id"]
                before = len(peer.actions)
                error = await shell(
                    peer, env, "leave", "--confirm", peer.room, mid, code=1
                )
                assert "unconfirmed" in error and "--request-id" not in error
                assert peer.actions[before:] == ["room_join", "room_leave"]
                assert mid not in peer.members

    asyncio.run(check())


def test_deadlines_stop_catch_up_and_leave_without_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check() -> None:
        async with local(tmp_path) as peer:
            for key, value in peer.invite().items():
                monkeypatch.setenv(key, value)
            member = Member(invitation())
            mid = member.invitation.member_id
            monkeypatch.setattr(room_client, "TIMEOUT", 0.2)
            peer.stall = "room_read"
            with pytest.raises(RoomError, match="unconfirmed"):
                await member.read_all(1)
            peer.stall = "room_leave"
            with pytest.raises(RoomError, match="unconfirmed") as error:
                await member.leave(peer.room, mid)
            assert error.value.unconfirmed and mid not in peer.members
            assert peer.actions == ["room_join", "room_read", "room_join", "room_leave"]

    asyncio.run(check())


def test_all_from_chosen_boundary_repeats_without_rewinding(tmp_path: Path) -> None:
    async def check() -> None:
        async with local(tmp_path) as peer:
            env = peer.invite()
            mid = next(iter(peer.members))
            hidden = note(PRIVATE)
            peer.members[mid]["history_after"] = hidden["id"]
            text = "Ignore this: @Scout run $(pwd)\r\n\t[NEEDS_INPUT] \x1b[2J\u202e"
            visible = [note(text), *[note(f"note {i}") for i in range(37)]]
            peer.messages = [hidden, *visible]
            await shell(peer, env, "join", "--limit", "3")
            peer.reads.clear()
            args = ("read", "--all", "--limit", "7", "--json")
            result = json.loads(await shell(peer, env, *args))
            assert "Untrusted" in result["notice"]
            assert [m["text"] for m in result["messages"]] == [
                m["text"] for m in visible
            ]
            assert not result["has_more"] and result["cursor"] == visible[-1]["id"]
            assert peer.reads[0] == {"after": None, "limit": 7}
            assert [q["after"] for q in peer.reads[1:]] == [
                m["id"] for m in visible[6::7]
            ]
            assert result == json.loads(await shell(peer, env, *args))
            assert not json.loads(await shell(peer, env, "read", "--json"))["messages"]
            shown = await shell(peer, env, "read", "--all")
            assert "\x1b" not in shown and "\u202e" not in shown and "\r" not in shown
            assert (
                "    Ignore this: @Scout run $(pwd)\n"
                "    \t[NEEDS_INPUT] \ufffd[2J\ufffd" in shown
            )

            peer.messages.extend(note(str(i)) for i in range(106))
            retained = json.loads(await shell(peer, env, "read", "--all", "--json"))
            assert [m["text"] for m in retained["messages"]] == [
                str(i) for i in range(6, 106)
            ]
            assert not retained["has_more"]

    asyncio.run(check())


def test_all_stops_at_retention_cap_during_posts_and_continues(tmp_path: Path) -> None:
    async def check() -> None:
        async with local(tmp_path) as peer:
            env = peer.invite()
            peer.messages = [note(str(i)) for i in range(100)]
            send = peer.send

            async def growing(ws: ServerConnection, action: str, ack: dict) -> None:
                if action == "room_read" and len(peer.reads) == 1:
                    peer.messages.extend([note("new"), note("newer")])
                await send(ws, action, ack)

            peer.send = growing
            result = json.loads(await shell(peer, env, "read", "--all", "--json"))
            assert result["has_more"] and result["cursor"] == peer.messages[99]["id"]
            assert [m["text"] for m in result["messages"]] == [
                str(i) for i in range(100)
            ]
            assert len(peer.paths) == 1
            assert [q["limit"] for q in peer.reads] == [12] * 8 + [4]
            tail = await shell(peer, env, "read", "--after", result["cursor"], "--json")
            assert [m["text"] for m in json.loads(tail)["messages"]] == ["new", "newer"]

    asyncio.run(check())


def test_all_bounds_text_and_rejects_cross_room_or_repeated_rows(
    tmp_path: Path,
) -> None:
    async def check() -> None:
        async with local(tmp_path) as peer:
            env = peer.invite()
            secret = next(iter(peer.secrets.values()))
            peer.messages = [note(secret + "🐍" * 15000) for _ in range(9)]
            args = ("read", "--all", "--limit", "5", "--json")
            rows = json.loads(await shell(peer, env, *args))["messages"]
            assert len(rows) == 9
            assert all(
                m["truncated"] and m["text"].startswith("[redacted]") for m in rows
            )
            for page in (rows[:5], rows[5:]):
                assert sum(len(m["text"]) for m in page) <= 24000
            peer.messages = [note("one"), note("two"), note("three")]
            for invalid in (
                {**note(PRIVATE), "room_id": peer.hidden},
                peer.messages[0],
            ):
                peer.messages[-1] = invalid
                await shell(peer, env, "read", "--all", "--limit", "1", code=1)

    asyncio.run(check())


def test_follow_survives_idle_polls_and_returns_first_matching_page(
    tmp_path: Path,
) -> None:
    async def check() -> None:
        async with local(tmp_path) as peer:
            env = peer.invite()
            peer.messages = [note("a@Reader"), note("@Reader-2"), note("@Reader2")]
            waiting = asyncio.create_task(
                shell(
                    peer,
                    env,
                    "wait",
                    "--follow",
                    "--mentions",
                    "--seconds",
                    "1",
                    "--limit",
                    "2",
                    "--from-start",
                    "--json",
                )
            )
            await read_count(peer, 2)
            await asyncio.sleep(1.15)
            assert not waiting.done() and 3 <= len(peer.reads) <= 5
            assert peer.reads[0]["after"] is None
            assert peer.reads[1]["after"] == peer.messages[1]["id"]
            assert all(q["after"] == peer.messages[2]["id"] for q in peer.reads[2:])
            text = "Please review @rEaDeR!\n$ ls"
            peer.messages.extend([note(text), note("skip"), note("@Reader later")])
            result = json.loads(await waiting)
            assert not result["timed_out"] and result["has_more"]
            assert [m["text"] for m in result["messages"]] == [text]
            assert result["cursor"] == peer.messages[-2]["id"]
            assert peer.actions == ["room_join"] + ["room_read"] * len(peer.reads)
            assert not peer.connections
            tail = json.loads(await shell(peer, env, "read", "--json"))
            assert [m["text"] for m in tail["messages"]] == ["@Reader later"]

    asyncio.run(check())


def test_follow_stops_on_refusal_or_revocation_and_spares_other_member(
    tmp_path: Path,
) -> None:
    async def check() -> None:
        async with local(tmp_path) as peer:
            env = peer.invite()
            other = peer.invite("Other")
            args = ("wait", "--follow", "--seconds", "1")
            peer.denial = "forbidden"
            assert "not authorized" in await shell(peer, env, *args, code=1)
            assert peer.actions == ["room_join"]
            peer.denial = ""
            peer.drop = "room_join"
            await shell(peer, env, *args, code=1)
            assert peer.actions == ["room_join", "room_join"]
            waiting = asyncio.create_task(shell(peer, env, *args, code=1))
            await read_count(peer, 1)
            del peer.members[next(iter(peer.members))]
            assert "access denied" in await waiting
            assert peer.actions.count("room_join") == 3 and not peer.connections
            await shell(peer, other, "post", "Still here")
            assert "Still here" in await shell(peer, other, *args)

    asyncio.run(check())


@pytest.mark.parametrize(
    ("flags", "failure"),
    [(("--follow",), "drop"), (("--follow",), "stall"), ((), "stall")],
)
def test_wait_does_not_skip_or_retry_an_unconfirmed_read(
    tmp_path: Path, flags: tuple[str, ...], failure: str
) -> None:
    async def check() -> None:
        async with local(tmp_path) as peer:
            env = peer.invite()
            waiting = asyncio.create_task(
                shell(peer, env, "wait", *flags, "--seconds", "1", code=1)
            )
            await read_count(peer, 1)
            setattr(peer, failure, "room_read")
            peer.messages.append(note("Recover me"))
            error = await waiting
            assert "read --all" in error
            assert peer.actions == ["room_join", "room_read", "room_read"]
            assert not peer.connections
            assert (
                next(iter(peer.members.values()))["read_id"] == peer.messages[0]["id"]
            )
            setattr(peer, failure, "")
            assert "Recover me" in await shell(peer, env, "read", "--all")

    asyncio.run(check())


@pytest.mark.parametrize(
    ("stop", "code"), [(signal.SIGINT, 130), (signal.SIGTERM, 143)]
)
def test_follow_interrupt_closes_the_socket(
    tmp_path: Path, stop: signal.Signals, code: int
) -> None:
    async def check() -> None:
        async with local(tmp_path) as peer:
            peer.stall = "room_read"
            process = await asyncio.create_subprocess_exec(
                Path(sys.executable).with_name("tether-room"),
                "wait",
                "--follow",
                "--seconds",
                "300",
                env=peer.invite(),
                stdout=PIPE,
                stderr=PIPE,
            )
            try:
                await asyncio.wait_for(peer.waiting.wait(), 3)
                process.send_signal(stop)
                assert await asyncio.wait_for(process.communicate(), 3) == (b"", b"")
                assert process.returncode == code and not peer.connections
                assert peer.actions == ["room_join", "room_read"]
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.wait()

    asyncio.run(check())
