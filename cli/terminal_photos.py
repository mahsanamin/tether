"""Receive one bounded upload on the computer with the attached terminal."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from server import photo_store, photos
from server import protocol as P
from server.photo_store import PhotoStore
from server.room_file_types import document

if TYPE_CHECKING:
    from cli.tether_term import Connector

SWEEP_SECONDS = 60
FIELDS = P.PHOTO_FIELDS | {"expires", "extension"}


class Receiver:
    def __init__(self, connector: Connector) -> None:
        self.connector = connector
        self.store = PhotoStore(Path.home(), ".tether-photos", files=True)
        self.enabled = False
        self.files = False
        self.seen: deque[str] = deque(maxlen=1024)
        self.transfer: dict | None = None
        self.data = bytearray()
        self.timer: asyncio.TimerHandle | None = None

    async def _sweep(self) -> None:
        try:
            await asyncio.to_thread(self.store.sweep)
        except OSError:
            logging.getLogger(__name__).warning("Terminal file cleanup postponed.")

    @asynccontextmanager
    async def maintain(self) -> AsyncIterator[None]:
        """Run outside the reconnect loop, also on a remote SSH connector."""
        await self._sweep()

        async def periodic() -> None:
            while True:
                await asyncio.sleep(SWEEP_SECONDS)
                await self._sweep()

        task = asyncio.create_task(periodic())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def clear(self, stream: str | None = None) -> None:
        if stream and (not self.transfer or self.transfer["stream"] != stream):
            return
        if self.timer:
            self.timer.cancel()
        self.transfer = None
        self.data = bytearray()

    def _live(self, p: dict) -> bool:
        c = self.connector
        st = c.streams.get(p["stream"])
        return bool(
            self.enabled
            and c.ws is not None
            and st
            and st.live()
            and not st.progress
            and c.machine == p["machine"]
            and st.session == p["session"]
            and not P.PROGRESS_RE.fullmatch(st.session)
            and st.session not in c.changing
            and st.session in c.known
            and not P.target_error({"session": st.session}, c.sessions)
            and (
                not st.instance
                or (
                    c.backend.owned.get(st.session) is st.instance
                    and st.instance.check(st.session)
                )
            )
        )

    async def receive(self, p: dict) -> None:
        request = p.get("request")
        if not P.opaque_id(request) or not P.opaque_id(p.get("stream")):
            return
        target = {k: p.get(k) for k in ("request", "machine", "session", "stream")}
        if not self.transfer or request != self.transfer["request"]:
            if request in self.seen:
                return
            self.seen.append(request)
            if self.transfer:
                return await self.connector.send(P.TERM_PHOTO_FAILED, target)
        try:
            if p.keys() != FIELDS or not self._live(p):
                raise ValueError
            size, expires, extension = p["size"], p["expires"], p["extension"]
            generic = self.files and photo_store.file_suffix(extension)
            limit = photos.MAX_INPUT if generic else photos.MAX_OUTPUT
            if (
                type(size) is not int
                or not 0 < size <= limit
                or type(expires) is not int
                or photo_store.expired(expires)
                or expires > time.time() + 4 * 86400 + 60
                or (not generic and extension not in ("png", "jpg"))
            ):
                raise ValueError
            meta = dict(target, size=size, expires=expires, extension=extension)
            if not self.transfer:
                self.transfer = meta
                self.timer = asyncio.get_running_loop().call_later(
                    90 if generic else 30, self.clear
                )
            if meta != self.transfer:
                raise ValueError
            self.data.extend(P.photo_chunk(p, len(self.data), size))
            if len(self.data) < size:
                return
            data = self.data
            self.clear()
            if generic:
                # Apply the same document checks even on a forged relay frame.
                await asyncio.to_thread(document, extension, "", data)
            else:
                await asyncio.to_thread(photos.verify, data, extension)
            if not self._live(target):
                raise ValueError
            # Neither the browser nor the relay supplies a path or a filename.
            name = f"{request}.{expires}.{extension}"
            path = await asyncio.to_thread(self.store.write, name, data)
            if not self._live(target):
                raise ValueError
        except (OSError, ValueError):
            self.clear()
            return await self.connector.send(P.TERM_PHOTO_FAILED, target)
        await self.connector.send(P.TERM_PHOTO_READY, dict(target, path=str(path)))
