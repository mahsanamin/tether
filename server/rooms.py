"""Rooms relay. Only live connector sockets own runs, never the database."""

from __future__ import annotations

import asyncio
import json
import re
from typing import TYPE_CHECKING, Any, NamedTuple
from uuid import UUID, uuid4

from fastapi import WebSocket

from server import protocol as P
from server.agent_options import (
    ICONS,
    PROFILE_RE,
    ROOM_PROVIDERS,
    valid_model,
    valid_role,
)
from server.terminals import MACHINE_RE, SESSION_RE

if TYPE_CHECKING:
    from server.hub import Hub

type Data = dict[str, Any]
type Dispatch = tuple[WebSocket, Data]
UNCONFIRMED = (
    "Delivery unconfirmed. Wait for the result or choose Stop. "
    "Check the project before retrying."
)
ACTIVE = ("working", "waiting")
ACTIONS = (
    "room_create",
    "room_rename",
    "room_delete",
    "room_agent_remove",
    "room_agent_add",
    "room_agent_update",
    "room_agent_terminal",
    "room_agent_start",
    "room_agent_stop",
    "room_send",
    "room_answer",
)
HISTORY = 100
DISPATCH_TIMEOUT = 5


class Run(NamedTuple):
    ws: WebSocket
    id: str
    room_id: str


class Invalid(ValueError):
    def __init__(self, message: str, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


def field(data: Data, key: str, limit: int, default: str | None = None) -> str:
    value = data.get(key, default)
    if (
        not isinstance(value, str)
        or len(value) > limit
        or "\x00" in value
        or (not value.strip() and default != "")
    ):
        raise Invalid(f"Invalid {key}")
    return value


def find(items: list[Data], key: Any, label: str) -> Data:
    for item in items:
        if item["id"] == key:
            return item
    raise Invalid(f"Unknown {label}")


def append(room: Data, agent: Data, author: str, text: str) -> None:
    messages = room["messages"]
    messages.append(
        dict(
            id=str(uuid4()),
            author=author,
            agent_id=agent["id"],
            text=text,
            at=P.now_iso(),
        )
    )
    del messages[:-HISTORY]


def presentation(data: Data) -> Data:
    if "role" in data and not valid_role(data["role"]):
        raise Invalid(
            "Use up to 240 printable characters for the role.", "invalid_role"
        )
    if "icon" in data and data["icon"] not in ICONS:
        raise Invalid("Choose an agent icon from the list.", "invalid_icon")
    return {k: data[k] for k in ("role", "icon") if k in data}


def new_agent(data: Data, messages: list[Data]) -> Data:
    name = field(data, "name", 32)
    machine = field(data, "machine", 64)
    provider = field(data, "provider", 32)
    project = field(data, "project", 128)
    permission = field(data, "permission", 32, "read-only")
    model = data.get("model", "")
    profile = data.get("claude_profile", "")
    start = data.get("start_from", "recent")
    if name.lower() == "you" or not re.fullmatch(r"[a-zA-Z0-9_-]+", name):
        raise Invalid("Invalid agent name")
    if not MACHINE_RE.fullmatch(machine):
        raise Invalid("Invalid machine")
    if provider not in ROOM_PROVIDERS:
        raise Invalid("Invalid provider")
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", project):
        raise Invalid("Invalid project alias")
    if permission not in ("read-only", "workspace-write"):
        raise Invalid("Invalid permission")
    if not valid_model(provider, model):
        raise Invalid(
            "Use a model identifier without spaces or flags.", "invalid_model"
        )
    if profile != "" and (
        provider != "claude"
        or not isinstance(profile, str)
        or not PROFILE_RE.fullmatch(profile)
    ):
        raise Invalid(
            "Choose a listed Claude profile or the default.", "invalid_profile"
        )
    if start not in ("recent", "latest") and not any(
        m["id"] == start for m in messages
    ):
        raise Invalid(
            "Choose a starting message still in this room.", "invalid_start_from"
        )
    agent = dict(
        id=str(uuid4()),
        name=name,
        machine=machine,
        provider=provider,
        project=project,
        permission=permission,
        model=model,
        claude_profile=profile,
        start_from=start,
        state="idle",
        session=None,
        error=None,
        resume_id=None,
        **presentation(data),
    )
    # Freeze "latest" when the agent joins, even across restarts and resumes.
    if start == "latest" and messages:
        agent["history_after"] = messages[-1]["id"]
    return agent


def context_for(agent: Data, messages: list[Data]) -> list[Data]:
    recent = messages[-12:]
    start = agent.get("start_from", "recent")
    boundary = agent.get("history_after") if start == "latest" else start
    # Only an existing id can be saved. Once it ages out of this window,
    # everything still in the window is newer.
    for i, message in enumerate(recent):
        if message["id"] == boundary:
            offset = i + 1 if start == "latest" else i
            recent = recent[offset:]
            break
    return [dict(author=m["author"], text=m["text"][:2000]) for m in recent]


class Rooms:
    def __init__(self, hub: Hub):
        self.hub = hub
        self.lock = asyncio.Lock()
        self.rooms: list[Data] = []
        self.loaded = False
        self.runs: dict[str, Run] = {}

    async def _load(self) -> None:
        if self.loaded:
            return
        conn = self.hub.db.conn
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS room_records (kind TEXT, id TEXT,"
            " body TEXT NOT NULL, PRIMARY KEY(kind,id))"
        )
        rows = await conn.execute_fetchall(
            "SELECT body FROM room_records WHERE kind='room' ORDER BY rowid"
        )
        self.rooms = [json.loads(row[0]) for row in rows]
        for room in self.rooms:
            for agent in room["agents"]:
                if agent["state"] == "question" and not agent.get("question_id"):
                    agent["question_id"] = str(uuid4())
                    await self._save(room)
                if agent["state"] in ACTIVE:
                    agent.update(state="error", session=None, error="Run interrupted")
                    await self._save(room)
        self.loaded = True

    async def _save(self, room: Data | None, reply: Data | None = None) -> None:
        # A single statement commits the snapshot and receipt together, even
        # with unrelated writes queued on the shared connection.
        rows = []
        if room:
            rows.append(("room", room["id"], json.dumps(room)))
        if reply:
            rows.append(("receipt", reply["payload"]["request_id"], json.dumps(reply)))
        conn = self.hub.db.conn
        await conn.execute(
            "INSERT INTO room_records(kind,id,body) VALUES (?,?,?)"
            + (",(?,?,?)" if len(rows) == 2 else "")
            + " ON CONFLICT(kind,id) DO UPDATE SET body=excluded.body",
            [value for row in rows for value in row],
        )
        await conn.commit()

    async def _delete(self, room: Data, reply: Data) -> None:
        # Replace the snapshot with its receipt in one statement. Other users
        # of the shared connection can commit between separate statements.
        conn = self.hub.db.conn
        cursor = await conn.execute(
            "UPDATE room_records SET kind='receipt', id=?, body=?"
            " WHERE kind='room' AND id=?",
            (reply["payload"]["request_id"], json.dumps(reply), room["id"]),
        )
        if cursor.rowcount != 1:
            raise RuntimeError("Missing room snapshot")
        await conn.commit()

    async def _publish(self, target: WebSocket | None = None) -> None:
        rooms = [
            {
                **room,
                "agents": [
                    {
                        k: v
                        for k, v in a.items()
                        if k not in ("resume_id", "history_after")
                    }
                    for a in room["agents"]
                ],
            }
            for room in self.rooms
        ]
        frame = P.frame("rooms_state", {"rooms": rooms})
        clients = [target] if target is not None else list(self.hub.ui)

        await asyncio.gather(*(self._send(ws, frame) for ws in clients))

    async def _send(self, ws: WebSocket, frame: Data) -> None:
        # Bound every UI write while preserving snapshot order under the lock.
        try:
            async with asyncio.timeout(5):
                await self.hub._send(ws, frame)
        except TimeoutError:
            pass

    def _socket(self, agent: Data) -> WebSocket:
        machine = self.hub.term.machines.get(agent["machine"])
        if not machine:
            raise Invalid("Machine offline")
        if agent["project"] not in getattr(machine, "projects", ()) or agent[
            "provider"
        ] not in getattr(machine, "providers", ()):
            raise Invalid("Project or provider unavailable")
        profile = agent.get("claude_profile")
        if (profile or agent.get("role") or agent["model"].endswith("[1m]")) and (
            getattr(machine, "agent_options", False) is not True
        ):
            raise Invalid(
                "Update the connector to use these agent options.", "connector_upgrade"
            )
        if profile and profile not in getattr(machine, "claude_profiles", ()):
            raise Invalid(
                "Claude profile unavailable. Restart the connector with that profile.",
                "profile_unavailable",
            )
        return machine.ws

    def has_progress(self, machine: str, session: str) -> bool:
        return bool(self.runs) and any(
            a["machine"] == machine and a.get("session") == session
            for room in self.rooms
            for a in room["agents"]
        )

    def _live_session(self, agent: Data, session: str) -> str:
        # Progress displays close with their turn, so they are never pinned.
        machine = self.hub.term.machines.get(agent["machine"])
        if (
            not machine
            or self.hub.term.is_progress(agent["machine"], session)
            or not any(
                s["name"] == session and not s["exited"] for s in machine.sessions
            )
        ):
            raise Invalid("Terminal unavailable on this machine")
        return session

    def _first_agent(self, data: Any) -> Data:
        if not isinstance(data, dict):
            raise Invalid("Invalid agent")
        agent = new_agent(data, [])
        self._socket(agent)
        session = field(data, "terminal", 128, "")
        if session:
            agent["terminal"] = self._live_session(agent, session)
        return agent

    def _require_inactive(self, agent: Data) -> None:
        if (
            agent["state"] in (*ACTIVE, "question", "unconfirmed")
            or agent["id"] in self.runs
        ):
            raise Invalid(f"Stop {agent['name']} first")

    def _change(self, kind: str, data: Data, ack: Data) -> tuple[Data, Dispatch | None]:
        if kind not in ACTIONS:
            raise Invalid("Unknown room request")
        if kind == "room_create":
            room = dict(
                id=str(uuid4()),
                title=field(data, "title", 160).strip(),
                agents=[],
                messages=[],
            )
            # The optional agent and pin are saved with the room or not at all.
            if "agent" in data:
                agent = self._first_agent(data["agent"])
                room["agents"].append(agent)
                ack["agent_id"] = agent["id"]
            ack["room_id"] = room["id"]
            return room, None
        original = find(self.rooms, data.get("room_id"), "room")
        # Stage changes until dispatch succeeds.
        room = {
            **original,
            "agents": [a.copy() for a in original["agents"]],
            "messages": original["messages"].copy(),
        }
        ack["room_id"] = room["id"]
        agents = room["agents"]
        if kind == "room_delete":
            for agent in agents:
                self._require_inactive(agent)
            if any(run.room_id == room["id"] for run in self.runs.values()):
                raise Invalid("Stop active runs first")
            return room, None
        if kind == "room_rename":
            room["title"] = field(data, "title", 160).strip()
            return room, None
        if kind == "room_agent_add":
            agent = new_agent(data, room["messages"])
            if any(a["name"].lower() == agent["name"].lower() for a in agents):
                raise Invalid("Agent name already in use")
            self._socket(agent)
            agents.append(agent)
            ack["agent_id"] = agent["id"]
            return room, None
        agent = find(agents, data.get("agent_id"), "agent")
        aid = ack["agent_id"] = agent["id"]
        if kind == "room_agent_update":
            if agent["state"] != "idle" or aid in self.runs:
                raise Invalid(
                    "Wait until the agent is idle to edit it.", "agent_not_idle"
                )
            changes = presentation(data)
            if not changes or data.keys() - {
                "request_id",
                "room_id",
                "agent_id",
                "role",
                "icon",
            }:
                raise Invalid("Only the agent role and icon can be edited.")
            agent.update(changes)
            if changes.get("role"):
                self._socket(agent)
            return room, None
        if kind == "room_agent_remove":
            self._require_inactive(agent)
            agents.remove(agent)
            return room, None
        if kind == "room_agent_terminal":
            session = field(data, "terminal", 128, "")
            if "terminal" not in data:
                raise Invalid("Choose a terminal")
            if session:
                self._live_session(agent, session)
            agent["terminal"] = session or None
            return room, None
        run = self.runs.get(aid)
        if kind == "room_agent_stop":
            agent.update(
                state="stopped",
                session=None,
                error=None,
                question=None,
                question_id=None,
            )
            if run:
                return room, (
                    run.ws,
                    P.frame("room_cancel", dict(agent_id=aid, run_id=run.id)),
                )
            return room, None
        if agent["state"] == "unconfirmed":
            raise Invalid(UNCONFIRMED)
        if run:
            raise Invalid("Agent is busy")
        ws = self._socket(agent)
        if kind == "room_agent_start":
            agent.update(state="idle", error=None, session=None)
            return room, None
        if agent["state"] == "stopped":
            raise Invalid("Start the agent first")
        if kind == "room_answer":
            if agent["state"] != "question" or field(
                data, "question_id", 36
            ) != agent.get("question_id"):
                raise Invalid("This question has changed. Check Needs input.")
        text = field(data, "text", 32768)
        payload = {
            k: agent[k]
            for k in ("project", "provider", "model", "permission", "resume_id")
        }
        for key in ("claude_profile", "role"):
            if agent.get(key):
                payload[key] = agent[key]
        payload.update(
            room_id=room["id"],
            agent_id=aid,
            run_id=str(uuid4()),
            text=text,
            context=context_for(agent, room["messages"]),
        )
        append(room, agent, "You", text)
        agent.update(
            state="working", session=None, error=None, question=None, question_id=None
        )
        return room, (ws, P.frame("room_run", payload))

    async def ui_message(self, ws: WebSocket, kind: str, data: Data) -> None:
        async with self.lock:
            await self._load()
            if kind == "rooms_list":
                await self._publish(ws)
                return
            rid = data.get("request_id") if isinstance(data, dict) else None
            try:
                if not isinstance(rid, str) or str(UUID(rid)) != rid.lower():
                    raise ValueError
            except ValueError:
                await self._send(
                    ws,
                    P.frame(
                        "room_error",
                        dict(
                            request_id=rid
                            if isinstance(rid, str) and len(rid) <= 64
                            else "",
                            message="Invalid request_id",
                        ),
                    ),
                )
                return
            rows = await self.hub.db.conn.execute_fetchall(
                "SELECT body FROM room_records WHERE kind='receipt' AND id=?", (rid,)
            )
            if rows:
                await self._send(ws, json.loads(rows[0][0]))
                return
            ack = dict(request_id=rid)
            try:
                room, dispatch = self._change(kind, data, ack)
                reply = (
                    await self._dispatch(room, ack, dispatch)
                    if dispatch
                    else P.frame("room_ack", ack)
                )
            except Invalid as exc:
                reply = P.frame("room_error", dict(request_id=rid, message=str(exc)))
                if exc.code:
                    reply["payload"]["code"] = exc.code
                await self._save(None, reply)
                await self._send(ws, reply)
                return
            if kind == "room_delete":
                await self._delete(room, reply)
                self.rooms.remove(room)
            else:
                await self._save(room, reply)
                if kind == "room_create":
                    self.rooms.append(room)
                else:
                    find(self.rooms, room["id"], "room").update(room)
            if kind == "room_agent_stop":
                self.runs.pop(ack["agent_id"], None)
            await self._send(ws, reply)
            await self._publish()

    async def _dispatch(self, room: Data, ack: Data, dispatch: Dispatch) -> Data:
        # Reserve before network I/O. A crash between send and commit must
        # never cause a retried UI request to launch a second run.
        ws, frame = dispatch
        is_run = frame["type"] == "room_run"
        uncertain = P.frame(
            "room_error",
            dict(**ack, message=UNCONFIRMED if is_run else "Cancellation unconfirmed"),
        )
        aid = ack["agent_id"]
        agent = find(room["agents"], aid, "agent")
        machine = self.hub.term.machines.get(agent["machine"])
        if not machine or machine.ws is not ws:
            raise Invalid("Machine disconnected")
        if is_run:
            self._socket(agent)
            # The transport cannot tell us whether the other end received a
            # failed write. Persist the prompt and block before sending, so
            # even a process crash cannot turn this into an automatic retry.
            agent.update(state="unconfirmed", error=UNCONFIRMED)
            uncertain["payload"]["code"] = "run_unconfirmed"
        await self._save(room if is_run else None, uncertain)
        try:
            async with asyncio.timeout(DISPATCH_TIMEOUT):
                await ws.send_text(json.dumps(frame))
        except Exception as exc:
            if not is_run:
                raise Invalid("Cancellation unconfirmed") from exc
            self.runs[aid] = Run(ws, frame["payload"]["run_id"], room["id"])
            return uncertain
        current = self.hub.term.machines.get(agent["machine"])
        if not current or current.ws is not ws:
            if is_run:
                return uncertain
            raise Invalid("Machine disconnected")
        if is_run:
            agent.update(state="working", error=None)
            self.runs[aid] = Run(ws, frame["payload"]["run_id"], room["id"])
        return P.frame("room_ack", ack)

    async def event(self, ws: WebSocket, payload: Data) -> None:
        if not isinstance(payload, dict):
            return
        aid = payload.get("agent_id")
        state = payload.get("state")
        if not isinstance(aid, str) or state not in (
            *ACTIVE,
            "idle",
            "error",
            "stopped",
        ):
            return
        async with self.lock:
            run = self.runs.get(aid)
            if not run or run.ws is not ws or run.id != payload.get("run_id"):
                return
            room = find(self.rooms, run.room_id, "room")
            agent = find(room["agents"], aid, "agent")
            before = agent.copy()
            machine = self.hub.term.machines.get(agent["machine"])
            if not machine or machine.ws is not ws:
                return
            session = payload.get("session")
            if isinstance(session, str) and SESSION_RE.fullmatch(session):
                agent["session"] = session
            resume = payload.get("resume_id")
            if isinstance(resume, str) and re.fullmatch(r"[\w.-]{1,256}", resume):
                agent["resume_id"] = resume
            agent.update(state=state, error=None)
            if state == "idle":
                text = payload.get("text")
                if isinstance(text, str) and text.strip() and len(text) <= 65536:
                    append(room, agent, agent["name"], text)
                    if payload.get("needs_input") is True:
                        agent.update(
                            state="question",
                            question=text,
                            question_id=room["messages"][-1]["id"],
                        )
                else:
                    agent.update(state="error", error="Invalid agent response")
            elif state == "error":
                reason = payload.get("error")
                agent["error"] = (
                    reason[:512] if isinstance(reason, str) and reason else "Run failed"
                )
            if state not in ACTIVE:
                agent["session"] = None
                self.runs.pop(aid)
            if agent != before:
                await self._save(room)
                await self._publish()

    async def disconnect(self, ws: WebSocket) -> None:
        async with self.lock:
            changed = False
            for room in self.rooms:
                dirty = False
                for agent in room["agents"]:
                    run = self.runs.get(agent["id"])
                    if run and run.ws is ws:
                        self.runs.pop(agent["id"])
                        # Losing the socket cannot resolve uncertain delivery.
                        if agent["state"] == "unconfirmed":
                            continue
                        agent.update(
                            state="offline", session=None, error="Machine disconnected"
                        )
                        dirty = changed = True
                if dirty:
                    await self._save(room)
            if changed:
                await self._publish()
