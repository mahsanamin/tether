"""Room-owned display requests. Only the connector can create or retire a pane."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import uuid4

from server import protocol as P
from server.room_records import Data, Invalid, live_session
from server.terminals import TAB_MESSAGES, Machine

if TYPE_CHECKING:
    from server.rooms import Rooms

TIMEOUT = 30
LOST = "Cannot verify the agent tab. Check Zellij or choose the session again."
INTERRUPTED = "Tab setup was interrupted. Check Zellij before trying again."


@dataclass
class Pending:
    machine: Machine
    title: str
    previous: set[str]
    timer: asyncio.Task | None = None


def clear(agent: Data) -> None:
    for key in ("_tab_request", "zellij_session", "tab_error", "terminal", "tab"):
        agent.pop(key, None)


def interrupted(agent: Data, message: str = INTERRUPTED) -> None:
    agent.pop("_tab_request", None)
    agent["tab_error"] = message


def bindings(room: Data | None) -> dict[str, Data]:
    return (
        {a["_tab_request"]: a for a in room["agents"] if a.get("_tab_request")}
        if room
        else {}
    )


class AgentTabs:
    def __init__(self, rooms: Rooms) -> None:
        self.rooms = rooms
        self.pending: dict[str, Pending] = {}

    def choose(self, agent: Data, session: object, *, editing: bool = False) -> None:
        if editing and session == "":
            clear(agent)
            return
        if not P.tab_session(session):
            raise Invalid("Choose a running Zellij session.", "invalid_tab")
        self.rooms._socket(agent)
        term = self.rooms.hub.term
        name = agent["machine"]
        machine = term.machines[name]
        if not getattr(machine, "agent_tabs", False) or not machine.complete:
            raise Invalid("This connector cannot create agent tabs.", "tab_unavailable")
        live_session(term, name, session)
        if P.target_error({"session": session}, machine.sessions):
            raise Invalid("Choose an unambiguous session.", "tab_unavailable")
        if session == agent.get("zellij_session") and not agent.get("tab_error"):
            return
        row = next(s for s in machine.sessions if s["name"] == session)
        if not row.get("session_tabs"):
            raise Invalid("Cannot verify the session's tabs.", "tab_unavailable")
        if len(row["tabs"]) >= P.MAX_ROOM_TABS:
            raise Invalid(TAB_MESSAGES["limit"], "tab_limit")
        clear(agent)
        agent.update(zellij_session=session, _tab_request=uuid4().hex)

    def target(self, agent: Data) -> Data:
        session = agent["zellij_session"]
        term = self.rooms.hub.term
        machine = term.machines[agent["machine"]]
        tab = agent.get("tab")
        key = agent.get("_tab_request")
        if not tab and not agent.get("tab_error"):
            raise Invalid("Wait for the agent tab to open.", "tab_pending")
        if (
            not getattr(machine, "agent_tabs", False)
            or not tab
            or agent.get("terminal") != session
            or machine.displays.get(key) != tab["id"]
            or not term.has_tab(agent["machine"], session, tab)
        ):
            raise Invalid(agent.get("tab_error") or LOST, "tab_unavailable")
        return dict(request=key, session=session, tab=tab)

    def _forget(self, request: str) -> None:
        job = self.pending.pop(request, None)
        if job and job.timer and job.timer is not asyncio.current_task():
            job.timer.cancel()

    async def _release(self, machine: Machine, request: str) -> None:
        await self.rooms._send(
            machine.ws, P.frame(P.ROOM_TAB_RELEASE, dict(request=request))
        )

    async def changed(self, before: dict[str, Data], room: Data | None) -> None:
        """Called under the room lock, after the snapshot and receipt commit."""
        after = bindings(room)
        machines = self.rooms.hub.term.machines
        for request in before.keys() - after.keys():
            self._forget(request)
            m = machines.get(before[request]["machine"])
            if m and m.agent_tabs:
                await self._release(m, request)
        for request in after.keys() - before.keys():
            agent = after[request]
            m = machines.get(agent["machine"])
            session = agent["zellij_session"]
            row = (
                next((s for s in m.sessions if s["name"] == session), None)
                if m
                else None
            )
            if not m or not m.agent_tabs or not row or not row.get("session_tabs"):
                interrupted(agent)
                await self.rooms._save(room)
                continue
            job = Pending(
                m,
                P.agent_tab_name(agent["name"], row["tabs"]),
                {t["id"] for t in row["session_tabs"] if "id" in t},
            )
            self.pending[request] = job
            job.timer = asyncio.create_task(self._expire(m, request))
            payload = dict(
                request=request,
                session=session,
                name=agent["name"],
                agent_id=agent["id"],
                project=agent["project"],
                provider=agent["provider"],
            )
            await self.rooms._send(m.ws, P.frame(P.ROOM_TAB_CREATE, payload))

    async def _expire(self, m: Machine, request: str) -> None:
        await asyncio.sleep(TIMEOUT)
        await self.report(m, dict(request=request, code="unconfirmed"))

    def disconnect(self, agent: Data, ws: object) -> bool:
        request = agent.get("_tab_request")
        job = self.pending.get(request)
        if not job or job.machine.ws is not ws:
            return False
        self._forget(request)
        interrupted(agent)
        return True

    async def report(self, m: Machine, failure: Data | None) -> None:
        """Accept proof only from the current registration and its live inventory."""
        term = self.rooms.hub.term
        async with self.rooms.lock:
            if term.machines.get(m.name) is not m:
                return
            await self.rooms._load()
            if failure is not None and (
                failure.keys() != {"request", "code"}
                or not P.opaque_id(failure["request"])
                or failure["code"] not in P.TAB_CREATE_ERRORS
            ):
                return
            unused = set(m.displays) if failure is None else set()
            changed = False
            for room in self.rooms.rooms:
                dirty = False
                for request, agent in bindings(room).items():
                    if agent["machine"] != m.name:
                        continue
                    unused.discard(request)
                    job = self.pending.get(request)
                    if failure is not None:
                        if (
                            not job
                            or job.machine is not m
                            or failure["request"] != request
                        ):
                            continue
                        interrupted(agent, TAB_MESSAGES[failure["code"]])
                        self._forget(request)
                        unused.add(request)
                        dirty = True
                        continue
                    session = agent["zellij_session"]
                    key = m.displays.get(request)
                    if job:
                        if job.machine is not m or request not in m.displays:
                            continue
                        self._forget(request)
                        tab = dict(name=job.title, id=key)
                        if key in job.previous or not term.has_tab(
                            m.name, session, tab
                        ):
                            interrupted(agent, LOST)
                            unused.add(request)
                        else:
                            agent.update(terminal=session, tab=tab)
                        dirty = True
                    elif tab := agent.get("tab"):
                        ready = key == tab["id"] and term.has_tab(m.name, session, tab)
                        if ready and agent.pop("tab_error", None):
                            dirty = True
                        elif not ready and agent.get("tab_error") != LOST:
                            agent["tab_error"] = LOST
                            dirty = True
                if dirty:
                    await self.rooms._save(room)
                    changed = True
            # Covers late success, lost release frames and deletion while offline.
            for request in unused:
                await self._release(m, request)
            if changed:
                await self.rooms._publish()
