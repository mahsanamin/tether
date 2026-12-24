"""Manage only new Chat images. Old attachment paths are never cleanup inputs."""

import asyncio
import hashlib
import logging
import sqlite3
import uuid
from pathlib import Path

from server import photo_store, photos
from server.db import Database
from server.photo_store import PhotoStore


class ChatPhotos:
    def __init__(self, db: Database, root: Path, days: int) -> None:
        self.db = db
        self.store = PhotoStore(root, "chat-photos")
        self.days = days
        self.lock = asyncio.Lock()

    async def save(self, data: bytes, limit: int) -> dict:
        expires = photo_store.deadline(self.days)
        image = await asyncio.to_thread(photos.convert, data)
        if len(image.data) > limit:
            raise OverflowError
        name = f"{uuid.uuid4().hex}.{expires}.{image.extension}"
        async with self.lock:
            path = await asyncio.to_thread(self.store.write, name, image.data)
            return await self.db.create_attachment(
                "image",
                str(path),
                image.mime,
                len(image.data),
                photo_expires=expires,
                photo_digest=hashlib.sha256(image.data).hexdigest(),
            )

    async def sweep(self) -> None:
        # The same lock covers publishing a file and committing its row.
        # A failed commit or a deleted session leaves an orphan for this sweep.
        try:
            async with self.lock:
                rows = await self.db.conn.execute_fetchall(
                    "SELECT path FROM attachments WHERE kind='image'"
                    " AND photo_expires IS NOT NULL AND photo_digest IS NOT NULL"
                )
                await asyncio.to_thread(
                    self.store.sweep, {Path(row["path"]).name for row in rows}
                )
        except (OSError, sqlite3.Error):
            logging.getLogger(__name__).warning("Chat photo cleanup postponed.")

    async def maintain(self) -> None:
        while True:
            await asyncio.sleep(60)
            await self.sweep()
