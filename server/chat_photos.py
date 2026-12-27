"""Private Chat uploads. Old attachment paths are never cleanup inputs."""

import asyncio
import hashlib
import logging
import sqlite3
import uuid
from pathlib import Path

from server import photo_store, photos
from server.db import Database
from server.photo_store import PhotoStore
from server.room_file_types import file_extension


class ChatPhotos:
    def __init__(self, db: Database, root: Path, days: int) -> None:
        self.db = db
        self.store = PhotoStore(root, "chat-photos")
        self.files = PhotoStore(root, "chat-files", files=True)
        self.days = days
        self.lock = asyncio.Lock()

    async def save(self, data: bytes, limit: int, filename: str | None = None) -> dict:
        if filename:
            # Ordinary Chat files have no automatic expiry.
            expires, store = 0, self.files
            kind, mime = "file", "application/octet-stream"
            extension = "file." + file_extension(filename)
        else:
            expires, store = photo_store.deadline(self.days), self.store
            image = await asyncio.to_thread(photos.convert, data)
            kind, mime = "image", image.mime
            extension, data = image.extension, image.data
        if len(data) > limit:
            raise OverflowError
        name = f"{uuid.uuid4().hex}.{expires}.{extension}"
        async with self.lock:
            path = await asyncio.to_thread(store.write, name, data)
            return await self.db.create_attachment(
                kind,
                str(path),
                mime,
                len(data),
                photo_expires=expires,
                photo_digest=hashlib.sha256(data).hexdigest(),
                filename=filename,
            )

    def read(self, item: dict) -> bytes | None:
        store = self.files if item["filename"] else self.store
        return store.read(item)

    async def sweep(self) -> None:
        # The same lock covers publishing a file and committing its row.
        # A failed commit or a deleted session leaves an orphan for this sweep.
        try:
            async with self.lock:
                rows = await self.db.conn.execute_fetchall(
                    "SELECT path, filename FROM attachments"
                    " WHERE photo_expires IS NOT NULL AND photo_digest IS NOT NULL"
                )
                for store in (self.store, self.files):
                    keep = {
                        Path(row["path"]).name
                        for row in rows
                        if bool(row["filename"]) == (store is self.files)
                    }
                    await asyncio.to_thread(store.sweep, keep)
        except (OSError, sqlite3.Error):
            logging.getLogger(__name__).warning("Chat upload cleanup postponed.")

    async def maintain(self) -> None:
        while True:
            await asyncio.sleep(60)
            await self.sweep()
