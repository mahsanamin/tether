"""One verified, unattended SSH connection. Never use personal SSH settings."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from cli import ssh
from cli.pair_store import ENV, Store, valid
from cli.tether_term import Connector, DirectConnection, Zellij
from server import pairing


def command(record: dict) -> list[str]:
    if not valid(record):
        raise ValueError("Invalid pairing")
    grant = record["id"]
    user, _ = pairing.result(record["result"], grant)
    # Relative names are always relative to the private, per-grant child cwd.
    # No state path, hostname or user is interpolated into an SSH config value.
    return [
        "/usr/bin/ssh",
        "-F",
        "/dev/null",
        "-T",
        "-oBatchMode=yes",
        "-oPreferredAuthentications=publickey",
        "-oPasswordAuthentication=no",
        "-oKbdInteractiveAuthentication=no",
        "-oIdentityAgent=none",
        "-oIdentitiesOnly=yes",
        "-oIdentityFile=./identity",
        "-oCertificateFile=none",
        "-oForwardAgent=no",
        "-oForwardX11=no",
        "-oClearAllForwardings=yes",
        "-oStrictHostKeyChecking=yes",
        "-oUpdateHostKeys=no",
        "-oVerifyHostKeyDNS=no",
        "-oHostKeyAlgorithms=ssh-ed25519",
        "-oGlobalKnownHostsFile=/dev/null",
        "-oUserKnownHostsFile=./known_hosts",
        f"-oHostKeyAlias=tether-{grant}",
        "-oConnectTimeout=10",
        "-oServerAliveInterval=15",
        "-oServerAliveCountMax=2",
        "-p",
        str(record["port"]),
        "-l",
        user,
        "--",
        record["host"],
        pairing.COMMAND,
    ]


class PairedBridge(ssh.Bridge):
    def __init__(
        self,
        url: str,
        store: Store,
        record: dict,
        ticket: str,
        connected: Callable[[], Awaitable[None]],
    ) -> None:
        self.argv = command(record)
        Connector.__init__(self, url, record["machine"], Zellij())
        self.record, self.store, self.ticket = record, store, ticket
        self.aliases, self.profiles = record["projects"], record["claude_profiles"]
        self.allow_create, self.allow_manage = record["create"], record["manage"]
        self.connected = connected
        self.failure = "offline"

    def _registration(self, hello: dict) -> dict:
        registration = super()._registration(hello)
        remote = hello["payload"]
        if (
            remote.get("backend") != "zellij"
            or remote.get("create") is not self.allow_create
            or remote.get("manage") is not self.allow_manage
            or not self.aliases
            and remote.get("providers")
        ):
            raise ValueError("Unexpected connector capabilities")
        registration["payload"].update(
            pair_id=self.record["id"], pair_ticket=self.ticket
        )
        return registration

    def connection(self) -> DirectConnection:
        return DirectConnection(self.url, max_size=ssh.LIMIT, proxy=None)

    async def registered(self, reply: dict) -> None:
        if reply.get("payload", {}).get("ok") is not True:
            raise ValueError("Registration not confirmed")
        await self.connected()

    async def _diagnose(self, stderr: asyncio.StreamReader) -> None:
        # Drain untrusted output, keeping only a fixed public failure category.
        tail = b""
        while data := await stderr.read(4096):
            text = tail + data.lower()
            if (
                b"host key verification failed" in text
                or b"no matching host key type" in text
            ):
                self.failure = "host_key"
            elif b"permission denied" in text:
                self.failure = "denied"
            tail = text[-64:]

    @asynccontextmanager
    async def process(self) -> AsyncIterator[asyncio.subprocess.Process]:
        try:
            directory = await asyncio.to_thread(self.store.pin, self.record)
        except (OSError, ValueError):
            self.failure = "storage"
            raise
        async with ssh.child(
            self.argv, cwd=directory, env=ENV, stderr=asyncio.subprocess.PIPE
        ) as proc:
            diagnostics = asyncio.create_task(self._diagnose(proc.stderr))
            try:
                yield proc
            finally:
                diagnostics.cancel()
                await asyncio.gather(diagnostics, return_exceptions=True)
