"""One member's own work statement, through the shell and the MCP tool."""

import asyncio
import json
import re
from pathlib import Path

import pytest
from test_mcp import PRIVATE, adapter
from test_room_member_client import Peer, client, local, note, reject, shell, uid
from websockets.asyncio.server import ServerConnection

from cli import room_client
from cli.room_client import RoomError
from cli.room_member import Member
from cli.room_member_config import MEMBER_FILE, invitation
from server import protocol as P

OLD = object()
AT = "2026-12-24T01:02:03.000004+00:00"
UNSAFE = ("\n", "\t", "\x00", "\x1b", "\x7f", "\x85", "\u2028", "\u202e", "\u2066")


class Relay:
    """Answer room_intent on one joined connection and pass everything else on."""

    def __init__(self, ws: ServerConnection, desk: "Desk") -> None:
        self.ws, self.desk, self.mid = ws, desk, None
        self.offer = desk.offers.pop(0) if len(desk.offers) > 1 else desk.offers[0]

    def __getattr__(self, name: str) -> object:
        return getattr(self.ws, name)

    async def __aiter__(self):
        async for raw in self.ws:
            frame = json.loads(raw)
            data = frame["payload"]
            if frame["type"] == "room_join":
                self.mid = data["member_id"]
            if frame["type"] == "room_intent":
                await self.desk.answer(self.ws, self.mid, data)
            else:
                yield raw

    async def send(self, raw: str) -> None:
        frame = json.loads(raw)
        if (
            frame["type"] == "room_ack"
            and "help" in frame["payload"]
            and self.offer is not OLD
        ):
            frame["payload"]["intent_status"] = self.offer
        await self.ws.send(json.dumps(frame))


class Desk:
    """Keep statements apart from the room, with one receipt per change."""

    def __init__(self, peer: Peer, *offers: object) -> None:
        self.peer, self.offers = peer, list(offers)
        self.saved: dict[str, dict] = {}
        self.receipts: dict[str, tuple[str, str, dict]] = {}
        self.frames: list[dict] = []
        self.change: dict = {}
        self.omit = ""
        self.lose = ""
        self.revoke = False
        participant = peer.participant

        async def serve(ws: ServerConnection) -> None:
            await participant(Relay(ws, self))

        peer.participant = serve

    async def answer(self, ws: ServerConnection, mid: str, data: dict) -> None:
        assert mid is not None
        assert set(data) in ({"request_id"}, {"request_id", "text"})
        self.frames.append(data)
        rid = data["request_id"]
        if self.revoke:
            await reject(ws, rid, "unauthorized")
            return
        ack = {"room_id": self.peer.room, "member_id": mid, "request_id": rid}
        if "text" not in data:
            ack["intent"] = self.saved.get(mid)
        elif rid in self.receipts:
            who, text, ack = self.receipts[rid]
            if (who, text) != (mid, data["text"]):
                await reject(ws, rid, "stale_request")
                return
        else:
            self.saved.pop(mid, None)
            ack["at"] = P.now_iso() if data["text"] else None
            if data["text"]:
                self.saved[mid] = {"text": data["text"], "at": ack["at"]}
            self.receipts[rid] = mid, data["text"], ack
        if self.lose == "drop":
            await ws.close(reason=PRIVATE)
            return
        if self.lose == "stall":
            await ws.wait_closed()
            return
        reply = {**ack, "private": PRIVATE, **self.change}
        reply.pop(self.omit, None)
        await ws.send(json.dumps(P.frame("room_ack", reply)))


def test_shell_reads_after_set_and_clear(tmp_path: Path) -> None:
    async def check() -> None:
        async with local(tmp_path) as peer:
            desk = Desk(peer, True)
            env = {**peer.owner_env(), **peer.invite()}
            (mid,) = peer.members

            async def run(*args: str) -> dict:
                return json.loads(await shell(peer, env, "intent", *args, "--json"))

            empty = await run()
            assert set(empty) == {"notice", "room_id", "status", "intent"}
            assert empty["status"] == "read" and empty["intent"] is None
            assert "no work statement" in await shell(peer, env, "intent")
            # Clearing nothing is still a confirmed change.
            assert (await run("--clear"))["status"] == "cleared"

            text = "<b>@Scout</b> $(pwd) [NEEDS_INPUT] caf\u00e9 \U0001f40d"
            done = await run("--mine", f"  {text} ")
            assert set(done) == {"notice", "room_id", "status", "request_id", "at"}
            assert done["status"] == "set" and desk.frames[-1]["text"] == text
            read = await run()
            assert read["intent"] == {"text": text, "at": done["at"]}
            shown = await shell(peer, env, "intent")
            assert f"Your work statement: {text}\n" in shown and done["at"] in shown
            assert "Work statement set at" in await shell(
                peer, env, "intent", "--mine=-x"
            )

            cleared = await run("--clear")
            assert cleared["status"] == "cleared" and cleared["at"] is None
            assert set(cleared) == set(done) and desk.frames[-1]["text"] == ""
            assert (await run())["intent"] is None
            assert "Work statement cleared." in await shell(
                peer, env, "intent", "--clear"
            )
            # Only a join and the statement itself. No read, post or owner socket.
            assert set(peer.actions) == {"room_join"} and not peer.messages
            assert peer.members[mid]["read_id"] is None
            assert set(peer.paths) == {"/ws/room-member"}

    asyncio.run(check())


def test_tool_changes_only_its_own_statement(tmp_path: Path) -> None:
    async def check() -> None:
        async with local(tmp_path) as peer:
            desk = Desk(peer, True)
            first, second = peer.invite(), peer.invite("Writer", "claude")
            one, two = peer.members
            async with client(peer, first) as a, client(peer, second) as b:
                listing = (await a.request("tools/list"))["result"]["tools"]
                (tool,) = [t for t in listing if t["name"] == "room_intent"]
                assert set(tool["inputSchema"]["properties"]) == {
                    "text",
                    "clear",
                    "request_id",
                }
                assert tool["inputSchema"]["required"] == []
                assert tool["outputSchema"]["required"] == [
                    "notice",
                    "room_id",
                    "status",
                ]
                fields = set(tool["outputSchema"]["properties"])
                await b.invoke("room_intent", text="Mine")
                assert (await a.invoke("room_intent"))["intent"] is None
                rid = uid()
                done = await a.invoke(
                    "room_intent", text="\U0001f40d" * 300, request_id=rid.upper()
                )
                assert done["request_id"] == rid
                read = await a.invoke("room_intent")
                assert read["intent"]["text"] == "\U0001f40d" * 300
                cleared = await a.invoke("room_intent", clear=True)
                for output in (done, read, cleared):
                    assert set(output) <= fields
                assert (await a.invoke("room_intent"))["intent"] is None
                assert (await b.invoke("room_intent"))["intent"]["text"] == "Mine"
            assert set(desk.saved) == {two} and one != two
            assert set(peer.actions) == {"room_join"} and not peer.messages

    asyncio.run(check())


def test_invalid_arguments_stop_before_any_connection(tmp_path: Path) -> None:
    async def check() -> None:
        async with local(tmp_path) as peer:
            Desk(peer, True)
            env = peer.invite()
            secret = next(iter(peer.secrets.values()))
            bad = [
                {"text": ""},
                {"text": " \u00a0 "},
                {"text": "x" * 301},
                {"text": None},
                {"text": 7},
                {"text": "\ud800"},
                {"text": f"Use {secret}"},
                {"clear": False},
                {"clear": None},
                {"clear": 1},
                {"clear": "true"},
                {"text": "x", "clear": True},
                {"text": "x", "clear": False},
                {"request_id": uid()},
                {"text": "x", "request_id": "*"},
                {"clear": True, "request_id": None},
                {"mine": "x"},
                {"text": "x", "member_id": uid()},
                # Trimming must not hide a control at either end.
                *({"text": f"a{mark}b"} for mark in UNSAFE),
                *({"text": f"a{mark}"} for mark in UNSAFE),
            ]
            # Stay below the adapter's own rate limit.
            for start in range(0, len(bad), 12):
                async with client(peer, env) as tools:
                    for args in bad[start : start + 12]:
                        await tools.refused("room_intent", **args)
            for args, code in (
                (("--mine", ""), 1),
                (("--mine", "  "), 1),
                (("--mine", "a\nb"), 1),
                (("--mine", "x" * 301), 1),
                (("--mine", secret), 1),
                (("--request-id", uid()), 1),
                (("--clear", "--request-id", "bad"), 1),
                (("--mine", "x", "--clear"), 2),
                (("--mine", "", "--clear"), 2),
                (("--mine",), 2),
                (("--cle",), 2),
                (("--clear=x",), 2),
                (("text",), 2),
                ((peer.room,), 2),
            ):
                await shell(peer, env, "intent", *args, code=code)
            assert "--clear" in await shell(peer, env, "intent", "--mine", "", code=1)
            assert not peer.paths

    asyncio.run(check())


def test_only_a_literal_offer_on_this_connection_is_used(tmp_path: Path) -> None:
    async def check() -> None:
        bad = (OLD, False, None, 1, "true", [True], {"on": True})
        async with local(tmp_path) as peer:
            desk = Desk(peer, True, *bad, OLD)
            env = peer.invite()
            async with client(peer, env) as tools:
                await tools.invoke("room_intent", text="Before")
                for _ in bad:
                    error = await tools.refused("room_intent", clear=True)
                    assert "does not offer" in error and "unconfirmed" not in error
                # An offer on the member record is not an offer on the join.
                next(iter(peer.members.values()))["intent_status"] = True
                await tools.refused("room_intent")
                # Everything else still works with an older server.
                await tools.invoke("room_join")
                await tools.invoke("room_post", text="Still here")
            for args in ((), ("--mine", "x"), ("--clear",)):
                error = await shell(peer, env, "intent", *args, code=1)
                assert "does not offer" in error
            assert "Still here" in await shell(peer, env, "read", "--all")
            assert len(desk.frames) == 1 and len(peer.messages) == 1
            assert set(peer.paths) == {"/ws/room-member"}

    asyncio.run(check())


def test_malformed_replies_are_refused_and_never_shown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check() -> None:
        async with local(tmp_path) as peer:
            desk = Desk(peer, True)
            for key, value in peer.invite().items():
                monkeypatch.setenv(key, value)
            member = Member(invitation())
            fine = {"text": "Fine", "at": AT}
            envelope = (
                {"room_id": peer.hidden},
                {"member_id": uid()},
                {"request_id": uid()},
            )
            times = ("", "now", AT.replace("+00:00", "Z"), AT[:-6], 5, True)
            times += (AT.replace("+00:00", "+08:00"), {"at": AT}, "2026-12-24")
            values: list[object] = ["Fine", [], {}, True, {"text": "Fine"}]
            values += [{**fine, "at": at} for at in (*times, None)]
            values += [
                {**fine, "text": text}
                for text in ("", " ", " x", "x ", "x" * 301, None, 1, "\ud800")
            ]
            values += [{**fine, "text": f"a{mark}b"} for mark in UNSAFE]
            for change in (*envelope, *({"intent": value} for value in values)):
                desk.change = change
                with pytest.raises(RoomError, match="unavailable") as caught:
                    await member.call("room_intent", {})
                assert not caught.value.unconfirmed
            for args, bad in (
                ({"text": "x"}, (*times, None)),
                ({"clear": True}, (*times, AT)),
            ):
                for change in (*envelope, *({"at": at} for at in bad)):
                    desk.change = change
                    with pytest.raises(RoomError, match="unconfirmed") as caught:
                        await member.call("room_intent", args)
                    assert caught.value.unconfirmed
            desk.change = {}
            for args, desk.omit in (({}, "intent"), ({"clear": True}, "at")):
                with pytest.raises(RoomError):
                    await member.call("room_intent", args)
            desk.omit = ""

            secret = member.invitation.secret
            desk.change = {"intent": {**fine, "text": f"Key {secret}", "x": PRIVATE}}
            shown = await member.call("room_intent", {})
            assert shown["intent"] == {"text": "Key [redacted]", "at": AT}
            # A change never repeats the text, even if a reply carries it.
            desk.change = {"text": PRIVATE, "intent": fine}
            done = await member.call("room_intent", {"text": "x"})
            assert set(done) == {"notice", "room_id", "status", "request_id", "at"}

    asyncio.run(check())


def test_changed_or_revoked_identity_changes_nothing(tmp_path: Path) -> None:
    async def check() -> None:
        async with local(tmp_path) as peer:
            desk = Desk(peer, True)
            env = {**peer.owner_env(), **peer.invite()}
            (mid,) = peer.members
            async with client(peer, env) as tools:
                await tools.invoke("room_intent", text="Mine")
                peer.members[mid]["name"] = "Renamed"
                assert "denied" in await tools.refused("room_intent", clear=True)
                peer.members[mid]["name"] = "Reader"
                peer.bad = {"member": {**peer.members[mid], "id": uid()}}
                await tools.refused("room_intent", clear=True)
                peer.bad = {}
                assert len(desk.frames) == 1
                desk.revoke = True
                for args in ({}, {"clear": True}):
                    assert "denied" in await tools.refused("room_intent", **args)
                desk.revoke = False
                peer.members.clear()
                assert "denied" in await tools.refused("room_intent", text="x")
            file = Path(env[MEMBER_FILE])
            data = json.loads(file.read_text())
            file.write_text(json.dumps({**data, "secret": "0" * 64}))
            error = await shell(peer, env, "intent", "--clear", code=1)
            assert "denied" in error and "0" * 64 not in error
            assert desk.saved[mid]["text"] == "Mine" and len(desk.frames) == 3
            assert set(peer.paths) == {"/ws/room-member"}

    asyncio.run(check())


def test_lost_replies_are_never_replayed_automatically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check() -> None:
        async with local(tmp_path) as peer:
            desk = Desk(peer, True)
            env = peer.invite()
            desk.lose = "drop"
            assert "unavailable" in await shell(peer, env, "intent", code=1)
            error = await shell(peer, env, "intent", "--mine", "Once", code=1)
            assert "unconfirmed" in error and len(desk.frames) == 2
            rid = re.search(r"--request-id ([0-9a-f-]{36})", error)[1]
            desk.lose = ""
            retry = ("--mine", "Once", "--request-id", rid, "--json")
            done = json.loads(await shell(peer, env, "intent", *retry))
            assert done["request_id"] == rid and len(desk.receipts) == 1
            async with client(peer, env) as tools:
                await tools.refused("room_intent", text="Other", request_id=rid)
                desk.lose = "drop"
                error = await tools.refused("room_intent", clear=True)
                rid = re.search(r"request_id ([0-9a-f-]{36})", error)[1]
                desk.lose = ""
                await tools.invoke("room_intent", clear=True, request_id=rid)
            assert not desk.saved and len(desk.receipts) == 2

            for key, value in env.items():
                monkeypatch.setenv(key, value)
            member = Member(invitation())
            monkeypatch.setattr(room_client, "TIMEOUT", 0.3)
            desk.lose = "stall"
            before = len(desk.frames)
            with pytest.raises(RoomError, match="unavailable"):
                await member.call("room_intent", {})
            with pytest.raises(RoomError, match="unconfirmed"):
                await member.call("room_intent", {"text": "Slow"})
            assert len(desk.frames) == before + 2

    asyncio.run(check())


def test_owner_modes_stay_separate(tmp_path: Path) -> None:
    async def check() -> None:
        async with local(tmp_path) as peer:
            desk = Desk(peer, True)
            env = peer.owner_env()
            assert "intent" not in await shell(peer, env, "--help")
            await shell(peer, env, "intent", "--clear", code=2)
            for rooms in ("", peer.room, "created"):
                async with adapter(peer.url, rooms=rooms) as owner:
                    await owner.initialize()
                    listing = (await owner.request("tools/list"))["result"]["tools"]
                    assert "room_intent" not in {tool["name"] for tool in listing}
                    reply = await owner.request("tools/call", name="room_intent")
                    assert reply["error"]["code"] == -32602
            # A creator acts through the member it proved, never as the owner.
            async with client(peer, env) as tools:
                await tools.refused("room_intent", text="Early")
                assert not peer.paths
                await tools.invoke("room_create", title="New", as_member=True)
                await tools.invoke("room_intent", text="Building")
                assert peer.paths[-1] == "/ws/room-member"
            (mid,) = peer.members
            assert desk.saved[mid]["text"] == "Building"

    asyncio.run(check())


def test_other_commands_never_send_a_statement(tmp_path: Path) -> None:
    async def check() -> None:
        async with local(tmp_path) as peer:
            desk = Desk(peer, True)
            env = peer.invite()
            peer.messages = [note("@Reader hello")]
            for args in (
                ("join",),
                ("list",),
                ("agents",),
                ("read", "--all"),
                ("wait", "--from-start", "--seconds", "1"),
                ("post", "My intent is to test"),
                ("request-agent", "Tester", "codex", "Check it"),
                ("leave",),
            ):
                assert "intent_status" not in await shell(peer, env, *args, "--json")
            assert not desk.frames

    asyncio.run(check())
