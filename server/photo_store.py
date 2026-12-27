"""Private files on the receiving computer. Only our generated names expire."""

import fcntl
import hashlib
import os
import re
import stat
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

from server import photos
from server.room_file_types import BLOCKED

DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
NAME = re.compile(
    r"([0-9a-f]{32})\.(0|[1-9][0-9]{0,10})\.(png|jpg|file\.[a-z0-9]{1,16})(\.part)?"
)
PART_SECONDS = 3600
MAX_FILES = 4096
CAPACITY = 512 * 1024 * 1024


def file_suffix(extension: object) -> bool:
    if not isinstance(extension, str) or not re.fullmatch(
        r"file\.[a-z0-9]{1,16}", extension
    ):
        return False
    suffix = extension[5:]
    return (
        suffix not in BLOCKED
        and suffix not in photos.FORMATS
        and suffix not in photos.UNSUPPORTED
    )


def deadline(days: int) -> int:
    return int(time.time()) + days * 86400 if days else 0


def expired(expires: int) -> bool:
    return expires != 0 and expires <= time.time()


class PhotoStore:
    def __init__(self, root: Path, directory: str, *, files: bool = False) -> None:
        self.root = root
        self.directory = directory
        self.path = root / directory
        self.files = files

    def _limit(self, extension: str) -> int:
        if extension in ("jpg", "png"):
            return photos.MAX_OUTPUT
        return photos.MAX_INPUT if self.files and file_suffix(extension) else 0

    @contextmanager
    def _folder(self, *, create: bool = False) -> Iterator[int]:
        root = os.open(self.root, DIRECTORY)
        try:
            if create:
                with suppress(FileExistsError):
                    os.mkdir(self.directory, 0o700, dir_fd=root)
            fd = os.open(self.directory, DIRECTORY, dir_fd=root)
        finally:
            os.close(root)
        try:
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise PermissionError("Upload storage must be private.")
            # Multiple connectors on this account can share one photo directory.
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield fd
        finally:
            os.close(fd)

    def _collect(self, folder: int, keep: set[str] | None = None) -> tuple[int, int]:
        count = used = 0
        with os.scandir(folder) as entries:
            for entry in entries:
                match = NAME.fullmatch(entry.name)
                if not match or not self._limit(match[3]):
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                    continue
                if match[4]:
                    stale = info.st_mtime <= time.time() - PART_SECONDS
                else:
                    stale = expired(int(match[2])) or (
                        keep is not None and entry.name not in keep
                    )
                if stale:
                    try:
                        os.unlink(entry.name, dir_fd=folder)
                        continue
                    except OSError:
                        pass  # count it against the quota and retry next sweep
                count += 1
                used += info.st_size
        return count, used

    def sweep(self, keep: set[str] | None = None) -> None:
        with suppress(FileNotFoundError), self._folder() as folder:
            self._collect(folder, keep)

    def write(self, name: str, data: bytes | bytearray) -> Path:
        match = NAME.fullmatch(name)
        if (
            not match
            or match[4]
            or expired(int(match[2]))
            or not 0 < len(data) <= self._limit(match[3])
        ):
            raise ValueError("Invalid upload")
        with self._folder(create=True) as folder:
            count, used = self._collect(folder)
            if count >= MAX_FILES or used + len(data) > CAPACITY:
                raise OSError("Upload storage is full.")
            part = name + ".part"
            fd = os.open(
                part,
                os.O_CREAT | os.O_WRONLY | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=folder,
            )
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(fd)
                # Publish a complete file without overwriting an existing entry.
                os.link(
                    part,
                    name,
                    src_dir_fd=folder,
                    dst_dir_fd=folder,
                    follow_symlinks=False,
                )
            finally:
                os.unlink(part, dir_fd=folder)
        return self.path / name

    def read(self, item: dict) -> bytes | None:
        """Verify a managed Chat photo without following a stored path."""
        name = Path(item["path"]).name
        match = NAME.fullmatch(name)
        size = item["bytes"]
        if (
            not match
            or match[4]
            or int(match[2]) != item["photo_expires"]
            or expired(item["photo_expires"])
            or str(self.path / name) != item["path"]
            or not 0 < size <= self._limit(match[3])
        ):
            return None
        try:
            with self._folder() as folder:
                fd = os.open(
                    name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder
                )
                with os.fdopen(fd, "rb") as stream:
                    info = os.fstat(fd)
                    if (
                        not stat.S_ISREG(info.st_mode)
                        or info.st_mode & 0o077
                        or info.st_uid != os.getuid()
                        or info.st_nlink != 1
                        or info.st_size != size
                    ):
                        return None
                    data = stream.read(size + 1)
        except OSError:
            return None
        if (
            len(data) == size
            and not expired(item["photo_expires"])
            and hashlib.sha256(data).hexdigest() == item["photo_digest"]
        ):
            return data
        return None
