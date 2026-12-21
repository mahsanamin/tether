"""Terminal relay: carries terminal bytes between the browser and a connector.

tether never starts, attaches to, or kills a terminal session. A connector
(`tether-term`, see cli/tether_term.py) runs on each machine as the user, dials in
to /ws/terminal, reports that machine's zellij sessions, and does the attaching.
This module only:

- keeps the latest session list each connector reported (in memory),
- routes frames between one browser socket and one connector by stream id,
- drops keystrokes unless the browser turned "Type" on for that stream.

It stores nothing about what a terminal shows. See specs.md section 5 and
docs/ai-rules/01-guardrails.md.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from fastapi import WebSocket

from server import protocol as P
from server.prompts import matches, prompt

ROOM_PROVIDERS = ("codex", "claude")
MACHINE_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
SESSION_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")

# Bounds on what one browser can ask for and on what one frame may carry.
MAX_STREAMS_PER_UI = 4
MAX_INPUT_CHARS = 16 * 1024
MAX_OUTPUT_CHARS = 256 * 1024
MAX_SESSIONS = 200
# Output frames waiting for one slow browser. When full, that stream is closed
# instead of holding up every other stream from the same machine.
MAX_PENDING_OUTPUT = 64
MAX_TABS = 50

Send = Callable[[WebSocket, dict[str, Any]], Awaitable[None]]


@dataclass
class Machine:
    name: str
    ws: WebSocket
    backend: str = "zellij"
    sessions: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None
    reported: bool = False
    projects: list[str] = field(default_factory=list)
    providers: list[str] = field(default_factory=list)
    transport: str = "local"
    prompts: list[dict] | None = None

    def visible(self) -> list[dict]:
        live = {s["name"] for s in self.sessions if not s["exited"]}
        return [p for p in self.prompts or [] if p["session"] in live]


@dataclass
class Stream:
    id: str
    ui: WebSocket
    machine: str
    session: str
    typing: bool = False
    pending: asyncio.Queue = field(
        default_factory=lambda: asyncio.Queue(maxsize=MAX_PENDING_OUTPUT)
    )
    sender: asyncio.Task | None = None


def _clean_sessions(raw: Any) -> list[dict[str, Any]]:
    """Keep only well-formed session entries; the browser renders these."""
    out: list[dict[str, Any]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if not isinstance(name, str) or not SESSION_RE.match(name):
            continue
        tabs = item.get("tabs") if isinstance(item.get("tabs"), list) else []
        out.append(
            {
                "name": name,
                "exited": bool(item.get("exited", False)),
                "created": str(item.get("created", ""))[:60],
                "tabs": [str(t)[:80] for t in tabs[:MAX_TABS]],
            }
        )
        if len(out) >= MAX_SESSIONS:
            break
    return out


def _clamp(v: Any, lo: int, hi: int, default: int) -> int:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


class TermRelay:
    def __init__(self, send: Send, ui_sockets: Callable[[], list[WebSocket]]):
        self._send = send
        self._ui_sockets = ui_sockets
        self.machines: dict[str, Machine] = {}
        self.by_ws: dict[WebSocket, str] = {}  # connector socket -> machine name
        self.streams: dict[str, Stream] = {}

    # ---- state the browser sees ----
    def machines_payload(self) -> dict[str, Any]:
        return {
            "machines": [
                {
                    "name": m.name,
                    "backend": m.backend,
                    "sessions": m.sessions,
                    "error": m.error,
                    "reported": m.reported,
                    "projects": m.projects,
                    "providers": m.providers,
                    "transport": m.transport,
                    "prompts": m.visible(),
                    "monitored": m.prompts is not None,
                }
                for m in sorted(self.machines.values(), key=lambda m: m.name.lower())
            ]
        }

    async def broadcast_machines(self) -> None:
        for ws in self._ui_sockets():
            # A slow first browser can outlive the prompt in an older snapshot.
            await self._send(ws, P.frame(P.TERM_MACHINES, self.machines_payload()))

    async def _close_stream(self, sid: str, reason: str, tell_connector: bool) -> None:
        st = self.streams.pop(sid, None)
        if not st:
            return
        if st.sender and st.sender is not asyncio.current_task():
            st.sender.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await st.sender
        if tell_connector:
            m = self.machines.get(st.machine)
            if m:
                await self._send(m.ws, P.frame(P.TERM_DETACH, {"stream": sid}))
        await self._send(
            st.ui, P.frame(P.TERM_CLOSED, {"stream": sid, "reason": reason})
        )

    async def _deliver(self, st: Stream) -> None:
        """Send one stream's output to its browser, in order, off the connector's
        receive loop so a slow browser only slows itself."""
        while True:
            chunk = await st.pending.get()
            await self._send(
                st.ui, P.frame(P.TERM_OUTPUT, {"stream": st.id, "data": chunk})
            )

    # ---- connector side (/ws/terminal) ----
    async def connector_message(
        self, ws: WebSocket, data: dict[str, Any], token_ok: Callable[[Any], bool]
    ) -> None:
        type_ = data.get("type")
        p = data.get("payload") or {}
        if not isinstance(p, dict):
            return
        if type_ == P.TERM_REGISTER:
            name = p.get("machine")
            if ws in self.by_ws:
                # One socket is one machine; a second register is refused.
                await self._send(ws, P.frame(P.ERROR, {"code": "already_registered"}))
                return
            if not token_ok(p.get("token")):
                await self._send(ws, P.frame(P.ERROR, {"code": "unauthorized"}))
                await ws.close()
                return
            if not isinstance(name, str) or not MACHINE_RE.match(name):
                await self._send(ws, P.frame(P.ERROR, {"code": "bad_machine_name"}))
                await ws.close()
                return
            if name in self.machines:
                await self._send(ws, P.frame(P.ERROR, {"code": "machine_name_taken"}))
                await ws.close()
                return
            projects, providers = p.get("projects"), p.get("providers")
            self.machines[name] = Machine(
                name=name,
                ws=ws,
                backend=str(p.get("backend") or "zellij")[:20],
                projects=sorted(
                    {
                        v
                        for v in projects[:100]
                        if isinstance(v, str) and MACHINE_RE.fullmatch(v)
                    }
                )
                if isinstance(projects, list)
                else [],
                providers=[v for v in ROOM_PROVIDERS if v in providers]
                if isinstance(providers, list)
                else [],
                transport="ssh" if p.get("transport") == "ssh" else "local",
            )
            self.by_ws[ws] = name
            await self._send(ws, P.frame(P.TERM_REGISTERED, {"ok": True}))
            await self.broadcast_machines()
            return

        name = self.by_ws.get(ws)
        if not name:
            return  # not registered: ignore everything
        m = self.machines[name]

        if m.ws is not ws:
            return
        if type_ == P.TERM_PROMPTS:
            raw = p.get("prompts")
            if isinstance(raw, list):
                sending = {q["generation"] for q in m.prompts or [] if q["sending"]}
                by_pane = {}
                for data in raw[:64]:
                    if item := prompt(data):
                        by_pane[item["session"], item["pane"]] = {
                            **item,
                            "sending": data.get("sending") is True
                            or item["generation"] in sending,
                        }
                m.prompts = list(by_pane.values())
                await self.broadcast_machines()
            return

        if type_ == P.TERM_SESSIONS:
            m.reported = True
            m.sessions = _clean_sessions(p.get("sessions"))
            if m.prompts is not None:
                m.prompts = m.visible()
            err = p.get("error")
            m.error = str(err)[:300] if err else None
            await self.broadcast_machines()
            return

        st = self.streams.get(str(p.get("stream", "")))
        if not st or st.machine != name:
            return  # only the machine a stream belongs to may write to it

        if type_ == P.TERM_OUTPUT:
            chunk = p.get("data")
            if isinstance(chunk, str) and len(chunk) <= MAX_OUTPUT_CHARS:
                if st.sender is None:
                    st.sender = asyncio.create_task(self._deliver(st))
                try:
                    st.pending.put_nowait(chunk)
                except asyncio.QueueFull:
                    await self._close_stream(
                        st.id, "the browser could not keep up", tell_connector=True
                    )
            return
        if type_ == P.TERM_CLOSED:
            reason = str(p.get("reason") or "the session ended")[:200]
            await self._close_stream(st.id, reason, tell_connector=False)
            return

    async def _drop_machine(self, ws: WebSocket, reason: str) -> None:
        name = self.by_ws.pop(ws, None)
        if not name:
            return
        for sid in [s.id for s in self.streams.values() if s.machine == name]:
            await self._close_stream(sid, reason, tell_connector=False)
        if self.machines.get(name) and self.machines[name].ws is ws:
            del self.machines[name]

    async def connector_disconnect(self, ws: WebSocket) -> None:
        if ws in self.by_ws:
            await self._drop_machine(ws, "the machine disconnected")
            await self.broadcast_machines()

    # ---- browser side (frames arrive on /ws/ui, already admitted) ----
    async def ui_message(self, ws: WebSocket, type_: str, p: dict[str, Any]) -> None:
        if type_ == P.TERM_LIST:
            await self._send(ws, P.frame(P.TERM_MACHINES, self.machines_payload()))
            return

        if type_ == P.TERM_ANSWER:
            machine = p.get("machine")
            m = self.machines.get(machine) if isinstance(machine, str) else None
            for item in m.visible() if m else []:
                if not item["sending"] and matches(item, p, m.name):
                    item["sending"] = True
                    keys = ("machine", "session", "pane", "generation", "answer")
                    await self._send(
                        m.ws, P.frame(P.TERM_ANSWER, {k: p[k] for k in keys})
                    )
                    await self.broadcast_machines()
                    return
            await self._send(ws, P.frame(P.TERM_MACHINES, self.machines_payload()))
            return

        if type_ == P.TERM_OPEN:
            machine = p.get("machine")
            session = p.get("session")
            m = self.machines.get(machine) if isinstance(machine, str) else None
            known = m and any(s["name"] == session for s in m.sessions)
            if not m or not known:
                await self._send(
                    ws,
                    P.frame(
                        P.TERM_ERROR,
                        {"message": "That session is not on the list any more."},
                    ),
                )
                return
            mine = [s for s in self.streams.values() if s.ui is ws]
            if len(mine) >= MAX_STREAMS_PER_UI:
                await self._send(
                    ws,
                    P.frame(
                        P.TERM_ERROR,
                        {"message": "Too many terminals open. Close one first."},
                    ),
                )
                return
            sid = uuid.uuid4().hex
            self.streams[sid] = Stream(sid, ws, m.name, session)
            await self._send(
                ws,
                P.frame(
                    P.TERM_OPENED,
                    {"stream": sid, "machine": m.name, "session": session},
                ),
            )
            await self._send(
                m.ws,
                P.frame(
                    P.TERM_ATTACH,
                    {
                        "stream": sid,
                        "session": session,
                        "rows": _clamp(p.get("rows"), 5, 300, 30),
                        "cols": _clamp(p.get("cols"), 10, 500, 100),
                    },
                ),
            )
            return

        st = self.streams.get(str(p.get("stream", "")))
        if not st or st.ui is not ws:
            return  # a browser only controls its own streams
        m = self.machines.get(st.machine)

        if type_ == P.TERM_CLOSE:
            await self._close_stream(st.id, "closed", tell_connector=True)
            return
        if not m:
            return
        if type_ == P.TERM_TYPING:
            st.typing = p.get("on") is True
            await self._send(
                m.ws, P.frame(P.TERM_TYPING, {"stream": st.id, "on": st.typing})
            )
            return
        if type_ == P.TERM_INPUT:
            chunk = p.get("data")
            # View only unless Type is on. The connector checks this too.
            if st.typing and isinstance(chunk, str) and len(chunk) <= MAX_INPUT_CHARS:
                await self._send(
                    m.ws, P.frame(P.TERM_INPUT, {"stream": st.id, "data": chunk})
                )
            return
        if type_ == P.TERM_RESIZE:
            await self._send(
                m.ws,
                P.frame(
                    P.TERM_RESIZE,
                    {
                        "stream": st.id,
                        "rows": _clamp(p.get("rows"), 5, 300, 30),
                        "cols": _clamp(p.get("cols"), 10, 500, 100),
                    },
                ),
            )
            return

    async def ui_disconnect(self, ws: WebSocket) -> None:
        for sid in [s.id for s in self.streams.values() if s.ui is ws]:
            st = self.streams.pop(sid)
            m = self.machines.get(st.machine)
            if m:
                await self._send(m.ws, P.frame(P.TERM_DETACH, {"stream": sid}))
