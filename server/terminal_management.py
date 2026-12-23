"""Route an explicit operator request to one connector registration."""

from __future__ import annotations

import asyncio
import sqlite3
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from fastapi import WebSocket

from server import protocol as P

if TYPE_CHECKING:
    from server.terminals import Machine, TermRelay

MANAGE_SECONDS = 30.0
MESSAGES = {
    "invalid": "Check the terminal name and confirm this exact session.",
    "offline": "That computer is offline. Refresh the session list.",
    "refused": "That computer refused the change. Check the connector options.",
    "stale": "That computer or terminal changed. Refresh and check the session.",
    "conflict": "That name is already in use or saved in a room. Choose another name.",
    "busy": "Another terminal change is in progress. Wait for it to finish.",
    "failed": "Could not prepare the change. Check the computer and room shortcuts.",
    "unconfirmed": "The change is not confirmed. It may have happened. "
    "Check the computer and refresh the list before doing anything else.",
}


@dataclass
class Change:
    ui: WebSocket | None
    original: dict
    request: str
    timer: asyncio.Task | None = None
    sent: bool = False
    snapshot: bool = False
    expired: bool = False

    def includes(self, name: str) -> bool:
        return name in (self.original["session"], self.original.get("new_name"))


class Management:
    def __init__(self, relay: TermRelay) -> None:
        self.relay = relay
        self.pending: dict[WebSocket, Change] = {}

    def busy(self, ui: WebSocket, machine: Machine) -> bool:
        return machine.ws in self.pending or any(
            c.ui is ui for c in self.pending.values()
        )

    def changing(self, machine: Machine, name: str) -> bool:
        change = self.pending.get(machine.ws)
        return bool(change and change.includes(name))

    async def _failed(self, ui: WebSocket, request: str, name: str, code: str) -> None:
        await self.relay._send(
            ui,
            P.frame(
                P.TERM_MANAGE_FAILED,
                dict(request=request, machine=name, code=code, message=MESSAGES[code]),
            ),
        )

    def _check(self, m: Machine, p: dict) -> str | None:
        if self.relay.machines.get(m.name) is not m or m.ws not in self.relay.by_ws:
            return "offline"
        if not m.generation:
            return "refused"
        if (
            m.generation != p["generation"]
            or not m.complete
            or p["session"] in m.retiring
        ):
            return "stale"
        if code := P.target_error(p, m.sessions):
            return code
        if (
            self.relay.is_progress(m.name, p["session"])
            or ("new_name" in p and self.relay.is_progress(m.name, p["new_name"]))
            or not any(
                s["name"] == p["session"] and s.get("manage_id") == p["manage_id"]
                for s in m.sessions
            )
        ):
            return "stale"
        return None

    async def request(self, ui: WebSocket, p: dict) -> None:
        request = p.get("request")
        if not P.opaque_id(request):
            return
        name = p.get("machine")
        m = self.relay.machines.get(name) if isinstance(name, str) else None
        if m and m.generation and m.generation == p.get("generation"):
            if request in m.manage_seen:
                return
            if len(m.manage_seen) >= P.MAX_MANAGE_REQUESTS:
                await self._failed(ui, request, name, "refused")
                return
            m.manage_seen.add(request)
        if not P.valid_management(p):
            await self._failed(ui, request, m.name if m else "", "invalid")
            return
        if not m:
            await self._failed(ui, request, name, "offline")
            return
        code = self._check(m, p)
        if self.busy(ui, m) or any(
            c.ui is ui or c.connector is m.ws for c in self.relay.creations.values()
        ):
            code = "busy"
        if code:
            await self._failed(ui, request, name, code)
            return

        # Reserve both names before yielding, including while saving room records.
        change = Change(ui, p, uuid.uuid4().hex)
        self.pending[m.ws] = change
        change.timer = asyncio.create_task(self._expire(m, change))
        try:
            async with asyncio.timeout(MANAGE_SECONDS):
                if self.relay.invalidate and not await self.relay.invalidate(
                    name, {p["session"]}, p.get("new_name")
                ):
                    await self._finish(m, change, "conflict")
                    return
                await self.relay.close_sessions(m, {p["session"]})
                # A disconnect, progress event or new list can race those awaits.
                if self.pending.get(m.ws) is not change:
                    return
                code = self._check(m, p)
                if code or change.ui is None:
                    await self._finish(m, change, code or "stale")
                    return
                change.sent = True
                await self.relay._send(
                    m.ws, P.frame(P.TERM_MANAGE, dict(p, request=change.request))
                )
        except (TimeoutError, OSError, sqlite3.Error):
            await self._finish(m, change, "unconfirmed" if change.sent else "failed")

    async def _expire(self, m: Machine, change: Change) -> None:
        await asyncio.sleep(MANAGE_SECONDS)
        await self._finish(m, change, "unconfirmed")

    def snapshot(self, m: Machine, request: object) -> None:
        change = self.pending.get(m.ws)
        if change and change.sent:
            change.snapshot = change.request == request
            if change.snapshot and change.expired:
                self.pending.pop(m.ws)

    def _confirmed(self, m: Machine, change: Change) -> bool:
        p = change.original
        if (
            not m.complete
            or not change.snapshot
            or any(
                (s["name"] == p["session"] and not s["exited"])
                or s.get("manage_id") == p["manage_id"]
                for s in m.sessions
            )
        ):
            return False
        if p["action"] == "end":
            return True
        return not self.relay.is_progress(m.name, p["new_name"]) and any(
            s["name"] == p["new_name"] and s.get("manage_id") for s in m.sessions
        )

    async def result(self, m: Machine, kind: str, p: dict) -> None:
        change = self.pending.get(m.ws)
        if (
            not change
            or not change.sent
            or change.expired
            or p.get("request") != change.request
        ):
            return
        code = "unconfirmed"
        if kind == P.TERM_MANAGE_FAILED:
            if p.keys() == {"request", "code"} and p["code"] in P.MANAGE_ERRORS:
                code = p["code"]
        elif p == dict(
            P.manage_result(change.original), request=change.request
        ) and self._confirmed(m, change):
            code = None
        await self._finish(m, change, code)

    async def _finish(self, m: Machine, change: Change, code: str | None) -> None:
        if self.pending.get(m.ws) is not change:
            return
        if change.timer and change.timer is not asyncio.current_task():
            change.timer.cancel()
        if change.sent and code == "unconfirmed" and not change.snapshot:
            # Delivery may still be in flight. Keep both names blocked until
            # the corresponding list arrives or this registration goes away.
            change.expired = True
        else:
            self.pending.pop(m.ws)
        ui, change.ui = change.ui, None
        if ui is None:
            return
        if code:
            await self._failed(ui, change.original["request"], m.name, code)
        else:
            await self.relay._send(
                ui, P.frame(P.TERM_MANAGED, P.manage_result(change.original))
            )

    async def disconnect(self, m: Machine) -> None:
        if change := self.pending.get(m.ws):
            await self._finish(m, change, "unconfirmed")
            self.pending.pop(m.ws, None)

    def forget(self, ui: WebSocket) -> None:
        for change in self.pending.values():
            if change.ui is ui:
                change.ui = None
