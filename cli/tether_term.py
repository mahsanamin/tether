"""tether-term: the terminal connector. Run one on each machine whose zellij
sessions you want to see in tether.

It dials out to tether (so the machine needs no open port and tether holds no SSH
keys) and reports the machine's Zellij sessions every few seconds. A whole
session uses `zellij attach <session>` in a pseudo-terminal. A focused
tab uses the local Zellij socket and verifies the selected terminal pane.
Tether itself only relays. This connector runs commands on this machine.

    uv run tether-term                       # this machine, local tether
    uv run tether-term --url ws://HOST:4444/ws/terminal --machine laptop

With --allow-new-tabs the browser may ask for a shell tab in an open
standalone session. --allow-new-terminals allows both tabs and new sessions.
The connector picks the name. Creation is off by default.
Also passing --allow-manage-terminals permits explicitly confirmed rename
and end requests for those new sessions while their identity can be proved.

Sessions open view only. Keystrokes reach the session only after you turn on
"Type" in the browser, and this connector checks that too.

Zellij uses the smallest attached screen, so a phone can shrink the desktop
view. A 0.46.1 or 0.46.2 pane subscription leaves the existing size alone.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import fcntl
import getpass
import json
import os
import re
import secrets
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import termios
import time
from collections import OrderedDict, deque
from collections.abc import Iterator
from pathlib import Path

import websockets
from websockets.exceptions import InvalidStatus
from websockets.headers import build_authorization_basic

from cli import live_invite, zellij_focus, zellij_new_tab
from cli.agent_tabs import Displays
from cli.prompt_socket import PromptSocket, check_directory
from cli.quota import QuotaReader
from cli.terminal_frames import (
    MAX_FRAME,
    MAX_HOLD_SECONDS,
    SUPPORTED,
    Frames,
)
from cli.terminal_identity import Instance, count_created, socket_directory, socket_root
from cli.terminal_photos import Receiver
from cli.tether_connect import TOKEN
from cli.zellij_tabs import UNAVAILABLE, Directory, TabAttachment, TabUnavailable
from server import protocol as P
from server.agent_options import MAX_PROFILES, PROFILE_RE, ROOM_PROVIDERS

DEFAULT_URL = "ws://127.0.0.1:4444/ws/terminal"
SESSION_RE = re.compile(r"[A-Za-z0-9._][A-Za-z0-9._-]{0,127}")
MACHINE_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
POLL_SECONDS = 3.0
READ_CHUNK = 16 * 1024
MAX_STREAMS = 8
MAX_CREATED = 16  # live sessions started from the browser, per machine
MANAGE_SECONDS = 18.0
MAX_PENDING_OUTPUT = 32  # output chunks queued per stream before reading pauses
MAX_LIST_BYTES = 1024 * 1024 - 1024  # leave room for the SSH frame and request id


def _valid_size(rows: object, cols: object) -> bool:
    return (
        type(rows) is int
        and 5 <= rows <= 300
        and type(cols) is int
        and 10 <= cols <= 500
    )


def default_machine_name() -> str:
    name = socket.gethostname().split(".")[0]
    name = re.sub(r"[^A-Za-z0-9._-]", "-", name)[:64]
    return name or "machine"


# Variables zellij sets inside a session. Inheriting them would make `attach`
# think it is nested. Others (ZELLIJ_SOCKET_DIR, ZELLIJ_CONFIG_DIR) are kept.
_IN_SESSION = ("ZELLIJ", "ZELLIJ_SESSION_NAME", "ZELLIJ_PANE_ID")


def clean_env() -> dict[str, str]:
    """The environment for zellij, without the variables of an enclosing session."""
    env = {k: v for k, v in os.environ.items() if k not in _IN_SESSION}
    env["TERM"] = "xterm-256color"
    return env


def session_env() -> dict[str, str]:
    """clean_env for sessions the browser can reach. A shell can inherit it, so
    leave out Tether settings and any proxy address that may carry a login."""
    return {
        k: v
        for k, v in clean_env().items()
        if not k.startswith("TETHER_")
        and not (k.lower().endswith("_proxy") and "@" in v)
    }


CREATED_RE = P.CREATED_RE


def new_session_name() -> str:
    return "term-" + secrets.token_hex(4)


_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def parse_list_sessions(text: str) -> list[dict]:
    """Parse `zellij list-sessions -n`, one session per line, for example:
    `work [Created 2h 5m ago] (EXITED - attach to resurrect)`."""
    out = []
    for raw in text.splitlines():
        line = _ANSI.sub("", raw).rstrip()
        row = re.fullmatch(
            r"(\S+)(?: \[Created (.+?) ago\])?"
            r"(?: \(current\)| (\(EXITED - attach to resurrect\)))?",
            line,
        )
        if not row or not SESSION_RE.fullmatch(row[1]) or row[1] in (".", ".."):
            continue
        out.append({"name": row[1], "created": row[2] or "", "exited": bool(row[3])})
    return out


class Attachment:
    """One program running in a pseudo-terminal, with its output streamed."""

    def __init__(self, argv: list[str], rows: int, cols: int, env: dict | None):
        self.master, slave = os.openpty()
        self._set_size(slave, rows, cols)
        self.proc = subprocess.Popen(
            argv,
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env=env,
            start_new_session=True,
            close_fds=True,
        )
        os.close(slave)
        self.typing = False
        self.progress = False
        self.zellij = False  # a Zellij client, which may ask about repaint markers
        self.session = ""
        self.instance: Instance | None = None
        self.closed = False
        self.viewer: str | None = None
        self.tab_source: zellij_new_tab.Source | None = None
        self.last_input = 0.0
        self.independent: str | None = None
        self.forward: asyncio.Future | None = None

    def live(self) -> bool:
        return not self.closed and self.proc.poll() is None

    @staticmethod
    def _set_size(fd: int, rows: int, cols: int) -> None:
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def resize(self, rows: int, cols: int) -> None:
        if self.closed:
            return
        self._set_size(self.master, rows, cols)
        # The child is not the terminal's foreground process on every platform, so
        # tell it about the new size directly.
        try:
            self.proc.send_signal(signal.SIGWINCH)
        except ProcessLookupError:
            pass

    def write(self, data: str) -> None:
        if self.closed or not self.typing:
            return  # view only unless Type is on
        os.write(self.master, data.encode())
        self.last_input = time.monotonic()

    @contextlib.contextmanager
    def discard_output(self) -> Iterator[None]:
        """Keep a full PTY from blocking the final redraw or SIGHUP."""
        loop = asyncio.get_running_loop()
        # close() runs in a worker and releases master. Own a separate fd so
        # removing our reader can never unregister a new stream on a reused fd.
        try:
            fd = os.dup(self.master)
        except OSError:
            yield  # Even if out of descriptors, close with the usual timeout.
            return

        def drain() -> None:
            try:
                if os.read(fd, READ_CHUNK):
                    return
            except OSError:
                pass
            loop.remove_reader(fd)

        try:
            loop.add_reader(fd, drain)
            yield
        finally:
            loop.remove_reader(fd)
            os.close(fd)

    async def stop(self) -> None:
        try:
            await asyncio.to_thread(self.close)
        finally:
            if self.forward:
                self.forward.cancel()
                await asyncio.gather(self.forward, return_exceptions=True)

    def close(self) -> None:
        """Detach: SIGHUP makes `zellij attach` leave and the session keeps
        running."""
        if self.closed:
            return
        self.closed = True
        self.typing = False
        with contextlib.suppress(ProcessLookupError):
            self.proc.send_signal(signal.SIGHUP)
        try:
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        try:
            os.close(self.master)
        except OSError:
            pass


class CreateError(Exception):
    """Why no new session is confirmed. The code is one of P.CREATE_ERRORS."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class ManageError(Exception):
    """A fixed refusal or an uncertain outcome. Never expose tool output."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


async def _finish(proc: asyncio.subprocess.Process, timeout: float) -> tuple:
    """Wait for a child, and never leave it running after a timeout or cancel."""
    try:
        return await asyncio.wait_for(proc.communicate(), timeout)
    except BaseException:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        raise


class Zellij:
    name = "zellij"

    def __init__(self, binary: str | None = None):
        self.binary = binary or shutil.which("zellij")
        self.owned: dict[str, Instance] = {}
        self.directory: Directory | None = None
        self.tab_dirs: dict[str, Directory] = {}
        self.detected = False

    async def _run(self, *args: str, timeout: float = 5.0) -> str:
        proc = await asyncio.create_subprocess_exec(
            self.binary,
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=session_env(),
        )
        try:
            out, _ = await _finish(proc, timeout)
        except TimeoutError:
            return ""
        return "" if proc.returncode else out.decode(errors="replace")

    async def detect(self) -> Directory | None:
        if not self.detected:
            with contextlib.suppress(OSError):
                self.directory = Directory.detect(
                    await self._run("--version"), await self._run("setup", "--check")
                )
            self.detected = True
        return self.directory

    async def sessions(self) -> tuple[list[dict], str | None]:
        if not self.binary:
            return [], "zellij is not installed on this machine"
        try:
            sessions = await self._listed()
        except (OSError, TimeoutError):
            return [], "Could not list Zellij sessions on this computer."
        await self.detect()
        self.tab_dirs = (
            await asyncio.to_thread(self.directory.bind, sessions)
            if self.directory
            else {}
        )
        workers = asyncio.Semaphore(4)

        async def list_tabs(s: dict) -> None:
            s["tabs"] = []
            if s["exited"]:
                return
            async with workers:
                try:
                    tabs = await self._run("-s", s["name"], "action", "query-tab-names")
                except OSError:
                    return
                names = tabs.splitlines()
                s["tabs"] = [t.strip()[:80] for t in names if t.strip()][
                    : P.MAX_SESSION_TABS
                ]
                directory = self.tab_dirs.get(s["name"])
                if directory and names == s["tabs"]:
                    s.update(await directory.live_report(s["name"], names))

        await asyncio.gather(*(list_tabs(s) for s in sessions[:200]))
        return sessions, None

    async def _listed(self, instance: Instance | None = None) -> list[dict]:
        """Every session, exited ones too. Raises when the list is not certain."""
        proc = await asyncio.create_subprocess_exec(
            self.binary,
            "list-sessions",
            "-n",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=instance.environment(session_env()) if instance else session_env(),
        )
        out, err = await _finish(proc, 5)
        # With no sessions at all, zellij says so and exits with 1.
        if proc.returncode and not (
            proc.returncode == 1
            and (out + err).strip() == b"No active zellij sessions found."
        ):
            raise OSError("zellij list-sessions failed")
        return parse_list_sessions(out.decode(errors="replace"))

    async def _visible_alias(self, instance: Instance) -> bool:
        """Some wrappers override ZELLIJ_SOCKET_DIR. Keep normal viewing then."""
        try:
            sessions = await self._listed(instance)
        except (OSError, TimeoutError):
            return False
        return P.target_error({"session": instance.control.name}, sessions) is None

    async def create(self, *, manage: bool = False) -> str:
        """Start one detached session with the default shell in the home folder.
        Nothing here comes from a frame. Returns the name once zellij lists it."""
        if not self.binary:
            raise CreateError("failed")
        try:
            sessions = await self._listed()
            directory = None
            tracked = (socket_root() / ".tether").exists()
            if manage or tracked:
                directory = socket_directory(await self._run("--version"))
                if tracked and not directory:
                    raise CreateError("failed")
            if count_created(sessions, directory) >= MAX_CREATED:
                raise CreateError("limit")
        except (OSError, TimeoutError):
            raise CreateError("failed") from None
        # `attach -b` refuses a live name but brings an exited one back, so only
        # a name that zellij does not list at all is used.
        name = new_session_name()
        if name in {s["name"].lower() for s in sessions} or (
            directory and os.path.lexists(directory / name)
        ):
            raise CreateError("failed")
        try:
            started = time.time_ns()
            proc = await asyncio.create_subprocess_exec(
                self.binary,
                "attach",
                "--create-background",
                name,
                cwd=Path.home(),
                env=session_env(),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            raise CreateError("failed") from None
        try:
            await _finish(proc, 10)
            if proc.returncode:
                raise CreateError("failed")
            instance = None
            if manage and directory:
                # No fallback to a later session of the same name.
                with contextlib.suppress(OSError):
                    instance = Instance.claim(directory, name, started)
            for _ in range(10):
                current = await self._listed()
                if not P.target_error({"session": name}, current):
                    if (
                        instance
                        and await self._visible_alias(instance)
                        and instance.check(name)
                    ):
                        self.owned[name] = instance
                    return name
                await asyncio.sleep(0.2)
        except (OSError, TimeoutError):
            pass
        raise CreateError("unconfirmed")

    async def manage(self, p: dict) -> list[dict]:
        """One bounded mutation against a private listener, then verify its effect."""
        if not P.valid_management(p):
            raise ManageError("invalid")
        name, new = p["session"], p.get("new_name")
        instance = self.owned.get(name)
        if (
            not instance
            or instance.manage_id != p["manage_id"]
            or not instance.check(name)
        ):
            raise ManageError("stale")
        alias = instance.control.name
        if not await self._visible_alias(instance):
            raise ManageError("stale")
        current = await self._listed()
        if code := P.target_error(p, current):
            raise ManageError(code)
        if new:
            if len(os.fsencode(instance.directory / new)) >= 104:
                raise ManageError("invalid")
            if os.path.lexists(instance.directory / new):
                raise ManageError("conflict")
        if (
            any(s["name"].lower() == alias for s in current)
            or self.owned.get(name) is not instance
            or not instance.check(name)
        ):
            raise ManageError("stale")
        args = (
            ("-s", alias, "action", "rename-session", new)
            if new
            else ("kill-session", alias)
        )
        # Once dispatched, never authorize a second attempt on this identity.
        del self.owned[name]
        proc = await asyncio.create_subprocess_exec(
            self.binary,
            *args,
            env=instance.environment(session_env()),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await _finish(proc, 5)
        if not proc.returncode:
            for _ in range(10):
                sessions = await self._listed()
                if not any(s["name"] == name and not s["exited"] for s in sessions):
                    if new and not P.target_error({"session": new}, sessions):
                        self.owned[new] = instance.renamed(new)
                        return sessions
                    if not new and instance.ended():
                        return sessions
                await asyncio.sleep(0.1)
        raise ManageError("unconfirmed")

    def attach(
        self, session: str, rows: int, cols: int, *, socket_root: str | None = None
    ) -> Attachment:
        name, env = session, session_env()
        if socket_root:
            env = dict(env, ZELLIJ_SOCKET_DIR=socket_root)
        elif instance := self.owned.get(session):
            name, env = instance.control.name, instance.environment(env)
        att = Attachment([self.binary, "attach", name], rows, cols, env)
        att.zellij = True
        return att


def bind_prompt_socket(listener: socket.socket, path: Path) -> None:
    """A stopped launch agent can leave a stale socket in its private directory."""
    # Serialize concurrent restarts. Never replace a file, symlink or live listener.
    with path.with_name(path.name + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            existing = path.lstat()
        except FileNotFoundError:
            pass
        else:
            if not stat.S_ISSOCK(existing.st_mode) or existing.st_uid != os.getuid():
                raise FileExistsError(path)
            with socket.socket(socket.AF_UNIX) as check:
                check.settimeout(1)
                try:
                    check.connect(str(path))
                except ConnectionRefusedError:
                    if path.lstat().st_ino != existing.st_ino:
                        raise FileExistsError(path) from None
                    path.unlink()
                else:
                    raise FileExistsError(f"Connector already using {path}")
        listener.bind(str(path))
        listener.listen()


class DirectConnection(websockets.connect):
    """Never follow a redirect with the user's proxy credentials."""

    def process_redirect(self, exc: Exception) -> Exception:
        return exc


class Connector:
    def __init__(
        self,
        url: str,
        machine: str,
        backend: Zellij,
        projects: dict[str, Path] | None = None,
        allow_create: bool = False,
        claude_profiles: dict[str, Path] | None = None,
        allow_manage: bool = False,
        allow_tabs: bool = False,
    ):
        self.url = url
        self.proxy_auth: str | None = None
        self.machine = machine
        self.backend = backend
        self.photos = Receiver(self)
        self.streams: dict[str, Attachment | TabAttachment] = {}
        self.focus: OrderedDict[tuple[str, str], zellij_focus.Focus | None] = (
            OrderedDict()
        )
        self.room_tabs = False
        self.catalog: live_invite.Catalog | None = None
        self.catalog_profiles = tuple((claude_profiles or {}).values())
        self.senders: dict[str, asyncio.Future] = {}
        self.known: set[str] = set()
        self.ws = None
        self.quota = QuotaReader(
            claude_profiles,
            lambda: self.runner.profile_names() if self.runner else [],
        )
        self.quota_task: asyncio.Task | None = None
        self.allow_create = allow_create
        self.allow_tabs = (allow_tabs or allow_create) and bool(backend.binary)
        self.create_tabs = False
        self.agent_tabs = False
        self.displays = Displays(self)
        self.creating_tab = False
        self.tab_requests: set[str] = set()
        self.allow_manage = allow_manage and allow_create and bool(backend.binary)
        self.generation: str | None = None
        self.managing: asyncio.Task | None = None
        self.changing: set[str] = set()
        self.manage_seen: set[str] = set()
        self.list_revision = 0
        self.creating: asyncio.Task | None = None
        self.create_seen: deque[str] = deque(maxlen=256)
        self.sessions: list[dict] = []
        self.fresh: list[dict] = []  # created since the current poll began
        self.published: tuple | None = None
        self.prompts = None
        self.projects = projects or {}
        self.runner = None
        if self.projects:
            from cli.room_runner import RoomRunner

            self.runner = RoomRunner(
                self.projects,
                self._room_event,
                zellij=backend.binary,
                claude_profiles=claude_profiles,
                open_display=self.displays.open,
            )

    async def _room_event(self, type_: str, payload: dict) -> None:
        # The runner has confirmed the display is ready. A short turn can end
        # before the next poll, so list the session before offering it in Rooms.
        if payload.get("state") == "working" and payload.get("session"):
            self.backend.owned.pop(payload["session"], None)
            await self.announce(payload["session"])
        await self.send(type_, payload)

    async def send(self, type_: str, payload: dict) -> None:
        if self.ws is not None:
            await self.ws.send(json.dumps({"type": type_, "payload": payload}))

    async def _publish_quota(self, refresh: bool) -> None:
        await self.send(P.TERM_QUOTA, {"entries": await self.quota.read(refresh)})

    async def publish_sessions(self) -> None:
        if self.changing or self.creating_tab:
            return
        revision = self.list_revision
        self.fresh = []
        sessions, err = await self.backend.sessions()
        if self.catalog:
            if err:
                self.catalog.targets.clear()
            else:
                await self.catalog.refresh(sessions)
        if revision != self.list_revision:
            return  # a terminal change superseded this poll
        # This list can be older than a session created while it was read.
        names = {s["name"] for s in sessions}
        sessions += [s for s in self.fresh if s["name"] not in names]
        await self._snapshot(sessions, err)

    async def _snapshot(
        self,
        sessions: list[dict],
        err: str | None,
        request: str | None = None,
        *,
        tab_request: str | None = None,
    ) -> None:
        if self.agent_tabs:
            await self.displays.inventory()
        for item in sessions:
            item.pop("manage_id", None)
            if not self.room_tabs or err:
                item.pop("room_tabs", None)
                item.pop("tab_providers", None)
                item.pop("session_tabs", None)
                item.pop("tab_reasons", None)
            name = item["name"]
            instance = self.backend.owned.get(name)
            if self.generation and instance and not err:
                if not P.target_error({"session": name}, sessions) and instance.check(
                    name
                ):
                    item["manage_id"] = instance.manage_id
                else:
                    del self.backend.owned[name]
        for name in list(self.backend.owned):
            if not err and not any(s["name"] == name for s in sessions):
                del self.backend.owned[name]
        # A large number of long tab names can exceed the SSH line limit.
        # Omit whole sets of tabs, never part of a potentially ambiguous list.
        displays = self.displays.ids if self.agent_tabs else {}
        limit = MAX_LIST_BYTES - len(json.dumps(displays))
        encoded = json.dumps(sessions, sort_keys=True)
        if len(encoded) > limit:
            excess = len(encoded) - limit
            for item in reversed(sessions):
                if excess <= 0:
                    break
                if item.get("tabs"):
                    size = len(json.dumps(item))
                    item.pop("room_tabs", None)
                    item.pop("tab_providers", None)
                    item.pop("session_tabs", None)
                    item.pop("tab_reasons", None)
                    item["tabs"] = []
                    excess -= size - len(json.dumps(item))
            encoded = json.dumps(sessions, sort_keys=True)
        self.sessions = sessions
        self.known = {s["name"] for s in sessions}
        if self.prompts:
            live = {s["name"] for s in sessions if not s.get("exited")}
            if self.prompts.retire_missing(live):
                # The relay prunes prompts on a session report. A short-lived
                # editor can arrive between two otherwise identical polls.
                self.published = None
        catalog = (
            self.catalog.public(sessions, limit - len(encoded))
            if self.catalog and not err
            else []
        )
        snapshot = (encoded, err, catalog, displays.copy())
        if request or tab_request or snapshot != self.published:
            self.published = snapshot
            payload = {"sessions": sessions, "error": err}
            if self.agent_tabs:
                payload["agent_displays"] = displays
            if self.catalog:
                payload["conversations"] = catalog
            if request:
                payload["managed_request"] = request
            if tab_request:
                payload["tab_request"] = tab_request
            await self.send(P.TERM_SESSIONS, payload)
        await self._retire_streams()

    async def announce(self, name: str) -> None:
        """List a new session now. A full poll can be slow when others hang."""
        entry = {"name": name, "created": "", "exited": False, "tabs": []}
        self.fresh.append(entry)
        sessions = [s for s in self.sessions if s["name"] != name]
        self.published = None
        await self._snapshot([*sessions, entry], None)

    async def poll_sessions(self) -> None:
        while True:
            await self.publish_sessions()
            await asyncio.sleep(POLL_SECONDS)

    async def _create(self, request: str) -> None:
        try:
            name = await self.backend.create(manage=bool(self.generation))
            # The server and `known` must list the session before it can open.
            await self.announce(name)
        except CreateError as exc:
            await self.send(
                P.TERM_CREATE_FAILED, {"request": request, "code": exc.code}
            )
        else:
            await self.send(P.TERM_CREATED, {"request": request, "session": name})

    async def _start_create(self, request: object) -> None:
        """Handle each request once. Never queue, retry or replay a creation."""
        if not isinstance(request, str) or not P.REQUEST_RE.fullmatch(request):
            return
        if request in self.create_seen:
            return
        self.create_seen.append(request)
        code = None
        if not self.allow_create:
            code = "refused"
        elif self.changing or (self.creating and not self.creating.done()):
            code = "busy"
        if code:
            await self.send(P.TERM_CREATE_FAILED, {"request": request, "code": code})
            return
        # A task, so a slow start does not hold up keys for other sessions.
        self.creating = asyncio.create_task(self._create(request))
        self.creating.add_done_callback(lambda t: t.cancelled() or t.exception())

    def _tab_origin(self, p: dict) -> Attachment | TabAttachment | None:
        att = self.streams.get(p["stream"])
        session = p["session"]
        if (
            not self.allow_tabs
            or not self.create_tabs
            or not self.room_tabs
            or self.ws is None
            or self.machine != p["machine"]
            or not att
            or att.session != session
            or att.progress
            or not att.live()
            or session in self.changing
            or session not in self.known
            or P.target_error(p, self.sessions)
            or (
                att.instance
                and (
                    self.backend.owned.get(session) is not att.instance
                    or not att.instance.check(session)
                )
            )
        ):
            return None
        if isinstance(att, TabAttachment):
            if not att.standalone or not self._listed_tab(session, att.tab, True):
                return None
        elif not P.opaque_id(att.viewer):
            return None
        return att

    async def publish_tab(
        self, session: str, report: dict, *, request: str | None = None
    ) -> None:
        sessions = [s.copy() for s in self.sessions]
        [row] = [s for s in sessions if s["name"] == session]
        row.pop("room_tabs", None)
        row.pop("tab_providers", None)
        row.pop("tab_reasons", None)
        row.update(report)
        await self._snapshot(sessions, None, tab_request=request)

    async def _create_tab(self, p: dict, att: Attachment | TabAttachment) -> None:
        def live() -> bool:
            return self._tab_origin(p) is att

        code = "unavailable"
        try:
            async with asyncio.timeout(zellij_new_tab.VERIFY_SECONDS):
                # Zellij publishes the new title before the pane metadata.
                # Hold scoped renders for this session until both agree so
                # the temporary mismatch cannot retire a verified viewer.
                async with contextlib.AsyncExitStack() as locks:
                    for other in list(self.streams.values()):
                        if (
                            isinstance(other, TabAttachment)
                            and other.session == att.session
                        ):
                            await locks.enter_async_context(other.lock)
                    report, tab = await att.tab_source.create(self.sessions, live)
                code = "unconfirmed"
                if not live():
                    raise zellij_new_tab.Unconfirmed
                await self.publish_tab(att.session, report, request=p["request"])
                if not live() or not self._listed_tab(att.session, tab, True):
                    raise zellij_new_tab.Unconfirmed
        except (zellij_new_tab.Unconfirmed, TimeoutError):
            code = "unconfirmed"
        except zellij_focus.UNAVAILABLE:
            pass
        else:
            await self.send(P.TERM_TAB_CREATED, dict(p, tab=tab))
            return
        finally:
            self.creating_tab = False
        await self.send(P.TERM_TAB_CREATE_FAILED, dict(request=p["request"], code=code))

    async def _start_create_tab(self, p: dict) -> None:
        request = p.get("request")
        if not P.opaque_id(request) or request in self.tab_requests:
            return
        code = "refused"
        if len(self.tab_requests) < P.MAX_TAB_REQUESTS:
            self.tab_requests.add(request)
            if not self.allow_tabs or not self.create_tabs or not self.room_tabs:
                code = "refused"
            elif not P.valid_create_tab(p) or not (att := self._tab_origin(p)):
                code = "stale"
            elif self.changing or (self.creating and not self.creating.done()):
                code = "busy"
            elif not att.tab_source:
                code = "unavailable"
            else:
                [row] = [s for s in self.sessions if s["name"] == att.session]
                tabs = P.session_tabs(row)
                if not tabs:
                    code = "unavailable"
                elif len(tabs) >= P.MAX_SESSION_TABS:
                    code = "limit"
                else:
                    self.list_revision += 1
                    self.creating_tab = True
                    self.creating = asyncio.create_task(self._create_tab(p.copy(), att))
                    self.creating.add_done_callback(
                        lambda t: t.cancelled() or t.exception()
                    )
                    return
        await self.send(P.TERM_TAB_CREATE_FAILED, dict(request=request, code=code))

    async def _retire_streams(self) -> None:
        stale = [
            sid
            for sid, att in self.streams.items()
            if att.session in self.changing
            or (
                isinstance(att, TabAttachment)
                and not self._listed_tab(att.session, att.tab, att.standalone)
            )
            or (
                att.instance and self.backend.owned.get(att.session) is not att.instance
            )
        ]
        for sid in stale:
            await self._detach(sid)
            await self.send(P.TERM_CLOSED, {"stream": sid, "reason": "Session changed"})

    async def _manage(self, p: dict) -> None:
        request = p["request"]
        code = err = None
        try:
            async with asyncio.timeout(MANAGE_SECONDS):
                await self._retire_streams()
                sessions = await self.backend.manage(p)
        except ManageError as exc:
            code = exc.code
        except (TimeoutError, OSError):
            code = "unconfirmed"
        if code:
            try:
                sessions = await self.backend._listed()
            except (OSError, TimeoutError):
                sessions, err = [], "Could not refresh the Zellij session list."
        # Send the actual list first, even when the command was not confirmed.
        await self._snapshot(sessions, err, request)
        if code:
            await self.send(P.TERM_MANAGE_FAILED, {"request": request, "code": code})
        else:
            await self.send(P.TERM_MANAGED, P.manage_result(p))

    async def _start_manage(self, p: dict) -> None:
        request = p.get("request")
        if not P.opaque_id(request) or request in self.manage_seen:
            return
        code = None
        if not self.allow_manage or not self.generation:
            code = "refused"
        elif not P.valid_management(p):
            code = "invalid"
        elif p["machine"] != self.machine or p["generation"] != self.generation:
            code = "stale"
        elif self.changing or (self.creating and not self.creating.done()):
            code = "busy"
        elif not any(
            s["name"] == p["session"] and s.get("manage_id") == p["manage_id"]
            for s in self.sessions
        ):
            code = "stale"
        else:
            code = P.target_error(p, self.sessions)
        if len(self.manage_seen) >= P.MAX_MANAGE_REQUESTS:
            code = "refused"
        else:
            self.manage_seen.add(request)
        if code:
            await self.send(P.TERM_MANAGE_FAILED, {"request": request, "code": code})
            return
        self.list_revision += 1
        self.changing = {p["session"]}
        if "new_name" in p:
            self.changing.add(p["new_name"])
        for att in self.streams.values():
            if att.session in self.changing:
                att.typing = False

        async def run() -> None:
            try:
                await self._manage(p)
            finally:
                self.changing.clear()

        self.managing = asyncio.create_task(run())
        self.managing.add_done_callback(lambda t: t.cancelled() or t.exception())

    def _pump(self, sid: str, att: Attachment) -> None:
        """Read what the program wrote and send it to tether, in order, without
        splitting a repaint. When the send queue is full, stop reading until it
        drains, so a slow link slows the program's output instead of piling up
        memory here."""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        frames = Frames(negotiate=att.zellij)
        limit = MAX_PENDING_OUTPUT * READ_CHUNK
        pending = 0  # bytes queued and not yet sent
        paused = False
        deadline: asyncio.TimerHandle | None = None

        def put(data: bytes) -> None:
            nonlocal paused, pending
            queue.put_nowait(data)
            pending += len(data)
            if not paused and (queue.qsize() >= MAX_PENDING_OUTPUT or pending >= limit):
                loop.remove_reader(att.master)
                paused = True

        def watch(restart: bool) -> None:
            nonlocal deadline
            if deadline and (restart or not frames.holding):
                deadline.cancel()
                deadline = None
            if frames.holding and not deadline:
                deadline = loop.call_later(MAX_HOLD_SECONDS, expired)

        def expired() -> None:
            nonlocal deadline
            deadline = None
            if att.closed:
                return
            if paused:
                watch(False)  # the rest is waiting for us to read it
            elif rest := frames.flush():
                put(rest)

        def readable() -> None:
            try:
                data = os.read(att.master, READ_CHUNK)
            except OSError:
                data = b""
            if not data:
                loop.remove_reader(att.master)
                if rest := frames.flush():
                    queue.put_nowait(rest)
                watch(False)
                queue.put_nowait(None)  # tells the sender to finish
                asyncio.ensure_future(self._ended(sid))
                return
            data, asked = frames.feed(data)
            if asked:
                # A fixed terminal capability reply to the Zellij client's own
                # startup question. It is not browser input and the client
                # reads it itself, so no pane receives it.
                with contextlib.suppress(OSError):
                    os.write(att.master, SUPPORTED)
            if data:
                put(data)
            watch(bool(data))

        async def sender() -> None:
            nonlocal paused, pending
            while True:
                data = await queue.get()
                if data is None:
                    return
                await self.send(
                    "term_output",
                    {"stream": sid, "data": base64.b64encode(data).decode()},
                )
                pending -= len(data)
                if (
                    paused
                    and queue.qsize() <= MAX_PENDING_OUTPUT // 2
                    and pending <= limit // 2
                ):
                    paused = False
                    if sid in self.streams:
                        loop.add_reader(att.master, readable)

        self.senders[sid] = asyncio.ensure_future(sender())
        loop.add_reader(att.master, readable)

    async def _ended(self, sid: str) -> None:
        self.photos.clear(sid)
        att = self.streams.pop(sid, None)
        task = self.senders.pop(sid, None)
        if task:
            # Let the queued output go out before saying the stream ended.
            with contextlib.suppress(Exception):
                await asyncio.wait_for(task, timeout=5)
        if att:
            await att.stop()
            await self.send("term_closed", {"stream": sid, "reason": "detached"})

    async def _detach(self, sid: str) -> None:
        self.photos.clear(sid)
        att = self.streams.pop(sid, None)
        task = self.senders.pop(sid, None)
        if task:
            task.cancel()
        if isinstance(att, TabAttachment):
            att.close()
            if task:
                await asyncio.gather(task, return_exceptions=True)
            return
        if att:
            try:
                asyncio.get_running_loop().remove_reader(att.master)
            except (ValueError, OSError):
                pass
            if not att.viewer or not att.live() or att.session in self.changing:
                await att.stop()
                return
            saved = None
            with att.discard_output():
                try:
                    saved = await zellij_focus.remember(self, att)
                except zellij_focus.UNAVAILABLE:
                    pass  # An uncertain selection must never prevent detach.
                finally:
                    if not att.closed:
                        await att.stop()
            # A failed capture must not silently resume typing on a default pane.
            self.focus[att.viewer, att.session] = saved
            if len(self.focus) > 256:
                self.focus.popitem(last=False)

    def _listed_tab(self, session: str, tab: object, standalone: bool = False) -> bool:
        listing = P.session_tabs if standalone else P.listed_tabs
        return bool(
            self.room_tabs
            and P.valid_tab(tab)
            and session not in self.changing
            and not P.PROGRESS_RE.fullmatch(session)
            and not P.target_error({"session": session}, self.sessions)
            and any(s["name"] == session and tab in listing(s) for s in self.sessions)
        )

    async def _watch_tab(self, sid: str, att: TabAttachment, names: list[str]) -> None:
        reason = UNAVAILABLE
        try:
            async with asyncio.timeout(8) as timer:
                await att.check_target(names)
                async with att.client:
                    await att.start()
                    if not self._listed_tab(att.session, att.tab, att.standalone):
                        return
                    att.client.query_timeout = 2
                    timer.reschedule(None)
                    await self.send(
                        P.TERM_TAB_READY,
                        dict(stream=sid, session=att.session, tab=att.tab),
                    )
                    while att.live():
                        data = await att.output()
                        # One render per message where it fits, so it paints whole.
                        for pos in range(0, len(data), MAX_FRAME):
                            chunk = base64.b64encode(
                                data[pos : pos + MAX_FRAME]
                            ).decode()
                            await self.send(P.TERM_OUTPUT, dict(stream=sid, data=chunk))
        except TabUnavailable as exc:
            reason = str(exc)
        except TimeoutError:
            reason = "Timed out verifying the selected tab. Check Zellij and try again."
        except (ValueError, OSError, EOFError, KeyError, TypeError, RecursionError):
            pass
        finally:
            att.close()
            if self.streams.get(sid) is att:
                self.photos.clear(sid)
                self.streams.pop(sid)
                self.senders.pop(sid)
                await self.send(P.TERM_CLOSED, dict(stream=sid, reason=reason))

    async def handle(self, frame: dict) -> None:
        t = frame.get("type")
        p = frame.get("payload") or {}
        if not isinstance(p, dict):
            return
        sid = str(p.get("stream", ""))
        if att := self.streams.get(sid):
            if t in (P.TERM_INPUT, P.TERM_TYPING, P.TERM_RESIZE) and (
                att.session in self.changing
                or (
                    att.instance
                    and (
                        self.backend.owned.get(att.session) is not att.instance
                        or not att.instance.check(att.session)
                    )
                )
            ):
                att.typing = False
                return
        if t == P.TERM_QUOTA_REQUEST:
            # A read takes seconds, so it must not stall terminal frames. One at
            # a time is enough: its answer goes to every open browser.
            if not self.quota_task or self.quota_task.done():
                self.quota_task = asyncio.create_task(
                    self._publish_quota(p.get("refresh") is True)
                )
        elif t in ("room_run", "room_cancel") and self.runner:
            await self.runner.handle(frame)
        elif t == P.ROOM_TAB_CREATE:
            await self.displays.create(p)
        elif t == P.ROOM_TAB_RELEASE and self.agent_tabs:
            await self.displays.release(p)
        elif t == P.TERM_SESSION_INVITE and self.catalog:
            self.catalog.invite(p)
        elif t == P.TERM_PHOTO:
            await self.photos.receive(p)
        elif t == P.TERM_CREATE:
            await self._start_create(p.get("request"))
        elif t == P.TERM_CREATE_TAB:
            await self._start_create_tab(p)
        elif t == P.TERM_MANAGE:
            await self._start_manage(p)
        elif (
            t == P.TERM_ANSWER
            and self.prompts
            and isinstance(p.get("session"), str)
            and p.get("session") not in self.changing
        ):
            self.prompts.answer(p)
        elif t in (P.TERM_ATTACH, P.TERM_ATTACH_TAB):
            session = p.get("session")
            rows, cols = p.get("rows", 30), p.get("cols", 100)
            instance = (
                self.backend.owned.get(session) if isinstance(session, str) else None
            )
            if (
                not isinstance(session, str)
                or not SESSION_RE.fullmatch(session)
                or session in (".", "..", "help", "options")
                or session not in self.known
                or session in self.changing
                or p.get("manage_id") != (instance.manage_id if instance else None)
                or (instance and not instance.check(session))
                or sid in self.streams
                or len(self.streams) >= MAX_STREAMS
                or not _valid_size(rows, cols)
                or (t == P.TERM_ATTACH and ("tab" in p or "standalone" in p))
            ):
                await self.send(
                    "term_closed", {"stream": sid, "reason": "could not attach"}
                )
                return
            source = None
            if self.create_tabs and (
                (t == P.TERM_ATTACH and P.opaque_id(p.get("viewer")))
                or (t == P.TERM_ATTACH_TAB and p.get("standalone") is True)
            ):
                if directory := self.backend.tab_dirs.get(session):
                    source = await asyncio.to_thread(
                        zellij_new_tab.Source.capture, directory, session
                    )
            if t == P.TERM_ATTACH_TAB:
                directory = self.backend.tab_dirs.get(session)
                standalone = p.get("standalone") is True
                if not (
                    directory
                    and ("standalone" not in p or standalone)
                    and self._listed_tab(session, p.get("tab"), standalone)
                    and P.opaque_id(p.get("stream"))
                ):
                    await self.send(P.TERM_CLOSED, dict(stream=sid, reason=UNAVAILABLE))
                    return
                names = next(s["tabs"] for s in self.sessions if s["name"] == session)
                att = TabAttachment(
                    directory,
                    session,
                    p["tab"].copy(),
                    rows,
                    cols,
                    instance,
                    standalone=standalone,
                )
                att.tab_source = source
                att.progress = self.displays.owns(att.tab)
                self.streams[sid] = att
                self.senders[sid] = asyncio.create_task(
                    self._watch_tab(sid, att, names)
                )
                return
            viewer = p.get("viewer")
            if (
                not P.opaque_id(viewer)
                or P.PROGRESS_RE.fullmatch(session)
                or not self.backend.directory
            ):
                viewer = None
            if viewer and (viewer, session) in self.focus:
                saved = self.focus.pop((viewer, session))
                try:
                    if saved is None:
                        raise ValueError("Uncertain previous tab")
                    att = await zellij_focus.restore(self, session, rows, cols, saved)
                except zellij_focus.UNAVAILABLE:
                    await self.send(
                        P.TERM_CLOSED,
                        dict(
                            stream=sid,
                            reason="Could not restore the tab. "
                            "Open the session again to choose a tab.",
                        ),
                    )
                    return
            else:
                att = self.backend.attach(session, rows, cols)
            att.viewer = viewer
            att.tab_source = source
            att.progress = bool(P.PROGRESS_RE.fullmatch(session))
            att.session, att.instance = session, instance
            self.streams[sid] = att
            self._pump(sid, att)
        elif t == "term_detach":
            await self._detach(sid)
        elif t == "term_typing" and sid in self.streams:
            att = self.streams[sid]
            att.typing = not att.progress and att.live() and p.get("on") is True
        elif t == "term_input" and sid in self.streams:
            data = p.get("data")
            if isinstance(data, str) and isinstance(att, TabAttachment):
                try:
                    await att.send_input(data)
                except (
                    ValueError,
                    OSError,
                    EOFError,
                    KeyError,
                    TypeError,
                    RecursionError,
                ):
                    if self.streams.get(sid) is att:
                        await self._detach(sid)
                        await self.send(
                            P.TERM_CLOSED, dict(stream=sid, reason=UNAVAILABLE)
                        )
            elif isinstance(data, str):
                att.write(data)
        elif t == "term_resize" and sid in self.streams:
            rows, cols = p.get("rows", 30), p.get("cols", 100)
            if _valid_size(rows, cols):
                self.streams[sid].resize(rows, cols)

    async def run_once(self) -> None:
        headers = {"Authorization": self.proxy_auth} if self.proxy_auth else None
        async with DirectConnection(
            self.url, max_size=2**20, additional_headers=headers
        ) as ws:
            await self.serve(ws)

    async def serve(self, ws, *, stdio: bool = False) -> None:
        offer_tabs = self.allow_tabs and (not stdio or self.allow_create)
        offer_displays = (
            offer_tabs
            and not stdio
            and self.runner is not None
            and await self.displays.supported()
        )
        await ws.send(
            json.dumps(
                {
                    "type": P.TERM_REGISTER,
                    "payload": {
                        "machine": self.machine,
                        "backend": self.backend.name,
                        "photos": bool(self.backend.binary),
                        "terminal_files": bool(self.backend.binary),
                        "room_tabs": bool(self.backend.binary),
                        "session_catalog": bool(self.backend.binary),
                        "token": "" if stdio else TOKEN,
                        "quota": self.quota.enabled,
                        "projects": list(self.projects),
                        "providers": self.runner.providers if self.runner else [],
                        "agent_options": True,
                        "provider_status": self.runner.provider_status
                        if self.runner
                        else {name: {"code": "no_projects"} for name in ROOM_PROVIDERS},
                        "claude_profiles": self.runner.profile_names()
                        if self.runner
                        else [],
                        "create": self.allow_create and bool(self.backend.binary),
                        "create_tabs": offer_tabs,
                        **({"agent_tabs": True} if offer_displays else {}),
                        "manage": self.allow_manage,
                    },
                }
            )
        )
        first = json.loads(await ws.recv())
        if first.get("payload", {}).get("code") == "machine_name_taken":
            # A stale socket can briefly outlive a network interruption.
            raise ConnectionError("name in use, choose a unique --machine")
        if first.get("type") != "term_registered":
            raise RuntimeError(f"tether refused this connector: {first}")
        destination = "stdio" if stdio else self.url
        print(
            f"tether-term: {self.machine} connected to {destination}",
            flush=True,
            file=sys.stderr,
        )
        self.ws = ws
        reply = first.get("payload", {})
        self.photos.enabled = bool(self.backend.binary) and (
            reply.get("ok") is True and reply.get("photos") is True
        )
        self.photos.files = self.photos.enabled and reply.get("terminal_files") is True
        self.room_tabs = bool(self.backend.binary) and (
            reply.get("ok") is True and reply.get("room_tabs") is True
        )
        self.create_tabs = (
            offer_tabs and self.room_tabs and reply.get("create_tabs") is True
        )
        self.agent_tabs = (
            self.create_tabs and offer_displays and reply.get("agent_tabs") is True
        )
        if self.room_tabs and reply.get("session_catalog") is True:
            if origin := live_invite.origin(reply, "" if stdio else self.url):
                self.catalog = live_invite.Catalog(self, origin)
        generation = reply.get("generation")
        if self.allow_manage and reply.get("ok") is True and P.opaque_id(generation):
            self.generation = generation
        self.published = None
        if self.prompts:
            await self.prompts.publish()
        poller = asyncio.create_task(self.poll_sessions())
        try:
            async for raw in ws:
                await self.handle(json.loads(raw))
        finally:
            self.ws = None
            self.photos.enabled = False
            self.photos.files = False
            self.room_tabs = False
            self.create_tabs = False
            self.agent_tabs = False
            self.displays.ids.clear()
            self.photos.clear()
            tasks = [
                t for t in (poller, self.creating, self.managing, self.quota_task) if t
            ]
            if self.catalog:
                tasks.extend(self.catalog.tasks)
                self.catalog = None
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.creating = self.managing = self.quota_task = None
            self.creating_tab = False
            self.tab_requests.clear()
            self.generation = None
            self.manage_seen.clear()
            self.changing.clear()
            self.known.clear()
            if self.runner:
                await self.runner.disconnect()
            if self.prompts:
                self.prompts.disconnect()
            for sid in list(self.streams):
                await self._detach(sid)
            self.sessions.clear()
            self.backend.owned.clear()

    async def run(self, path: Path | None = None) -> None:
        async with self.photos.maintain():
            await self._run(path)

    async def _run(self, path: Path | None) -> None:
        if not path:
            await self._connect()
            return
        check_directory(path)
        self.prompts = PromptSocket(self)
        with socket.socket(socket.AF_UNIX) as listener:
            bind_prompt_socket(listener, path)
            try:
                async with await asyncio.start_unix_server(
                    self.prompts.receive, sock=listener, limit=1024
                ):
                    await self._connect()
            finally:
                path.unlink(missing_ok=True)

    async def _connect(self) -> None:
        delay = 1.0
        while True:
            try:
                await self.run_once()
                delay = 1.0
            except InvalidStatus as exc:
                response = exc.response
                if response.status_code != 401:
                    raise
                challenge = response.headers.get("WWW-Authenticate", "")
                if not (
                    self.url.startswith("wss://")
                    and challenge.lower().startswith("basic ")
                    and sys.stdin.isatty()
                ):
                    raise SystemExit(
                        "Proxy login requires wss:// and an interactive terminal."
                    ) from None
                if self.proxy_auth:
                    raise SystemExit(
                        "Proxy login rejected. Check the username and password."
                    ) from None
                username = input(f"Proxy username for {self.url}: ")
                self.proxy_auth = build_authorization_basic(
                    username, getpass.getpass("Proxy password: ")
                )
                continue
            except (OSError, websockets.WebSocketException) as e:
                print(
                    f"tether-term: not connected ({e}); retrying in {delay:.0f}s",
                    flush=True,
                )
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30.0)


def project_paths(values: list[str]) -> dict[str, Path]:
    projects = {}
    for value in values:
        alias, _, raw = value.partition("=")
        path = Path(raw).expanduser()
        if (
            not MACHINE_RE.fullmatch(alias)
            or alias in projects
            or not path.is_absolute()
            or not path.is_dir()
            or len(projects) >= 100
        ):
            raise ValueError("Use unique --project NAME=/absolute/directory entries")
        projects[alias] = path.resolve(strict=True)
    return projects


def profile_paths(values: list[str], *, remote: bool = False) -> dict[str, Path]:
    """Check SSH arguments locally, and directories only on the execution host."""
    profiles = {}
    error = "Use unique --claude-profile NAME=/absolute/directory entries"
    for value in values:
        alias, _, raw = value.partition("=")
        path = Path(raw)
        if (
            not PROFILE_RE.fullmatch(alias)
            or alias in profiles
            or len(profiles) >= MAX_PROFILES
            or not path.is_absolute()
            or "\x00" in raw
        ):
            raise ValueError(error)
        if not remote:
            try:
                if path.is_symlink() or not path.is_dir():
                    raise ValueError(error)
                path = path.resolve(strict=True)
            except (OSError, RuntimeError):
                raise ValueError(error) from None
        profiles[alias] = path
    return profiles


def main() -> None:
    ap = argparse.ArgumentParser(
        prog="tether-term", description=__doc__.split("\n")[0], allow_abbrev=False
    )
    ap.add_argument("--url", default=DEFAULT_URL)
    ap.add_argument(
        "--machine",
        default=default_machine_name(),
        help="name shown in tether (default: this machine's host name)",
    )
    ap.add_argument("--zellij", default=None, help="path to the zellij binary")
    ap.add_argument("--input-socket", type=Path, help="opt in to Git editor prompts")
    ap.add_argument(
        "--project",
        action="append",
        default=[],
        metavar="NAME=/path",
        help="Allow room agents in this directory (repeatable)",
    )
    ap.add_argument(
        "--claude-profile",
        action="append",
        default=[],
        metavar="NAME=/absolute/path",
        help="Offer a named Claude configuration directory (repeatable)",
    )
    ap.add_argument(
        "--allow-new-tabs",
        action="store_true",
        help="Allow new shell tabs in open standalone sessions on a direct connector",
    )
    ap.add_argument(
        "--allow-new-terminals",
        action="store_true",
        help="Let the browser start new Zellij sessions and shell tabs",
    )
    ap.add_argument(
        "--allow-manage-terminals",
        action="store_true",
        help="Allow confirmed rename and end for new terminals on this computer",
    )
    ap.add_argument("--stdio", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()
    if not MACHINE_RE.fullmatch(args.machine):
        ap.error("--machine may only use letters, digits, dot, dash and underscore")
    backend = Zellij(args.zellij)
    if backend.binary and not Path(backend.binary).exists():
        ap.error(f"zellij not found at {backend.binary}")
    try:
        connector = Connector(
            args.url,
            args.machine,
            backend,
            project_paths(args.project),
            args.allow_new_terminals,
            profile_paths(args.claude_profile),
            allow_manage=args.allow_manage_terminals,
            allow_tabs=args.allow_new_tabs,
        )
        if args.stdio:
            from cli.ssh import remote

            asyncio.run(remote(connector))
        else:
            asyncio.run(connector.run(args.input_socket))
    except (ValueError, OSError) as exc:
        ap.error(str(exc))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
