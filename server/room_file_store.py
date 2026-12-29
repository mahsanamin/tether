"""Private room blobs. All filesystem operations run off the event loop."""

import asyncio
import hashlib
import os
import re
import stat
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

from server import photos
from server.room_file_upload import MIB, Upload, limits
from server.room_records import Data, Invalid

CAPACITY = 2 * 1024 * MIB
BLOB = re.compile(r"[0-9a-f]{32}\.[0-9a-f]{32}\.blob")
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
PREVIEWS = {"image/png", "image/jpeg", "image/webp"}


def now() -> datetime:
    return datetime.now(UTC)


def _key(room_id: str, file: Data) -> str:
    return f"{UUID(room_id).hex}.{UUID(file['id']).hex}.blob"


def _live(file: Data, at: datetime) -> bool:
    expires = file["expires_at"]
    return not file.get("removed") and (
        expires is None or at < datetime.fromisoformat(expires)
    )


def _regular(info: os.stat_result, size: int) -> bool:
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size == size


def _unlink(folder: int, key: str) -> None:
    # Access ends with the committed snapshot. Retry failed unlinks on each sweep.
    with suppress(OSError):
        os.unlink(key, dir_fd=folder)


class Store:
    def __init__(self, root: Path, max_bytes: int, photo_days: int = 4) -> None:
        self.root = root
        self.policy = dict(limits(max_bytes), photo_days=photo_days)
        self.uploading = 0
        self.pending: set[asyncio.Task] = set()
        self.live: set[str] = set()
        self.missing: set[str] = set()

    @contextmanager
    def _folder(self, *, create: bool = False) -> Iterator[int]:
        root = os.open(self.root, DIRECTORY)
        try:
            if create:
                with suppress(FileExistsError):
                    os.mkdir("room-files", 0o700, dir_fd=root)
            folder = os.open("room-files", DIRECTORY, dir_fd=root)
        finally:
            os.close(root)
        try:
            if os.fstat(folder).st_mode & 0o077:
                raise PermissionError("Room file storage must be private.")
            yield folder
        finally:
            os.close(folder)

    def write(self, room_id: str, uploads: list[Upload]) -> list[Data]:
        uploaded = now()
        files = []
        with self._folder(create=True) as folder:
            with os.scandir(folder) as entries:
                used = sum(
                    entry.stat(follow_symlinks=False).st_size
                    for entry in entries
                    if BLOB.fullmatch(entry.name)
                )
            if used + sum(len(u.data) for u in uploads) > CAPACITY:
                raise Invalid(
                    "Room file storage is full. Remove old files.", "storage_full"
                )
            try:
                for upload in uploads:
                    photo = upload.media_type in PREVIEWS
                    days = self.policy["photo_days" if photo else "days"]
                    file = dict(
                        id=str(uuid4()),
                        filename=upload.stored_name,
                        media_type=upload.media_type,
                        size_bytes=len(upload.data),
                        digest=hashlib.sha256(upload.data).hexdigest(),
                        expires_at=(uploaded + timedelta(days=days)).isoformat()
                        if days
                        else None,
                    )
                    if photo:
                        file.update(
                            source_name=upload.filename,
                            source_digest=upload.source_digest,
                        )
                    fd = os.open(
                        _key(room_id, file),
                        os.O_CREAT | os.O_WRONLY | os.O_EXCL | os.O_NOFOLLOW,
                        0o600,
                        dir_fd=folder,
                    )
                    files.append(file)
                    with os.fdopen(fd, "wb") as stream:
                        stream.write(upload.data)
                        stream.flush()
                        os.fsync(fd)
            except OSError:
                for file in files:
                    _unlink(folder, _key(room_id, file))
                raise
        return files

    def discard(self, room_id: str, files: list[Data]) -> None:
        with suppress(OSError), self._folder() as folder:
            for file in files:
                _unlink(folder, _key(room_id, file))

    def _read(self, key: str, file: Data) -> bytes | None:
        size = file["size_bytes"]
        # Previously accepted files stay readable if the operator lowers the cap.
        if not 0 < size <= photos.MAX_INPUT:
            return None
        with self._folder() as folder:
            fd = os.open(
                key, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder
            )
            try:
                if not _regular(os.fstat(fd), size):
                    return None
                with os.fdopen(fd, "rb", closefd=False) as stream:
                    data = stream.read(size + 1)
            finally:
                os.close(fd)
        if len(data) == size and hashlib.sha256(data).hexdigest() == file["digest"]:
            return data
        return None

    async def read(self, room_id: str, file: Data) -> bytes | None:
        if not _live(file, now()):
            return None
        key = _key(room_id, file)
        try:
            data = await asyncio.to_thread(self._read, key, file)
        except OSError:
            data = None
        if data is None:
            self.missing.add(key)
        else:
            self.missing.discard(key)
        return data if _live(file, now()) else None

    def _inspect(self, live: dict[str, Data], stale: set[str], sweep: bool) -> set[str]:
        missing = set()
        try:
            with self._folder() as folder:
                if sweep:
                    with os.scandir(folder) as entries:
                        for entry in entries:
                            if BLOB.fullmatch(entry.name) and entry.name not in live:
                                _unlink(folder, entry.name)
                else:
                    for name in stale:
                        _unlink(folder, name)
                for name, file in live.items():
                    try:
                        info = os.stat(name, dir_fd=folder, follow_symlinks=False)
                        if not _regular(info, file["size_bytes"]):
                            missing.add(name)
                        elif name in self.missing and self._read(name, file) is None:
                            missing.add(name)
                    except OSError:
                        missing.add(name)
        except OSError:
            return set(live)
        return missing

    async def refresh(
        self, rooms: list[Data], *, inspect: bool = False, sweep: bool = False
    ) -> bool:
        """Reconcile only committed history, while holding the room lock."""
        at = now()
        live = {
            _key(room["id"], file): file
            for room in rooms
            for message in room["messages"]
            for file in message.get("attachments", ())
            if _live(file, at)
        }
        stale = self.live - live.keys()
        missing = self.missing.intersection(live)
        if stale or sweep or (inspect and live):
            missing = await asyncio.to_thread(self._inspect, live, stale, sweep)
        changed = self.live != live.keys() or self.missing != missing
        self.live = set(live)
        self.missing = missing
        return changed

    def public(self, room_id: str, file: Data) -> Data:
        result = {
            k: file[k] for k in ("filename", "media_type", "size_bytes", "expires_at")
        }
        if file.get("removed"):
            status = "removed"
        elif not _live(file, now()):
            status = "expired"
        else:
            status = "missing" if _key(room_id, file) in self.missing else "available"
            result["id"] = file["id"]
        result.update(
            status=status,
            preview=status == "available" and file["media_type"] in PREVIEWS,
        )
        return result


def owner_messages(room: Data, store: Store | None) -> list[Data]:
    messages = []
    for item in room["messages"]:
        if "attachments" in item:
            item = item.copy()
            files = item.pop("attachments")
            if store:
                for file in files:
                    view = store.public(room["id"], file)
                    if "source_url" in file:
                        view["source_url"] = file["source_url"]
                        item.setdefault("artifacts", []).append(view)
                    else:
                        item.setdefault("attachments", []).append(view)
            elif not item["text"]:
                item["text"] = "[Attachment]"
        messages.append(item)
    return messages
