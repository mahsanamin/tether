"""Remember a whole-session PTY's tab without sending keys or moving another client."""

from __future__ import annotations

import asyncio
import json
import socket
import tempfile
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from cli import zellij_contract as modern
from cli import zellij_ipc as legacy
from cli.zellij_tabs import Directory, _blocks, _own_client
from server import protocol as P

if TYPE_CHECKING:
    from cli.tether_term import Attachment, Connector


# Zellij 0.43 answers a client query by starting CLI work that can take over a
# second on a busy computer. Only these servers get longer limits.
LEGACY_CAPTURE_SECONDS = 3.0  # for each of the two waits in remember()
LEGACY_RESTORE_SECONDS = 10.0  # stays under the browser's 15 second open wait


UNAVAILABLE = (
    OSError,
    EOFError,
    ValueError,
    TypeError,
    KeyError,
    IndexError,
    RecursionError,
    asyncio.LimitOverrunError,
)


@dataclass(frozen=True)
class Focus:
    identity: str
    pane: int
    tab: tuple[str, int | None]
    independent: bool


class _IncompleteLayout(ValueError):
    """The first metadata write can precede the complete tab list."""


async def _layout(
    client: legacy.Client | modern.PaneClient,
    directory: Directory,
    session: str,
    clients: dict[int, int],
) -> tuple[str, dict[int, tuple[str, int | None]], bool]:
    """Standalone tabs can have the same title or several terminal panes."""
    names = await client.names()
    identity, text = await asyncio.to_thread(directory.metadata_for, session)
    if isinstance(client, modern.PaneClient):
        panes = [
            (p["id"], p["tab_name"], p["tab_id"], p["tab_id"])
            for p in await client._list(98)
            if p["is_plugin"] is False
            and p["is_selectable"] is True
            and all(p[k] is False for k in ("exited", "is_suppressed", "is_held"))
            and any(
                t["tab_id"] == p["tab_id"] and t["name"] == p["tab_name"]
                for t in client.tabs
            )
        ]
    else:
        tabs = {t["position"]: json.loads(t["name"]) for t in _blocks(text, "tab")}
        if sorted(tabs.values()) != sorted(names):
            raise _IncompleteLayout("Tab list changed")
        panes = [
            (int(p["id"]), tabs[p["tab_position"]], None, int(p["tab_position"]))
            for p in _blocks(text, "pane")
            if p["is_plugin"] == "false"
            and p["is_selectable"] == "true"
            and all(p[k] == "false" for k in ("exited", "is_suppressed", "is_held"))
        ]
    result = {}
    # On 0.43.1 use positions only within this snapshot to prove separate
    # focus. Never restore by position, which can change as tabs move.
    locations = set()
    for pane, name, tab_id, location in panes:
        if type(pane) is not int or not 0 <= pane < 2**32 or pane in result:
            raise ValueError("Ambiguous terminal pane")
        if not isinstance(name, str) or type(location) is not int:
            raise ValueError("Invalid tab")
        result[pane] = (name, tab_id)
        if pane in clients.values():
            locations.add(location)
    return identity, result, len(locations) > 1


async def _binding(conn: Connector, session: str) -> tuple[Directory, str]:
    # A new socket can be live for a second before Zellij writes its first
    # metadata. Retry only the binding, without polling or changing Room lists.
    backend = conn.backend
    if not backend.directory or P.target_error({"session": session}, conn.sessions):
        raise ValueError("Unknown session")
    while True:
        directory = backend.tab_dirs.get(session)
        if not directory:
            bound = await asyncio.to_thread(backend.directory.bind, conn.sessions)
            directory = bound.get(session)
        if directory:
            try:
                identity, _ = await asyncio.to_thread(directory.metadata_for, session)
                return directory, identity
            except FileNotFoundError:
                pass
        await asyncio.sleep(0.08)


async def remember(conn: Connector, att: Attachment) -> Focus:
    """Only the client that disappears when this PTY closes belongs to us."""
    # The CLI and tab-bar plugin process a click asynchronously. Detaching
    # too soon can send the outstanding action to a surviving desktop.
    await asyncio.sleep(max(0, att.last_input + 0.18 - time.monotonic()))
    async with asyncio.timeout(1.25) as deadline:
        directory, identity = await _binding(conn, att.session)
        legacy_server = not directory.socket_id
        if legacy_server:
            deadline.reschedule(
                asyncio.get_running_loop().time() + LEGACY_CAPTURE_SECONDS
            )
        async with directory.client(att.session) as client:
            # The session may change while the CLI finishes exiting. Save
            # the layout with this map, then identify our row by subtraction.
            while True:
                before = await client.clients()
                try:
                    current, panes, independent = await _layout(
                        client, directory, att.session, before
                    )
                    break
                except _IncompleteLayout:
                    await asyncio.sleep(0.08)
            if not att.live() or identity != current:
                raise ValueError("Session changed")
            deadline.reschedule(None)  # close() has its own subprocess timeout
            await att.stop()
            wait = LEGACY_CAPTURE_SECONDS if legacy_server else 0.75
            deadline.reschedule(asyncio.get_running_loop().time() + wait)
            while (after := await client.clients()).keys() == before.keys():
                await asyncio.sleep(0.02)
            [own] = before.keys() - after.keys()
            if after.keys() - before.keys():
                raise ValueError("Other viewers changed")
            pane = before[own]
            return Focus(
                identity, pane, panes[pane], independent or att.independent == identity
            )


async def _handshake(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    pane: int,
    contract: bool,
) -> bytes | None:
    """Answer the CLI's local discovery probes, then fill its empty pane field."""
    if contract:
        size = int.from_bytes(await reader.readexactly(4), "little")
        if size > legacy.LIMIT:
            raise ValueError("Oversize Zellij handshake")
        [(kind, body)] = modern._fields(await reader.readexactly(size))
        if kind == 13 and body == b"":  # ConnStatus
            writer.write(modern._message(4, b""))  # Connected
        elif kind == 8 and isinstance(body, bytes):  # AttachClient
            [(field, assets)] = modern._fields(body)
            if field == 1 and isinstance(assets, bytes):
                target = modern._field(3, b"\x08" + modern._varint(pane))
                return modern._message(8, body + target)
            raise ValueError("Unexpected attach fields")
        else:
            raise ValueError("Unexpected Zellij handshake")
    else:
        message = await reader.readuntil(legacy._CONTEXT)
        tail = b"\xc0\xc0\xc2" + legacy._CONTEXT  # no tab, no pane, not web
        if message == b"\x92\xaaConnStatus" + legacy._CONTEXT:
            writer.write(legacy._frame("Connected"))
        elif message.startswith(b"\x92\x81\xacAttachClient\x96") and message.endswith(
            tail
        ):
            return (
                message[: -len(tail)]
                + b"\xc0"
                + legacy._encode([pane, False])
                + b"\xc2"
                + legacy._CONTEXT
            )
        else:
            raise ValueError("Unexpected Zellij handshake")
    await writer.drain()
    return None


async def _copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except OSError:
        pass
    finally:
        writer.close()


async def restore(
    conn: Connector, session: str, rows: int, cols: int, saved: Focus
) -> Attachment:
    """Supply the target on this attach only, never via a session-wide action.

    The CLI has no pane flag. Give just this child a private socket for its
    handshake. Keep its full config and ordinary key and mouse handling.
    """
    att = None
    try:
        async with asyncio.timeout(4) as deadline:
            directory, identity = await _binding(conn, session)
            if not directory.socket_id:
                deadline.reschedule(
                    asyncio.get_running_loop().time() + LEGACY_RESTORE_SECONDS
                )
            if identity != saved.identity:
                raise ValueError("Session replaced")
            async with (
                directory.client(session) as client,
                AsyncExitStack() as cleanup,
            ):
                server, upstream = await asyncio.open_unix_connection(client.path)
                cleanup.callback(upstream.close)
                before = await client.clients()
                current, panes, independent = await _layout(
                    client, directory, session, before
                )
                if current != saved.identity or panes.get(saved.pane) != saved.tab:
                    raise ValueError("Tab changed")
                if (
                    before
                    and not (independent or saved.independent)
                    and set(before.values()) != {saved.pane}
                ):
                    raise ValueError("Cannot confirm independent focus")
                with (
                    tempfile.TemporaryDirectory(dir="/tmp") as root,
                    socket.socket(socket.AF_UNIX) as listener,
                ):
                    folder = Path(root) / directory.sockets.name
                    folder.mkdir(mode=0o700)
                    listener.bind(str(folder / client.path.name))
                    listener.setblocking(False)
                    listener.listen()
                    att = conn.backend.attach(
                        client.path.name, rows, cols, socket_root=root
                    )
                    while True:
                        sock, _ = await asyncio.get_running_loop().sock_accept(listener)
                        child, downstream = await asyncio.open_unix_connection(
                            sock=sock, limit=legacy.LIMIT
                        )
                        cleanup.callback(downstream.close)
                        request = await _handshake(
                            child, downstream, saved.pane, bool(directory.socket_id)
                        )
                        if request:
                            break
                        downstream.close()
                if await client.clients() != before:
                    raise ValueError("Other viewers changed")
                upstream.write(request)
                await upstream.drain()
                own = await _own_client(client, before, saved.pane)
                current, panes, _ = await _layout(client, directory, session, before)
                if (
                    current != saved.identity
                    or panes.get(saved.pane) != saved.tab
                    or await client.clients() != before | {own: saved.pane}
                ):
                    raise ValueError("Tab changed during attach")
                if saved.independent or independent:
                    att.independent = identity
                att.forward = asyncio.gather(
                    _copy(child, upstream), _copy(server, downstream)
                )
                cleanup.pop_all()
                return att
    except BaseException:
        if att:
            with att.discard_output():
                await att.stop()
        raise
