"""Bind a scoped attachment to a verified live Zellij tab on the connector."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import stat
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from cli import zellij_contract as modern
from cli.terminal_identity import Instance, socket_directory
from cli.zellij_ipc import VERSION, Client, Connection
from server import protocol as P

if TYPE_CHECKING:
    from cli.zellij_new_tab import Source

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

    def content(self, data: bytes, height: int) -> bytes:
        """Remove Zellij's own bars from its absolute-position render records."""

        def keep(match: re.Match[bytes]) -> bytes:
            line = int(match[1])
            return b"" if line <= self.top or line > height - self.bottom else match[0]

        return re.sub(
            rb"\x1b\[([0-9]+);[0-9]+H.*?(?=\x1b\[(?:[0-9]+;[0-9]+H|\?25[hl])|\Z)",
            keep,
            data,
            flags=re.S,
        )


_REDRAW = b"\x1b[?25l\x1b[2J"


def _redraw_rows(data: bytes) -> int | None:
    """A 0.43.1 full repaint visits column one on every native screen row."""
    # Stop before cursor placement or another render. A partial update or a
    # single cursor move says nothing about the actual size shared by viewers.
    screen = data.partition(b"\x1b[?25")[0]
    rows = {int(n) for n in re.findall(rb"\x1b\[([1-9][0-9]{0,2});1H", screen)}
    if 5 <= len(rows) <= 300 and max(rows) == len(rows):
        return len(rows)
    return None


def _blocks(text: str, kind: str) -> list[dict[str, str]]:
    """Read just the tab and pane records from Zellij's generated KDL."""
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


@dataclass
class Layout:
    names: list[str]
    targets: dict[int, Target]
    reasons: list[str | None]
    panes: set[int]
    tab_ids: set[int]

    def room_targets(self) -> list[Target]:
        if len(self.names) > P.MAX_ROOM_TABS:
            return []
        counts = Counter(self.names)
        return [t for i, t in self.targets.items() if counts[self.names[i]] == 1]

    def report(self) -> dict:
        """Keep every display position, including disabled rows."""
        rows = [
            self.targets[i].tab if i in self.targets else dict(name=name)
            for i, name in enumerate(self.names)
        ]
        report = dict(tabs=self.names, session_tabs=rows)
        if any(self.reasons):
            report["tab_reasons"] = self.reasons
        if unique := self.room_targets():
            report["room_tabs"] = [t.tab for t in unique]
        return report


def _reason(tab: dict, panes: list[dict]) -> str | None:
    """Explain only conditions Zellij explicitly reported for a disabled row."""
    if tab.get("is_sync_panes_active") == "true":
        return "synchronized"
    floating = tab.get("selectable_floating_panes_count", "")
    tiled = tab.get("selectable_tiled_panes_count", "")
    if tab.get("are_floating_panes_visible") == "true" or (
        floating.isdecimal() and 0 < len(floating) <= 10 and int(floating) > 0
    ):
        return "floating"
    if tiled.isdecimal() and len(tiled) <= 10 and int(tiled) > 1:
        return "split"
    if len(panes) == 1 and panes[0].get("is_plugin") == "false":
        if panes[0].get("is_floating") == "true":
            return "floating"
        if panes[0].get("exited") == "true":
            return "exited"
        if panes[0].get("is_held") == "true":
            return "held"
    return None


def _layout(
    text: str, identity: str, names: list[str], *, require_tab_id: bool = False
) -> Layout | None:
    """A single live, unambiguous interactive pane identifies the selected tab.

    QueryTabNames returns internal order, not visual position after moves.
    Resolve pane IDs through metadata, comparing exact names with the live list.
    """
    tabs = sorted(_blocks(text, "tab"), key=lambda t: int(t["position"]))
    panes = _blocks(text, "pane")
    ordered = [json.loads(t["name"]) for t in tabs]
    native = [int(t["tab_id"]) for t in tabs if "tab_id" in t]
    if (
        not 0 < len(names) <= P.MAX_SESSION_TABS
        or sorted(names) != sorted(ordered)
        or any(t["position"] != str(i) for i, t in enumerate(tabs))
        or ((require_tab_id or native) and len(set(native)) != len(tabs))
        or any(not 0 <= tid < 2**32 for tid in native)
    ):
        return None
    result = {}
    counts = Counter(int(p["id"]) for p in panes if p["is_plugin"] == "false")
    selectable = defaultdict(list)
    for p in panes:
        if p["is_selectable"] == "true" and p["is_suppressed"] == "false":
            selectable[p["tab_position"]].append(p)
    for index, t in enumerate(tabs):
        name = ordered[index]
        if (
            t["is_sync_panes_active"] != "false"
            or t["are_floating_panes_visible"] != "false"
            or t["selectable_tiled_panes_count"] != "1"
            or t["selectable_floating_panes_count"] != "0"
        ):
            continue
        matches = selectable[t["position"]]
        if len(matches) != 1 or any(
            matches[0][k] != "false"
            for k in ("is_plugin", "is_suppressed", "is_floating", "exited", "is_held")
        ):
            continue
        pane = matches[0]
        pid = int(pane["id"])
        if not 0 <= pid < 2**32 or counts[pid] != 1:
            continue
        tid = int(t["tab_id"]) if "tab_id" in t else None
        digest = hashlib.blake2s(
            f"{identity}:{tid}:{pid}:{name}".encode(), digest_size=16
        )
        tab = dict(name=name, id=digest.hexdigest())
        rows, top = int(t["display_area_rows"]), int(pane["pane_y"])
        bottom = rows - top - int(pane["pane_rows"])
        if P.valid_tab(tab) and 0 <= top < rows and 0 <= bottom < rows:
            result[index] = Target(tab, pid, top, bottom, rows, tid)
    reasons = [
        None if i in result else _reason(t, selectable[t["position"]])
        for i, t in enumerate(tabs)
    ]
    return Layout(ordered, result, reasons, set(counts), set(native))


def _targets(
    text: str,
    identity: str,
    names: list[str],
    *,
    standalone: bool = False,
    require_tab_id: bool = False,
) -> list[Target]:
    layout = _layout(text, identity, names, require_tab_id=require_tab_id)
    if not layout:
        return []
    return list(layout.targets.values()) if standalone else layout.room_targets()


def _safe_session(name: str) -> bool:
    return bool(
        re.fullmatch(r"[A-Za-z0-9._][A-Za-z0-9._-]{0,127}", name)
        and name not in (".", "..", "help", "options", "web_server_bus")
        and not P.PROGRESS_RE.fullmatch(name)
    )


def _check_tree(path: Path, root: Path, *, allow_group: bool) -> bool:
    """Require ownership from root down. Only a private directory there can
    shield later group-writable entries, never a temporary parent above it.
    """
    if not path.is_absolute() or ".." in path.parts or not path.is_relative_to(root):
        raise ValueError("Unsafe Zellij path")
    uid = os.getuid()
    private = False
    for folder in (*reversed(path.parents), path):
        info = folder.lstat()
        # macOS provides /tmp and /var as root-owned system aliases.
        if (
            sys.platform == "darwin"
            and info.st_uid == 0
            and str(folder) in ("/tmp", "/var")
        ):
            info = folder.stat()
        owned = folder.is_relative_to(root)
        if not stat.S_ISDIR(info.st_mode) or (
            info.st_uid != uid and (owned or info.st_uid != 0)
        ):
            raise ValueError("Unsafe Zellij directory")
        if not owned and info.st_uid == 0 and info.st_mode & stat.S_ISVTX:
            continue  # A system temp directory protects existing entries.
        if info.st_mode & (0o002 if private else 0o022):
            raise ValueError("Writable Zellij directory")
        if owned and allow_group and stat.S_IMODE(info.st_mode) == 0o700:
            private = True
    return private


@dataclass(frozen=True)
class Directory:
    sockets: Path
    metadata: Path
    socket_id: str | None = None

    def client(self, session: str) -> Client | modern.PaneClient:
        if self.socket_id:
            return modern.PaneClient(self.sockets / self.socket_id)
        return Client(self.sockets / session)

    @classmethod
    def detect(cls, version: str, setup: str) -> Directory | None:
        sockets = socket_directory(version)
        cache = re.search(r"^\[CACHE DIR\]: (/.+)$", setup, re.M)
        if sockets and sockets.name == VERSION and cache:
            return cls(sockets, Path(cache[1]) / VERSION / "session_info")
        if sockets and sockets.name in modern.VERSIONS and cache:
            return cls(
                sockets.with_name(modern.CONTRACT),
                Path(cache[1]) / modern.CONTRACT / "session_info",
            )
        return None

    def _check_sockets(self) -> None:
        root = self.sockets.parent
        runtime = os.environ.get("XDG_RUNTIME_DIR")
        if runtime and root == Path(runtime) / "zellij":
            root = Path(runtime)
        _check_tree(
            self.sockets.parent, root, allow_group=self.sockets.name == modern.CONTRACT
        )
        info = self.sockets.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o022
        ):
            raise ValueError("Unsafe socket directory")

    def _read(self, socket: str, *, header: bool) -> tuple[os.stat_result, bytes]:
        info = (self.sockets / socket).lstat()
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError("Unverified Zellij socket")
        folder = self.metadata / socket
        home = Path.home()
        root = (
            home if self.metadata.is_relative_to(home) else self.metadata.parent.parent
        )
        private = _check_tree(
            folder, root, allow_group=self.sockets.name == modern.CONTRACT
        )
        path = folder / "session-metadata.kdl"
        meta = path.lstat()
        if (
            not stat.S_ISREG(meta.st_mode)
            or meta.st_uid != os.getuid()
            or meta.st_nlink != 1
            or meta.st_mode & (0o002 if private else 0o022)
            or meta.st_size > MAX_METADATA
            or meta.st_mtime_ns < info.st_mtime_ns
        ):
            raise ValueError("Unverified Zellij metadata")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as file:
            if not os.path.samestat(meta, os.fstat(fd)):
                raise ValueError("Zellij metadata changed")
            data = file.readline(150) if header else file.read(MAX_METADATA + 1)
        return info, data

    def bind(self, sessions: list[dict]) -> dict[str, Directory]:
        """Match each live session to exactly one owned socket."""
        counts = Counter(s["name"].lower() for s in sessions)
        names = {
            s["name"]
            for s in sessions
            if s["exited"] is False
            and counts[s["name"].lower()] == 1
            and _safe_session(s["name"])
        }
        if self.sockets.name == VERSION:
            return dict.fromkeys(names, self)
        found: dict[str, Directory | None] = {}
        try:
            self._check_sockets()
            paths = list(self.sockets.iterdir())
        except (OSError, ValueError):
            return {}
        for path in paths:
            if path.name not in names and not modern.SOCKET_ID.fullmatch(path.name):
                continue
            try:
                _, first = self._read(path.name, header=True)
            except (OSError, ValueError):
                continue
            match = re.fullmatch(rb'name "([A-Za-z0-9._-]+)"\n', first)
            if not match or (name := match[1].decode()) not in names:
                continue
            # A listed name, even one that looks like an ID, must match exactly.
            if path.name.lower() in counts and path.name != name:
                continue
            found[name] = (
                None
                if name in found
                else Directory(self.sockets, self.metadata, path.name)
            )
        return {name: directory for name, directory in found.items() if directory}

    def metadata_for(self, session: str) -> tuple[str, str]:
        socket = self.socket_id or session
        if not _safe_session(session) or (
            socket != session and not modern.SOCKET_ID.fullmatch(socket)
        ):
            raise ValueError("Invalid session")
        self._check_sockets()
        info, data = self._read(socket, header=False)
        if len(data) > MAX_METADATA or not data.startswith(
            f'name "{session}"\n'.encode()
        ):
            raise ValueError("Invalid session metadata")
        identity = f"{session}:{socket}:{info.st_dev}:{info.st_ino}:{info.st_ctime_ns}"
        return identity, data.decode()

    def report(self, session: str, names: list[str]) -> dict:
        """Keep every display position, even if only some panes can be verified."""
        try:
            identity, text = self.metadata_for(session)
            layout = _layout(
                text, identity, names, require_tab_id=self.socket_id is not None
            )
        except (OSError, ValueError, TypeError, KeyError, IndexError, RecursionError):
            return {}
        return layout.report() if layout else {}

    async def live_report(self, session: str, names: list[str]) -> dict:
        """Add optional Join chat hints without changing tab availability."""
        report = await asyncio.to_thread(self.report, session, names)
        if not self.socket_id or not report.get("room_tabs"):
            return report
        try:
            # One read-only pair of native queries for the entire session.
            # Recompute target IDs afterwards to catch a replaced socket.
            async with asyncio.timeout(1), self.client(session) as client:
                if sorted(await client.names()) != sorted(names):
                    return report
                panes = await client._list(98)
                targets = await asyncio.to_thread(self.targets, session, names)
                providers = {}
                for target in targets:
                    if target.tab not in report["room_tabs"] or target.tab_id is None:
                        continue
                    try:
                        row = client.verified_pane(
                            panes, target.tab["name"], target.tab_id, target.pane
                        )
                    except (ValueError, KeyError, TypeError):
                        continue
                    if kind := modern.pane_provider(row):
                        providers[target.tab["id"]] = kind
                if providers:
                    report["tab_providers"] = providers
        except (OSError, EOFError, ValueError, TypeError, KeyError, RecursionError):
            pass  # Older or unavailable native listings leave the choice manual.
        return report

    def targets(
        self, session: str, names: list[str], *, standalone: bool = False
    ) -> list[Target]:
        try:
            identity, text = self.metadata_for(session)
            return _targets(
                text,
                identity,
                names,
                standalone=standalone,
                require_tab_id=self.socket_id is not None,
            )
        except (OSError, ValueError, TypeError, KeyError, IndexError, RecursionError):
            return []


class TabUnavailable(ValueError):
    """A fixed explanation for the browser, with no local process details."""


async def _own_client(client: Connection, before: dict[int, int], pane: int) -> int:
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
        *,
        standalone: bool = False,
    ) -> None:
        self.directory, self.session, self.tab = directory, session, tab
        self.standalone = standalone
        self.tab_source: Source | None = None
        self.rows, self.cols = rows, cols
        self._render_rows: int | None = None
        self.instance = instance
        self.typing = self.progress = self.ready = self.closed = False
        self.client = directory.client(session)
        self.lock = asyncio.Lock()

    def live(self) -> bool:
        return self.ready and not self.closed and not self.client.closed

    async def _targets(self, names: list[str] | None = None) -> list[Target]:
        if names is None:
            names = await self.client.names()
        return await asyncio.to_thread(
            self.directory.targets, self.session, names, standalone=self.standalone
        )

    def _selected(self, targets: list[Target]) -> Target:
        hits = [t for t in targets if t.tab == self.tab]
        if len(hits) != 1 or (self.instance and not self.instance.check(self.session)):
            raise TabUnavailable(UNAVAILABLE)
        return hits[0]

    async def check_target(self, names: list[str]) -> None:
        # Check the owned socket and current metadata before connecting. The
        # second check uses the live listing on that connection.
        self._selected(await self._targets(names))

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
            await self.client.verify(
                self.tab["name"], target.tab_id, target.pane, standalone=self.standalone
            )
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
            return self._content(target, data)

    def _content(self, target: Target, data: bytes) -> bytes:
        if not self.standalone:
            return target.content(data, min(target.rows, self.rows))
        # Cached layout metadata lags a resize. Cropping a taller repaint to
        # the old height erases the prompt and the incremental echoes after it.
        # A desktop client can also cap the display below our requested size.
        # Use the actual repaint for clipping only, after target verification.
        # The reader can coalesce several renders into one batch.
        first, *redraws = data.split(_REDRAW)
        parts = [
            target.content(first, min(self._render_rows or target.rows, self.rows))
        ]
        for redraw in redraws:
            self._render_rows = _redraw_rows(redraw)
            height = min(self._render_rows or target.rows, self.rows)
            parts.append(_REDRAW + target.content(redraw, height))
        return b"".join(parts)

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
