"""Bind one Room attachment to a verified live Zellij tab on the connector."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from cli import zellij_contract as modern
from cli.terminal_identity import Instance, socket_directory
from cli.zellij_ipc import VERSION, Client
from server import protocol as P

MAX_METADATA = 1024 * 1024
UNAVAILABLE = "The tab changed or is unavailable. Check the tab and choose it again."
MIRRORED = "Cannot confirm independent focus. Check Zellij mirroring and pane frames."


@dataclass(frozen=True)
class Target:
    tab: dict
    pane: int
    top: int
    bottom: int
    rows: int
    tab_id: int | None

    def content(self, data: bytes, rows: int) -> bytes:
        """Remove Zellij's own bars from its absolute-position render records."""
        height = min(self.rows, rows)

        def keep(match: re.Match[bytes]) -> bytes:
            line = int(match[1])
            return b"" if line <= self.top or line > height - self.bottom else match[0]

        return re.sub(
            rb"\x1b\[([0-9]+);[0-9]+H.*?(?=\x1b\[(?:[0-9]+;[0-9]+H|\?25[hl])|\Z)",
            keep,
            data,
            flags=re.S,
        )


def _blocks(text: str, kind: str) -> list[dict[str, str]]:
    """Read just the tab and pane records from 0.43.1's generated KDL."""
    section = text.split(f"\n{kind}s {{\n", 1)[1].split("\n}", 1)[0]
    entries = []
    for part in section.split(f"    {kind} {{\n")[1:]:
        fields = {}
        for line in part.split("\n    }", 1)[0].splitlines():
            key, _, value = line.strip().partition(" ")
            if key in fields:
                raise ValueError("Duplicate field")
            fields[key] = value
        entries.append(fields)
    return entries


def _targets(text: str, identity: str, names: list[str]) -> list[Target]:
    """A single live, unambiguous interactive pane identifies the selected tab.

    QueryTabNames returns internal order, not visual position after moves.
    Resolve pane IDs through metadata, comparing exact names with the live list.
    """
    tabs = _blocks(text, "tab")
    panes = _blocks(text, "pane")
    if not 0 < len(names) <= 50 or sorted(names) != sorted(
        json.loads(t["name"]) for t in tabs
    ):
        return []
    result = []
    for t in tabs:
        name = json.loads(t["name"])
        if (
            names.count(name) != 1
            or t["is_sync_panes_active"] != "false"
            or t["are_floating_panes_visible"] != "false"
            or t["selectable_tiled_panes_count"] != "1"
            or t["selectable_floating_panes_count"] != "0"
        ):
            continue
        matches = [
            p
            for p in panes
            if p["tab_position"] == t["position"]
            and p["is_selectable"] == "true"
            and p["is_suppressed"] == "false"
        ]
        if len(matches) != 1 or any(
            matches[0][k] != "false"
            for k in ("is_plugin", "is_suppressed", "is_floating", "exited", "is_held")
        ):
            continue
        pane = matches[0]
        pid = int(pane["id"])
        if (
            not 0 <= pid < 2**32
            or sum(p["id"] == pane["id"] and p["is_plugin"] == "false" for p in panes)
            != 1
        ):
            continue
        tid = int(t["tab_id"]) if "tab_id" in t else None
        digest = hashlib.blake2s(
            f"{identity}:{tid}:{pid}:{name}".encode(), digest_size=16
        )
        tab = dict(name=name, id=digest.hexdigest())
        rows, top = int(t["display_area_rows"]), int(pane["pane_y"])
        bottom = rows - top - int(pane["pane_rows"])
        if P.valid_tab(tab) and 0 <= top < rows and 0 <= bottom < rows:
            result.append(Target(tab, pid, top, bottom, rows, tid))
    return result


@dataclass(frozen=True)
class Directory:
    sockets: Path
    metadata: Path
    socket_id: str | None = None

    @classmethod
    def detect(cls, version: str, setup: str) -> Directory | None:
        sockets = socket_directory(version)
        cache = re.search(r"^\[CACHE DIR\]: (/.+)$", setup, re.M)
        if sockets and sockets.name == VERSION and cache:
            return cls(sockets, Path(cache[1]) / VERSION / "session_info")
        if sockets and sockets.name == modern.VERSION and cache:
            return cls(
                sockets.with_name(modern.CONTRACT),
                Path(cache[1]) / modern.CONTRACT / "session_info",
            )
        return None

    def bind(self, sessions: list[dict]) -> dict[str, Directory]:
        """0.46 uses socket IDs. Match only names of owned live sockets."""
        names = {s["name"] for s in sessions if not s["exited"]}
        if self.sockets.name == VERSION:
            return dict.fromkeys(names, self)
        found = {}
        try:
            paths = list(self.sockets.iterdir())
        except OSError:
            return {}
        for path in paths:
            if not re.fullmatch("[0-9a-f]{12}", path.name):
                continue
            try:
                folder = self.metadata / path.name
                file = folder / "session-metadata.kdl"
                if not (
                    stat.S_ISSOCK(path.lstat().st_mode)
                    and stat.S_ISDIR(folder.lstat().st_mode)
                    and stat.S_ISREG(file.lstat().st_mode)
                    and file.lstat().st_uid == os.getuid()
                ):
                    continue
                with file.open("rb") as source:
                    first = source.readline(150)
                match = re.fullmatch(rb'name "([A-Za-z0-9._-]+)"\n', first)
                if match and (name := match[1].decode()) in names:
                    if name in found:
                        names.remove(name)
                        del found[name]
                    else:
                        found[name] = Directory(self.sockets, self.metadata, path.name)
            except OSError:
                continue
        return found

    def targets(self, session: str, names: list[str]) -> list[Target]:
        if (
            not re.fullmatch(r"[A-Za-z0-9._][A-Za-z0-9._-]{0,127}", session)
            or session in (".", "..", "help", "options", "web_server_bus")
            or P.PROGRESS_RE.fullmatch(session)
        ):
            return []
        try:
            socket = self.socket_id or session
            for folder in (self.sockets, self.metadata, self.metadata / socket):
                info = folder.lstat()
                if (
                    not stat.S_ISDIR(info.st_mode)
                    or info.st_uid != os.getuid()
                    or info.st_mode & 0o022
                ):
                    return []
            info = (self.sockets / socket).lstat()
            if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
                return []
            path = self.metadata / socket / "session-metadata.kdl"
            meta = path.lstat()
            if (
                not stat.S_ISREG(meta.st_mode)
                or meta.st_uid != os.getuid()
                or meta.st_mode & 0o022
                or meta.st_size > MAX_METADATA
                or meta.st_mtime_ns < info.st_mtime_ns
            ):
                return []
            with path.open("rb") as file:
                if not os.path.samestat(meta, os.fstat(file.fileno())):
                    return []
                data = file.read(MAX_METADATA + 1)
            if len(data) > MAX_METADATA or not data.startswith(
                f'name "{session}"\n'.encode()
            ):
                return []
            identity = (
                f"{session}:{socket}:{info.st_dev}:{info.st_ino}:{info.st_ctime_ns}"
            )
            return _targets(data.decode(), identity, names)
        except (OSError, ValueError, TypeError, KeyError, IndexError, RecursionError):
            return []


class TabUnavailable(ValueError):
    """A fixed explanation for the browser, with no local process details."""


async def _own_client(client: Client, before: dict[int, int], pane: int) -> int:
    # A first render can precede the new entry in ListClients. While the
    # original map is unchanged, keep the output private and use the same
    # startup deadline. The first change must be our single expected viewer.
    while (after := await client.clients()) == before:
        await asyncio.sleep(0.04)
    added = after.keys() - before.keys()
    if len(added) != 1 or not before.items() <= after.items():
        raise TabUnavailable(UNAVAILABLE)
    own = next(iter(added))
    if after[own] != pane:
        raise TabUnavailable(UNAVAILABLE)
    return own


# Zellij 0.43.1 omits its multi-user frame decoration in mirrored mode.
# Require the native styled frame, including the border and SGR/OSC resets.
# A title, prompt, command or ordinary text saying "MY FOCUS" is insufficient.
_FOCUS = re.compile(
    "┤".encode() + rb"\x1b\[m\x1b\]8;;\x1b\\ \x1b\[38;[0-9;]+m"
    rb"\x1b\[1mMY FOCUS AND:\x1b\[m\x1b\]8;;\x1b\\ "
    rb"(?:\x1b\[48;[0-9;]+m )+\x1b\[m\x1b\]8;;\x1b\\ "
    rb"\x1b\[38;[0-9;]+m\x1b\[1m" + "├".encode()
)


async def _independent(
    path: Path, before: dict[int, int], target: Target
) -> int | None:
    """Prove a switch won't move other clients before requesting any focus."""
    # Different simultaneously focused panes prove independent focus.
    if len(set(before.values())) > 1:
        return None
    async with Client(path) as probe:
        # No focus request or keyboard data. This temporary client's screen
        # never leaves the connector. A frameless/unknown layout fails closed.
        probe.attach(300, 500, None)
        data = await probe.render()
        own = await _own_client(probe, before, target.pane)
        start = f"\x1b[{target.top + 1};1H".encode()
        border = data.partition(start)[2]
        border = re.split(rb"\x1b\[[0-9]+;[0-9]+H", border, maxsplit=1)[0]
        if not _FOCUS.search(border):
            raise TabUnavailable(MIRRORED)
        return own


async def _probe_left(
    client: Client, before: dict[int, int], probe: int | None, pane: int
) -> None:
    # ClientExited is asynchronous on a different connection. The only
    # transient state allowed is the exact set we just verified, including
    # our own probe on its original pane. Never wait out a viewer change.
    # Even the first ListClients can be slow under load. The whole attach
    # shares _watch_tab's eight-second deadline, including these queries.
    pending = before | {probe: pane} if probe is not None else None
    while (active := await client.clients()) != before:
        if active != pending:
            raise TabUnavailable(UNAVAILABLE)
        await asyncio.sleep(0.04)


class TabAttachment:
    """One native connection, bound to the socket, name and terminal pane."""

    def __init__(
        self,
        directory: Directory,
        session: str,
        tab: dict,
        rows: int,
        cols: int,
        instance: Instance | None,
    ) -> None:
        self.directory, self.session, self.tab = directory, session, tab
        self.rows, self.cols = rows, cols
        self.instance = instance
        self.typing = self.progress = self.ready = self.closed = False
        self.client = (
            modern.PaneClient(directory.sockets / directory.socket_id)
            if directory.socket_id
            else Client(directory.sockets / session)
        )
        self.lock = asyncio.Lock()

    def live(self) -> bool:
        return self.ready and not self.closed and not self.client.closed

    async def _targets(self) -> list[Target]:
        names = await self.client.names()
        return await asyncio.to_thread(self.directory.targets, self.session, names)

    def _selected(self, targets: list[Target]) -> Target:
        hits = [t for t in targets if t.tab == self.tab]
        if len(hits) != 1 or (self.instance and not self.instance.check(self.session)):
            raise TabUnavailable(UNAVAILABLE)
        return hits[0]

    async def check_target(self, names: list[str]) -> None:
        # Check the owned socket and current metadata before connecting. The
        # second check uses the live listing on that connection.
        self._selected(
            await asyncio.to_thread(self.directory.targets, self.session, names)
        )

    async def start(self) -> None:
        if isinstance(self.client, modern.PaneClient):
            target = await self._verify()
            self.client.subscribe(target.pane)
            await self.client.changed.wait()
            await self._verify()
            self.ready = True
            return
        before = await self.client.clients()
        targets = await self._targets()
        target = self._selected(targets)
        focus = target.pane
        if before:
            if set(before.values()) == {target.pane}:
                focus = None  # the existing focus is sufficient
            else:
                source = next((t for t in targets if t.pane in before.values()), None)
                if not source:
                    raise TabUnavailable(MIRRORED)
                probe = await _independent(self.client.path, before, source)
                await _probe_left(self.client, before, probe, source.pane)
                self._selected(await self._targets())
        self.client.attach(self.rows, self.cols, focus)
        await self.client.changed.wait()
        self.owner = await _own_client(self.client, before, target.pane)
        await self._verify()
        self.ready = True

    async def _verify(self) -> Target:
        target = self._selected(await self._targets())
        if isinstance(self.client, modern.PaneClient):
            if target.tab_id is None:
                raise TabUnavailable(UNAVAILABLE)
            await self.client.verify(self.tab["name"], target.tab_id, target.pane)
            return target
        if (await self.client.clients()).get(self.owner) != target.pane:
            raise TabUnavailable(UNAVAILABLE)
        return target

    async def output(self) -> bytes:
        # Check *after* the render and before releasing any bytes. Closing a
        # tab can automatically move a native client onto an unrelated one.
        data = await self.client.render()
        async with self.lock:
            target = await self._verify()
            if isinstance(self.client, modern.PaneClient):
                return data
            return target.content(data, self.rows)

    async def send_input(self, data: str) -> None:
        if not self.typing or not self.live() or len(data) > 16384:
            return
        async with self.lock:
            await self._verify()
            if self.typing and self.live():
                self.client.write(data)

    def resize(self, rows: int, cols: int) -> None:
        if self.live() and isinstance(self.client, Client):
            self.rows, self.cols = rows, cols
            self.client.resize(rows, cols)

    def close(self) -> None:
        self.closed = True
        self.typing = False
