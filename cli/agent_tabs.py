"""Local, connector-owned displays for managed room agents."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import shutil
import stat
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

from cli import zellij_agent_tab, zellij_contract, zellij_focus
from cli.zellij_new_tab import Source
from cli.zellij_tabs import Layout, TabAttachment, Target
from server import protocol as P

if TYPE_CHECKING:
    from cli.tether_term import Connector

FIELDS = {"agent_id", "project", "provider"}
CREATE = FIELDS | {"request", "session", "name"}


def _private(path: Path) -> None:
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise ValueError("Unsafe display directory")


def _writer(directory: Path) -> BinaryIO:
    fd = os.open(directory / "events", os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    info = os.fstat(fd)
    if not stat.S_ISFIFO(info.st_mode) or info.st_uid != os.getuid():
        os.close(fd)
        raise ValueError("Missing display pipe")
    return os.fdopen(fd, "wb", buffering=0)


def _binding(p: dict, session: str, tab: dict) -> dict:
    return {k: p[k] for k in FIELDS} | dict(session=session, tab=tab)


class Displays:
    def __init__(self, connector: Connector) -> None:
        self.c = connector
        # Independent connectors for different servers may share one OS account.
        namespace = hashlib.blake2s(
            f"{connector.url}\0{connector.machine}".encode(), digest_size=16
        ).hexdigest()
        self.root = Path.home() / ".tether-agent-tabs" / namespace
        self.helper: str | None = None
        self.ids: dict[str, str] = {}
        self.pending: str | None = None

    async def supported(self) -> bool:
        self.helper = shutil.which("a_c_zellij_tab")
        if not self.helper or not os.path.isabs(self.helper):
            return False
        directory = await self.c.backend.detect()
        return bool(directory and directory.sockets.name == zellij_contract.CONTRACT)

    def _prepare(self, request: str) -> Path:
        # a_c_zellij_tab embeds the launcher path as a quoted KDL string.
        if (
            not self.root.is_absolute()
            or not str(self.root).isprintable()
            or any(c in str(self.root) for c in ('"', "\\"))
        ):
            raise ValueError("Unsafe launcher path")
        for folder in (self.root.parent, self.root):
            folder.mkdir(mode=0o700, exist_ok=True)
            _private(folder)
        directory = self.root / request
        directory.mkdir(mode=0o700)
        try:
            os.mkfifo(directory / "events", 0o600)
            zellij_agent_tab.executable(directory / "display", "agent_display.py")
        except BaseException:
            self._remove(request)
            raise
        return directory

    def _remove(self, request: str) -> None:
        # Never target Zellij by name, pane number, focus, or process ID.
        directory = self.root / request
        with contextlib.suppress(OSError, ValueError):
            for folder in (self.root.parent, self.root, directory):
                _private(folder)
            for name in ("events", "display", "ready", "binding"):
                (directory / name).unlink(missing_ok=True)
            directory.rmdir()

    def _inventory(self) -> dict[str, str]:
        ids = {}
        try:
            _private(self.root.parent)
            _private(self.root)
            entries = list(self.root.iterdir())
        except (OSError, ValueError):
            return {}
        for folder in entries:
            request = folder.name
            if not P.opaque_id(request):
                continue
            try:
                _private(folder)
                with _writer(folder):
                    binding = json.loads((folder / "binding").read_text())
                    ids[request] = binding["tab"]["id"]
            except (OSError, ValueError, TypeError, KeyError):
                # Report lost displays too so a removal while offline can be
                # reconciled. Never expose local paths or process details.
                if request != self.pending:
                    ids[request] = ""
        return ids

    async def inventory(self) -> None:
        self.ids = await asyncio.to_thread(self._inventory)

    def owns(self, tab: dict) -> bool:
        return tab["id"] in self.ids.values()

    def _source(self, session: str) -> Source:
        c = self.c
        directory = c.backend.tab_dirs.get(session)
        if (
            not self.helper
            or not c.ws
            or not c.agent_tabs
            or not c.allow_tabs
            or not c.create_tabs
            or not c.room_tabs
            or not directory
            or not directory.socket_id
            or session in c.changing
            or P.target_error({"session": session}, c.sessions)
        ):
            raise ValueError("Unverified session")
        source = Source.capture(directory, session)
        if not source:
            raise ValueError("Missing session")
        return source

    async def _verify(
        self, source: Source, directory: Path, title: str, before: Layout | None = None
    ) -> tuple[dict, Target]:
        async with source.directory.client(source.session) as client:
            while True:
                names = await client.names()
                layout = await asyncio.to_thread(source._read, names)
                if names.count(title) > 1 or len(names) > P.MAX_ROOM_TABS:
                    raise ValueError("Ambiguous tab")
                if layout and title in names:
                    [target] = [
                        t for t in layout.room_targets() if t.tab["name"] == title
                    ]
                    if before and (
                        target.pane in before.panes or target.tab_id in before.tab_ids
                    ):
                        raise ValueError("Not a new pane")
                    await client.verify(title, target.tab_id, target.pane)
                    ready = directory / "ready"
                    if (
                        ready.exists()
                        and ready.read_text() == f"{source.session}:{target.pane}"
                    ):
                        return layout.report(), target
                if not before:
                    raise ValueError("Display changed")
                await asyncio.sleep(0.08)

    async def open(self, p: dict) -> BinaryIO:
        """Recheck the exact saved reader, live tab and pane before each turn."""
        target = p["agent_tab"]
        if not isinstance(target, dict) or target.keys() != {
            "request",
            "session",
            "tab",
        }:
            raise ValueError("Invalid display")
        request, session, tab = target["request"], target["session"], target["tab"]
        if (
            not P.opaque_id(request)
            or not P.tab_session(session)
            or not P.valid_tab(tab)
            or self.ids.get(request) != tab["id"]
            or not self.c._listed_tab(session, tab)
        ):
            raise ValueError("Unlisted display")
        directory = self.root / request
        async with asyncio.timeout(5):
            source = await asyncio.to_thread(self._source, session)
            _, current = await self._verify(source, directory, tab["name"])
            if current.tab != tab:
                raise ValueError("Tab changed")
            for folder in (self.root.parent, self.root, directory):
                _private(folder)
            if json.loads((directory / "binding").read_text()) != _binding(
                p, session, tab
            ):
                raise ValueError("Wrong display")
            return _writer(directory)

    async def _create(self, p: dict) -> None:
        c = self.c
        request, session = p["request"], p["session"]
        directory = None
        done = False
        code = "unavailable"
        try:
            async with asyncio.timeout(20):
                source = await asyncio.to_thread(self._source, session)
                [row] = [s for s in c.sessions if s["name"] == session]
                async with source.directory.client(session) as client:
                    names = await client.names()
                    before = await asyncio.to_thread(source._read, names)
                if (
                    not before
                    or not before.panes
                    or before.report()["session_tabs"] != P.session_tabs(row)
                ):
                    raise ValueError("Stale inventory")
                if len(names) >= P.MAX_ROOM_TABS:
                    code = "limit"
                    raise ValueError("Too many tabs")
                title = P.agent_tab_name(p["name"], names)
                directory = await asyncio.to_thread(self._prepare, request)
                code = "unconfirmed"
                # Block only scoped readers in this session while the live
                # name list and the cached layout can disagree.
                async with contextlib.AsyncExitStack() as locks:
                    for viewer in list(c.streams.values()):
                        if (
                            isinstance(viewer, TabAttachment)
                            and viewer.session == session
                        ):
                            await locks.enter_async_context(viewer.lock)
                    await zellij_agent_tab.launch(
                        source,
                        c.backend.binary,
                        self.helper,
                        title,
                        directory / "display",
                    )
                    report, target = await self._verify(
                        source, directory, title, before
                    )
                with _writer(directory) as out:
                    out.write(
                        f"{p['name']} ({p['provider']})\nReady for messages.\n".encode()
                    )
                (directory / "binding").write_text(
                    json.dumps(_binding(p, session, target.tab))
                )
                await c.publish_tab(session, report)
                if self.ids.get(request) != target.tab["id"] or not c._listed_tab(
                    session, target.tab
                ):
                    raise ValueError("Unconfirmed display")
                done = True
        except (*zellij_focus.UNAVAILABLE, TimeoutError):
            await c.send(P.ROOM_TAB_FAILED, dict(request=request, code=code))
        finally:
            if directory and not done:
                await asyncio.to_thread(self._remove, request)

    async def create(self, p: dict) -> None:
        c = self.c
        request = p.get("request")
        if not P.opaque_id(request) or request in c.tab_requests or request in self.ids:
            return
        code = "refused"
        if len(c.tab_requests) < P.MAX_TAB_REQUESTS:
            c.tab_requests.add(request)
            if (
                c.agent_tabs
                and c.allow_tabs
                and c.create_tabs
                and c.room_tabs
                and c.runner
                and p.keys() == CREATE
                and P.tab_session(p["session"])
                and isinstance(p["name"], str)
                and re.fullmatch(r"[A-Za-z0-9_-]{1,32}", p["name"])
                and isinstance(p["agent_id"], str)
                and re.fullmatch(r"[a-f0-9-]{36}", p["agent_id"])
                and isinstance(p["project"], str)
                and p["project"] in c.runner.projects
                and p["provider"] in c.runner.providers
            ):
                if c.changing or (c.creating and not c.creating.done()):
                    code = "busy"
                else:
                    self.pending = request
                    c.list_revision += 1
                    c.creating_tab = True
                    c.creating = asyncio.create_task(self._create(p.copy()))
                    c.creating.add_done_callback(self._finished)
                    return
        await c.send(P.ROOM_TAB_FAILED, dict(request=request, code=code))

    def _finished(self, task: asyncio.Task) -> None:
        if self.c.creating is task:
            self.c.creating_tab = False
            self.pending = None
        if not task.cancelled():
            task.exception()

    async def release(self, p: dict) -> None:
        request = p.get("request")
        if p.keys() != {"request"} or not P.opaque_id(request):
            return
        if request == self.pending and self.c.creating:
            self.c.creating.cancel()
            await asyncio.gather(self.c.creating, return_exceptions=True)
        if request in self.ids:
            await asyncio.to_thread(self._remove, request)
            self.ids.pop(request, None)
