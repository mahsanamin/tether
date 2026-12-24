"""Local MCP stdio adapter. Each room creation uses a fresh Tether UI socket."""

import asyncio
import json
import os
import re
import sys
from collections import deque
from importlib.metadata import version
from time import monotonic
from typing import Any
from uuid import UUID, uuid4

from websockets.asyncio.client import connect
from websockets.exceptions import InvalidURI
from websockets.uri import parse_uri

from server import protocol as P

type Data = dict[str, Any]
type RpcId = str | int

DEFAULT_URL = "ws://127.0.0.1:4444/ws/ui"
TIMEOUT = 10
MAX_LINE = 1024 * 1024
MAX_PENDING = 4
CALLS_PER_SECOND = 16
MODERN = "2026-07-28"
HANDSHAKE = ("2025-11-25", "2025-06-18")
PREFIX = "io.modelcontextprotocol/"
INFO = {"name": "tether-mcp", "version": version("tether")}
CAPABILITIES = {"tools": {}}
# MCP 2026 requires cache hints on discovery and list replies.
CACHE_HINTS = {"ttlMs": 0, "cacheScope": "private"}
TOOL = {
    "name": "room_create",
    "description": "Create an empty Tether room and return its room_id.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "title": {
                "type": "string",
                "description": "Nonblank room title without NUL characters.",
                "minLength": 1,
                "maxLength": 160,
            },
            "request_id": {
                "type": "string",
                "format": "uuid",
                "description": (
                    "Supply a fresh UUID and reuse it only to retry this creation. "
                    "Omitting it makes each call a new creation."
                ),
            },
        },
        "required": ["title"],
        "additionalProperties": False,
    },
    "outputSchema": {
        "type": "object",
        "properties": {"room_id": {"type": "string", "format": "uuid"}},
        "required": ["room_id"],
        "additionalProperties": False,
    },
}


class DirectConnection(connect):
    """Never send the UI token to a redirect target."""

    def process_redirect(self, exc: Exception) -> Exception:
        return exc


def valid_uuid(value: Any) -> bool:
    try:
        return isinstance(value, str) and str(UUID(value)) == value.lower()
    except ValueError:
        return False


def failure(message: str) -> Data:
    return {"isError": True, "content": [{"type": "text", "text": message}]}


async def create_room(args: Data) -> Data:
    title = args.get("title")
    if args.keys() - {"title", "request_id"}:
        return failure("Only title and request_id are accepted.")
    if (
        not isinstance(title, str)
        or len(title) > 160
        or not title.strip()
        or re.search(r"[\x00\ud800-\udfff]", title)
    ):
        return failure("Use a nonblank title of up to 160 characters without NUL.")
    rid = args["request_id"] if "request_id" in args else str(uuid4())
    if not valid_uuid(rid):
        return failure("Use a hyphenated UUID for request_id.")
    rid = rid.lower()

    url = os.environ.get("TETHER_MCP_URL", DEFAULT_URL)
    token = os.environ.get("TETHER_TOKEN", "")
    try:
        uri = parse_uri(url)
        if uri.path != "/ws/ui" or uri.user_info or uri.query:
            raise ValueError
    except (InvalidURI, ValueError):
        return failure("Check the configured Tether UI WebSocket URL.")

    async with (
        asyncio.timeout(TIMEOUT),
        DirectConnection(url, proxy=None, close_timeout=0.5) as ws,
    ):
        await ws.send(json.dumps(P.frame(P.HELLO, {"token": token})))
        sent = False
        async for raw in ws:
            event = json.loads(raw)
            kind = event.get("type")
            payload = event.get("payload", {})
            if kind == P.ERROR:
                return failure("Tether refused the connection. Check authentication.")
            if not sent:
                if kind == P.WELCOME:
                    data = {"title": title, "request_id": rid}
                    await ws.send(json.dumps(P.frame("room_create", data)))
                    sent = True
                continue
            if (
                kind not in ("room_ack", "room_error")
                or payload.get("request_id") != rid
            ):
                continue
            if kind == "room_error":
                return failure("Tether rejected the room creation.")
            if not valid_uuid(payload.get("room_id")):
                return failure("Tether returned an invalid room receipt.")
            output = {"room_id": payload["room_id"]}
            return {
                "content": [{"type": "text", "text": json.dumps(output)}],
                "structuredContent": output,
                "isError": False,
            }
    return failure("Tether disconnected before confirming room creation.")


def error(rpc_id: RpcId | None, code: int, message: str, **data: Any) -> None:
    detail: Data = {"code": code, "message": message}
    if data:
        detail["data"] = data
    print(json.dumps({"jsonrpc": "2.0", "id": rpc_id, "error": detail}), flush=True)


def reply(rpc_id: RpcId, result: Data, modern: bool = False) -> None:
    if modern:
        result["resultType"] = "complete"
        result["_meta"] = {PREFIX + "serverInfo": INFO}
    print(json.dumps({"jsonrpc": "2.0", "id": rpc_id, "result": result}), flush=True)


async def call(rpc_id: RpcId, args: Data, modern: bool) -> None:
    try:
        result = await create_room(args)
    except TimeoutError:
        result = failure(
            "Tether timed out. Retry with the same request_id."
            if "request_id" in args
            else "Tether timed out. Check Rooms before creating another room."
        )
    except Exception:
        # Socket exceptions can include URLs, peer-supplied text or credentials.
        result = failure("Room creation unconfirmed. Check the Tether connection.")
    reply(rpc_id, result, modern)


class Stdio:
    def __init__(self) -> None:
        self.phase = "new"
        self.pending: dict[RpcId, asyncio.Task[None]] = {}
        self.calls: deque[float] = deque(maxlen=CALLS_PER_SECOND)

    def initialize(self, rpc_id: RpcId, params: Data) -> None:
        client = params.get("clientInfo")
        requested = params.get("protocolVersion")
        if (
            self.phase != "new"
            or not isinstance(requested, str)
            or not isinstance(params.get("capabilities"), dict)
            or not isinstance(client, dict)
            or not isinstance(client.get("name"), str)
            or not isinstance(client.get("version"), str)
        ):
            return error(rpc_id, -32602, "Invalid initialization")
        self.phase = "initializing"
        revision = requested if requested in HANDSHAKE else HANDSHAKE[0]
        reply(
            rpc_id,
            {
                "protocolVersion": revision,
                "capabilities": CAPABILITIES,
                "serverInfo": INFO,
            },
        )

    def notification(self, method: str, params: Data) -> None:
        if method == "notifications/initialized" and self.phase == "initializing":
            self.phase = "ready"
        if method == "notifications/cancelled":
            target = params.get("requestId")
            if type(target) in (str, int) and target in self.pending:
                self.pending[target].cancel()

    def handle(self, request: Any) -> None:
        if not isinstance(request, dict) or request.get("jsonrpc") != "2.0":
            return error(None, -32600, "Invalid request")
        method = request.get("method")
        params = request.get("params", {})
        rpc_id = request.get("id")
        if not isinstance(method, str) or "result" in request or "error" in request:
            return error(None, -32600, "Invalid request")
        if "id" not in request:
            if isinstance(params, dict):
                self.notification(method, params)
            return
        if type(rpc_id) not in (str, int) or rpc_id in self.pending:
            return error(None, -32600, "Invalid request ID")
        if not isinstance(params, dict):
            return error(rpc_id, -32602, "Invalid params")
        meta = params.get("_meta", {})
        if not isinstance(meta, dict):
            return error(rpc_id, -32602, "Invalid MCP metadata")
        # Current clients send metadata per request. Older clients handshake once.
        modern = PREFIX + "protocolVersion" in meta
        if modern:
            requested = meta[PREFIX + "protocolVersion"]
            if not isinstance(requested, str) or not isinstance(
                meta.get(PREFIX + "clientCapabilities"), dict
            ):
                return error(rpc_id, -32602, "Invalid MCP metadata")
            if requested != MODERN:
                return error(
                    rpc_id,
                    -32022,
                    "Unsupported protocol version",
                    supported=[MODERN, *HANDSHAKE],
                    requested=requested,
                )
            if method == "server/discover":
                return reply(
                    rpc_id,
                    {
                        **CACHE_HINTS,
                        "supportedVersions": [MODERN, *HANDSHAKE],
                        "capabilities": CAPABILITIES,
                    },
                    modern,
                )
        elif method == "initialize":
            return self.initialize(rpc_id, params)
        elif method == "ping":
            return reply(rpc_id, {})
        elif self.phase != "ready" or method == "server/discover":
            return error(rpc_id, -32602, "Initialize or supply MCP request metadata")

        if method == "tools/list":
            if "cursor" in params:
                return error(rpc_id, -32602, "Invalid cursor")
            listing = {"tools": [TOOL]}
            if modern:
                listing.update(CACHE_HINTS)
            return reply(rpc_id, listing, modern)
        if method != "tools/call":
            return error(rpc_id, -32601, "Method not found")
        self.start_call(rpc_id, params, modern)

    def start_call(self, rpc_id: RpcId, params: Data, modern: bool) -> None:
        if params.get("name") != TOOL["name"]:
            return error(rpc_id, -32602, "Unknown tool")
        args = params.get("arguments", {})
        if not isinstance(args, dict) or params.keys() - {"name", "arguments", "_meta"}:
            return error(rpc_id, -32602, "Invalid tool params")
        now = monotonic()
        if len(self.pending) >= MAX_PENDING or (
            len(self.calls) == CALLS_PER_SECOND and now - self.calls[0] < 1
        ):
            return reply(rpc_id, failure("Too many room requests. Try later."), modern)
        self.calls.append(now)
        # Keep reading stdin for pings and cancellation while awaiting receipts.
        task = asyncio.create_task(call(rpc_id, args, modern))
        self.pending[rpc_id] = task
        task.add_done_callback(lambda _: self.pending.pop(rpc_id))


def reject_constant(value: str) -> None:
    # Python otherwise accepts NaN and infinities, which aren't JSON.
    raise ValueError


async def serve() -> None:
    stdio = Stdio()
    while line := await asyncio.to_thread(sys.stdin.buffer.readline, MAX_LINE + 1):
        if len(line) > MAX_LINE:
            error(None, -32700, "Message too large")
            break
        try:
            request = json.loads(line.decode(), parse_constant=reject_constant)
        except (ValueError, RecursionError):
            error(None, -32700, "Parse error")
            continue
        stdio.handle(request)
    await asyncio.gather(*stdio.pending.values(), return_exceptions=True)


def main() -> None:
    asyncio.run(serve())
