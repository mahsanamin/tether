"""Narrow native Zellij 0.43.1 client for one scoped tab stream.

The CLI's attach index selects a session. The local AttachClient message
can select a terminal pane in a tab for just this client. Keep the small
MessagePack subset here, version gated by zellij_tabs. Never accept an
action name, client ID, command, path or config from a browser.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from server.protocol import MAX_SESSION_TABS

VERSION = "0.43.1"
LIMIT = 4 * 1024 * 1024
# The release build sends a two-element tuple of message and error context.
_CONTEXT = b"\x91\x96" + b"\xa5Empty" * 6


def _encode(value: object) -> bytes:
    """Encode only the fixed shapes used below. Strings are length delimited."""
    if value is None:
        return b"\xc0"
    if isinstance(value, bool):
        return b"\xc3" if value else b"\xc2"
    if isinstance(value, int):
        return b"\xce" + value.to_bytes(4)
    if isinstance(value, str):
        raw = value.encode()
        return b"\xdb" + len(raw).to_bytes(4) + raw
    if isinstance(value, list) and len(value) < 16:
        return bytes([0x90 + len(value)]) + b"".join(map(_encode, value))
    if isinstance(value, dict) and len(value) <= 1:
        return bytes([0x80 + len(value)]) + b"".join(
            _encode(k) + _encode(v) for k, v in value.items()
        )
    raise ValueError("Unsupported Zellij message")


def _frame(message: object) -> bytes:
    return b"\x92" + _encode(message) + _CONTEXT


def _attach(rows: int, cols: int, pane: int | None) -> bytes:
    # ClientAttributes needs a palette even when the session draws its own
    # theme. No keybindings, user config, plugins or startup actions.
    colors = [{"EightBit": c} for c in (255, 16, 166, 51, 154, 201)]
    palette = [colors] * 9 + [None] + [colors] * 4 + [(colors * 2)[:10]]
    attrs = [[rows, cols], [palette, False, False]]
    config = [
        {},
        {},
        {},
        [{}],
        [[False, False]],
        [{}],
        [],
        ["monospace", None, False, None, None, False],
    ]
    target = [pane, False] if pane is not None else None  # terminal, never plugin
    return _frame({"AttachClient": [attrs, config, {}, None, target, False]})


async def _length(
    reader: asyncio.StreamReader, tag: int, *, array: bool = False
) -> int:
    start, last, extended = (
        (0x90, 0xA0, {0xDC: 2, 0xDD: 4})
        if array
        else (0xA0, 0xC0, {0xD9: 1, 0xDA: 2, 0xDB: 4})
    )
    if start <= tag < last:
        return tag - start
    if tag not in extended:
        raise ValueError("Unknown message length")
    return int.from_bytes(await reader.readexactly(extended[tag]))


async def _string(reader: asyncio.StreamReader, limit: int = LIMIT) -> bytes:
    length = await _length(reader, (await reader.readexactly(1))[0])
    if length > limit:
        raise ValueError("Oversize Zellij message")
    return await reader.readexactly(length)


async def _receive(reader: asyncio.StreamReader) -> bytes | list[str] | None:
    """Consume complete records. Never scan terminal content for boundaries."""
    start = await reader.readexactly(2)
    result: bytes | list[str] | None
    if start == b"\x92\x81":
        kind = await _string(reader, 16)
        if kind == b"Render":
            result = await _string(reader)
        elif kind == b"Log":
            count = await _length(reader, (await reader.readexactly(1))[0], array=True)
            if count > MAX_SESSION_TABS:
                raise ValueError("Too many Zellij tabs")
            remaining = LIMIT
            result = []
            for _ in range(count):
                data = await _string(reader, min(65536, remaining))
                remaining -= len(data)
                result.append(data.decode())
        else:
            # This includes exit, rename, session switch and config requests.
            raise ValueError("Zellij session changed")
    elif start == b"\x92\xb1" and await reader.readexactly(17) == b"QueryTerminalSize":
        # Broadcast after a layout change. The viewer already reports its
        # size on attach and resize. This carries no input or output.
        result = None
    elif start == b"\x92\xb2" and await reader.readexactly(18) == b"UnblockInputThread":
        result = None
    else:
        raise ValueError("Unexpected Zellij event")
    if await reader.readexactly(len(_CONTEXT)) != _CONTEXT:
        raise ValueError("Unknown Zellij context")
    return result


class Connection:
    """One connection. Only this client's verified input is ever forwarded."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.output = bytearray()
        self.changed = asyncio.Event()
        self._answers: asyncio.Queue[list[str] | None] = asyncio.Queue(2)
        self._requests = asyncio.Lock()
        self.closed = False
        # Startup uses the shared attachment deadline. After verification
        # each live query is bounded separately.
        self.query_timeout: float | None = None

    async def __aenter__(self) -> Connection:
        reader, self.writer = await asyncio.open_unix_connection(self.path)
        self._task = asyncio.create_task(self._read(reader))
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.close()
        await asyncio.gather(self._task, return_exceptions=True)

    def close(self) -> None:
        if not self.closed:
            self.writer.write(self.goodbye)
            self.writer.close()
            self._task.cancel()
            self.closed = True
            self.changed.set()

    async def _read(self, reader: asyncio.StreamReader) -> None:
        try:
            while True:
                data = await self.receive(reader)
                if isinstance(data, list):
                    self._answers.put_nowait(data)
                elif data:
                    if len(self.output) + len(data) > LIMIT:
                        break
                    self.output.extend(data)
                    self.changed.set()
        except (ValueError, OSError, EOFError, asyncio.QueueFull):
            pass
        finally:
            if not self._answers.full():
                self._answers.put_nowait(None)
            self.close()

    async def _query(self, request: bytes) -> list[str]:
        async with self._requests, asyncio.timeout(self.query_timeout):
            if self.closed:
                raise OSError("Closed Zellij connection")
            self.writer.write(request)
            await self.writer.drain()
            reply = await self._answers.get()
            if self.closed or reply is None:
                raise OSError("No Zellij response")
            return reply

    async def render(self) -> bytes:
        await self.changed.wait()
        self.changed.clear()
        if self.closed:
            raise OSError("Zellij session closed")
        data = bytes(self.output)
        self.output.clear()
        return data

    async def clients(self) -> dict[int, int]:
        # Ignore the running command. It is private and cannot choose a target.
        [report] = await self._query(self.list_clients)
        header, *lines = report.splitlines()
        if header.split() != ["CLIENT_ID", "ZELLIJ_PANE_ID", "RUNNING_COMMAND"]:
            raise ValueError("Unknown client list")
        result = {}
        for line in lines:
            match = re.fullmatch(r"([0-9]+) +terminal_([0-9]+) +.*", line)
            if not match or int(match[1]) in result:
                raise ValueError("Ambiguous client")
            result[int(match[1])] = int(match[2])
        return result


class Client(Connection):
    goodbye = _frame("ClientExited")
    list_clients = _frame({"Action": ["ListClients", None, None]})
    receive = staticmethod(_receive)

    def attach(self, rows: int, cols: int, pane: int | None) -> None:
        self.writer.write(_attach(rows, cols, pane))

    def resize(self, rows: int, cols: int) -> None:
        self.writer.write(_frame({"TerminalResize": [rows, cols]}))

    def write(self, data: str) -> None:
        # Send text as typed. Do not let Zellij keybindings, mouse gestures
        # or escape sequences turn an input frame into a focus command.
        self.writer.write(_frame({"Action": [{"WriteChars": data}, None, None]}))

    async def names(self) -> list[str]:
        return await self._query(_frame({"Action": ["QueryTabNames", None, None]}))

    async def new_tab(self, name: str) -> None:
        # A single tiled shell. No run instruction, initial contents, cwd,
        # focus change or target client. This release returns no tab ID.
        pane = [
            "Horizontal",
            None,
            [],
            None,
            None,
            False,
            None,
            None,
            False,
            False,
            None,
            [],
            False,
            None,
        ]
        tab = {"NewTab": [pane, [], None, None, name, False, None]}
        self.writer.write(_frame({"Action": [tab, None, None]}))
        await self.writer.drain()
