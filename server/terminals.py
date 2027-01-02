"""Terminal relay: carries terminal bytes between the browser and a connector.

tether never starts, attaches to, or kills a terminal session. A connector
(`tether-term`, see cli/tether_term.py) runs on each machine as the user, dials in
to /ws/terminal, reports that machine's zellij sessions, and does the attaching.
This module only:

- keeps the latest session list each connector reported (in memory),
- routes frames between one browser socket and one connector by stream id,
- drops keystrokes unless the browser turned "Type" on for that stream,
- relays creation and confirmed management requests to opted-in connectors.

It stores nothing about what a terminal shows. See specs.md section 5 and
docs/ai-rules/01-guardrails.md.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import uuid
from collections import Counter, deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from fastapi import WebSocket

from server import protocol as P
from server.agent_options import capabilities
from server.prompts import matches, prompt
from server.quota import entries as quota_entries
from server.terminal_management import Management
from server.terminal_photos import TerminalPhotos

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

TAB_MESSAGES = {
    "refused": "This connector does not allow new tabs. Check its permissions.",
    "stale": "This terminal changed. Open the session again before creating a tab.",
    "unavailable": "Cannot verify this session. Check Zellij 0.43.1, 0.46.1 or 0.46.2 "
    "and reopen the terminal.",
    "busy": "Another terminal change is in progress. Wait for it to finish.",
    "limit": "Close a tab in Zellij before creating another.",
    "unconfirmed": "New tab not confirmed. It may exist. "
    "Check the tab list before trying again.",
}

Send = Callable[[WebSocket, dict[str, Any]], Awaitable[None]]
Invalidate = Callable[[str, set[str], str | None], Awaitable[bool]]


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
    quota: bool = False  # this connector can read its own account limits
    here: bool = False  # it runs on the same computer as this server
    quotas: list[dict] | None = None
    pair_id: str | None = None
    create: bool = False  # the owner allowed new sessions on the command line
    generation: str | None = None
    complete: bool = False
    manage_seen: set[str] = field(default_factory=set)
    managed: dict[str, str] = field(default_factory=dict)
    retiring: set[str] = field(default_factory=set)
    retired: set[str] = field(default_factory=set)
    prompts: list[dict] | None = None
    photo_epoch: str | None = None
    terminal_files: bool = False
    room_tabs: bool = False
    session_catalog: bool = False
    conversations: list[dict] = field(default_factory=list)
    create_tabs: bool = False
    agent_tabs: bool = False
    displays: dict[str, str] = field(default_factory=dict)
    tab_requests: set[str] = field(default_factory=set)

    def visible(self) -> list[dict]:
        live = {s["name"] for s in self.sessions if not s["exited"]}
        return [p for p in self.prompts or [] if p["session"] in live]

    def display(self, tab: dict | None) -> bool:
        return bool(tab and tab.get("id") in self.displays.values())


@dataclass
class Stream:
    id: str
    ui: WebSocket
    machine: str
    session: str
    connector: WebSocket
    typing: bool = False
    pending: asyncio.Queue = field(
        default_factory=lambda: asyncio.Queue(maxsize=MAX_PENDING_OUTPUT)
    )
    sender: asyncio.Task | None = None
    tab: dict | None = None
    standalone: bool = False
    opening: asyncio.TimerHandle | None = None


@dataclass
class Creation:
    """One browser waiting for one connector to start a session or tab."""

    ui: WebSocket
    ui_request: str
    connector: WebSocket
    machine: str
    timer: asyncio.Task | None = None
    stream: Stream | None = None
    previous_ids: set[str] = field(default_factory=set)
    snapshot: bool = False

    def target(self, request: str) -> dict:
        if self.stream:
            return dict(
                request=request,
                machine=self.machine,
                session=self.stream.session,
                stream=self.stream.id,
            )
        return dict(request=request)


def _from_this_computer(ws: Any) -> bool:
    """A loopback peer with no proxy in between. A proxy adds a forwarding header."""
    client = getattr(ws, "client", None)
    headers = getattr(ws, "headers", None) or {}
    return bool(
        client
        and client.host in ("127.0.0.1", "::1")
        and "x-forwarded-for" not in headers
    )


def _clean_sessions(raw: Any) -> list[dict[str, Any]]:
    """Keep only well-formed session entries; the browser renders these."""
    out: list[dict[str, Any]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if not isinstance(name, str) or not SESSION_RE.fullmatch(name):
            continue
        tabs = item.get("tabs") if isinstance(item.get("tabs"), list) else []
        out.append(
            {
                "name": name,
                "exited": bool(item.get("exited", False)),
                "created": str(item.get("created", ""))[:60],
                "tabs": [str(t)[:80] for t in tabs[: P.MAX_SESSION_TABS]],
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
        invalidate: Invalidate | None = None,
        session_origin: Callable[[], str | None] | None = None,
        agent_report: Callable[[Machine, dict | None], Awaitable[None]] | None = None,
        ready: Callable[[Machine], Awaitable[None]] | None = None,
    ):
        self._send = send
        self._ui_sockets = ui_sockets
        self._has_progress = has_progress
        self.invalidate = invalidate
        self.session_origin = session_origin
        self.agent_report = agent_report
        self.ready = ready
        self.management = Management(self)
        self.photos = TerminalPhotos(self)
        self.machines: dict[str, Machine] = {}
        self.disconnecting: set[str] = set()
        self.by_ws: dict[WebSocket, str] = {}  # connector socket -> machine name
        self.streams: dict[str, Stream] = {}
        self.creations: dict[str, Creation] = {}  # by the id the connector sees
        self.create_seen: deque[str] = deque(maxlen=1024)  # browser request ids

    def is_progress(self, machine: str, session: str) -> bool:
        # The session list can arrive before the agent announces its display.
        return bool(P.PROGRESS_RE.fullmatch(session)) or (
            self._has_progress is not None and self._has_progress(machine, session)
        )

    def changing(self, m: Machine, session: str) -> bool:
        return session in getattr(m, "retiring", ()) or self.management.changing(
            m, session
        )

    def has_tab(
        self, machine: str, session: str, tab: object, *, standalone: bool = False
    ) -> bool:
        m = self.machines.get(machine)
        field = "session_tabs" if standalone else "room_tabs"
        return bool(
            m
            and m.room_tabs
            and m.complete
            and P.valid_tab(tab)
            and not self.is_progress(machine, session)
            and not self.changing(m, session)
            and not P.target_error({"session": session}, m.sessions)
            and any(
                s["name"] == session and tab in s.get(field, ()) for s in m.sessions
            )
        )

    def stream_tab_available(self, st: Stream) -> bool:
        return st.tab is None or self.has_tab(
            st.machine, st.session, st.tab, standalone=st.standalone
        )

    async def close_sessions(self, m: Machine, names: set[str]) -> None:
        streams = [
            s
            for s in self.streams.values()
            if s.connector is m.ws and s.session in names
        ]
        for st in streams:
            st.typing = False
        for st in streams:
            await self._close_stream(st.id, "Session changed", tell_connector=True)

    async def _report(self, m: Machine, p: dict) -> None:
        raw = p.get("sessions")
        m.reported = True
        m.sessions = _clean_sessions(raw)
        if m.prompts is not None:
            m.prompts = m.visible()
        err = p.get("error")
        m.error = str(err)[:300] if err else None
        m.complete = (
            err is None
            and isinstance(raw, list)
            and len(m.sessions) == len(raw)
            and all(type(item.get("exited")) is bool for item in raw)
        )
        if m.agent_tabs and m.complete:
            displays = p.get("agent_displays")
            m.displays = (
                {
                    request: tab if P.opaque_id(tab) else ""
                    for request, tab in displays.items()
                    if P.opaque_id(request)
                }
                if isinstance(displays, dict)
                else {}
            )
        if m.room_tabs and m.complete:
            for source, item in zip(raw, m.sessions, strict=True):
                if not self.is_progress(m.name, item["name"]) and not P.target_error(
                    {"session": item["name"]}, m.sessions
                ):
                    if tabs := P.listed_tabs(source):
                        item["room_tabs"] = tabs
                        if providers := P.tab_providers(
                            source, [t for t in tabs if not m.display(t)]
                        ):
                            item["tab_providers"] = providers
                    if tabs := P.session_tabs(source):
                        item["session_tabs"] = tabs
                        if any(reasons := P.tab_reasons(source, tabs)):
                            item["tab_reasons"] = reasons
        m.conversations = (
            P.conversations(p.get("conversations"), m.sessions)
            if m.session_catalog and m.complete
            else []
        )
        for st in list(self.streams.values()):
            if st.connector is m.ws and not self.stream_tab_available(st):
                await self._close_stream(st.id, "Tab unavailable", tell_connector=True)
        if m.generation and m.complete:
            names = Counter(s["name"].lower() for s in m.sessions)
            ids = Counter(
                s["manage_id"] for s in raw if P.opaque_id(s.get("manage_id"))
            )
            managed = {
                s["name"]: s["manage_id"]
                for s in raw
                if not s["exited"]
                and P.managed_name(s["name"])
                and P.opaque_id(s.get("manage_id"))
                and ids[s["manage_id"]] == 1
                and names[s["name"].lower()] == 1
                and not self.is_progress(m.name, s["name"])
            }
            lost = {n for n, i in m.managed.items() if managed.get(n) != i}
            if len(m.retired) < P.MAX_MANAGE_REQUESTS:
                m.retired.update(m.managed[n] for n in lost)
            m.managed = {
                n: i
                for n, i in managed.items()
                if i not in m.retired and len(m.retired) < P.MAX_MANAGE_REQUESTS
            }
            for item in m.sessions:
                if item["name"] in m.managed:
                    item["manage_id"] = m.managed[item["name"]]
            if lost:
                m.retiring = lost
                await self.close_sessions(m, lost)
                if self.invalidate:
                    await self.invalidate(m.name, lost, None)
                m.retiring.clear()
        self.management.snapshot(m, p.get("managed_request"))
        for rid, job in self.creations.items():
            if job.connector is m.ws and job.stream:
                job.snapshot = p.get("tab_request") == rid
        for job in list(self.photos.pending.values()):
            if job.stream.connector is m.ws and not self.photos._live(job.stream):
                await self.photos.closed(job.stream)
        await self.broadcast_machines()
        if m.agent_tabs and m.complete and self.agent_report:
            await self.agent_report(m, None)
        if self.ready:
            await self.ready(m)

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
                    **({"room_tabs": True} if m.room_tabs else {}),
                    **({"conversations": m.conversations} if m.session_catalog else {}),
                    **({"create_tabs": True} if m.create_tabs and m.complete else {}),
                    **({"agent_tabs": True} if m.agent_tabs and m.complete else {}),
                    **({"pair_id": m.pair_id} if m.pair_id else {}),
                    "create": m.create,
                    "manage": bool(m.generation),
                    **({"generation": m.generation} if m.generation else {}),
                    "prompts": m.visible(),
                    "monitored": m.prompts is not None,
                    **(
                        {
                            "photos": True,
                            "photo_epoch": m.photo_epoch,
                            "photo_bytes": self.photos.limit,
                            "photo_days": self.photos.days,
                            **({"terminal_files": True} if m.terminal_files else {}),
                        }
                        if m.photo_epoch and m.complete
                        else {}
                    ),
                }
                for m in sorted(self.machines.values(), key=lambda m: m.name.lower())
            ]
        }

    def quota_payload(self) -> dict[str, Any]:
        return {
            "machines": [
                {
                    "name": m.name,
                    "here": m.here,
                    "supported": m.quota,
                    "entries": m.quotas,
                }
                for m in sorted(self.machines.values(), key=lambda m: m.name.lower())
            ]
        }

    async def broadcast_quota(self) -> None:
        for ws in self._ui_sockets():
            await self._send(ws, P.frame(P.TERM_QUOTA, self.quota_payload()))

    async def broadcast_machines(self) -> None:
        for ws in self._ui_sockets():
            # A slow first browser can outlive the prompt in an older snapshot.
            await self._send(ws, P.frame(P.TERM_MACHINES, self.machines_payload()))

    async def _close_stream(self, sid: str, reason: str, tell_connector: bool) -> None:
        st = self.streams.pop(sid, None)
        if not st:
            return
        if st.opening:
            st.opening.cancel()
        for rid, c in list(self.creations.items()):
            if c.stream is st and self._take_creation(rid):
                await self._unconfirmed(c)
        await self.photos.closed(st)
        if st.sender and st.sender is not asyncio.current_task():
            st.sender.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await st.sender
        if tell_connector:
            await self._send(st.connector, P.frame(P.TERM_DETACH, {"stream": sid}))
        if st.opening:
            await self._send(st.ui, P.frame(P.TERM_ERROR, {"message": reason}))
            return
        await self._send(
            st.ui, P.frame(P.TERM_CLOSED, {"stream": sid, "reason": reason})
        )

    # ---- new sessions and standalone tabs ----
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
            await self._unconfirmed(c)

    async def _unconfirmed(self, c: Creation) -> None:
        if c.stream:
            await self._tab_failed(c.ui, c.target(c.ui_request), "unconfirmed")
        else:
            await self._create_failed(c.ui, c.ui_request, c.machine, "unconfirmed")

    async def _tab_failed(self, ui: WebSocket, p: dict, code: str) -> None:
        target = {
            k: p[k][:128] if isinstance(p.get(k), str) else ""
            for k in ("request", "machine", "session", "stream")
        }
        await self._send(
            ui,
            P.frame(
                P.TERM_TAB_CREATE_FAILED,
                dict(target, code=code, message=TAB_MESSAGES[code]),
            ),
        )

    def _tab_source(self, m: Machine, st: Stream) -> list[dict]:
        if (
            self.streams.get(st.id) is not st
            or st.connector is not m.ws
            or not st.standalone
            or st.opening
            or not m.create_tabs
            or not m.complete
            or self.is_progress(m.name, st.session)
            or self.changing(m, st.session)
            or P.target_error({"session": st.session}, m.sessions)
            or not self.stream_tab_available(st)
        ):
            return []
        return next(
            s.get("session_tabs", []) for s in m.sessions if s["name"] == st.session
        )

    async def _request_tab(self, ui: WebSocket, p: dict) -> None:
        request = p.get("request")
        if not P.opaque_id(request):
            return
        if not P.valid_create_tab(p):
            return await self._tab_failed(ui, p, "stale")
        m = self.machines.get(p["machine"])
        st = self.streams.get(p["stream"])
        if (
            not m
            or not st
            or st.ui is not ui
            or st.session != p["session"]
            or st.connector is not m.ws
        ):
            return await self._tab_failed(ui, p, "stale")
        if request in m.tab_requests:
            return
        if not m.create_tabs or len(m.tab_requests) >= P.MAX_TAB_REQUESTS:
            return await self._tab_failed(ui, p, "refused")
        m.tab_requests.add(request)
        tabs = self._tab_source(m, st)
        if not tabs:
            return await self._tab_failed(ui, p, "stale")
        if len(tabs) >= P.MAX_SESSION_TABS:
            return await self._tab_failed(ui, p, "limit")
        if self._creation_busy(ui, m):
            return await self._tab_failed(ui, p, "busy")
        await self._dispatch_creation(
            Creation(
                ui,
                request,
                m.ws,
                m.name,
                stream=st,
                previous_ids={t["id"] for t in tabs if "id" in t},
            )
        )

    def _creation_busy(self, ui: WebSocket, m: Machine) -> bool:
        return self.management.busy(ui, m) or any(
            c.ui is ui or c.connector is m.ws for c in self.creations.values()
        )

    async def _dispatch_creation(self, job: Creation) -> None:
        rid = uuid.uuid4().hex
        self.creations[rid] = job
        job.timer = asyncio.create_task(self._expire_creation(rid))
        kind = P.TERM_CREATE_TAB if job.stream else P.TERM_CREATE
        await self._send(job.connector, P.frame(kind, job.target(rid)))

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
        elif self._creation_busy(ws, m):
            code = "busy"
        if code:
            await self._create_failed(ws, request, name, code)
            return
        await self._dispatch_creation(Creation(ws, request, m.ws, m.name))

    async def _finish_create(self, m: Machine, type_: str, p: dict[str, Any]) -> None:
        rid = p.get("request")
        c = self.creations.get(rid) if isinstance(rid, str) else None
        if not c or c.connector is not m.ws:
            return  # late, unknown, or from another connector
        if bool(c.stream) != (type_ in (P.TERM_TAB_CREATED, P.TERM_TAB_CREATE_FAILED)):
            return
        self._take_creation(rid)
        if c.stream:
            target = c.target(c.ui_request)
            if type_ == P.TERM_TAB_CREATE_FAILED:
                code = p.get("code")
                if p.keys() != {"request", "code"} or code not in P.TAB_CREATE_ERRORS:
                    code = "unconfirmed"
                return await self._tab_failed(c.ui, target, code)
            tab = p.get("tab")
            if (
                not c.snapshot
                or not P.valid_tab(tab)
                or p != dict(c.target(rid), tab=tab)
                or tab["id"] in c.previous_ids
                or tab not in self._tab_source(m, c.stream)
            ):
                return await self._unconfirmed(c)
            await self._send(c.ui, P.frame(P.TERM_TAB_CREATED, dict(target, tab=tab)))
            return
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
            if not isinstance(name, str) or not MACHINE_RE.fullmatch(name):
                await self._send(ws, P.frame(P.ERROR, {"code": "bad_machine_name"}))
                await ws.close()
                return
            if name in self.machines or name in self.disconnecting:
                await self._send(ws, P.frame(P.ERROR, {"code": "machine_name_taken"}))
                await ws.close()
                return
            projects = p.get("projects")
            registration = {"ok": True}
            room_tabs = p.get("room_tabs") is True and p.get("backend") == "zellij"
            if room_tabs:
                registration["room_tabs"] = True
            if room_tabs and p.get("session_catalog") is True and self.session_origin:
                origin = self.session_origin()
                if origin is not None:
                    registration["session_catalog"] = True
                    if origin:
                        registration["session_origin"] = origin
            create_tabs = (
                room_tabs
                and p.get("create_tabs") is True
                and (
                    p.get("create") is True
                    or (p.get("transport", "local") == "local" and "pair_id" not in p)
                )
            )
            if create_tabs:
                registration["create_tabs"] = True
            if (
                create_tabs
                and p.get("agent_tabs") is True
                and p.get("transport", "local") == "local"
                and "pair_id" not in p
                and "pair_ticket" not in p
            ):
                registration["agent_tabs"] = True
            photo_epoch = None
            if p.get("photos") is True and p.get("backend", "zellij") == "zellij":
                registration["photos"] = True
                photo_epoch = uuid.uuid4().hex
                if p.get("terminal_files") is True and p.get("backend") == "zellij":
                    registration["terminal_files"] = True
            generation = None
            if (
                p.get("create") is True
                and p.get("manage") is True
                and p.get("backend", "zellij") == "zellij"
            ):
                generation = uuid.uuid4().hex
                registration["generation"] = generation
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
                quota=p.get("quota") is True,
                here=p.get("transport", "local") == "local"
                and "pair_id" not in p
                and _from_this_computer(ws),
                pair_id=p.get("pair_id"),
                create=p.get("create") is True,
                generation=generation,
                room_tabs=room_tabs,
                session_catalog=registration.get("session_catalog", False),
                create_tabs=create_tabs,
                agent_tabs=registration.get("agent_tabs", False),
                photo_epoch=photo_epoch,
                terminal_files=registration.get("terminal_files", False),
            )
            self.by_ws[ws] = name
            await self._send(ws, P.frame(P.TERM_REGISTERED, registration))
            await self.broadcast_machines()
            if self.machines[name].quota:
                await self.broadcast_quota()
            if self.ready:
                await self.ready(self.machines[name])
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

        if type_ == P.TERM_QUOTA:
            if m.quota:
                m.quotas = quota_entries(p.get("entries"))
                await self.broadcast_quota()
            return

        if type_ == P.TERM_SESSIONS:
            await self._report(m, p)
            return

        if type_ == P.ROOM_TAB_FAILED:
            if m.agent_tabs and self.agent_report:
                await self.agent_report(m, p)
            return

        if type_ in (P.TERM_PHOTO_READY, P.TERM_PHOTO_FAILED):
            await self.photos.result(m, type_, p)
            return

        if type_ in (P.TERM_MANAGED, P.TERM_MANAGE_FAILED):
            await self.management.result(m, type_, p)
            return

        if type_ in (
            P.TERM_CREATED,
            P.TERM_CREATE_FAILED,
            P.TERM_TAB_CREATED,
            P.TERM_TAB_CREATE_FAILED,
        ):
            await self._finish_create(m, type_, p)
            return

        st = self.streams.get(str(p.get("stream", "")))
        if not st or st.connector is not ws:
            return  # only the machine a stream belongs to may write to it

        if not self.stream_tab_available(st):
            await self._close_stream(st.id, "Tab unavailable", tell_connector=True)
            return
        if st.opening and type_ != P.TERM_CLOSED:
            if (
                type_ != P.TERM_TAB_READY
                or p.get("session") != st.session
                or p.get("tab") != st.tab
            ):
                await self._close_stream(
                    st.id, "Could not verify the selected tab.", tell_connector=True
                )
                return
            st.opening.cancel()
            st.opening = None
            await self._send(
                st.ui,
                P.frame(
                    P.TERM_OPENED,
                    dict(stream=st.id, machine=m.name, session=st.session, tab=st.tab),
                ),
            )
            return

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
        m = self.machines.get(name)
        if not m or m.ws is not ws:
            return
        del self.machines[name]
        try:
            lost = set(m.managed) | m.retiring
            if lost and self.invalidate:
                # A new registration cannot prove continuity with a managed
                # listener. Clear its shortcuts before accepting a replacement.
                self.disconnecting.add(name)
                await self.invalidate(name, lost, None)
        finally:
            self.disconnecting.discard(name)
            await self.management.disconnect(m)
            for sid in [s.id for s in self.streams.values() if s.connector is ws]:
                await self._close_stream(sid, reason, tell_connector=False)
            for rid in [r for r, c in self.creations.items() if c.connector is ws]:
                if c := self._take_creation(rid):
                    await self._unconfirmed(c)

    async def connector_disconnect(self, ws: WebSocket) -> None:
        if ws in self.by_ws:
            read = self.machines[self.by_ws[ws]].quota
            await self._drop_machine(ws, "the machine disconnected")
            await self.broadcast_machines()
            if read:
                await self.broadcast_quota()

    # ---- browser side (frames arrive on /ws/ui, already admitted) ----
    async def ui_message(self, ws: WebSocket, type_: str, p: dict[str, Any]) -> None:
        if not isinstance(p, dict):
            return
        if type_ == P.TERM_LIST:
            await self._send(ws, P.frame(P.TERM_MACHINES, self.machines_payload()))
            return

        if type_ == P.TERM_QUOTA_GET:
            await self._send(ws, P.frame(P.TERM_QUOTA, self.quota_payload()))
            request = {"refresh": p.get("refresh") is True}
            for m in list(self.machines.values()):
                if m.quota:
                    await self._send(m.ws, P.frame(P.TERM_QUOTA_REQUEST, request))
            return

        if type_ == P.TERM_PHOTO:
            await self.photos.receive(ws, p)
            return

        if type_ == P.TERM_ANSWER:
            machine = p.get("machine")
            m = self.machines.get(machine) if isinstance(machine, str) else None
            for item in m.visible() if m else []:
                if (
                    not item["sending"]
                    and matches(item, p, m.name)
                    and not self.changing(m, item["session"])
                ):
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
        if type_ == P.TERM_CREATE_TAB:
            await self._request_tab(ws, p)
            return

        if type_ == P.TERM_MANAGE:
            await self.management.request(ws, p)
            return

        if type_ in (P.TERM_OPEN, P.TERM_OPEN_TAB):
            machine = p.get("machine")
            session = p.get("session")
            m = self.machines.get(machine) if isinstance(machine, str) else None
            known = [s for s in m.sessions if s["name"] == session] if m else []
            focused = type_ == P.TERM_OPEN_TAB
            standalone = p.get("standalone") is True
            if (focused or "tab" in p or "standalone" in p) and not (
                focused
                and m
                and ("standalone" not in p or standalone)
                and isinstance(session, str)
                and self.has_tab(m.name, session, p.get("tab"), standalone=standalone)
            ):
                await self._send(
                    ws,
                    P.frame(
                        P.TERM_ERROR,
                        {
                            "message": "This tab is unavailable. "
                            "Check the machine, session and tab."
                        },
                    ),
                )
                return
            if (
                not m
                or len(known) != 1
                or self.changing(m, session)
                or ("manage_id" in p and p["manage_id"] != known[0].get("manage_id"))
                or ("generation" in p and p["generation"] != m.generation)
                or (
                    "photo_epoch" in p
                    and (
                        not m.photo_epoch
                        or p["photo_epoch"] != m.photo_epoch
                        or not m.complete
                        or known[0]["exited"]
                        or self.is_progress(machine, session)
                        or P.target_error(p, m.sessions)
                    )
                )
            ):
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
            st = self.streams[sid] = Stream(sid, ws, m.name, session, m.ws)
            if focused:
                st.tab = p["tab"].copy()
                st.standalone = standalone
                st.opening = asyncio.get_running_loop().call_later(
                    10,
                    lambda: asyncio.create_task(
                        self._close_stream(sid, "Tab verification timed out.", True)
                    ),
                )
            else:
                await self._send(
                    ws,
                    P.frame(
                        P.TERM_OPENED,
                        {"stream": sid, "machine": m.name, "session": session},
                    ),
                )
            if (
                sid not in self.streams
                or self.changing(m, session)
                or self.machines.get(m.name) is not m
            ):
                return
            identity = known[0].get("manage_id")
            viewer = p.get("viewer")
            remember = (
                not focused
                and "photo_epoch" not in p
                and not known[0]["exited"]
                and not self.is_progress(m.name, session)
                and P.opaque_id(viewer)
            )
            if remember:
                st.standalone = True
            await self._send(
                m.ws,
                P.frame(
                    P.TERM_ATTACH_TAB if focused else P.TERM_ATTACH,
                    {
                        "stream": sid,
                        "session": session,
                        **({"tab": st.tab} if focused else {}),
                        **({"standalone": True} if standalone else {}),
                        **({"viewer": viewer} if remember else {}),
                        **({"manage_id": identity} if identity else {}),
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
        if (
            st.opening
            or not m
            or m.ws is not st.connector
            or self.changing(m, st.session)
        ):
            return
        if not self.stream_tab_available(st):
            await self._close_stream(st.id, "Tab unavailable", tell_connector=True)
            return
        # An already open global session can be identified as progress later.
        if type_ in (P.TERM_TYPING, P.TERM_INPUT) and (
            self.is_progress(st.machine, st.session) or (st.tab and m.display(st.tab))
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
        self.management.forget(ws)
        for rid in [r for r, c in self.creations.items() if c.ui is ws]:
            self._take_creation(rid)
        for sid in [s.id for s in self.streams.values() if s.ui is ws]:
            await self._close_stream(sid, "closed", tell_connector=True)
