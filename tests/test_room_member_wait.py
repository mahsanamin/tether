"""The wait mode a member reports, only during an explicit wait that offered it."""

import asyncio
import json
import signal
import sys
from asyncio.subprocess import PIPE
from pathlib import Path

import pytest
from test_room_member_client import ASK, Peer, client, local, note, shell
from websockets.asyncio.server import ServerConnection

from cli import room_client
from cli.room_client import RoomError
from cli.room_member import Member
from cli.room_member_config import MEMBER_FILE, invitation

OLD = object()


class Tap:
    """Add the join advertisement and record each raw request on one connection."""

    def __init__(self, ws: ServerConnection, offer: object) -> None:
        self.ws, self.offer = ws, offer
        self.frames: list[tuple[str, dict]] = []

    def __getattr__(self, name: str) -> object:
        return getattr(self.ws, name)

    async def __aiter__(self):
        async for raw in self.ws:
            frame = json.loads(raw)
            self.frames.append((frame["type"], frame["payload"].copy()))
            # Without an offer the strict peer sees the field and fails the test.
            if self.offer is True and frame["type"] == "room_read":
                frame["payload"].pop("wait_mode", None)
            yield json.dumps(frame)

    async def send(self, raw: str) -> None:
        frame = json.loads(raw)
        joined = self.frames[-1][0] == "room_join" and frame["type"] == "room_ack"
        if joined and self.offer is not OLD:
            frame["payload"]["wait_status"] = self.offer
        await self.ws.send(json.dumps(frame))

    @property
    def modes(self) -> list[object]:
        return [
            data.get("wait_mode")
            for action, data in self.frames
            if action != "room_join"
        ]


def tap(peer: Peer, *offers: object) -> list[Tap]:
    """Give each new connection the next offer, then keep repeating the last."""
    taps: list[Tap] = []
    participant = peer.participant

    async def serve(ws: ServerConnection) -> None:
        taps.append(Tap(ws, offers[min(len(taps), len(offers) - 1)]))
        await participant(taps[-1])

    peer.participant = serve
    return taps


def member(env: dict, monkeypatch: pytest.MonkeyPatch) -> Member:
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return Member(invitation())


async def reads(taps: list[Tap], count: int, index: int = 0) -> None:
    async with asyncio.timeout(4):
        while len(taps) <= index or len(taps[index].modes) < count:
            await asyncio.sleep(0.01)


@pytest.mark.parametrize("follow", [(), ("--follow",)])
@pytest.mark.parametrize(("flag", "mode"), [((), "all"), (("--mentions",), "mentions")])
def test_every_poll_of_a_wait_carries_its_mode_until_a_match(
    tmp_path: Path, follow: tuple[str, ...], flag: tuple[str, ...], mode: str
) -> None:
    async def check() -> None:
        async with local(tmp_path) as peer:
            taps = tap(peer, True)
            env = peer.invite()
            if flag:
                peer.messages = [note("skip"), note("@Reader2")]
            waiting = asyncio.create_task(
                shell(
                    peer,
                    env,
                    "wait",
                    *follow,
                    *flag,
                    "--from-start",
                    "--seconds",
                    "4",
                    "--json",
                )
            )
            await reads(taps, 2)
            peer.messages.append(note("Hello @reader"))
            out = await waiting
            result = json.loads(out)
            assert [m["text"] for m in result["messages"]] == ["Hello @reader"]
            assert result["cursor"] == peer.messages[-1]["id"]
            assert not result["timed_out"] and "wait_" not in out
            (only,) = taps
            assert set(only.modes) == {mode} and len(only.modes) >= 2
            join, *polls = only.frames
            assert join[0] == "room_join"
            assert set(join[1]) == {"request_id", "room_id", "member_id", "secret"}
            assert all(
                action == "room_read"
                and set(data) == {"request_id", "after", "limit", "wait_mode"}
                for action, data in polls
            )
            # An empty or skipped page still moves the next query forward.
            last = peer.messages[1]["id"] if flag else None
            assert [data["after"] for _, data in polls[:2]] == [None, last]
            assert not peer.connections

    asyncio.run(check())


def test_timeout_result_matches_an_older_server(tmp_path: Path) -> None:
    async def check() -> None:
        async with local(tmp_path) as peer:
            taps = tap(peer, True, OLD)
            env = peer.invite()
            args = ("wait", "--seconds", "1", "--json")
            offered = await shell(peer, env, *args)
            assert json.loads(offered)["timed_out"]
            assert await shell(peer, env, *args) == offered
            assert set(taps[0].modes) == {"all"} and set(taps[1].modes) == {None}
            assert len(taps[0].modes) == len(taps[1].modes)

    asyncio.run(check())


def test_only_literal_true_in_the_join_reply_enables_the_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check() -> None:
        bad = (OLD, False, None, 1, 1.0, "true", "", [], [True], {}, {"all": True})
        async with local(tmp_path) as peer:
            taps = tap(peer, *bad, OLD)
            reader = member(peer.invite(), monkeypatch)
            peer.messages = [note("@Reader hello")]
            for _ in bad:
                result = await reader.wait({"after": None}, 1, True)
                assert len(result["messages"]) == 1
            # An offer in the wrong place or on a later reply is no offer.
            next(iter(peer.members.values()))["wait_status"] = True
            peer.bad_action, peer.bad = "room_read", {"wait_status": True}
            assert (await reader.wait({}, 1, False))["timed_out"]
            assert len(taps) == len(bad) + 1 and len(taps[-1].modes) >= 2
            assert all(set(t.modes) == {None} for t in taps)

    asyncio.run(check())


def test_each_connection_decides_for_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check() -> None:
        async with local(tmp_path) as peer:
            taps = tap(peer, True, OLD, True, OLD)
            reader = member(peer.invite(), monkeypatch)
            peer.messages = [note("@Reader hello")]
            for mentions in (False, True, True):
                await reader.wait({"after": None}, 1, mentions)
            assert [t.modes for t in taps] == [["all"], [None], ["mentions"]]

            # Overlapping waits of one identity share no state.
            taps.clear()
            query = {"after": peer.messages[0]["id"]}
            first = asyncio.create_task(reader.wait(query, 4, True, follow=True))
            await reads(taps, 1)
            second = asyncio.create_task(reader.wait(query, 4, False, follow=True))
            await reads(taps, 2, index=1)
            await reads(taps, 2)
            peer.messages.append(note("@Reader again"))
            assert (await first)["messages"] == (await second)["messages"]
            assert set(taps[0].modes) == {"mentions"} and set(taps[1].modes) == {None}
            assert len(taps) == 2

    asyncio.run(check())


def test_other_commands_and_tools_never_report_a_mode(tmp_path: Path) -> None:
    async def check() -> None:
        async with local(tmp_path) as peer:
            taps = tap(peer, True)
            env = peer.invite()
            mid = json.loads(Path(env[MEMBER_FILE]).read_text())["member_id"]
            peer.members[mid]["lead"] = True
            peer.messages = [note(f"@Reader {i}") for i in range(3)]
            agent = peer.agent["id"]
            shown = [
                await shell(peer, env, *args, "--json")
                for args in (
                    ("join",),
                    ("list",),
                    ("agents",),
                    ("read", "--from-start"),
                    ("read", "--all", "--limit", "1"),
                    ("post", "Done"),
                    ("request-agent", "Tester", "claude", "Check it"),
                    ("pause", agent),
                )
            ]
            async with client(peer, env) as tools:
                for name, args in (
                    ("room_join", {}),
                    ("room_list", {}),
                    ("room_read", {"after": None}),
                    ("room_agents", {}),
                    ("room_post", {"text": "Hi"}),
                    ("room_request_agent", ASK),
                    ("room_pause", {"agent_id": agent}),
                ):
                    shown.append(json.dumps(await tools.invoke(name, **args)))
                await tools.refused("room_read", wait_mode="all")
            shown.append(
                await shell(peer, env, "leave", "--confirm", peer.room, mid, "--json")
            )
            assert not any("wait_" in out for out in shown)
            frames = [frame for t in taps for frame in t.frames]
            assert not any("wait_mode" in data for _, data in frames)
            assert {action for action, _ in frames} == {
                "room_join",
                "room_read",
                "room_agents",
                "room_post",
                "room_request_agent",
                "room_pause",
                "room_leave",
            }
            for action, data in frames:
                if action == "room_read":
                    assert set(data) <= {"request_id", "after", "limit"}

    asyncio.run(check())


def test_refusal_revocation_and_lost_replies_end_the_wait_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check() -> None:
        async with local(tmp_path) as peer:
            taps = tap(peer, True)
            reader = member(peer.invite(), monkeypatch)
            peer.denial = "unauthorized"
            with pytest.raises(RoomError, match="denied"):
                await reader.wait({}, 1, False)
            assert [action for action, _ in taps[0].frames] == ["room_join"]
            peer.denial = ""

            monkeypatch.setattr(room_client, "TIMEOUT", 0.5)
            for index, failure in enumerate(("drop", "stall"), 1):
                setattr(peer, failure, "room_read")
                with pytest.raises(RoomError, match="read --all"):
                    await reader.wait({}, 4, True, follow=True)
                setattr(peer, failure, "")
                assert taps[index].modes == ["mentions"]

            waiting = asyncio.create_task(reader.wait({}, 4, False, follow=True))
            await reads(taps, 1, index=3)
            peer.members.clear()
            with pytest.raises(RoomError, match="denied"):
                await waiting
            assert taps[3].modes == ["all", "all"]
            assert len(taps) == 4

    asyncio.run(check())


@pytest.mark.parametrize(
    ("stop", "code"), [(signal.SIGINT, 130), (signal.SIGTERM, 143)]
)
def test_stopping_a_reported_wait_only_closes_the_socket(
    tmp_path: Path, stop: signal.Signals, code: int
) -> None:
    async def check() -> None:
        async with local(tmp_path) as peer:
            taps = tap(peer, True)
            process = await asyncio.create_subprocess_exec(
                Path(sys.executable).with_name("tether-room"),
                "wait",
                "--follow",
                "--mentions",
                env=peer.invite(),
                stdout=PIPE,
                stderr=PIPE,
            )
            try:
                await reads(taps, 2)
                process.send_signal(stop)
                assert await asyncio.wait_for(process.communicate(), 3) == (b"", b"")
                assert process.returncode == code
                async with asyncio.timeout(2):
                    while peer.connections:
                        await asyncio.sleep(0.01)
                assert set(taps[0].modes) == {"mentions"} and len(taps) == 1
                assert set(peer.actions) == {"room_join", "room_read"}
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.wait()

    asyncio.run(check())
