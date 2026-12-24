"""One explicit photo for one live terminal. No terminal input or disk I/O."""

from __future__ import annotations

import asyncio
import base64
import re
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from fastapi import WebSocket

from server import photo_store, photos
from server import protocol as P

if TYPE_CHECKING:
    from server.terminals import Machine, Stream, TermRelay

TIMEOUT = 90
MAX_PENDING = 2
MESSAGES = {
    "stale": "This session changed. Choose a live terminal again.",
    "busy": "Another photo is in progress. Try again shortly.",
    "limit": "This photo exceeds the upload limit.",
    "invalid": photos.INVALID,
    "failed": "The computer could not save the photo. Check its private storage.",
    "unconfirmed": "Delivery not confirmed. The photo may be on the computer.",
}


@dataclass
class Transfer:
    stream: Stream
    request: str
    size: int
    expires: int
    rid: str = field(default_factory=lambda: uuid.uuid4().hex)
    data: bytearray = field(default_factory=bytearray)
    name: str = ""
    timer: asyncio.TimerHandle | None = None
    worker: asyncio.Task | None = None

    def target(self) -> dict:
        st = self.stream
        return dict(machine=st.machine, session=st.session, stream=st.id)


class TerminalPhotos:
    def __init__(self, relay: TermRelay) -> None:
        self.relay = relay
        self.limit = photos.MAX_INPUT
        self.days = 1
        self.pending: dict[WebSocket, Transfer] = {}
        self.seen: deque[str] = deque(maxlen=1024)

    def _live(self, st: Stream) -> bool:
        m = self.relay.machines.get(st.machine)
        return bool(
            m
            and m.ws is st.connector
            and not st.opening
            and (not st.tab or self.relay.has_tab(st.machine, st.session, st.tab))
            and m.photo_epoch
            and m.complete
            and self.relay.streams.get(st.id) is st
            and not self.relay.changing(m, st.session)
            and not self.relay.is_progress(st.machine, st.session)
            and not P.target_error({"session": st.session}, m.sessions)
        )

    def _take(self, job: Transfer) -> bool:
        if self.pending.get(job.stream.ui) is not job:
            return False
        del self.pending[job.stream.ui]
        if job.timer:
            job.timer.cancel()
        if job.worker and job.worker is not asyncio.current_task():
            job.worker.cancel()
        return True

    async def _error(self, ui: WebSocket, request: str, code: str) -> None:
        await self.relay._send(
            ui,
            P.frame(
                P.TERM_PHOTO_FAILED,
                dict(request=request, code=code, message=MESSAGES[code]),
            ),
        )

    async def _fail(self, job: Transfer, code: str) -> None:
        if self._take(job):
            await self._error(job.stream.ui, job.request, code)

    async def closed(self, st: Stream) -> None:
        job = self.pending.get(st.ui)
        if job and job.stream is st:
            await self._fail(job, "stale")

    async def receive(self, ui: WebSocket, p: dict) -> None:
        request = p.get("request")
        if not P.opaque_id(request):
            return
        job = self.pending.get(ui)
        if not job or request != job.request:
            if request in self.seen:
                return
            self.seen.append(request)
            st = (
                self.relay.streams.get(p.get("stream"))
                if P.opaque_id(p.get("stream"))
                else None
            )
            if not st or st.ui is not ui or not self._live(st):
                return await self._error(ui, request, "stale")
            size = p.get("size")
            if type(size) is not int or not 0 < size <= self.limit:
                return await self._error(ui, request, "limit")
            if (
                job
                or len(self.pending) >= MAX_PENDING
                or any(
                    other.stream.connector is st.connector
                    for other in self.pending.values()
                )
            ):
                return await self._error(ui, request, "busy")
            self.pending[ui] = job = Transfer(
                st, request, size, photo_store.deadline(self.days)
            )
            job.timer = asyncio.get_running_loop().call_later(
                TIMEOUT, lambda: asyncio.create_task(self._fail(job, "unconfirmed"))
            )
        if job.worker:
            return
        if not self._live(job.stream) or not job.target().items() <= p.items():
            return await self._fail(job, "stale")
        try:
            if p.keys() != P.PHOTO_FIELDS:
                raise ValueError
            job.data.extend(P.photo_chunk(p, len(job.data), job.size))
        except ValueError:
            return await self._fail(job, "invalid")
        if len(job.data) < job.size:
            await self.relay._send(
                ui,
                P.frame(
                    P.TERM_PHOTO_NEXT,
                    dict(request=request, stream=job.stream.id, offset=len(job.data)),
                ),
            )
        else:
            # Keep consuming close and typing frames while decoding a large file.
            job.worker = asyncio.create_task(self._deliver(job))

    async def _deliver(self, job: Transfer) -> None:
        try:
            photo = await asyncio.to_thread(photos.convert, job.data)
        except ValueError:
            return await self._fail(job, "invalid")
        job.data.clear()
        size = len(photo.data)
        if size > self.limit:
            return await self._fail(job, "limit")
        for offset in range(0, size, P.PHOTO_CHUNK):
            if not self._live(job.stream) or self.pending.get(job.stream.ui) is not job:
                return await self._fail(job, "stale")
            part = photo.data[offset : offset + P.PHOTO_CHUNK]
            if offset + len(part) == size:
                job.name = f"{job.rid}.{job.expires}.{photo.extension}"
            await self.relay._send(
                job.stream.connector,
                P.frame(
                    P.TERM_PHOTO,
                    dict(
                        **job.target(),
                        request=job.rid,
                        offset=offset,
                        size=size,
                        extension=photo.extension,
                        expires=job.expires,
                        data=base64.b64encode(part).decode("ascii"),
                    ),
                ),
            )

    async def result(self, m: Machine, type_: str, p: dict) -> None:
        job = next(
            (
                j
                for j in self.pending.values()
                if j.rid == p.get("request") and j.stream.connector is m.ws
            ),
            None,
        )
        if not job or not job.target().items() <= p.items():
            return
        if not self._live(job.stream):
            return await self._fail(job, "stale")
        if type_ == P.TERM_PHOTO_FAILED:
            return await self._fail(job, "failed")
        path = p.get("path")
        if (
            not job.name
            or not isinstance(path, str)
            or len(path) > 1024
            or not path.endswith("/.tether-photos/" + job.name)
            or not re.fullmatch(r"/[A-Za-z0-9._ /-]+", path)
            or any(s in ("", ".", "..") for s in path.split("/")[1:])
            or photo_store.expired(job.expires)
        ):
            return await self._fail(job, "unconfirmed")
        if self._take(job):
            await self.relay._send(
                job.stream.ui,
                P.frame(
                    P.TERM_PHOTO_READY,
                    dict(
                        **job.target(),
                        request=job.request,
                        path=path,
                        expires=job.expires,
                    ),
                ),
            )
