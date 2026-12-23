"""tether-term: the terminal connector. Run one on each machine whose zellij
sessions you want to see in tether.

It dials out to tether (so the machine needs no open port and tether holds no SSH
keys), reports the machine's zellij sessions every few seconds, and when you open
a session in the browser it runs `zellij attach <session>` in a pseudo-terminal
and passes the bytes back and forth. tether itself only relays; this process is
the one that runs commands, as you, on this machine.

    uv run tether-term                       # this machine, local tether
    uv run tether-term --url ws://HOST:4444/ws/terminal --machine laptop

With --allow-new-terminals the browser may also ask for a new session. This
connector picks its name and starts your default shell. Off by default.

Sessions open view only. Keystrokes reach the session only after you turn on
"Type" in the browser, and this connector checks that too.

While a session is open in the browser, zellij draws it at the smaller of the
attached screens, so a phone shrinks your desk view until you close it there.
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
from collections import deque
from pathlib import Path

import websockets
from websockets.exceptions import InvalidStatus
from websockets.headers import build_authorization_basic

from cli.prompt_socket import PromptSocket, check_directory
from cli.tether_connect import TOKEN
from server import protocol as P
from server.agent_options import MAX_PROFILES, PROFILE_RE, ROOM_PROVIDERS

DEFAULT_URL = "ws://127.0.0.1:4444/ws/terminal"
SESSION_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
MACHINE_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
POLL_SECONDS = 3.0
READ_CHUNK = 16 * 1024
MAX_STREAMS = 8
MAX_CREATED = 16  # live sessions started from the browser, per machine
MAX_PENDING_OUTPUT = 32  # output chunks queued per stream before reading pauses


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


CREATED_RE = re.compile(r"term-[0-9a-f]{8}")


def new_session_name() -> str:
    return "term-" + secrets.token_hex(4)


_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def parse_list_sessions(text: str) -> list[dict]:
    """Parse `zellij list-sessions -n`, one session per line, for example:
    `work [Created 2h 5m ago] (EXITED - attach to resurrect)`."""
    out = []
    for raw in text.splitlines():
        line = _ANSI.sub("", raw).strip()
        if not line:
            continue
        name = line.split()[0]
        if not SESSION_RE.match(name):
            continue
        created = ""
        m = re.search(r"\[Created (.+?) ago\]", line)
        if m:
            created = m.group(1)
        out.append({"name": name, "created": created, "exited": "EXITED" in line})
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
        self.closed = False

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

    def close(self) -> None:
        """Detach: SIGHUP makes `zellij attach` leave and the session keeps
        running."""
        if self.closed:
            return
        self.closed = True
        try:
            self.proc.send_signal(signal.SIGHUP)
        except ProcessLookupError:
            pass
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

    async def _run(self, *args: str, timeout: float = 5.0) -> str:
        proc = await asyncio.create_subprocess_exec(
            self.binary,
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=session_env(),
        )
        try:
            out, _ = await _finish(proc, timeout)
        except TimeoutError:
            return ""
        return out.decode(errors="replace")

    async def sessions(self) -> tuple[list[dict], str | None]:
        if not self.binary:
            return [], "zellij is not installed on this machine"
        text = await self._run("list-sessions", "-n")
        sessions = parse_list_sessions(text)
        for s in sessions[:30]:
            if s["exited"]:
                s["tabs"] = []
                continue
            tabs = await self._run("-s", s["name"], "action", "query-tab-names")
            s["tabs"] = [t.strip() for t in tabs.splitlines() if t.strip()][:50]
        return sessions, None

    async def _listed(self) -> list[dict]:
        """Every session, exited ones too. Raises when the list is not certain."""
        proc = await asyncio.create_subprocess_exec(
            self.binary,
            "list-sessions",
            "-n",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=session_env(),
        )
        out, err = await _finish(proc, 5)
        # With no sessions at all, zellij says so and exits with 1.
        if proc.returncode and b"No active zellij sessions" not in out + err:
            raise OSError("zellij list-sessions failed")
        return parse_list_sessions(out.decode(errors="replace"))

    async def create(self) -> str:
        """Start one detached session with the default shell in the home folder.
        Nothing here comes from a frame. Returns the name once zellij lists it."""
        if not self.binary:
            raise CreateError("failed")
        try:
            sessions = await self._listed()
        except (OSError, TimeoutError):
            raise CreateError("failed") from None
        live = [s for s in sessions if not s["exited"]]
        if sum(bool(CREATED_RE.fullmatch(s["name"])) for s in live) >= MAX_CREATED:
            raise CreateError("limit")
        # `attach -b` refuses a live name but brings an exited one back, so only
        # a name that zellij does not list at all is used.
        name = new_session_name()
        if name in {s["name"] for s in sessions}:
            raise CreateError("failed")
        try:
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
            for _ in range(10):
                if any(
                    s["name"] == name and not s["exited"] for s in await self._listed()
                ):
                    return name
                await asyncio.sleep(0.2)
        except (OSError, TimeoutError):
            pass
        raise CreateError("unconfirmed")

    def attach(self, session: str, rows: int, cols: int) -> Attachment:
        return Attachment([self.binary, "attach", session], rows, cols, session_env())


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
    ):
        self.url = url
        self.proxy_auth: str | None = None
        self.machine = machine
        self.backend = backend
        self.streams: dict[str, Attachment] = {}
        self.senders: dict[str, asyncio.Future] = {}
        self.known: set[str] = set()
        self.ws = None
        self.allow_create = allow_create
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
            )

    async def _room_event(self, type_: str, payload: dict) -> None:
        # The runner has confirmed the display is ready. A short turn can end
        # before the next poll, so list the session before offering it in Rooms.
        if payload.get("state") == "working" and payload.get("session"):
            await self.announce(payload["session"])
        await self.send(type_, payload)

    async def send(self, type_: str, payload: dict) -> None:
        if self.ws is not None:
            await self.ws.send(json.dumps({"type": type_, "payload": payload}))

    async def publish_sessions(self) -> None:
        self.fresh = []
        sessions, err = await self.backend.sessions()
        # This list can be older than a session created while it was read.
        names = {s["name"] for s in sessions}
        sessions += [s for s in self.fresh if s["name"] not in names]
        self.sessions = sessions
        self.known = {s["name"] for s in sessions}
        if self.prompts:
            live = {s["name"] for s in sessions if not s.get("exited")}
            self.prompts.retire_missing(live)
        snapshot = (json.dumps(sessions, sort_keys=True), err)
        if snapshot != self.published:
            self.published = snapshot
            await self.send("term_sessions", {"sessions": sessions, "error": err})

    async def announce(self, name: str) -> None:
        """List a new session now. A full poll can be slow when others hang."""
        entry = {"name": name, "created": "", "exited": False, "tabs": []}
        self.fresh.append(entry)
        self.known.add(name)
        if all(s["name"] != name for s in self.sessions):
            self.sessions = [*self.sessions, entry]
        self.published = None  # the next poll sends its tabs
        await self.send("term_sessions", {"sessions": self.sessions, "error": None})

    async def poll_sessions(self) -> None:
        while True:
            await self.publish_sessions()
            await asyncio.sleep(POLL_SECONDS)

    async def _create(self, request: str) -> None:
        try:
            name = await self.backend.create()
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
        elif self.creating and not self.creating.done():
            code = "busy"
        if code:
            await self.send(P.TERM_CREATE_FAILED, {"request": request, "code": code})
            return
        # A task, so a slow start does not hold up keys for other sessions.
        self.creating = asyncio.create_task(self._create(request))
        self.creating.add_done_callback(lambda t: t.cancelled() or t.exception())

    def _pump(self, sid: str, att: Attachment) -> None:
        """Read what the program wrote and send it to tether, in order. When the
        send queue is full, stop reading until it drains, so a slow link slows
        the program's output instead of piling up memory here."""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue(maxsize=MAX_PENDING_OUTPUT)
        paused = False

        def readable() -> None:
            nonlocal paused
            try:
                data = os.read(att.master, READ_CHUNK)
            except OSError:
                data = b""
            if not data:
                loop.remove_reader(att.master)
                if not queue.full():
                    queue.put_nowait(None)  # tells the sender to finish
                asyncio.ensure_future(self._ended(sid))
                return
            queue.put_nowait(data)
            if queue.full():
                loop.remove_reader(att.master)
                paused = True

        async def sender() -> None:
            nonlocal paused
            while True:
                data = await queue.get()
                if data is None:
                    return
                await self.send(
                    "term_output",
                    {"stream": sid, "data": base64.b64encode(data).decode()},
                )
                if paused and queue.qsize() <= MAX_PENDING_OUTPUT // 2:
                    paused = False
                    if sid in self.streams:
                        loop.add_reader(att.master, readable)

        self.senders[sid] = asyncio.ensure_future(sender())
        loop.add_reader(att.master, readable)

    async def _ended(self, sid: str) -> None:
        att = self.streams.pop(sid, None)
        task = self.senders.pop(sid, None)
        if task:
            # Let the queued output go out before saying the stream ended.
            with contextlib.suppress(Exception):
                await asyncio.wait_for(task, timeout=5)
        if att:
            await asyncio.to_thread(att.close)
            await self.send("term_closed", {"stream": sid, "reason": "detached"})

    async def _detach(self, sid: str) -> None:
        att = self.streams.pop(sid, None)
        task = self.senders.pop(sid, None)
        if task:
            task.cancel()
        if att:
            try:
                asyncio.get_running_loop().remove_reader(att.master)
            except (ValueError, OSError):
                pass
            await asyncio.to_thread(att.close)

    async def handle(self, frame: dict) -> None:
        t = frame.get("type")
        p = frame.get("payload") or {}
        sid = str(p.get("stream", ""))
        if t in ("room_run", "room_cancel") and self.runner:
            await self.runner.handle(frame)
        elif t == P.TERM_CREATE:
            await self._start_create(p.get("request"))
        elif t == P.TERM_ANSWER and self.prompts:
            self.prompts.answer(p)
        elif t == "term_attach":
            session = p.get("session")
            if (
                not isinstance(session, str)
                or not SESSION_RE.match(session)
                or session not in self.known
                or len(self.streams) >= MAX_STREAMS
            ):
                await self.send(
                    "term_closed", {"stream": sid, "reason": "could not attach"}
                )
                return
            att = self.backend.attach(
                session, int(p.get("rows", 30)), int(p.get("cols", 100))
            )
            att.progress = bool(P.PROGRESS_RE.fullmatch(session))
            self.streams[sid] = att
            self._pump(sid, att)
        elif t == "term_detach":
            await self._detach(sid)
        elif t == "term_typing" and sid in self.streams:
            att = self.streams[sid]
            att.typing = not att.progress and p.get("on") is True
        elif t == "term_input" and sid in self.streams:
            data = p.get("data")
            if isinstance(data, str):
                self.streams[sid].write(data)
        elif t == "term_resize" and sid in self.streams:
            self.streams[sid].resize(int(p.get("rows", 30)), int(p.get("cols", 100)))

    async def run_once(self) -> None:
        headers = {"Authorization": self.proxy_auth} if self.proxy_auth else None
        async with DirectConnection(
            self.url, max_size=2**20, additional_headers=headers
        ) as ws:
            await self.serve(ws)

    async def serve(self, ws, *, stdio: bool = False) -> None:
        await ws.send(
            json.dumps(
                {
                    "type": P.TERM_REGISTER,
                    "payload": {
                        "machine": self.machine,
                        "backend": self.backend.name,
                        "token": "" if stdio else TOKEN,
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
        print(
            f"tether-term: {self.machine} connected to {self.url}",
            flush=True,
            file=sys.stderr,
        )
        self.ws = ws
        self.published = None
        if self.prompts:
            await self.prompts.publish()
        poller = asyncio.create_task(self.poll_sessions())
        try:
            async for raw in ws:
                await self.handle(json.loads(raw))
        finally:
            self.ws = None
            self.known.clear()
            poller.cancel()
            if self.creating:
                self.creating.cancel()
                await asyncio.gather(self.creating, return_exceptions=True)
                self.creating = None
            if self.runner:
                await self.runner.disconnect()
            if self.prompts:
                self.prompts.disconnect()
            for sid in list(self.streams):
                await self._detach(sid)

    async def run(self, path: Path | None = None) -> None:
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
    ap = argparse.ArgumentParser(prog="tether-term", description=__doc__.split("\n")[0])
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
        "--allow-new-terminals",
        action="store_true",
        help="Let the browser start a new Zellij session with your default shell",
    )
    ap.add_argument("--stdio", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()
    if not MACHINE_RE.match(args.machine):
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
