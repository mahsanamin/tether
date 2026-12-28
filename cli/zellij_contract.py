"""Native Zellij 0.46.1 and 0.46.2 operations on local contract version 1.

These are the native list-tabs, list-panes, subscribe and pane-targeted
write-chars messages. One socket pins all four to the same session and
keeps typed text out of process arguments. No interactive client or focus
change is necessary. Only the fields used here are accepted.
"""

import asyncio
import json
import re
from collections.abc import Iterator
from io import BytesIO

from cli.zellij_ipc import LIMIT, Connection

VERSIONS = ("0.46.1", "0.46.2")
CONTRACT = "contract_version_1"
SOCKET_ID = re.compile(r"[0-9a-f]{12}")


def pane_provider(row: dict) -> str | None:
    """Read only the current program and executable of a verified pane."""
    state = row.get("command_state")
    if "command_state" in row and (
        not isinstance(state, dict) or state.get("phase") not in ("Running", "Unknown")
    ):
        return None
    # A shell can host either provider. Never search its arguments or the
    # shell's current/last command text (which may come from the screen).
    command = row.get("pane_command")
    if command is not None and not isinstance(command, str):
        return None
    executable = (command or "").partition(" ")[0]
    if not executable.isprintable():
        return None
    if executable.startswith("/"):
        executable = executable.rsplit("/", 1)[-1]
    direct = executable if executable in ("claude", "codex") else None
    statuses = row.get("program_status", [])
    if statuses == []:
        return direct
    if not isinstance(statuses, list):
        return None
    # A provider can report its own work and named subtasks in one pane.
    # Only the primary status identifies the conversation.
    primary = None
    for status in statuses:
        if not isinstance(status, dict) or status.get("state") not in (
            "Idle",
            "Working",
            "Done",
            "Blocked",
            "Error",
        ):
            return None
        if status.get("id") is None:
            if primary is not None:
                return None
            primary = status
    if primary is None and len(statuses) != 1:
        return None
    app = (primary or statuses[0]).get("app")
    if any(status.get("app") != app for status in statuses):
        return None
    if app not in ("claude-code", "codex"):
        return None
    kind = "claude" if app == "claude-code" else "codex"
    return kind if direct is None or direct == kind else None


def _varint(n: int) -> bytes:
    if not 0 <= n < 2**32:
        raise ValueError("Out of range")
    if n < 128:
        return bytes([n])
    return bytes([128 | (n & 127)]) + _varint(n >> 7)


def _field(number: int, data: bytes) -> bytes:
    return _varint(number * 8 + 2) + _varint(len(data)) + data


def _message(number: int, data: bytes) -> bytes:
    body = _field(number, data)
    return len(body).to_bytes(4, "little") + body


def _action(number: int, data: bytes) -> bytes:
    return _message(9, _field(1, _field(number, data)) + b"\x20\x01")  # CLI client


def _number(stream: BytesIO) -> int:
    value = 0
    for shift in range(0, 35, 7):
        (byte,) = stream.read(1)
        value |= (byte & 127) << shift
        if byte < 128:
            return value
    raise ValueError("Invalid integer")


def _fields(data: bytes) -> Iterator[tuple[int, bytes | int]]:
    stream = BytesIO(data)
    while stream.tell() < len(data):
        number, wire = divmod(_number(stream), 8)
        value = _number(stream)
        if wire == 0:
            yield number, value
        elif wire == 2 and value <= len(data) - stream.tell():
            yield number, stream.read(value)
        else:
            raise ValueError("Invalid Zellij field")


class PaneClient(Connection):
    goodbye = _message(11, b"")
    list_clients = _action(86, b"")
    pane: bytes | None = None
    last: bytes | None = None

    async def receive(self, reader: asyncio.StreamReader) -> bytes | list[str] | None:
        size = int.from_bytes(await reader.readexactly(4), "little")
        if size > LIMIT:
            raise ValueError("Oversize Zellij message")
        [(event, payload)] = _fields(await reader.readexactly(size))
        if not isinstance(payload, bytes):
            raise ValueError("Invalid message")
        # SessionAttention is asynchronous session-wide metadata. It can
        # arrive between an input and its echo. Never forward it as output.
        if event in (2, 23):  # UnblockInputThread, SessionAttention
            return None
        if event == 5:  # Log, the JSON result of a list request
            [(number, text)] = _fields(payload)
            if number == 1 and isinstance(text, bytes):
                return [text.decode()]
        if event != 14 or self.pane is None:
            raise ValueError("Subscription changed")
        viewport = []
        seen = False
        for key, field in _fields(payload):
            if key == 1 and not seen and field == self.pane:
                seen = True
            elif key == 2 and isinstance(field, bytes) and len(viewport) < 4096:
                viewport.append(field)
            elif key not in (4, 5) or field != 1:  # has scrollback, initial
                raise ValueError("Unexpected pane render")
        if not seen:
            raise ValueError("Unidentified pane")
        # Each update is the complete viewport. Discard superseded snapshots.
        self.output.clear()
        return b"\x1b[?25l\x1b[H\x1b[2J\x1b[3J" + b"\r\n".join(viewport)

    async def _list(self, action: int) -> list[dict]:
        [text] = await self._query(_action(action, b"\x30\x01"))  # JSON
        data = json.loads(text)
        if not isinstance(data, list) or not all(isinstance(d, dict) for d in data):
            raise ValueError("Unknown listing")
        return data

    async def names(self) -> list[str]:
        self.tabs = await self._list(104)
        return [t["name"] for t in self.tabs]

    async def new_tab(self, name: str) -> tuple[int, int]:
        # One tiled shell, horizontal split direction. No command, initial
        # contents, cwd or focus flag. This dedicated socket has no other
        # outstanding actions. Zellij returns two Log records in order.
        pane = _field(1, b"\x08\x01")
        [tab] = await self._query(_action(42, pane + _field(5, name.encode())))
        [terminal] = await self._answers.get() or []
        match = re.fullmatch(r"terminal_([0-9]{1,10})", terminal)
        if not re.fullmatch(r"[0-9]{1,10}", tab) or not match:
            raise ValueError("Unverified new tab")
        return int(tab), int(match[1])

    def _expanded(self, tab: dict, row: dict) -> bool:
        if "is_collapsed" in row:
            return row["is_collapsed"] is False
        # Older contract v1 servers with a session-name socket omit this flag.
        # Require the only terminal to be tiled with a usable content area.
        if (
            SOCKET_ID.fullmatch(self.path.name)
            or tab.get("is_fullscreen_active") is not False
            or row.get("is_fullscreen") is not False
        ):
            return False
        for key, count in (
            ("selectable_tiled_panes_count", 1),
            ("selectable_floating_panes_count", 0),
        ):
            if type(tab.get(key)) is not int or tab[key] != count:
                return False
        for axis in ("rows", "columns"):
            size = row.get(f"pane_{axis}")
            content = row.get(f"pane_content_{axis}")
            if (
                type(size) is not int
                or type(content) is not int
                or not 0 < content <= size
            ):
                return False
        return True

    async def verify(
        self, name: str, tab_id: int, pane: int, *, standalone: bool = False
    ) -> None:
        self.verified_pane(
            await self._list(98), name, tab_id, pane, standalone=standalone
        )

    def verified_pane(
        self,
        panes: list[dict],
        name: str,
        tab_id: int,
        pane: int,
        *,
        standalone: bool = False,
    ) -> dict:
        [tab] = [t for t in self.tabs if t.get("tab_id") == tab_id]
        [row] = [p for p in panes if p["tab_id"] == tab_id and p["is_plugin"] is False]
        if (
            type(tab["tab_id"]) is not int
            or tab["name"] != name
            or (not standalone and sum(t.get("name") == name for t in self.tabs) != 1)
            or tab["is_sync_panes_active"] is not False
            or tab["are_floating_panes_visible"] is not False
            or row["tab_name"] != name
            or type(row["tab_id"]) is not int
            or type(row["id"]) is not int
            or row["id"] != pane
            or sum(p["id"] == pane and p["is_plugin"] is False for p in panes) != 1
            or row["is_selectable"] is not True
            or any(
                row[k] is not False
                for k in ("exited", "is_held", "is_suppressed", "is_floating")
            )
            or not self._expanded(tab, row)
        ):
            raise ValueError("Pane changed")
        return row

    def subscribe(self, pane: int) -> None:
        self.pane = b"\x08" + _varint(pane)  # PaneId.terminal
        self._refresh()

    def _refresh(self) -> None:
        self.writer.write(_message(17, _field(1, self.pane) + b"\x18\x01"))  # ANSI

    async def render(self) -> bytes:
        # A tab with no interactive client can stop getting render events.
        # Renew this same pane subscription to obtain a fresh viewport.
        if not self.changed.is_set():
            try:
                async with asyncio.timeout(0.5):
                    await self.changed.wait()
            except TimeoutError:
                self._refresh()
        async with asyncio.timeout(2):
            data = await super().render()
        if data == self.last:
            return b""
        self.last = data
        return data

    def write(self, data: str) -> None:
        if self.pane is None:
            raise ValueError("Missing subscription")
        self.writer.write(_action(99, _field(1, self.pane) + _field(2, data.encode())))
