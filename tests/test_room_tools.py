"""Scoped room reads through the installed tether-mcp and tether-room commands."""

import asyncio
import json
import sys
from asyncio.subprocess import PIPE
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import pytest
from test_mcp import META, PRIVATE, TOKEN, Client, adapter, tether
from websockets.asyncio.server import ServerConnection, serve

from cli import room_client
from cli.room_client import RoomError, Scope
from server import main
from server import protocol as P
from server.db import Database

READS = ["room_list", "room_read", "room_agents"]
FIRST, SECOND, HIDDEN, GONE = (str(uuid4()) for _ in range(4))


def message(text: str, author: str = "You") -> dict:
    return {
        "id": str(uuid4()),
        "author": author,
        "agent_id": PRIVATE,
        "text": text,
        "at": "2026-12-23T10:00:00+00:00",
        "future": PRIVATE,
    }


def agent(name: str, state: str = "idle") -> dict:
    private = ("id", "machine", "project", "model", "session", "error", "resume_id")
    return {
        "name": name,
        "provider": "codex",
        "state": state,
        **dict.fromkeys((*private, "question", "terminal", "future"), PRIVATE),
    }


def room(room_id: str, title: str, messages: list, agents: list) -> dict:
    return {
        "id": room_id,
        "title": title,
        "messages": messages,
        "agents": agents,
        # These fixtures replace the loaded rooms after the storage upgrade.
        "members": [],
        "agent_requests": [],
        "future": PRIVATE,
    }


@pytest.fixture
def served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[[Callable[[str], Coroutine]], None]:
    """Run a check against a real server holding two allowed rooms and one private."""

    @asynccontextmanager
    async def start() -> AsyncIterator[str]:
        async with tether(Database(tmp_path / "rooms.db"), monkeypatch) as url:
            await main.hub.rooms._load()
            main.hub.rooms.rooms = [
                room(
                    FIRST,
                    "First",
                    [message(f"m{n}", "scout") for n in range(25)],
                    [agent("scout", "working"), agent("odd", PRIVATE)],
                ),
                room(HIDDEN, PRIVATE, [message(PRIVATE)], [agent(PRIVATE)]),
                room(SECOND, "Second", [], []),
            ]
            yield url

    def run(check: Callable[[str], Coroutine]) -> None:
        async def go() -> None:
            async with asyncio.timeout(30), start() as url:
                await check(url)

        asyncio.run(go())

    return run


async def use(client: Client, name: str, **args: object) -> dict:
    response = await client.request("tools/call", name=name, arguments=args)
    result = response["result"]
    if not result["isError"]:
        assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
        if name != "room_create":
            assert "Untrusted" in result["structuredContent"]["notice"]
    return result


async def refused(client: Client, name: str, **args: object) -> str:
    result = await use(client, name, **args)
    assert result["isError"] and "structuredContent" not in result
    return result["content"][0]["text"]


async def tools(client: Client) -> dict[str, dict]:
    listing = await client.request("tools/list")
    return {tool["name"]: tool for tool in listing["result"]["tools"]}


async def command(url: str, *args: str, rooms: str = "") -> tuple[int, str, str]:
    process = await asyncio.create_subprocess_exec(
        Path(sys.executable).with_name("tether-room"),
        *args,
        env={"TETHER_MCP_URL": url, "TETHER_TOKEN": TOKEN, "TETHER_MCP_ROOMS": rooms},
        stdout=PIPE,
        stderr=PIPE,
    )
    out, err = await asyncio.wait_for(process.communicate(), 10)
    assert TOKEN.encode() not in out + err and PRIVATE.encode() not in out + err
    return process.returncode, out.decode(), err.decode()


def test_reads_are_off_by_default_and_bad_scope_refuses_to_start(served) -> None:
    async def check(url: str) -> None:
        for unset in (None, "", " "):
            async with adapter(url, rooms=unset) as client:
                await client.initialize()
                assert list(await tools(client)) == ["room_create"]
                for name in READS:
                    denied = await client.request("tools/call", name=name, arguments={})
                    assert denied["error"]["code"] == -32602
        for bad in ("*", "all", "Created", f"{FIRST},", FIRST.replace("-", ""), "a b"):
            process = await asyncio.create_subprocess_exec(
                Path(sys.executable).with_name("tether-mcp"),
                env={"TETHER_MCP_URL": url, "TETHER_MCP_ROOMS": bad},
                stdin=PIPE,
                stdout=PIPE,
                stderr=PIPE,
            )
            out, err = await asyncio.wait_for(process.communicate(), 5)
            assert process.returncode == 1 and not out
            assert b"TETHER_MCP_ROOMS" in err and b"Traceback" not in err

    served(check)


def test_only_allowed_rooms_and_fields_are_visible(served) -> None:
    async def check(url: str) -> None:
        web = url.replace("ws://", "http://").removesuffix("ws/ui")
        scope = f"{FIRST.upper()}, {SECOND},{GONE}"
        # Client.read fails if any reply contains the PRIVATE marker or the token.
        async with adapter(url, rooms=scope) as client:
            await client.initialize()
            catalog = await tools(client)
            assert list(catalog) == ["room_create", *READS]
            for name in READS:
                assert catalog[name]["annotations"] == {"readOnlyHint": True}
                assert catalog[name]["inputSchema"]["additionalProperties"] is False
                assert "untrusted" in catalog[name]["description"]
            listed = (await use(client, "room_list"))["structuredContent"]
            assert listed["rooms"] == [
                {"room_id": i, "title": t, "link": f"{web}#room={i}"}
                for i, t in ((FIRST, "First"), (SECOND, "Second"))
            ]
            roster = (await use(client, "room_agents", room_id=FIRST.upper()))[
                "structuredContent"
            ]
            assert roster["link"] == f"{web}#room={FIRST}" and not roster["truncated"]
            assert roster["agents"] == [
                {"name": "scout", "provider": "codex", "state": "working"},
                {"name": "odd", "provider": "codex", "state": "unknown"},
            ]
            for name in ("room_read", "room_agents"):
                answers = {
                    await refused(client, name, room_id=room_id)
                    for room_id in (HIDDEN, str(uuid4()), GONE)
                }
                assert answers == {room_client.NO_ROOM}
            # Deleting an allowed room makes it look like any other unknown room.
            main.hub.rooms.rooms.pop(0)
            assert await refused(client, "room_read", room_id=FIRST) in answers
            # The stateless protocol sees the same scope.
            modern = await client.request(
                "tools/call", _meta=META, name="room_list", arguments={}
            )
            assert modern["result"]["resultType"] == "complete"
            (only,) = modern["result"]["structuredContent"]["rooms"]
            assert only["room_id"] == SECOND

    served(check)


def test_pages_cursors_and_strict_arguments(served) -> None:
    async def check(url: str) -> None:
        history = main.hub.rooms.rooms[0]["messages"]
        async with adapter(url, rooms=f"{FIRST},{SECOND}") as client:
            await client.initialize()
            seen, query = [], {}
            for size in (10, 10, 5):
                page = (await use(client, "room_read", room_id=FIRST, **query))[
                    "structuredContent"
                ]
                assert len(page["messages"]) == size
                seen = page["messages"] + seen
                query = {"cursor": page["next_cursor"]}
                # New messages never shift older pages.
                history.append(message("later"))
            assert page["next_cursor"] is None
            assert [m["text"] for m in seen] == [f"m{n}" for n in range(25)]
            assert set(seen[0]) == set(
                ["message_id", "author", "at", "text", "truncated", "link"]
            )
            target = f"/#room={FIRST}&m={history[0]['id']}"
            assert seen[0]["link"].endswith(target)
            empty = await use(client, "room_read", room_id=SECOND)
            assert empty["structuredContent"]["messages"] == []
            assert empty["structuredContent"]["next_cursor"] is None

            expired = await refused(
                client, "room_read", room_id=SECOND, cursor=history[0]["id"]
            )
            assert "Cursor expired" in expired
            for bad in (
                {},
                {"room_id": None},
                {"room_id": "*"},
                {"room_id": FIRST, "limit": 0},
                {"room_id": FIRST, "limit": 21},
                {"room_id": FIRST, "limit": True},
                {"room_id": FIRST, "limit": "5"},
                {"room_id": FIRST, "cursor": None},
                {"room_id": FIRST, "cursor": "0"},
                {"room_id": FIRST, "url": url},
                {"room_id": FIRST, "rooms": HIDDEN},
            ):
                await refused(client, "room_read", **bad)
            await refused(client, "room_agents", room_id=FIRST, limit=1)
            await refused(client, "room_list", room_id=FIRST)
            odd = await client.request("tools/call", name=["room_list"], arguments={})
            assert odd["error"]["code"] == -32602

    served(check)


def test_created_grants_only_new_rooms_to_this_process(served) -> None:
    async def check(url: str) -> None:
        # A receipt left by another client's earlier creation.
        old = str(uuid4())
        async with adapter(url) as other:
            await other.initialize()
            theirs = (await other.create(title="Theirs", request_id=old))[
                "structuredContent"
            ]["room_id"]
            await other.create(title="Not granted")
        async with adapter(url, rooms="created") as client:
            await client.initialize()
            catalog = await tools(client)
            assert list(catalog) == ["room_create", *READS]
            assert "Omit request_id" in catalog["room_create"]["description"]
            assert (await use(client, "room_list"))["structuredContent"]["rooms"] == []
            # Replays and fresh caller IDs still work, but grant nothing.
            replay = await use(client, "room_create", title="x", request_id=old)
            assert replay["structuredContent"] == {"room_id": theirs}
            await use(client, "room_create", title="x", request_id=str(uuid4()))
            await refused(client, "room_read", room_id=theirs)
            assert (await use(client, "room_list"))["structuredContent"]["rooms"] == []
            made = await use(client, "room_create", title="Mine")
            mine = made["structuredContent"]["room_id"]
            listed = (await use(client, "room_list"))["structuredContent"]["rooms"]
            assert [r["room_id"] for r in listed] == [mine]
            await use(client, "room_read", room_id=mine)
        async with adapter(url, rooms="created") as later:
            await later.initialize()
            assert await refused(later, "room_read", room_id=mine) == (
                room_client.NO_ROOM
            )
        # Without the created option an allowed list does not grow.
        async with adapter(url, rooms=FIRST) as client:
            await client.initialize()
            made = await use(client, "room_create", title="Not listed")
            await refused(client, "room_read", **made["structuredContent"])

    served(check)


def test_large_history_is_bounded(served, monkeypatch: pytest.MonkeyPatch) -> None:
    async def check(url: str) -> None:
        rooms = main.hub.rooms.rooms
        rooms[0]["messages"] = [message("x" * 65536) for _ in range(40)]
        rooms[0]["messages"][-1]["text"] = "\ud800" + "\N{SNAKE}" * 9000
        rooms[0]["agents"] = [agent(f"a{n}") for n in range(60)]
        async with adapter(url, rooms=FIRST) as client:
            await client.initialize()
            result = await use(client, "room_read", room_id=FIRST, limit=20)
            page = result["structuredContent"]
            assert len(page["messages"]) == 3 and page["next_cursor"]
            assert all(m["truncated"] for m in page["messages"])
            newest = page["messages"][-1]["text"]
            assert newest == "\ufffd" + "\N{SNAKE}" * 7999
            roster = await use(client, "room_agents", room_id=FIRST)
            assert len(roster["structuredContent"]["agents"]) == 50
            assert roster["structuredContent"]["truncated"]
        monkeypatch.setenv("TETHER_MCP_URL", url)
        monkeypatch.setenv("TETHER_TOKEN", TOKEN)
        monkeypatch.setattr(room_client, "MAX_SNAPSHOT", 2**20)
        with pytest.raises(RoomError, match="more room data than the limit"):
            await room_client.list_rooms({}, Scope(frozenset({FIRST})))

    served(check)


def test_auth_timeout_cancellation_and_malformed_peers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def check() -> None:
        waiting = asyncio.Event()
        reply: list[str] = []

        async def peer(ws: ServerConnection) -> None:
            await ws.recv()
            await ws.send(json.dumps(P.frame("welcome", {"sessions": [PRIVATE]})))
            assert json.loads(await ws.recv())["type"] == "rooms_list"
            waiting.set()
            for raw in reply:
                await ws.send(raw)
            await ws.wait_closed()

        async with serve(peer, "127.0.0.1", 0) as server:
            url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/ws/ui"
            async with adapter(url, rooms=FIRST) as client:
                await client.initialize()
                # Refused before any connection.
                await refused(client, "room_read", room_id=HIDDEN)
                assert not waiting.is_set()
                params = {"name": "room_list", "arguments": {}}
                client.send("tools/call", id="stop", params=params)
                await asyncio.wait_for(waiting.wait(), 3)
                assert (await client.request("ping"))["result"] == {}
                client.send("notifications/cancelled", params={"requestId": "stop"})
                assert (await client.request("ping"))["result"] == {}
                # The cancelled read must release the snapshot lock.
                for raw in (
                    PRIVATE,
                    json.dumps(P.frame("rooms_state", {PRIVATE: 1})),
                    json.dumps(P.frame("rooms_state", {"rooms": [{"id": FIRST}]})),
                ):
                    reply[:] = [raw]
                    text = await refused(client, "room_list")
                    assert text.startswith("Rooms unavailable")
                reply[:] = [json.dumps(P.frame("error", {"message": PRIVATE}))]
                assert "auth" in await refused(client, "room_list")
            reply.clear()
            monkeypatch.setenv("TETHER_MCP_URL", url)
            monkeypatch.setattr(room_client, "TIMEOUT", 0.25)
            with pytest.raises(RoomError, match="timed out"):
                await room_client.list_rooms({}, Scope(frozenset({FIRST})))

    asyncio.run(check())


def test_wrong_token_is_refused(served) -> None:
    async def check(url: str) -> None:
        async with adapter(url, "wrong", rooms=FIRST) as client:
            await client.initialize()
            for name, args in zip(
                READS, ({}, {"room_id": FIRST}, {"room_id": FIRST}), strict=True
            ):
                assert "auth" in await refused(client, name, **args)

    served(check)


def test_links_follow_the_configured_address(monkeypatch: pytest.MonkeyPatch) -> None:
    for url, web in (
        ("wss://tether.example.com/ws/ui", "https://tether.example.com/"),
        ("ws://[::1]:4444/ws/ui", "http://[::1]:4444/"),
    ):
        monkeypatch.setenv("TETHER_MCP_URL", url)
        assert room_client.room_link(FIRST) == f"{web}#room={FIRST}"
    monkeypatch.setenv("TETHER_MCP_URL", f"wss://me:{TOKEN}@tether.example.com/ws/ui")
    with pytest.raises(RoomError) as caught:
        room_client.room_link(FIRST)
    assert TOKEN not in str(caught.value)


def test_command_line(served) -> None:
    async def check(url: str) -> None:
        history = main.hub.rooms.rooms[0]["messages"]
        history.append(message("one\r\ntwo\x1b[2J\u202e", "bad\nname"))
        web = url.replace("ws://", "http://").removesuffix("ws/ui")

        code, out, _ = await command(url, "list", rooms=f"{FIRST},{SECOND}")
        assert code == 0 and out.startswith("Untrusted")
        assert "First" in out and f"{web}#room={SECOND}" in out
        code, out, _ = await command(url, "read", FIRST, "--limit", "2", rooms=FIRST)
        assert code == 0 and "bad name" in out
        assert "    one\n    two\ufffd[2J\ufffd\n" in out
        cursor = history[-2]["id"]
        assert f"--cursor {cursor}" in out
        code, out, _ = await command(
            url, "read", FIRST, "--cursor", cursor, "--json", rooms=FIRST
        )
        page = json.loads(out)
        assert code == 0 and page["messages"][-1]["text"] == "m23"
        code, out, _ = await command(url, "agents", FIRST, rooms=FIRST)
        assert code == 0 and "scout  codex  working" in out

        code, out, _ = await command(url, "create", "From a shell", "--json")
        made = json.loads(out)
        assert code == 0 and made["link"] == f"{web}#room={made['room_id']}"
        for args, rooms in (
            (("read", HIDDEN), FIRST),
            (("list",), ""),
            (("list",), "created"),
            (("list",), "*"),
            (("create", " "), ""),
        ):
            code, out, err = await command(url, *args, rooms=rooms)
            assert code == 1 and not out and err.startswith("tether-room: ")
        assert (await command(url, "send", FIRST, rooms=FIRST))[0] == 2

    served(check)

    async def offline() -> None:
        rid = str(uuid4())
        code, _, err = await command(
            "ws://127.0.0.1:1/ws/ui", "create", "Offline", "--request-id", rid
        )
        assert code == 1 and f"--request-id {rid}" in err

    asyncio.run(offline())
