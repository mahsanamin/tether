"""Pin the Unix listener created by Zellij, independently of its public name.

A hard link keeps the inode allocated even after the public name is reused.
Clients use that link so a name change between verification and dispatch
cannot redirect a request. Management IDs exist only in this process.
"""

import errno
import os
import re
import secrets
import socket
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path

from server import protocol as P


def socket_root() -> Path:
    if root := os.environ.get("ZELLIJ_SOCKET_DIR"):
        return Path(root)
    if sys.platform.startswith("linux") and (
        runtime := os.environ.get("XDG_RUNTIME_DIR")
    ):
        return Path(runtime) / "zellij"
    return Path(os.environ.get("TMPDIR") or "/tmp") / f"zellij-{os.getuid()}"


def socket_directory(version: str) -> Path | None:
    match = re.fullmatch(r"zellij ([0-9]+\.[0-9]+\.[0-9]+)", version.strip())
    root = socket_root()
    return root / match[1] if match and root.is_absolute() else None


def _safe_directory(path: Path, *, private: bool = True) -> bool:
    info = path.lstat()
    return (
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.getuid()
        and not info.st_mode & (0o077 if private else 0o022)
    )


def _listener(path: Path) -> os.stat_result:
    info = path.lstat()
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
        raise OSError("Not an owned Unix socket")
    return info


def _controls(directory: Path) -> Path:
    # Zellij appends its version to ZELLIJ_SOCKET_DIR.
    return directory.parent / ".tether" / directory.name


def _expired(path: Path, info: os.stat_result) -> bool:
    """A missing public path alone does not prove that the listener stopped."""
    if info.st_nlink != 1:
        return False
    with socket.socket(socket.AF_UNIX) as probe:
        probe.setblocking(False)
        return probe.connect_ex(str(path)) == errno.ECONNREFUSED


def count_created(sessions: list[dict], directory: Path | None) -> int:
    """Count renamed sockets even after a restart. Never adopt them."""
    names = {s["name"] for s in sessions if not s["exited"]}
    created = {name for name in names if P.CREATED_RE.fullmatch(name)}
    if directory is None:
        return len(created)
    controls = _controls(directory)
    if not controls.exists():
        return len(created)
    if not (
        _safe_directory(directory.parent, private=False)
        and _safe_directory(controls.parent)
        and _safe_directory(controls)
    ):
        raise OSError("Unsafe control directory")
    pinned = set()
    for path in controls.iterdir():
        if not re.fullmatch("term-[a-f0-9]{12}", path.name):
            continue
        try:
            info = _listener(path)
            if _expired(path, info):
                # Only the private link remains after Zellij exits.
                path.unlink()
            else:
                pinned.add((info.st_dev, info.st_ino))
        except FileNotFoundError:
            continue
    # A just-started listener can be missing from the first list query.
    # Count each pin directly and avoid counting its generated name twice.
    unpinned = len(created)
    for name in created:
        try:
            info = _listener(directory / name)
        except FileNotFoundError:
            continue
        if (info.st_dev, info.st_ino) in pinned:
            unpinned -= 1
    return unpinned + len(pinned)


@dataclass(frozen=True)
class Instance:
    directory: Path
    control: Path
    device: int
    inode: int
    changed: int
    manage_id: str = field(default_factory=lambda: secrets.token_hex(16))

    @classmethod
    def claim(cls, directory: Path, name: str, started: int) -> "Instance":
        """Called only on successful creation, before any post-launch poll."""
        public = directory / name
        info = _listener(public)
        if (
            not P.CREATED_RE.fullmatch(name)
            or not _safe_directory(directory.parent, private=False)
            or not _safe_directory(directory)
            or info.st_nlink != 1
            or info.st_ctime_ns < started
        ):
            raise OSError("Cannot verify the new socket")
        controls = _controls(directory)
        for folder in (controls.parent, controls):
            folder.mkdir(mode=0o700, exist_ok=True)
            if not _safe_directory(folder):
                raise OSError("Unsafe control directory")
        control = controls / ("term-" + secrets.token_hex(6))
        if len(os.fsencode(control)) >= 104:
            raise OSError("Socket path too long")
        os.link(public, control, follow_symlinks=False)
        linked = _listener(control)
        if not os.path.samestat(info, linked) or linked.st_nlink != 2:
            raise OSError("The new socket changed")
        return cls(directory, control, info.st_dev, info.st_ino, linked.st_ctime_ns)

    def check(self, name: str, *, renamed: bool = False) -> bool:
        try:
            info = _listener(self.directory / name)
            return (
                _safe_directory(self.directory.parent, private=False)
                and _safe_directory(self.directory)
                and _safe_directory(self.control.parent.parent)
                and _safe_directory(self.control.parent)
                and (info.st_dev, info.st_ino) == (self.device, self.inode)
                and (renamed or info.st_ctime_ns == self.changed)
                and info.st_nlink == 2
                and os.path.samestat(info, _listener(self.control))
            )
        except OSError:
            return False

    def renamed(self, name: str) -> "Instance":
        if not self.check(name, renamed=True):
            raise OSError("Cannot verify renamed session")
        return Instance(
            self.directory,
            self.control,
            self.device,
            self.inode,
            _listener(self.control).st_ctime_ns,
        )

    def ended(self) -> bool:
        info = _listener(self.control)
        if (info.st_dev, info.st_ino) != (self.device, self.inode):
            raise OSError("Control socket changed")
        if not _expired(self.control, info):
            return False
        self.control.unlink()
        return True

    def environment(self, env: dict[str, str]) -> dict[str, str]:
        return {**env, "ZELLIJ_SOCKET_DIR": str(self.control.parent.parent)}
