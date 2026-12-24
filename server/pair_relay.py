"""Relay public setup requests between admitted owners and one local manager."""

from __future__ import annotations

import asyncio
import re
import secrets
from dataclasses import dataclass
from typing import TYPE_CHECKING

from fastapi import WebSocket

from server import pair_control as control
from server import pairing
from server import protocol as P

if TYPE_CHECKING:
    from server.hub import Hub


@dataclass
class Pending:
    ui: WebSocket
    request: str
    grant: str | None
    timeout: asyncio.TimerHandle


class PairRelay:
    def __init__(self, hub: Hub) -> None:
        self.hub = hub
        self.manager: WebSocket | None = None
        self.ticket = ""
        self.rows: list[dict] = []
        self.pending: dict[str, Pending] = {}

    def state(self) -> dict:
        rows = []
        for row in self.rows:
            live = self.hub.term.machines.get(row["machine"])
            if not self.manager or (
                row["status"] == "online" and (not live or live.pair_id != row["id"])
            ):
                row = dict(row, status="offline")
            rows.append(row)
        return {"enabled": self.manager is not None, "machines": rows}

    def welcome(self) -> dict:
        return {"pairing": self.state()} if self.manager or self.rows else {}

    async def _broadcast(self) -> None:
        for ui in list(self.hub.ui):
            await self.hub._send(ui, P.frame(P.PAIR_STATE, self.state()))

    def bridge(self, ws: WebSocket, p: dict) -> bool:
        """Bind this terminal registration to the current manager, never by name."""
        return (
            self.manager is not None
            and "origin" not in ws.headers
            and P.opaque_id(p.get("pair_ticket"))
            and secrets.compare_digest(self.ticket, p["pair_ticket"])
            and p.get("transport") == "ssh"
            and any(
                row["id"] == p.get("pair_id")
                and row["machine"] == p.get("machine")
                and row["status"] != "pending"
                for row in self.rows
            )
        )

    async def _error(self, ui: WebSocket, request: str, code: str) -> None:
        await self.hub._send(
            ui, P.frame(P.PAIR_ERROR, {"request": request, "code": code})
        )

    def disconnect(self, ui: WebSocket) -> None:
        for rid, item in list(self.pending.items()):
            if item.ui is ui:
                self.pending.pop(rid).timeout.cancel()

    async def _expire(self, rid: str) -> None:
        if item := self.pending.pop(rid, None):
            item.timeout.cancel()
            await self._error(item.ui, item.request, "unconfirmed")

    async def ui_message(self, ui: WebSocket, data: dict) -> None:
        kind, p = data["type"], data.get("payload")
        rid = p.get("request") if isinstance(p, dict) else None
        if not control.envelope(data) or not control.request(kind, p):
            await self._error(ui, rid if P.opaque_id(rid) else "", "invalid")
            return
        if self.manager is None:
            await self._error(ui, rid, "disabled")
            return
        if len(self.pending) >= 32 or any(
            item.ui is ui for item in self.pending.values()
        ):
            await self._error(ui, rid, "busy")
            return
        if kind != P.PAIR_FORGET:
            name = p.get("machine") or next(
                (r["machine"] for r in self.rows if r["id"] == p["id"]), ""
            )
            if any(m.lower() == name.lower() for m in self.hub.term.machines):
                await self._error(ui, rid, "duplicate")
                return
        # Separate IDs keep a second browser from claiming the first one's reply.
        key = secrets.token_hex(16)
        timer = asyncio.get_running_loop().call_later(
            20, lambda: asyncio.create_task(self._expire(key))
        )
        self.pending[key] = Pending(ui, rid, p.get("id"), timer)
        await self.hub._send(self.manager, P.frame(kind, dict(p, request=key)))

    async def _reply(self, kind: str, p: dict) -> None:
        key = p.get("request")
        if not P.opaque_id(key) or not (item := self.pending.get(key)):
            return
        valid = (
            kind == P.PAIR_ERROR
            and p.keys() == {"request", "code"}
            and p["code"] in control.ERRORS
            or kind == P.PAIR_READY
            and item.grant is None
            and p.keys() == {"request", "id", "key"}
            and P.opaque_id(p["id"])
            and pairing.public_key(p["key"])
            or kind == P.PAIR_ACK
            and item.grant is not None
            and p.keys() == {"request", "id"}
            and p["id"] == item.grant
        )
        if not valid:
            await self._expire(key)
            return
        self.pending.pop(key).timeout.cancel()
        await self.hub._send(item.ui, P.frame(kind, dict(p, request=item.request)))

    async def serve(self, ws: WebSocket, data: dict) -> None:
        p = data.get("payload")
        if (
            "origin" in ws.headers
            or not control.envelope(data)
            or not isinstance(p, dict)
            or p.keys() != {"token", "capability", "machines"}
            or not isinstance(p["token"], str)
            or not self.hub.term_token_ok(p["token"])
            or not isinstance(p["capability"], str)
            or not re.fullmatch("[a-f0-9]{64}", p["capability"])
            or not control.machines(p["machines"])
        ):
            await ws.close(code=1008)
            return
        try:
            capability = await asyncio.to_thread(control.capability)
        except (OSError, ValueError):
            capability = None
        if (
            self.manager
            or not capability
            or not secrets.compare_digest(capability, p["capability"])
        ):
            await ws.close(code=1008)
            return
        self.manager, self.rows = ws, p["machines"]
        self.ticket = secrets.token_hex(16)
        try:
            await ws.send_json(P.frame(P.PAIR_REGISTERED, {"ticket": self.ticket}))
            await self._broadcast()
            while True:
                data = await ws.receive_json()
                if not control.envelope(data):
                    await ws.close(code=1008)
                    return
                kind, p = data.get("type"), data["payload"]
                if kind == P.PAIR_STATE:
                    if p.keys() != {"machines"} or not control.machines(p["machines"]):
                        await ws.close(code=1008)
                        return
                    self.rows = p["machines"]
                    await self._broadcast()
                else:
                    await self._reply(kind, p)
        finally:
            self.manager, self.ticket = None, ""
            for rid in list(self.pending):
                await self._expire(rid)
            await self._broadcast()
