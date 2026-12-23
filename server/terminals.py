"""Terminal relay: carries terminal bytes between the browser and a connector.

tether never starts, attaches to, or kills a terminal session. A connector
(`tether-term`, see cli/tether_term.py) runs on each machine as the user, dials in
to /ws/terminal, reports that machine's zellij sessions, and does the attaching.
This module only:

- keeps the latest session list each connector reported (in memory),
- routes frames between one browser socket and one connector by stream id,
- drops keystrokes unless the browser turned "Type" on for that stream,
- passes on a request for a new session to a connector that offers it, and its
  answer to the browser that asked. The connector picks the name and starts it.

It stores nothing about what a terminal shows. See specs.md section 5 and
docs/ai-rules/01-guardrails.md.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from fastapi import WebSocket

from server import protocol as P
from server.agent_options import capabilities
from server.prompts import matches, prompt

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
CREATE_SECONDS = 30.0  # how long a browser waits for a new session

CREATE_MESSAGES = {
    "offline": "That computer is not connected. Nothing was created.",
    "refused": "That computer does not allow new terminals. Nothing was created.",
    "busy": "A terminal is already being created. Wait for it to finish.",
    "limit": "That computer has too many terminals started from Tether. "
    "Close one there first.",
    "failed": "Zellij could not start a new session. Check Zellij on that computer.",
    "unconfirmed": "The new terminal is not confirmed, but it may exist. "
    "Check the session list before you try again.",
}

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
    provider_status: dict[str, dict[str, str]] = field(default_factory=dict)
    agent_options: bool = False
    claude_profiles: list[str] = field(default_factory=list)
    transport: str = "local"
    create: bool = False  # the owner allowed new sessions on the command line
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


@dataclass
class Creation:
    """One browser waiting for one connector to start a session."""

    ui: WebSocket
    ui_request: str
    connector: WebSocket
    machine: str
    timer: asyncio.Task | None = None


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
    def __init__(
        self,
        send: Send,
        ui_sockets: Callable[[], list[WebSocket]],
        has_progress: Callable[[str, str], bool] | None = None,
    ):
        self._send = send
        self._ui_sockets = ui_sockets
        self._has_progress = has_progress
        self.machines: dict[str, Machine] = {}
        self.by_ws: dict[WebSocket, str] = {}  # connector socket -> machine name
        self.streams: dict[str, Stream] = {}
        self.creations: dict[str, Creation] = {}  # by the id the connector sees
        self.create_seen: deque[str] = deque(maxlen=1024)  # browser request ids

    def is_progress(self, machine: str, session: str) -> bool:
        # The session list can arrive before the agent announces its display.
        return bool(P.PROGRESS_RE.fullmatch(session)) or (
            self._has_progress is not None and self._has_progress(machine, session)
        )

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
                    "provider_status": m.provider_status,
                    "agent_options": m.agent_options,
                    "claude_profiles": m.claude_profiles,
                    "transport": m.transport,
                    "create": m.create,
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

    # ---- new sessions ----
    async def _create_failed(
        self, ui: WebSocket, request: str, machine: str, code: str
    ) -> None:
        await self._send(
            ui,
            P.frame(
                P.TERM_CREATE_FAILED,
                {
                    "request": request,
                    "machine": machine,
                    "code": code,
                    "message": CREATE_MESSAGES[code],
                },
            ),
        )

    def _take_creation(self, request: str) -> Creation | None:
        c = self.creations.pop(request, None)
        if c and c.timer and c.timer is not asyncio.current_task():
            c.timer.cancel()
        return c

    async def _expire_creation(self, request: str) -> None:
        await asyncio.sleep(CREATE_SECONDS)
        if c := self._take_creation(request):
            await self._create_failed(c.ui, c.ui_request, c.machine, "unconfirmed")

    async def _request_create(self, ws: WebSocket, p: dict[str, Any]) -> None:
        """Only a machine and a request id are read. Nothing else is passed on."""
        request, name = p.get("request"), p.get("machine")
        if not isinstance(request, str) or not P.REQUEST_RE.fullmatch(request):
            return
        if request in self.create_seen:
            return  # a repeat never creates a second session
        self.create_seen.append(request)
        name = name if isinstance(name, str) and MACHINE_RE.fullmatch(name) else ""
        m = self.machines.get(name)
        code = None
        if not m:
            code = "offline"
        elif not m.create:
            code = "refused"
        elif any(c.ui is ws or c.connector is m.ws for c in self.creations.values()):
            code = "busy"
        if code:
            await self._create_failed(ws, request, name, code)
            return
        rid = uuid.uuid4().hex
        self.creations[rid] = c = Creation(ws, request, m.ws, m.name)
        c.timer = asyncio.create_task(self._expire_creation(rid))
        await self._send(m.ws, P.frame(P.TERM_CREATE, {"request": rid}))

    async def _finish_create(self, m: Machine, type_: str, p: dict[str, Any]) -> None:
        rid = p.get("request")
        c = self.creations.get(rid) if isinstance(rid, str) else None
        if not c or c.connector is not m.ws:
            return  # late, unknown, or from another connector
        self._take_creation(rid)
        if type_ == P.TERM_CREATE_FAILED:
            code = p.get("code")
            code = code if code in P.CREATE_ERRORS else "unconfirmed"
            await self._create_failed(c.ui, c.ui_request, m.name, code)
            return
        session = p.get("session")
        if not any(s["name"] == session and not s["exited"] for s in m.sessions):
            await self._create_failed(c.ui, c.ui_request, m.name, "unconfirmed")
            return
        await self._send(
            c.ui,
            P.frame(
                P.TERM_CREATED,
                {"request": c.ui_request, "machine": m.name, "session": session},
            ),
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
            projects = p.get("projects")
            self.machines[name] = Machine(
                name=name,
                ws=ws,
                projects=sorted(
                    {
                        v
                        for v in projects[:100]
                        if isinstance(v, str) and MACHINE_RE.fullmatch(v)
                    }
                )
                if isinstance(projects, list)
                else [],
                **capabilities(p),
                transport="ssh" if p.get("transport") == "ssh" else "local",
                create=p.get("create") is True,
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

        if type_ in (P.TERM_CREATED, P.TERM_CREATE_FAILED):
            await self._finish_create(m, type_, p)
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
        for rid in [r for r, c in self.creations.items() if c.connector is ws]:
            if c := self._take_creation(rid):
                await self._create_failed(c.ui, c.ui_request, name, "unconfirmed")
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

        if type_ == P.TERM_CREATE:
            await self._request_create(ws, p)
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
        # An already open global session can be identified as progress later.
        if type_ in (P.TERM_TYPING, P.TERM_INPUT) and self.is_progress(
            st.machine, st.session
        ):
            st.typing = False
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
        for rid in [r for r, c in self.creations.items() if c.ui is ws]:
            self._take_creation(rid)
        for sid in [s.id for s in self.streams.values() if s.ui is ws]:
            st = self.streams.pop(sid)
            m = self.machines.get(st.machine)
            if m:
                await self._send(m.ws, P.frame(P.TERM_DETACH, {"stream": sid}))
