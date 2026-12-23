"""Relay one remote connector over a verified, non-interactive OpenSSH connection.

The SSH destination and advertised projects come exclusively from local argv.
No credentials, SSH service or general command endpoint on the Tether server.
"""

import argparse
import asyncio
import contextlib
import json
import re
import shlex
import sys

from cli.tether_connect import TOKEN
from cli.tether_term import DEFAULT_URL, MACHINE_RE, Connector, DirectConnection, Zellij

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
        await connector.serve(Pipe(reader, writer), stdio=True)
    finally:
        writer.close()


def command(host, machine, projects, executable, allow_create=False):
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.@-]*", host):
        raise ValueError("Use an SSH config alias or user@host")
    if not MACHINE_RE.fullmatch(machine):
        raise ValueError("Invalid machine name")
    if executable != "tether-term" and not executable.startswith("/"):
        raise ValueError("Specify an absolute remote connector path")
    argv = [executable, "--stdio", "--machine", machine]
    for project in projects:
        argv.extend(["--project", project])
    if allow_create:
        argv.append("--allow-new-terminals")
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


class Bridge(Connector):
    """Authenticate locally and forward only this connector's frames."""

    def __init__(self, args):
        super().__init__(args.url, args.machine, Zellij())
        self.allow_create = args.allow_new_terminals
        self.argv = command(
            args.host,
            args.machine,
            args.project,
            args.remote_bin,
            self.allow_create,
        )
        self.aliases = [x.partition("=")[0] for x in args.project]

    async def run_once(self):
        headers = {"Authorization": self.proxy_auth} if self.proxy_auth else None
        proc = await asyncio.create_subprocess_exec(
            *self.argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            limit=LIMIT,
        )
        try:
            pipe = Pipe(proc.stdout, proc.stdin)
            hello = json.loads(await asyncio.wait_for(pipe.recv(), 25))
            if hello.get("type") != "term_register":
                raise ValueError(
                    "Unexpected SSH output. Check remote connector installation."
                )
            payload = hello["payload"]
            if (
                payload.get("machine") != self.machine
                or payload.get("projects") != self.aliases
            ):
                raise ValueError("Unexpected remote connector identity")
            # The remote side can only offer what this command line allowed.
            create = self.allow_create and payload.get("create") is True
            payload.update(token=TOKEN, transport="ssh", create=create)
            async with DirectConnection(
                self.url, max_size=LIMIT, additional_headers=headers
            ) as ws:
                await ws.send(json.dumps(hello))
                first = await asyncio.wait_for(ws.recv(), 10)
                reply = json.loads(first)
                if reply.get("payload", {}).get("code") == "machine_name_taken":
                    # A stale socket can briefly outlive a network interruption.
                    # ConnectionError is retried with backoff by _connect.
                    raise ConnectionError(
                        "machine name still registered, waiting for it to clear"
                    )
                if reply.get("type") != "term_registered":
                    raise ValueError(
                        "Registration failed. Check machine name and Tether token."
                    )
                await pipe.send(first)
                print(f"Connected {self.machine} over SSH", file=sys.stderr, flush=True)

                async def pump(source, dest):
                    async for msg in source:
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
        finally:
            proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), 5)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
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
        "--allow-new-terminals",
        action="store_true",
        help="Let the browser start a new Zellij session on the remote computer",
    )
    try:
        asyncio.run(Bridge(parser.parse_args())._connect())
    except KeyboardInterrupt:
        pass
    except (ValueError, EOFError, TimeoutError, KeyError) as exc:
        parser.error(f"Could not start SSH connector: {exc}")
