"""Find an existing conversation locally, without consulting terminal text."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from cli.room_client import unique_fields, valid_uuid
from server import protocol as P

if TYPE_CHECKING:
    from cli.tether_term import Zellij


def identity(provider: str, session_id: str) -> str:
    """Stable across connector restarts, never a provider resume argument."""
    if not valid_uuid(session_id):
        raise ValueError
    value = f"{provider}:{session_id.lower()}".encode()
    return hashlib.sha256(value).hexdigest()[:32]


@dataclass(frozen=True)
class Conversation:
    provider: str
    session_id: str = field(repr=False)
    name: str
    cwd: str = field(repr=False)
    status: str
    updated: int
    socket: Path = field(repr=False)
    instance: tuple = field(repr=False)
    registry: Path | None = field(default=None, repr=False)
    terminal: str = ""
    tab: dict | None = None
    pane: int | None = None

    @property
    def id(self) -> str:
        return identity(self.provider, self.session_id)

    def public(self, nonce: bytes) -> dict:
        # Only the connector can resolve this registration's exact live target.
        binding = (self.id, self.instance, self.terminal, self.tab, self.pane, self.cwd)
        key = hashlib.blake2s(
            json.dumps(binding, sort_keys=True).encode(), key=nonce, digest_size=16
        ).hexdigest()
        folder = Path(self.cwd).name
        title = self.name or (self.tab or {}).get("name") or folder or self.provider
        row = dict(
            id=self.id,
            key=key,
            provider=self.provider,
            name=title[:160].strip(),
            folder=folder[:160] if folder.isprintable() else "",
            status=self.status,
            updated=self.updated,
        )
        if self.tab:
            row.update(terminal=self.terminal, tab=self.tab, pane=self.pane)
        return row


def owned(path: Path, kind: int, *, private: bool = False) -> os.stat_result:
    info = path.lstat()
    if (
        stat.S_IFMT(info.st_mode) != kind
        or info.st_uid != os.getuid()
        or info.st_mode & (0o077 if private else 0o022)
        or (kind == stat.S_IFREG and info.st_nlink != 1)
    ):
        raise ValueError
    return info


def registry_entry(path: Path) -> dict:
    meta = owned(path, stat.S_IFREG)
    if not 0 < meta.st_size <= 16384:
        raise ValueError
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not os.path.samestat(meta, os.fstat(fd)):
            raise ValueError
        data = json.loads(stream.read(16385), object_pairs_hook=unique_fields)
    if not isinstance(data, dict):
        raise ValueError
    return data


def _ps(*args: str) -> str:
    return (
        subprocess.check_output(
            ["/bin/ps", *args],
            env={"LC_ALL": "C", "TZ": "UTC", "PATH": "/usr/bin:/bin"},
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=1,
        )
        .decode()
        .strip()
    )


def _location(pid: int, started: str) -> tuple[str, int]:
    """Keep only the two Zellij coordinates. Never use a command as environment."""
    target = str(pid)
    if sys.platform == "darwin":
        process = _ps("-ww", "-p", target, "-o", "lstart=", "-o", "comm=")
        start, program = process[:24], process[24:].strip()
        if (
            not start
            or " ".join(start.split()) != " ".join(started.split())
            or not re.fullmatch(r"(?:/.*?/)?claude(?:/versions/[0-9.]+)?", program)
        ):
            raise ValueError
        args = ("-p", target, "-o", "command=")
        command = _ps("-ww", *args)
        expanded = _ps("eww", *args)
        if not expanded.startswith(command + " ") or "ZELLIJ_" in command:
            raise ValueError
        entries = expanded[len(command) + 1 :].split()
    elif sys.platform == "linux":
        # Linux registries store field 22 of /proc/PID/stat in clock ticks.
        proc = Path("/proc") / target
        fields = (proc / "stat").read_text().rpartition(") ")[2].split()
        if (
            len(fields) < 20
            or fields[19] != started
            or (proc / "comm").read_text().strip() != "claude"
        ):
            raise ValueError
        entries = (proc / "environ").read_bytes().decode().split("\0")
    else:
        raise ValueError
    [session] = [
        s.split("=", 1)[1] for s in entries if s.startswith("ZELLIJ_SESSION_NAME=")
    ]
    [pane] = [s.split("=", 1)[1] for s in entries if s.startswith("ZELLIJ_PANE_ID=")]
    if not re.fullmatch("[0-9]{1,10}", pane):
        raise ValueError
    return session, int(pane)


def claude_key(registry: Path, socket: Path) -> Path:
    tag = hashlib.sha256(os.fsencode(socket)).hexdigest()
    return registry.with_name(f"{registry.stem}.{tag}.key")


def _claude(path: Path, targets: dict) -> Conversation:
    data = registry_entry(path)
    pid, sid, start = data["pid"], data["sessionId"], data["procStart"]
    cwd = data.get("cwd")
    if (
        type(pid) is not int
        or pid < 1
        or path.stem != str(pid)
        or not valid_uuid(sid)
        or not isinstance(start, str)
        or not start
        or not isinstance(cwd, str)
        or not cwd.startswith("/")
        or data.get("kind") != "interactive"
        or data.get("entrypoint") != "cli"
        or type(data.get("peerProtocol")) is not int
        or data["peerProtocol"] != 1
    ):
        raise ValueError
    socket = Path(data["messagingSocketPath"])
    if (
        not socket.is_absolute()
        or socket.name != f"{pid}.sock"
        or socket.parent.name not in ("cc-socks", f"cc-socks-{os.getuid()}")
        or ".." in socket.parts
    ):
        raise ValueError
    owned(socket.parent, stat.S_IFDIR, private=True)
    info = owned(socket, stat.S_IFSOCK, private=True)
    # Check availability only. Discovery never opens a peer credential.
    owned(claude_key(path, socket), stat.S_IFREG, private=True)
    terminal, pane = _location(pid, start)
    tab = targets[terminal, pane, "claude"]
    status = data.get("status")
    updated = data.get("statusUpdatedAt")
    name = data.get("name")
    return Conversation(
        "claude",
        sid,
        name.strip() if isinstance(name, str) and name.isprintable() else "",
        cwd,
        status if status in ("idle", "busy") else "unknown",
        updated // 1000 if type(updated) is int and updated > 0 else 0,
        socket,
        (pid, start, info.st_dev, info.st_ino, info.st_ctime_ns),
        path,
        terminal,
        tab,
        pane,
    )


def claude_sessions(
    targets: dict, profiles: tuple[Path, ...] = ()
) -> list[Conversation]:
    if not any(provider == "claude" for _, _, provider in targets):
        return []
    home = Path.home()
    roots = {home / ".claude", *profiles}
    if config := os.getenv("CLAUDE_CONFIG_DIR"):
        roots.add(Path(config))
    extra = home / ".claude-profiles"
    try:
        owned(extra, stat.S_IFDIR)
        roots.update(extra.iterdir())
    except (OSError, ValueError):
        pass
    rows = []
    for root in roots:
        try:
            if not root.is_absolute() or root.resolve(strict=True) != root:
                continue
            owned(root, stat.S_IFDIR)
            owned(root / "sessions", stat.S_IFDIR)
            files = list((root / "sessions").glob("[0-9]*.json"))
        except (OSError, ValueError, RuntimeError):
            continue
        for path in files:
            try:
                rows.append(_claude(path, targets))
            except (
                OSError,
                ValueError,
                TypeError,
                KeyError,
                RecursionError,
                subprocess.SubprocessError,
            ):
                continue
    return rows


def _targets(backend: Zellij, sessions: list[dict]) -> dict:
    targets = {}
    for session in sessions:
        name = session["name"]
        directory = backend.tab_dirs.get(name)
        if not directory or not session.get("tab_providers"):
            continue
        tabs = P.listed_tabs(session)
        providers = P.tab_providers(session, tabs)
        for target in directory.targets(name, session["tabs"]):
            if target.tab in tabs and (kind := providers.get(target.tab["id"])):
                targets[name, target.pane, kind] = target.tab
    return targets


async def discover(
    backend: Zellij, sessions: list[dict], profiles: tuple[Path, ...] = ()
) -> list[Conversation]:
    """Only unique live identities. A provider hint alone is never an address."""
    from cli.live_codex import codex_sessions

    enabled = os.getenv("TETHER_PROVIDERS", "codex,claude").split(",")
    targets = await asyncio.to_thread(_targets, backend, sessions)
    async with asyncio.TaskGroup() as group:
        claude = (
            group.create_task(asyncio.to_thread(claude_sessions, targets, profiles))
            if "claude" in enabled
            else None
        )
        codex = group.create_task(codex_sessions()) if "codex" in enabled else None
    rows = [row for job in (claude, codex) if job for row in job.result()]
    ids = Counter(row.id for row in rows)
    panes = Counter((row.terminal, row.pane) for row in rows if row.tab)
    return [
        row
        for row in rows
        if ids[row.id] == 1 and (not row.tab or panes[row.terminal, row.pane] == 1)
    ]
