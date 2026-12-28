"""Use only the running, same-user Codex daemon. Never start or resume a thread."""

import asyncio
import json
import logging
import os
import stat
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from websockets.asyncio.client import ClientConnection, unix_connect
from websockets.exceptions import WebSocketException

from cli.live_sessions import Conversation, owned
from cli.room_client import unique_fields, valid_uuid


def _daemon() -> tuple[Path, tuple]:
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    directory = home / "app-server-control"
    owned(directory, stat.S_IFDIR, private=True)
    # Codex can use an owner-only short path when the home path is long.
    path = (directory / "app-server-control.sock").resolve(strict=True)
    owned(path.parent, stat.S_IFDIR, private=True)
    info = owned(path, stat.S_IFSOCK, private=True)
    return path, (info.st_dev, info.st_ino, info.st_ctime_ns)


async def _request(
    ws: ClientConnection, rid: int, method: str, **params: object
) -> dict:
    await ws.send(json.dumps(dict(id=rid, method=method, params=params)))
    while True:
        data = json.loads(await ws.recv(), object_pairs_hook=unique_fields)
        if not isinstance(data, dict):
            raise ValueError
        if data.get("id") == rid:
            if "error" in data or not isinstance(data.get("result"), dict):
                raise ValueError
            return data["result"]


@asynccontextmanager
async def _connection(path: Path) -> AsyncIterator[ClientConnection]:
    # The daemon may include a preview in metadata responses. Never log frames.
    logger = logging.Logger("tether.local.codex")
    logger.disabled = True
    async with unix_connect(
        str(path), max_size=2**20, close_timeout=0.2, logger=logger
    ) as ws:
        await _request(
            ws,
            1,
            "initialize",
            clientInfo=dict(name="tether", title="Tether", version="1"),
            capabilities={"experimentalApi": True},
        )
        await ws.send(json.dumps(dict(method="initialized")))
        yield ws


def _thread(data: dict, path: Path, instance: tuple) -> Conversation:
    sid, cwd, updated = data["id"], data["cwd"], data["updatedAt"]
    name, status = data.get("name"), data.get("status")
    if (
        not valid_uuid(sid)
        or not isinstance(cwd, str)
        or not cwd.startswith("/")
        or type(updated) is not int
        or data.get("source") != "cli"
        or data.get("parentThreadId")
        or data.get("ephemeral")
        or data.get("canAcceptDirectInput") is False
        or not isinstance(status, dict)
        or status.get("type") not in ("idle", "active")
    ):
        raise ValueError
    return Conversation(
        "codex",
        sid,
        name.strip() if isinstance(name, str) and name.isprintable() else "",
        cwd,
        "idle" if status["type"] == "idle" else "busy",
        updated,
        path,
        instance,
    )


async def codex_sessions() -> list[Conversation]:
    try:
        path, instance = await asyncio.to_thread(_daemon)
        async with asyncio.timeout(3), _connection(path) as ws:
            loaded = await _request(ws, 2, "thread/loaded/list", limit=100)
            ids = loaded["data"]
            if (
                not isinstance(ids, list)
                or not 0 < len(ids) <= 100
                or not all(map(valid_uuid, ids))
            ):
                return []
            result = await _request(
                ws,
                3,
                "thread/list",
                includedThreadIds=ids,
                limit=100,
                sourceKinds=["cli"],
                archived=False,
                useStateDbOnly=True,
            )
            rows = []
            for item in result["data"]:
                if isinstance(item, dict) and item.get("id") in ids:
                    try:
                        rows.append(_thread(item, path, instance))
                    except (KeyError, ValueError, TypeError):
                        continue
            return rows
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        RuntimeError,
        RecursionError,
        WebSocketException,
    ):
        return []


async def queue(session: Conversation, mid: str, invitation: str) -> None:
    path, instance = await asyncio.to_thread(_daemon)
    if instance != session.instance or path != session.socket:
        raise ValueError
    async with _connection(path) as ws:
        loaded = await _request(ws, 2, "thread/loaded/list", limit=100)
        if (
            not isinstance(loaded.get("data"), list)
            or loaded["data"].count(session.session_id) != 1
        ):
            raise ValueError
        result = await _request(
            ws, 3, "thread/read", threadId=session.session_id, includeTurns=False
        )
        current = _thread(result["thread"], path, instance)
        if current.id != session.id or current.cwd != session.cwd:
            raise ValueError
        # Same protocol as codex queue, no CLI arguments, resume, turn, or tool grants.
        result = await _request(
            ws,
            4,
            "thread/queue/add",
            threadId=session.session_id,
            clientUserMessageId=mid,
            input=[dict(type="text", text=invitation)],
        )
        if result["queuedSubmission"]["clientUserMessageId"] != mid:
            raise ValueError
