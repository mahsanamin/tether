"""Drive the installed stdio command with an isolated Tether and scripted peers."""

import asyncio
import json
import socket
import sys
from asyncio.subprocess import PIPE, Process
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import uvicorn
from websockets.asyncio.client import connect
from websockets.asyncio.server import ServerConnection, serve
from websockets.http11 import Request, Response

from cli import room_client, tether_mcp
from cli.room_client import Scope
from server import main
from server import protocol as P
from server.db import Database
from server.hub import Hub

TOKEN = "fixture-token-only"
PRIVATE = "unrelated-private-data"
META = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientCapabilities": {},
}


class Client:
    def __init__(self, process: Process) -> None:
        self.process = process
        self.seq = 0

    def send(self, method: str, **fields: object) -> None:
        message = {"jsonrpc": "2.0", "method": method, **fields}
        self.process.stdin.write(json.dumps(message).encode() + b"\n")

    async def read(self) -> dict:
        raw = await asyncio.wait_for(self.process.stdout.readline(), 3)
        assert TOKEN.encode() not in raw and PRIVATE.encode() not in raw
        response = json.loads(raw)
        assert response["jsonrpc"] == "2.0"
        return response

    async def request(self, method: str, **params: object) -> dict:
        self.seq += 1
        self.send(method, id=self.seq, params=params)
        response = await self.read()
        assert response["id"] == self.seq
        return response

    async def initialize(self, revision: str = "2025-11-25") -> None:
        response = await self.request(
            "initialize",
            protocolVersion=revision,
            capabilities={},
            clientInfo={"name": "fixture", "version": "1"},
        )
        result = response["result"]
        assert result["protocolVersion"] == revision
        assert result["serverInfo"]["name"] == "tether-mcp"
        assert result["capabilities"] == {"tools": {}}
        self.send("notifications/initialized")

    async def create(self, **args: object) -> dict:
        response = await self.request("tools/call", name="room_create", arguments=args)
        return response["result"]


@asynccontextmanager
async def adapter(
    url: str, token: str = TOKEN, rooms: str | None = None
) -> AsyncIterator[Client]:
    env = {"TETHER_MCP_URL": url, "TETHER_TOKEN": token}
    if rooms is not None:
        env["TETHER_MCP_ROOMS"] = rooms
    process = await asyncio.create_subprocess_exec(
        Path(sys.executable).with_name("tether-mcp"),
        env=env,
        limit=2**20,
        stdin=PIPE,
        stdout=PIPE,
        stderr=PIPE,
    )
    try:
        yield Client(process)
        process.stdin.close()
        assert await asyncio.wait_for(process.wait(), 3) == 0
        assert not await process.stdout.read()  # no unsolicited replies
        assert not await process.stderr.read()
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


@asynccontextmanager
async def tether(db: Database, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[str]:
    hub = Hub(db)
    hub.auth_token = TOKEN
    monkeypatch.setattr(main, "hub", hub)
    monkeypatch.setattr(main, "db", db)
    config = uvicorn.Config(main.app, log_level="error", ws="websockets-sansio")
    server = uvicorn.Server(config)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    await asyncio.sleep(0.01)
            yield f"ws://127.0.0.1:{sock.getsockname()[1]}/ws/ui"
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 5)


def test_create_broadcast_retry_and_auth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check() -> None:
        db = Database(tmp_path / "rooms.db")
        rid = str(uuid4())
        title = "Review 🐍"
        async with (
            tether(db, monkeypatch) as url,
            connect(url, proxy=None) as browser,
            asyncio.timeout(10),
        ):
            await browser.send(json.dumps(P.frame(P.HELLO, {"token": TOKEN})))
            assert json.loads(await browser.recv())["type"] == "welcome"
            async with adapter(url, "wrong") as refused:
                await refused.initialize()
                failed = await refused.create(title="Denied")
                assert failed["isError"] and "auth" in failed["content"][0]["text"]

            async with adapter(url) as client:
                await client.initialize()
                listing = await client.request("tools/list")
                assert "ttlMs" not in listing["result"]
                assert "cacheScope" not in listing["result"]
                (tool,) = listing["result"]["tools"]
                assert tool["name"] == "room_create"
                schema = tool["inputSchema"]
                assert schema["required"] == ["title"]
                assert set(schema["properties"]) == {"title", "request_id"}
                assert schema["additionalProperties"] is False
                created = await client.create(title=title, request_id=rid.upper())
                snapshot = json.loads(await browser.recv())
                assert snapshot["type"] == "rooms_state"
                (room,) = snapshot["payload"]["rooms"]
                assert (
                    room["title"] == title
                    and not room["agents"]
                    and not room["messages"]
                )
                expected = {"room_id": room["id"]}
                assert created["structuredContent"] == expected
                assert json.loads(created["content"][0]["text"]) == expected
                assert not created["isError"]

        # Restart both sides with the same database and a different MCP revision.
        async with tether(db, monkeypatch) as url, adapter(url) as client:
            found = await client.request("server/discover", _meta=META)
            assert found["result"]["capabilities"] == {"tools": {}}
            assert "2026-07-28" in found["result"]["supportedVersions"]
            listed = await client.request("tools/list", _meta=META)
            assert listed["result"]["tools"] == [tool]
            for catalog in (found, listed):
                assert catalog["result"]["resultType"] == "complete"
                assert catalog["result"]["ttlMs"] == 0
                assert catalog["result"]["cacheScope"] == "private"
            missing = await client.request("tools/list")
            assert missing["error"]["code"] == -32602
            retried = await client.request(
                "tools/call",
                _meta=META,
                name="room_create",
                arguments={"request_id": rid, "title": "Already saved"},
            )
            assert retried["result"]["resultType"] == "complete"
            assert retried["result"]["structuredContent"] == expected
            rows = await db.conn.execute_fetchall(
                "SELECT kind,id,body FROM room_records"
            )
            assert len(rows) == 2
            stored = {row["kind"]: row for row in rows}
            assert stored["receipt"]["id"] == rid
            # The owner view derives these lists from current membership.
            # A new room has no members and stores none of the lists.
            assert room.pop("member_progress", []) == []
            assert room.pop("member_waits", []) == []
            assert room.pop("member_intents", []) == []
            assert json.loads(stored["room"]["body"]) == room
            assert not await db.conn.execute_fetchall("SELECT * FROM tasks")
            assert not await db.conn.execute_fetchall("SELECT * FROM messages")
            assert not main.hub.rooms.runs and not main.hub.term.streams

    asyncio.run(check())


def test_only_matching_receipts_and_no_other_frames() -> None:
    async def check() -> None:
        room_id = str(uuid4())
        seen = []

        async def peer(ws: ServerConnection) -> None:
            frames = []
            seen.append(frames)
            async for raw in ws:
                event = json.loads(raw)
                frames.append((event["type"], event["payload"]))
                if event["type"] == "hello":
                    await ws.send(
                        json.dumps(P.frame("welcome", {"sessions": [PRIVATE]}))
                    )
                    continue
                rid = event["payload"]["request_id"]
                wrong = {"request_id": str(uuid4()), "room_id": str(uuid4())}
                for kind in ("rooms_state", "room_error", "room_ack"):
                    await ws.send(json.dumps(P.frame(kind, {**wrong, "data": PRIVATE})))
                kind = "room_ack" if len(seen) < 3 else "room_error"
                ack = {"request_id": rid, "room_id": room_id, "message": PRIVATE}
                if len(seen) == 2:
                    ack["room_id"] = PRIVATE
                await ws.send(json.dumps(P.frame(kind, ack)))

        async with serve(peer, "127.0.0.1", 0) as server:
            url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/ws/ui"
            async with adapter(url) as client:
                await client.initialize()
                result = await client.create(title=PRIVATE)
                assert result["structuredContent"] == {"room_id": room_id}
                assert (await client.create(title=PRIVATE))["isError"]
                assert (await client.create(title=PRIVATE))["isError"]
        assert len(seen) == 3
        ids = set()
        for hello, create in seen:
            assert hello == ("hello", {"token": TOKEN})
            rid = create[1]["request_id"]
            assert create == ("room_create", {"request_id": rid, "title": PRIVATE})
            ids.add(UUID(rid))
        assert len(ids) == 3

    asyncio.run(check())


def test_timeout_and_cancellation(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def check() -> None:
        waiting = asyncio.Event()

        async def silent(ws: ServerConnection) -> None:
            await ws.recv()
            await ws.send(json.dumps(P.frame("welcome")))
            await ws.recv()
            waiting.set()
            await ws.wait_closed()

        async with serve(silent, "127.0.0.1", 0) as server:
            url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/ws/ui"
            monkeypatch.setenv("TETHER_MCP_URL", url)
            monkeypatch.setenv("TETHER_TOKEN", TOKEN)
            monkeypatch.setattr(room_client, "TIMEOUT", 0.25)
            await asyncio.wait_for(
                tether_mcp.call(1, "room_create", {"title": "Test"}, False, Scope()), 2
            )
            result = json.loads(capsys.readouterr().out)["result"]
            assert waiting.is_set() and result["isError"]
            assert "timed out" in result["content"][0]["text"]
            waiting.clear()
            async with adapter(url) as client:
                await client.initialize()
                params = {"name": "room_create", "arguments": {"title": "Test"}}
                client.send("tools/call", id="cancel-me", params=params)
                await asyncio.wait_for(waiting.wait(), 2)
                assert (await client.request("ping"))["result"] == {}
                client.send(
                    "notifications/cancelled", params={"requestId": "cancel-me"}
                )

    asyncio.run(check())


def test_redirect_cannot_receive_token() -> None:
    async def check() -> None:
        paths = []

        def redirect(ws: ServerConnection, request: Request) -> Response:
            paths.append(request.path)
            response = ws.respond(302, PRIVATE)
            response.headers["Location"] = f"/{PRIVATE}"
            return response

        async with serve(
            ServerConnection.wait_closed, "127.0.0.1", 0, process_request=redirect
        ) as server:
            url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/ws/ui"
            async with adapter(url) as client:
                await client.initialize()
                assert (await client.create(title="Test"))["isError"]
            for invalid in (
                url.replace("://", f"://operator:{TOKEN}@"),
                url + "?token=" + TOKEN,
                url.replace("/ui", "/terminal"),
                "bad-url-" + PRIVATE,
            ):
                async with adapter(invalid) as client:
                    await client.initialize()
                    assert (await client.create(title="Test"))["isError"]
        assert paths == ["/ws/ui"]

    asyncio.run(check())


def test_invalid_requests_never_connect() -> None:
    async def check() -> None:
        connections = []

        async def unexpected(ws: ServerConnection) -> None:
            connections.append(ws)

        async with serve(unexpected, "127.0.0.1", 0) as server:
            url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/ws/ui"
            async with adapter(url) as client:
                client.process.stdin.write(b"not JSON\n")
                assert (await client.read())["error"]["code"] == -32700
                args = {"name": "room_create", "arguments": {"title": "No"}}
                assert "error" in await client.request("tools/call", **args)
                assert "error" in await client.request("initialize")
                invalid = {**META, "io.modelcontextprotocol/protocolVersion": "other"}
                bad = await client.request("tools/call", _meta=invalid, **args)
                assert bad["error"]["code"] == -32022
                await client.initialize("2025-06-18")
                client.send("tools/call", params=args)  # notifications cannot mutate
                client.send("tools/call", params=args, id=True)
                assert (await client.read())["error"]["code"] == -32600
                client.send("tools/call", params=args, id="bad", result={})
                assert (await client.read())["error"]["code"] == -32600
                client.send("tools/call", params=args, id=float("nan"))
                assert (await client.read())["error"]["code"] == -32700
                assert "error" in await client.request("tools/list", cursor="other")
                assert "error" in await client.request("tools/call", **args, url=url)
                assert "error" in await client.request("room_create", title="No")
                assert "error" in await client.request("tools/call", name="room_send")
                for fields in [
                    {},
                    {"title": None},
                    {"title": " \t"},
                    {"title": "\x00"},
                    {"title": "x" * 161},
                    {"title": "\ud800"},
                    {"title": "No", "request_id": None},
                    {"title": "No", "request_id": uuid4().hex},
                    {"title": "No", "url": url},
                    {"title": "No", "token": TOKEN},
                    {"title": "No", "command": PRIVATE},
                ]:
                    assert (await client.create(**fields))["isError"]
                assert (await client.request("ping"))["result"] == {}
        assert not connections

    asyncio.run(check())
