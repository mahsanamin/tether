"""Relay one remote connector over a verified, non-interactive OpenSSH connection.

The manual bridge takes the destination and advertised projects from local argv.
No credentials, SSH service or general command endpoint on the Tether server.
"""

import argparse
import asyncio
import contextlib
import json
import re
import shlex
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from cli.tether_connect import TOKEN
from cli.tether_term import (
    DEFAULT_URL,
    MACHINE_RE,
    Connector,
    DirectConnection,
    Zellij,
    profile_paths,
)
from server import protocol as P
from server.agent_options import capabilities

LIMIT = 1024 * 1024


class Pipe:
    """Newline-delimited JSON on the remote child's stdin/stdout."""

    def __init__(self, reader, writer):
        self.reader = reader
        self.writer = writer

    async def send(self, message):
        self.writer.write(message.encode() + b"\n")
        await self.writer.drain()

    async def recv(self):
        line = await self.reader.readline()
        if not line:
            raise EOFError("SSH stream closed")
        return line.decode()

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return await self.recv()
        except EOFError:
            raise StopAsyncIteration from None


async def remote(connector):
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=LIMIT)
    await loop.connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(reader), sys.stdin.buffer
    )
    transport, protocol = await loop.connect_write_pipe(
        asyncio.streams.FlowControlMixin, sys.stdout.buffer
    )
    writer = asyncio.StreamWriter(transport, protocol, None, loop)
    try:
        async with connector.photos.maintain():
            await connector.serve(Pipe(reader, writer), stdio=True)
    finally:
        writer.close()


def command(
    host: str,
    machine: str,
    projects: list[str],
    executable: str,
    allow_create: bool = False,
    claude_profiles: dict[str, Path] | None = None,
    allow_manage: bool = False,
) -> list[str]:
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.@-]*", host):
        raise ValueError("Use an SSH config alias or user@host")
    if not MACHINE_RE.fullmatch(machine):
        raise ValueError("Invalid machine name")
    if executable != "tether-term" and not executable.startswith("/"):
        raise ValueError("Specify an absolute remote connector path")
    argv = [executable, "--stdio", "--machine", machine]
    for project in projects:
        argv.extend(["--project", project])
    for alias, path in (claude_profiles or {}).items():
        argv.extend(["--claude-profile", f"{alias}={path}"])
    if allow_create:
        argv.append("--allow-new-terminals")
        if allow_manage:
            argv.append("--allow-manage-terminals")
    return [
        "ssh",
        "-T",
        "-oBatchMode=yes",
        "-oStrictHostKeyChecking=yes",
        "-oForwardAgent=no",
        "-oClearAllForwardings=yes",
        "-oConnectTimeout=10",
        "-oServerAliveInterval=15",
        "-oServerAliveCountMax=2",
        "--",
        host,
        shlex.join(argv),
    ]


class NameTaken(ConnectionError):
    """A stale socket can briefly outlive a network interruption."""


@contextlib.asynccontextmanager
async def child(
    argv: list[str], **options: Any
) -> AsyncIterator[asyncio.subprocess.Process]:
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        limit=LIMIT,
        **options,
    )
    try:
        yield proc
    finally:
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), 5)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()


class Bridge(Connector):
    """Authenticate locally and forward only this connector's frames."""

    def __init__(self, args):
        super().__init__(args.url, args.machine, Zellij())
        self.allow_create = args.allow_new_terminals
        self.allow_manage = self.allow_create and getattr(
            args, "allow_manage_terminals", False
        )
        self.profiles = profile_paths(getattr(args, "claude_profile", []), remote=True)
        self.argv = command(
            args.host,
            args.machine,
            args.project,
            args.remote_bin,
            self.allow_create,
            self.profiles,
            allow_manage=self.allow_manage,
        )
        self.aliases = [x.partition("=")[0] for x in args.project]

    def _registration(self, hello: dict) -> dict:
        payload = hello.get("payload")
        if (
            not isinstance(payload, dict)
            or payload.get("machine") != self.machine
            or payload.get("projects") != self.aliases
        ):
            raise ValueError("Unexpected remote connector identity")
        offered = payload.get("claude_profiles", [])
        if (
            not isinstance(offered, list)
            or len(offered) > len(self.profiles)
            or any(not isinstance(a, str) or a not in self.profiles for a in offered)
            or len(set(offered)) != len(offered)
        ):
            raise ValueError("Unexpected remote Claude profiles")
        # Build a fresh registration. Only the bridge knows the Tether token.
        tabs = payload.get("room_tabs") is True and payload.get("backend") == "zellij"
        create = self.allow_create and payload.get("create") is True
        return {
            "type": "term_register",
            "payload": {
                "machine": self.machine,
                "projects": self.aliases,
                "backend": "zellij",
                "transport": "ssh",
                "token": TOKEN,
                "photos": payload.get("photos") is True,
                "terminal_files": payload.get("photos") is True
                and payload.get("backend") == "zellij"
                and payload.get("terminal_files") is True,
                "room_tabs": tabs,
                **(
                    {"session_catalog": True}
                    if tabs and payload.get("session_catalog") is True
                    else {}
                ),
                "create": create,
                "quota": payload.get("quota") is True,
                "create_tabs": create and tabs and payload.get("create_tabs") is True,
                "manage": self.allow_manage
                and payload.get("create") is True
                and payload.get("manage") is True,
                **capabilities(payload),
            },
        }

    def connection(self) -> DirectConnection:
        headers = {"Authorization": self.proxy_auth} if self.proxy_auth else None
        return DirectConnection(self.url, max_size=LIMIT, additional_headers=headers)

    async def registered(self, reply: dict) -> None:
        print(f"Connected {self.machine} over SSH", file=sys.stderr, flush=True)

    def process(self) -> contextlib.AbstractAsyncContextManager:
        return child(self.argv)

    async def run_once(self) -> None:
        async with self.process() as proc:
            pipe = Pipe(proc.stdout, proc.stdin)
            hello = json.loads(await asyncio.wait_for(pipe.recv(), 25))
            if not isinstance(hello, dict) or hello.get("type") != P.TERM_REGISTER:
                raise ValueError(
                    "Unexpected SSH output. Check remote connector installation."
                )
            registration = self._registration(hello)
            async with self.connection() as ws:
                await ws.send(json.dumps(registration))
                first = await asyncio.wait_for(ws.recv(), 10)
                reply = json.loads(first)
                if not isinstance(reply, dict) or not isinstance(
                    reply.get("payload"), dict
                ):
                    raise ValueError("Invalid registration reply")
                if reply.get("payload", {}).get("code") == "machine_name_taken":
                    raise NameTaken(
                        "machine name still registered, waiting for it to clear"
                    )
                if reply.get("type") != "term_registered":
                    raise ValueError(
                        "Registration failed. Check machine name and Tether token."
                    )
                await self.registered(reply)
                offered = registration["payload"]
                files = (
                    offered["terminal_files"]
                    and reply["payload"].get("ok") is True
                    and reply["payload"].get("photos") is True
                    and reply["payload"].get("terminal_files") is True
                )
                if not files and "terminal_files" in reply["payload"]:
                    del reply["payload"]["terminal_files"]
                    first = json.dumps(reply)
                tab_creation = (
                    offered["create_tabs"]
                    and reply["payload"].get("ok") is True
                    and reply["payload"].get("room_tabs") is True
                    and reply["payload"].get("create_tabs") is True
                )
                if not tab_creation and "create_tabs" in reply["payload"]:
                    del reply["payload"]["create_tabs"]
                    first = json.dumps(reply)
                catalog = (
                    offered.get("session_catalog")
                    and reply["payload"].get("ok") is True
                    and reply["payload"].get("room_tabs") is True
                    and reply["payload"].get("session_catalog") is True
                )
                if not catalog and "session_catalog" in reply["payload"]:
                    del reply["payload"]["session_catalog"]
                    reply["payload"].pop("session_origin", None)
                    first = json.dumps(reply)
                await pipe.send(first)

                async def pump(source: Any, dest: Any) -> None:
                    async for msg in source:
                        if dest is pipe:
                            frame = json.loads(msg)
                            kind = frame.get("type")
                            if kind == P.TERM_CREATE_TAB and not tab_creation:
                                continue
                            if kind == P.TERM_SESSION_INVITE and not catalog:
                                continue
                            if kind == P.TERM_MANAGE and not offered["manage"]:
                                continue
                            if kind == P.TERM_PHOTO:
                                extension = frame.get("payload", {}).get("extension")
                                if not offered["photos"] or (
                                    not files and extension not in ("png", "jpg")
                                ):
                                    continue
                            if kind == P.TERM_ATTACH_TAB and not offered["room_tabs"]:
                                continue
                        await dest.send(msg)

                tasks = [
                    asyncio.create_task(pump(pipe, ws)),
                    asyncio.create_task(pump(ws, pipe)),
                ]
                try:
                    done, _ = await asyncio.wait(
                        tasks, return_when=asyncio.FIRST_COMPLETED
                    )
                    for task in done:
                        task.result()
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("host", help="Previously verified OpenSSH host or alias")
    parser.add_argument("--machine", required=True)
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument(
        "--remote-bin", default="tether-term", help="Remote tether-term executable"
    )
    parser.add_argument(
        "--project", action="append", default=[], metavar="NAME=/remote/path"
    )
    parser.add_argument(
        "--claude-profile",
        action="append",
        default=[],
        metavar="NAME=/remote/path",
        help="Offer a named Claude configuration on the remote computer (repeatable)",
    )
    parser.add_argument(
        "--allow-new-terminals",
        action="store_true",
        help="Allow new Zellij sessions and shell tabs on the remote computer",
    )
    parser.add_argument(
        "--allow-manage-terminals",
        action="store_true",
        help="Allow confirmed rename and end for new terminals on the remote computer",
    )
    try:
        asyncio.run(Bridge(parser.parse_args())._connect())
    except KeyboardInterrupt:
        pass
    except (ValueError, EOFError, TimeoutError, KeyError) as exc:
        parser.error(f"Could not start SSH connector: {exc}")
