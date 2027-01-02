"""Rooms relay. Only live connector sockets own runs, never the database."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, NamedTuple
from uuid import uuid4

from fastapi import WebSocket, WebSocketDisconnect

from server import agent_tabs, room_attach, room_queue, session_chat
from server import protocol as P
from server import room_members as members
from server.agent_options import (
    APPEARANCE,
    PROFILE_RE,
    ROOM_PROVIDERS,
    appearance_error,
    valid_model,
    valid_role,
)
from server.room_file_store import Store, owner_messages
from server.room_records import (
    RECORD_ACTIONS,
    TRANSITIONS,
    Data,
    Invalid,
    check_appearance,
    edit_record,
    field,
    live_session,
    new_room,
    with_defaults,
)
from server.terminals import MACHINE_RE, SESSION_RE, Machine

if TYPE_CHECKING:
    from server.hub import Hub

type Dispatch = tuple[WebSocket, Data]
type CloseCodes = dict[WebSocket, int]
UNCONFIRMED = (
    "Delivery unconfirmed. Wait for the result or choose Stop. "
    "Check the project before retrying."
)
ACTIVE = ("working", "waiting")
INACTIVE = ("idle", "stopped", "offline", "error")
PERMISSIONS = ("read-only", "workspace-write")
AGENT_CONTROLS = ("room_agent_pause", "room_agent_resume", "room_agent_permission")
FEATURES = (
    "room_send_many",
    "room_queue",
    "room_send_now",
    *RECORD_ACTIONS,
    *AGENT_CONTROLS,
    "room_agent_add_terminal",
    "room_agent_identity",
    "room_agent_appearance",
    "room_tabs",
)
ACTIONS = (
    *RECORD_ACTIONS,
    *AGENT_CONTROLS,
    *members.OWNER_ACTIONS,
    *session_chat.ACTIONS,
    "room_note",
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
    "room_send_many",
    "room_answer",
    *room_queue.ACTIONS,
)
HISTORY = 100
DISPATCH_TIMEOUT = 5
MEMBER_CLOSE_TIMEOUT = 2


class Run(NamedTuple):
    ws: WebSocket
    id: str
    room_id: str


async def finish_member_update(update: Awaitable[object]) -> None:
    """Finish cleanup or its bounded owner writes before propagating cancellation."""
    pending = asyncio.ensure_future(update)
    cancelled = None
    while True:
        try:
            await asyncio.shield(pending)
            break
        except asyncio.CancelledError as exc:
            if pending.cancelled():
                raise
            # The socket handler can be cancelled again while queued for
            # the lock. Keep awaiting the same update without restarting it.
            cancelled = exc
    if cancelled is not None:
        raise cancelled


async def _close_member(ws: WebSocket, code: int) -> None:
    try:
        async with asyncio.timeout(MEMBER_CLOSE_TIMEOUT):
            await ws.close(code=code)
    except (WebSocketDisconnect, OSError, RuntimeError, TimeoutError):
        pass


@asynccontextmanager
async def defer_member_closes() -> AsyncIterator[CloseCodes]:
    """Finish detached connections together after releasing the room lock."""
    pending: CloseCodes = {}
    try:
        yield pending
    finally:
        if pending:
            async with asyncio.TaskGroup() as tasks:
                for ws, code in pending.items():
                    tasks.create_task(_close_member(ws, code))


def find(items: list[Data], key: Any, label: str) -> Data:
    for item in items:
        if item["id"] == key:
            return item
    raise Invalid(f"Unknown {label}")


def append(
    room: Data,
    agent: Data | None,
    author: str,
    text: str,
    *,
    member_id: str | None = None,
    turn: int | None = None,
) -> str:
    messages = room["messages"]
    aid = agent["id"] if agent else None
    owner = author == "You"
    messages.append(
        dict(
            id=str(uuid4()),
            author=author,
            author_id="owner" if owner else member_id or aid,
            author_kind="owner" if owner else "member" if member_id else "agent",
            agent_id=aid,
            text=text,
            at=P.now_iso(),
            **({"turn": turn} if turn else {}),
        )
    )
    del messages[:-HISTORY]
    return messages[-1]["id"]


def presentation(data: Data) -> Data:
    if "role" in data and not valid_role(data["role"]):
        raise Invalid(
            "Use up to 240 printable characters for the role.", "invalid_role"
        )
    changes = {key: data[key] for key in APPEARANCE if key in data}
    if changes:
        check_appearance(changes)
    if "role" in data:
        changes["role"] = data["role"]
    return changes


def new_agent(data: Data, messages: list[Data]) -> Data:
    name = field(data, "name", 32)
    machine = field(data, "machine", 64)
    if name.lower() == "you" or not re.fullmatch(r"[a-zA-Z0-9_-]+", name):
        raise Invalid("Invalid agent name")
    if not MACHINE_RE.fullmatch(machine):
        raise Invalid("Invalid machine")
    if "kind" in data:
        if data["kind"] != "terminal" or data.keys() != {
            "kind",
            "name",
            "machine",
            "terminal",
            "tab",
        }:
            raise Invalid("Choose a name and a running tab.", "invalid_tab")
        return dict(
            id=str(uuid4()),
            kind="terminal",
            name=name,
            machine=machine,
            state="idle",
            paused=False,
            session=None,
        )
    provider = field(data, "provider", 32)
    project = field(data, "project", 128)
    permission = field(data, "permission", 32, "read-only")
    model = data.get("model", "")
    profile = data.get("claude_profile", "")
    start = data.get("start_from", "recent")
    if provider not in ROOM_PROVIDERS:
        raise Invalid("Invalid provider")
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", project):
        raise Invalid("Invalid project alias")
    if permission not in PERMISSIONS:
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
        paused=False,
        session=None,
        error=None,
        resume_id=None,
        **presentation(data),
    )
    # Freeze "latest" when the agent joins, even across restarts and resumes.
    if start == "latest" and messages:
        agent["history_after"] = messages[-1]["id"]
    return agent


class Rooms:
    def __init__(self, hub: Hub):
        self.hub = hub
        self.lock = asyncio.Lock()
        self.rooms: list[Data] = []
        self.files: Store | None = None
        self.loaded = False
        self.runs: dict[str, Run] = {}
        self.tabs = agent_tabs.AgentTabs(self)
        self.member_sockets: dict[WebSocket, tuple[str, str]] = {}
        self._member_waits: dict[tuple[str, str], dict[WebSocket, str]] = {}
        self.serve_host: str | None = None
        self.shared_owner_logins: frozenset[str] = frozenset()
        self.chat_proposals: dict[str, session_chat.Proposal] = {}

    def members_enabled(self, ws: WebSocket) -> bool:
        # The guard is mandatory for every UI and member socket in Serve mode.
        if self.serve_host:
            return bool(session_chat.login(ws))
        return members.enabled(self.hub.auth_token)

    def session_origin(self) -> str | None:
        if self.serve_host:
            return f"https://{self.serve_host}"
        # A direct connector can derive the origin from its own trusted URL.
        return "" if members.enabled(self.hub.auth_token) else None

    def _wait_mode(self, room_id: str, member_id: str) -> str | None:
        waits = self._member_waits.get((room_id, member_id))
        if not waits:
            return None
        return "all" if "all" in waits.values() else "mentions"

    def set_member_wait(self, ws: WebSocket, mode: str | None) -> bool:
        """Update one socket under the room lock. Only a visible change needs a push."""
        identity = self.member_sockets[ws]
        waits = self._member_waits.get(identity, {})
        if waits.get(ws) == mode:
            return False
        before = self._wait_mode(*identity)
        if mode is None:
            del waits[ws]
            if not waits:
                del self._member_waits[identity]
        else:
            waits[ws] = mode
            self._member_waits[identity] = waits
        return before != self._wait_mode(*identity)

    def detach_member(self, ws: WebSocket) -> bool:
        changed = self.set_member_wait(ws, None)
        del self.member_sockets[ws]
        return changed

    def detach_members(self, room_id: str, member_id: str | None = None) -> CloseCodes:
        """Invalidate every matching socket under the lock, before any further I/O."""
        removed = {
            ws: 1008
            for ws, (rid, mid) in self.member_sockets.items()
            if rid == room_id and (member_id is None or member_id == mid)
        }
        for ws in removed:
            self.detach_member(ws)
        return removed

    async def _load(self) -> None:
        if self.loaded:
            return
        conn = self.hub.db.conn
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS room_records (kind TEXT, id TEXT,"
            " body TEXT NOT NULL, PRIMARY KEY(kind,id))"
        )
        await conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS unique_member_key"
            " ON room_records(body) WHERE kind='member_key'"
        )
        rows = await conn.execute_fetchall(
            "SELECT body FROM room_records WHERE kind='room' ORDER BY rowid"
        )
        self.rooms = [
            members.initialize(with_defaults(json.loads(row[0]))) for row in rows
        ]
        for room in self.rooms:
            for agent in room["agents"]:
                if agent.get("_tab_request") and not agent.get("tab"):
                    agent_tabs.interrupted(agent)
                    await self._save(room)
                if agent["state"] == "question" and not agent.get("question_id"):
                    agent["question_id"] = str(uuid4())
                    await self._save(room)
                if agent["state"] in ACTIVE:
                    agent.update(state="error", session=None, error="Run interrupted")
                    await self._save(room)
                # Waiting entries stay until the connector is ready again.
                # A question or an idle pause still waits for the owner.
                if (
                    agent.get("queue")
                    and not agent.get("queue_hold")
                    and (
                        agent["state"] in ("error", "offline")
                        or (agent["state"] == "idle" and not agent["paused"])
                    )
                ):
                    room_queue.hold(agent, room_queue.RESTARTED)
                    await self._save(room)
        self.loaded = True

    async def _save(
        self,
        room: Data | None,
        reply: Data | None = None,
        member_key: str | None = None,
        *,
        receipt_kind: str = "receipt",
        joining: str | None = None,
    ) -> None:
        # A single statement commits the snapshot and receipt together, even
        # with unrelated writes queued on the shared connection.
        rows = []
        if room:
            rows.append(("room", room["id"], json.dumps(room)))
        if reply:
            rows.append(
                (receipt_kind, reply["payload"]["request_id"], json.dumps(reply))
            )
        if member_key:
            mid = joining or reply["payload"]["member_id"]
            rows.append(("member_key", mid, member_key))
        conn = self.hub.db.conn
        await conn.execute(
            "INSERT INTO room_records(kind,id,body) VALUES "
            + ",".join("(?,?,?)" for _ in rows)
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

    async def _publish(
        self,
        target: WebSocket | None = None,
        *,
        features: bool = False,
        membership: bool = False,
    ) -> None:
        enabled = (
            self.members_enabled(target)
            if target is not None
            else bool(self.serve_host) or members.enabled(self.hub.auth_token)
        )
        if self.files:
            await self.files.refresh(self.rooms, inspect=target is not None)
        files = self.files if enabled else None
        rooms = [
            {
                **room,
                "messages": owner_messages(room, files),
                "members": [
                    session_chat.public(self, room, m) for m in room["members"]
                ],
                "member_progress": members.progress(room),
                **({"member_intents": members.intents(room)} if enabled else {}),
                "agents": [room_queue.public(a) for a in room["agents"]],
            }
            for room in self.rooms
        ]
        if enabled:
            for room in rooms:
                room["member_waits"] = [
                    dict(member_id=m["id"], mode=mode)
                    for m in room["members"]
                    if (mode := self._wait_mode(room["id"], m["id"]))
                ]
        payload: Data = {"rooms": rooms}
        if features:
            payload["features"] = [
                *FEATURES,
                *(("room_note",) if enabled or membership else ()),
                *(members.FEATURES if enabled else ()),
                *((*session_chat.ACTIONS, session_chat.REJOIN) if enabled else ()),
                *((room_attach.FEATURE,) if enabled else ()),
            ]
            if enabled:
                payload["session_chat"] = {
                    "cli": session_chat.CLI,
                    "serve_host": self.serve_host,
                }
            if files:
                payload["features"].extend(("room_files", "room_artifacts"))
                payload["room_file_limits"] = files.policy
        frame = P.frame("rooms_state", payload)
        clients = [target] if target is not None else list(self.hub.ui)
        if self.serve_host:
            clients = [ws for ws in clients if self.members_enabled(ws)]

        writes = asyncio.gather(*(self._send(ws, frame) for ws in clients))
        if target is None and enabled:
            # A cancelled socket can be the last one reporting a wait.
            await finish_member_update(writes)
        else:
            await writes

    async def _send(self, ws: WebSocket, frame: Data) -> None:
        # A failed member reply must end the connection and its wait. UI
        # broadcasts remain best effort, with the same bound on each write.
        member = ws in self.member_sockets
        try:
            async with asyncio.timeout(5):
                if member:
                    await ws.send_text(json.dumps(frame))
                else:
                    await self.hub._send(ws, frame)
        except TimeoutError:
            if member:
                raise

    def _socket(self, agent: Data) -> WebSocket:
        if agent.get("kind") == "terminal":
            raise Invalid("Turn typing on in this agent's terminal.", "terminal_only")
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

    async def invalidate_terminals(
        self, machine: str, names: set[str], destination: str | None
    ) -> bool:
        """Detach name-only shortcuts before a change can outlive its reply."""
        async with self.lock:
            await self._load()
            if destination and any(
                item["machine"] == machine
                and (item.get(key) or "").lower() == destination.lower()
                for room in self.rooms
                for key, entries in (
                    ("session", room["terminals"]),
                    ("terminal", room["agents"]),
                )
                for item in entries
            ):
                return False  # do not revive a different session's offline shortcut
            changed = False
            for room in self.rooms:
                links = [
                    link
                    for link in room["terminals"]
                    if link["machine"] != machine or link["session"] not in names
                ]
                agents = [
                    dict(agent, terminal=None)
                    if agent["machine"] == machine
                    and agent.get("terminal") in names
                    and not agent.get("tab")
                    else agent
                    for agent in room["agents"]
                ]
                if links != room["terminals"] or agents != room["agents"]:
                    # live_source is historical and never used for attachment.
                    updated = dict(
                        room,
                        terminals=links,
                        agents=agents,
                        revision=room["revision"] + 1,
                    )
                    await self._save(updated)
                    room.update(updated)
                    changed = True
            if changed:
                await self._publish()
            return True

    def _add_agent(self, room: Data, data: Any) -> str:
        if not isinstance(data, dict):
            raise Invalid("Invalid agent")
        agent = new_agent(data, room["messages"])
        if "zellij_session" in data:
            if "terminal" in data or "tab" in data:
                raise Invalid(
                    "Choose a new agent tab or an existing pin.", "invalid_tab"
                )
            self.tabs.choose(agent, data["zellij_session"])
        elif "terminal" in data or "tab" in data:
            self._pin(agent, data)
        members.check_name(room, agent["name"])
        if agent.get("kind") != "terminal":
            self._socket(agent)
        room["agents"].append(agent)
        return agent["id"]

    def _pin(self, agent: Data, data: Data) -> None:
        session = field(data, "terminal", 128, "")
        machine = agent["machine"]
        if agent.get("zellij_session"):
            self._require_inactive(agent)
            if session and "tab" not in data:
                raise Invalid("Select a specific tab.", "invalid_tab")
            if session and (session, data["tab"]) == (
                agent.get("terminal"),
                agent.get("tab"),
            ):
                return
            agent_tabs.clear(agent)
        if "tab" in data or agent.get("kind") == "terminal":
            if (
                not session
                or not self.hub.term.has_tab(machine, session, data.get("tab"))
                or self.hub.term.machines[machine].display(data["tab"])
            ):
                raise Invalid(
                    "The selected tab is unavailable. Check the connector and tab.",
                    "tab_unavailable",
                )
            # Only terminal agents reserve tabs. Check every room under the
            # mutation lock, including shortcuts with no linked membership.
            current = agent.get("terminal"), agent.get("tab")
            if current != (session, data["tab"]) and any(
                room_attach.same_tab(saved, machine, data)
                for room in self.rooms
                for saved in room["agents"]
            ):
                raise Invalid(
                    "This tab is already saved in a room. Use its terminal agent.",
                    "session_in_room",
                )
            agent.update(terminal=session, tab=data["tab"].copy())
        else:
            # Older clients can still keep session-only shortcuts. Never
            # downgrade a saved tab when such a client edits the pin.
            if session and agent.get("tab"):
                raise Invalid("Select a specific tab.", "invalid_tab")
            if session:
                live_session(self.hub.term, machine, session)
            agent.pop("tab", None)
            agent["terminal"] = session or None

    def _inactive(self, agent: Data) -> bool:
        return (
            agent.get("state") in INACTIVE
            and agent.get("question_id") is None
            and agent.get("question") is None
            and agent["id"] not in self.runs
        )

    def _require_inactive(self, agent: Data) -> None:
        if not self._inactive(agent):
            raise Invalid(f"Stop {agent['name']} first", "room_active")

    def _agent_control(self, kind: str, agent: Data, data: Data) -> None:
        if agent.get("kind") == "terminal":
            raise Invalid("This agent uses terminal input only.", "invalid_pause")
        extra = data.keys() - {"request_id", "room_id", "agent_id"}
        if kind == "room_agent_permission":
            if agent["state"] != "idle" or agent["paused"] or not self._inactive(agent):
                raise Invalid("Wait for an idle, unpaused agent.", "agent_not_idle")
            if (
                extra != {"expected_permission", "permission", "confirmed"}
                or data["confirmed"] is not True
                or data["permission"] not in PERMISSIONS
                or data["expected_permission"] not in PERMISSIONS
            ):
                raise Invalid("Confirm the permission change.", "invalid_permission")
            if data["expected_permission"] != agent["permission"]:
                raise Invalid(
                    "Permission changed. Review the current permission first.",
                    "stale_permission",
                )
            if data["permission"] == agent["permission"]:
                raise Invalid("Choose a different permission.", "invalid_permission")
            self._socket(agent)
            agent["permission"] = data["permission"]
            return

        # A pause gates the next message. The live run and its result still
        # belong to the same connector, including a question arriving later.
        pause = kind == "room_agent_pause"
        if (
            extra
            or agent["paused"] == pause
            or agent["state"] not in (*ACTIVE, "question", "idle", "error", "offline")
        ):
            raise Invalid("Check the agent's current pause state.", "invalid_pause")
        agent["paused"] = pause

    def _change(
        self,
        kind: str,
        data: Data,
        ack: Data,
        actor: str = "",
        *,
        allow_members: bool = False,
    ) -> tuple[Data, Dispatch | list[Dispatch] | None]:
        if kind not in ACTIONS:
            raise Invalid("Unknown room request")
        if kind == "room_create":
            if "attach" in data:
                return room_attach.reserve(self, data, ack, actor), None
            setup = {k: v for k, v in data.items() if k != "member"}
            room = members.initialize(new_room(setup, self.hub.term))
            if "agent" in data:
                ack["agent_id"] = self._add_agent(room, data["agent"])
            if "member" in data:
                ack["member_id"] = members.invite(room, data["member"])
            ack["room_id"] = room["id"]
            return room, None
        original = find(self.rooms, data.get("room_id"), "room")
        # Stage changes until dispatch succeeds.
        room = members.stage(original)
        ack["room_id"] = room["id"]
        agents = room["agents"]
        if kind in ("room_delete", "room_close", "room_archive"):
            for agent in agents:
                self._require_inactive(agent)
                if kind != "room_delete":
                    room_queue.hold(agent, room_queue.CLOSED)
            if any(run.room_id == room["id"] for run in self.runs.values()):
                raise Invalid("Stop active runs first", "room_active")
        if kind == "room_delete":
            return room, None
        if room["status"] != "open" and kind not in TRANSITIONS:
            raise Invalid("Reopen this room before making changes.", "room_closed")
        if kind in RECORD_ACTIONS or kind == "room_rename":
            edit_record(room, kind, data, self.hub.term)
            return room, None
        if kind == "room_note":
            if data.keys() != {"room_id", "request_id", "text"}:
                raise Invalid("A note takes only text.", "invalid_request")
            ack["message_id"] = append(
                room, None, "You", members.plain_text(data["text"])
            )
            return room, None
        if kind == "room_session_invite":
            if "attach" in data:
                return room_attach.reserve(self, data, ack, actor, room), None
            ack["member_id"] = session_chat.reserve(self, room, data, actor)
            return room, None
        if kind == "room_session_confirm":
            ack["member_id"] = data["member_id"]
            ack["code"] = data["code"]
            return room, None
        if kind == "room_send_many":
            return room, self._group(room, data, ack, allow_members)
        if kind == "room_member_message":
            text = session_chat.message(room, data)
            ack["member_id"] = data["member_id"]
            ack["message_id"] = append(room, None, "You", text)
            room["messages"][-1]["recipient_id"] = data["member_id"]
            return room, None
        if kind in members.OWNER_ACTIONS:
            settings = members.manage(room, kind, data, ack)
            if settings is not None:
                ack["agent_id"] = self._add_agent(room, settings)
                members.approve(room, ack["agent_request_id"], ack["agent_id"])
            return room, None
        if kind == "room_agent_add":
            settings = {
                k: v for k, v in data.items() if k not in ("request_id", "room_id")
            }
            ack["agent_id"] = self._add_agent(room, settings)
            return room, None
        agent = find(agents, data.get("agent_id"), "agent")
        aid = ack["agent_id"] = agent["id"]
        if kind == "room_agent_update":
            fields = data.keys() - {"request_id", "room_id", "agent_id"}
            if fields and fields <= APPEARANCE.keys():
                # This path cannot edit a role, retarget a tab or disturb a run.
                agent.update(presentation(data))
                return room, None
        if agent.get("queue") and kind in (
            "room_agent_update",
            "room_agent_permission",
        ):
            # Queued messages run with the settings they were sent under.
            raise Invalid("Run or remove its queued messages first.", "agent_queued")
        if agent.get("kind") == "terminal" and kind not in (
            "room_agent_remove",
            "room_agent_terminal",
        ):
            raise Invalid("Turn typing on in this agent's terminal.", "terminal_only")
        if kind in AGENT_CONTROLS:
            self._agent_control(kind, agent, data)
            if kind == "room_agent_resume":
                try:
                    return room, self._continue(room, agent)
                except Invalid as exc:
                    room_queue.hold(agent, str(exc), wait=True)
            return room, None
        if kind in room_queue.ACTIONS:
            return room, self._queue_control(kind, room, agent, data)
        if kind == "room_agent_update":
            if agent["state"] != "idle" or not self._inactive(agent):
                raise Invalid(
                    "Wait until the agent is idle to edit it.", "agent_not_idle"
                )
            changes = presentation(data)
            pin = "terminal" in data and ("tab" in data or data["terminal"] == "")
            destination = "zellij_session" in data
            if not (changes or pin or destination) or data.keys() - {
                "request_id",
                "room_id",
                "agent_id",
                *changes,
                "zellij_session",
                *(("terminal", "tab") if pin and not destination else ()),
            }:
                raise Invalid("Edit only the role, icon, color or terminal tab.")
            if destination:
                self.tabs.choose(agent, data["zellij_session"], editing=True)
            elif pin:
                self._pin(agent, data)
            agent.update(changes)
            if changes.get("role"):
                self._socket(agent)
            return room, None
        if kind == "room_agent_remove":
            self._require_inactive(agent)
            if agent.get("queue"):
                raise Invalid("Remove its queued messages first.", "agent_queued")
            if member := session_chat.linked(room, aid):
                members.remove(room, member, "revocation")
            agents.remove(agent)
            return room, None
        if kind == "room_agent_terminal":
            if "terminal" not in data or data.keys() - {
                "room_id",
                "request_id",
                "agent_id",
                "terminal",
                "tab",
            }:
                raise Invalid("Choose a terminal")
            old_tab = agent.get("terminal"), agent.get("tab")
            self._pin(agent, data)
            if (agent.get("terminal"), agent.get("tab")) != old_tab and (
                member := session_chat.linked(room, aid)
            ):
                members.remove(room, member, "revocation")
            return room, None
        run = self.runs.get(aid)
        if kind == "room_agent_stop":
            agent.update(
                state="stopped",
                paused=False,
                session=None,
                error=None,
                question=None,
                question_id=None,
            )
            room_queue.hold(agent, room_queue.STOPPED)
            if run:
                return room, (
                    run.ws,
                    P.frame("room_cancel", dict(agent_id=aid, run_id=run.id)),
                )
            return room, None
        if kind == "room_agent_start":
            self._available(agent)
            self._require_inactive(agent)
            agent.update(state="idle", error=None, session=None)
            return room, None
        if kind == "room_send":
            queued = self._queues(agent, self._send_now(data))
            turn = room.get("turns", 0) + 1
            dispatch = None if queued else self._turn(room, agent, data)
            message_id = append(room, agent, "You", data.get("text"), turn=turn)
            if queued:
                self._enqueue(room, agent, data, message_id, turn)
            else:
                agent["turn"] = turn
            room["turns"] = turn
            return room, dispatch
        if kind != "room_answer":
            raise Invalid("Unknown room request")
        # An answer continues the turn that asked, ahead of anything queued.
        dispatch = self._turn(room, agent, data, answer=True)
        turn = agent.get("turn", 0)
        append(room, agent, "You", data["text"], turn=turn)
        room_queue.remember(room, turn, room["messages"][-1])
        return room, dispatch

    def _send_now(self, data: Data) -> bool:
        if "send_now" not in data:
            return False
        if data["send_now"] is not True:
            raise Invalid("Send now takes only true.", "invalid_request")
        return True

    def _queues(self, agent: Data, now: bool) -> bool:
        """A new message waits behind a running turn or an earlier message.

        Send now starts it beside a held queue, or refuses. It never releases,
        reorders or drops what is held.
        """
        if not now:
            return bool(agent.get("queue")) or agent["state"] in ACTIVE
        if agent["state"] in ACTIVE:
            raise Invalid("Agent is busy", "agent_busy")
        if agent["state"] == "question":
            raise Invalid("Reply to its question first.", "agent_question")
        if agent.get("queue") and not agent.get("queue_hold"):
            raise Invalid("Its queue is not held.", "queue_not_held")
        return False

    def _enqueue(
        self, room: Data, agent: Data, data: Data, message_id: str, turn: int
    ) -> None:
        # The same refusals as an immediate turn, apart from being busy.
        if agent["paused"]:
            raise Invalid("Resume the agent first.", "agent_paused")
        if agent["state"] == "unconfirmed":
            raise Invalid(UNCONFIRMED)
        if agent["state"] == "stopped":
            raise Invalid("Start the agent first")
        self._socket(agent)
        text = field(data, "text", 32768)
        # The post itself is last. Its history is everything before it.
        items = room_queue.history(agent, room["messages"][:-1], waiting=True)
        room_queue.add(agent, message_id, turn, text, items)

    def _next(self, room: Data, agent: Data) -> Dispatch | None:
        """Take the head of an idle, released queue. A refusal keeps the entry."""
        if (
            not agent.get("queue")
            or agent.get("queue_hold")
            or agent["paused"]
            or agent["state"] != "idle"
            or not self._inactive(agent)
        ):
            return None
        entry, *rest = agent["queue"]
        ws = self._socket(agent)
        frame = self._frame(
            room, agent, entry["text"], room_queue.context(entry["context"])
        )
        agent.update(queue=rest, turn=entry["turn"])
        return ws, frame

    def _continue(self, room: Data, agent: Data) -> Dispatch | None:
        """Take the next entry of a ready agent, ending a hold for its absence.

        Nothing changes unless a turn starts. Stops, failures, questions and
        unconfirmed delivery are left for the owner.
        """
        trial = dict(agent)
        if room_queue.away(trial) and trial["state"] in ("idle", "offline", "error"):
            room_queue.release(trial)
            trial.update(state="idle", error=None, session=None)
        dispatch = self._next(room, trial)
        if dispatch:
            agent.clear()
            agent.update(trial)
        return dispatch

    async def ready(self, machine: Machine) -> None:
        """A connector registered or reported. Continue what waited for it."""
        async with self.lock:
            # A replaced or departed registration proves nothing.
            if self.hub.term.machines.get(machine.name) is not machine:
                return
            if not machine.projects:
                return
            await self._load()
            changed = False
            for room in self.rooms:
                if room["status"] != "open":
                    continue
                turns, dirty = [], False
                for agent in room["agents"]:
                    if agent["machine"] != machine.name or not agent.get("queue"):
                        continue
                    try:
                        if dispatch := self._continue(room, agent):
                            agent.update(state="unconfirmed", error=UNCONFIRMED)
                            turns.append(dispatch)
                    except Invalid as exc:
                        if not agent.get("queue_hold"):
                            room_queue.hold(agent, str(exc), wait=True)
                            dirty = True
                if turns:
                    # Saved as unconfirmed first, so nothing can run it twice.
                    await self._save(room)
                    await self._deliver(room, turns)
                if turns or dirty:
                    await self._save(room)
                    changed = True
            if changed:
                await self._publish()

    def _queue_control(
        self, kind: str, room: Data, agent: Data, data: Data
    ) -> Dispatch | None:
        extra = data.keys() - {"request_id", "room_id", "agent_id"}
        if kind == "room_queue_remove":
            if extra != {"message_id"}:
                raise Invalid("Choose a queued message.", "invalid_request")
            room_queue.remove(room, agent, data["message_id"])
            return None
        if extra or not agent.get("queue"):
            raise Invalid("Nothing is queued.", "stale_request")
        self._available(agent)
        if agent["state"] == "stopped":
            raise Invalid("Start the agent first")
        if agent["state"] == "question":
            raise Invalid("Reply to its question first.", "agent_question")
        if not self._inactive(agent):
            raise Invalid("Agent is busy")
        room_queue.release(agent)
        agent.update(state="idle", error=None, session=None)
        return self._next(room, agent)

    def _available(self, agent: Data) -> WebSocket:
        if agent["paused"]:
            raise Invalid("Resume the agent first.", "agent_paused")
        if agent["state"] == "unconfirmed":
            raise Invalid(UNCONFIRMED)
        if agent["id"] in self.runs:
            raise Invalid("Agent is busy")
        return self._socket(agent)

    def _turn(
        self, room: Data, agent: Data, data: Data, *, answer: bool = False
    ) -> Dispatch:
        ws = self._available(agent)
        if agent["state"] == "stopped":
            raise Invalid("Start the agent first")
        if agent["state"] != "question" and not self._inactive(agent):
            raise Invalid("Agent is busy")
        if answer:
            if agent["state"] != "question" or field(
                data, "question_id", 36
            ) != agent.get("question_id"):
                raise Invalid("This question has changed. Check Needs input.")
        text = field(data, "text", 32768)
        items = room_queue.history(agent, room["messages"])
        return ws, self._frame(room, agent, text, room_queue.context(items))

    def _frame(self, room: Data, agent: Data, text: str, context: list[Data]) -> Data:
        payload = {
            k: agent[k]
            for k in ("project", "provider", "model", "permission", "resume_id")
        }
        for key in ("claude_profile", "role"):
            if agent.get(key):
                payload[key] = agent[key]
        if agent.get("zellij_session"):
            payload["agent_tab"] = self.tabs.target(agent)
        payload.update(
            room_id=room["id"],
            agent_id=agent["id"],
            run_id=str(uuid4()),
            text=text,
            context=context,
        )
        agent.update(
            state="working", session=None, error=None, question=None, question_id=None
        )
        return P.frame("room_run", payload)

    def _group(
        self, room: Data, data: Data, ack: Data, allow_members: bool
    ) -> list[Dispatch]:
        """Validate every explicit ID on the staged room before recording a post."""
        ids = data.get("recipient_ids")
        recipients = {a["id"]: a for a in room["agents"]}
        if allow_members:
            recipients.update(
                (m["id"], m) for m in room["members"] if m["state"] == "joined"
            )
        if (
            data.keys() - {"send_now"}
            != {"room_id", "request_id", "recipient_ids", "text"}
            or not isinstance(ids, list)
            or len(ids) < 2
            or not all(members.uuid_string(i) for i in ids)
            or len(set(ids)) != len(ids)
        ):
            raise Invalid("Choose at least two distinct recipients.", "invalid_request")
        if any(i not in recipients for i in ids):
            raise Invalid(
                "A recipient is no longer available. Check the names.", "stale_request"
            )
        prefix = " ".join("@" + recipients[i]["name"] for i in ids)
        text = members.plain_text(prefix + " " + members.plain_text(data["text"]))
        now = self._send_now(data)
        runs, waiting = [], []
        turn = room.get("turns", 0) + 1
        for target in ids:
            if members.member_in(room, target):
                continue
            agent = recipients[target]
            try:
                if self._queues(agent, now):
                    waiting.append(agent)
                    continue
                runs.append(self._turn(room, agent, data))
            except Invalid as exc:
                raise Invalid(f"@{agent['name']}: {exc}", exc.code) from exc
            agent["turn"] = turn
        ack.update(
            message_id=append(room, None, "You", text, turn=turn), recipient_ids=ids
        )
        room["messages"][-1]["recipient_ids"] = ids
        room["turns"] = turn
        for agent in waiting:
            try:
                self._enqueue(room, agent, data, ack["message_id"], turn)
            except Invalid as exc:
                raise Invalid(f"@{agent['name']}: {exc}", exc.code) from exc
        return runs

    async def ui_message(self, ws: WebSocket, kind: str, data: Data) -> None:
        async with defer_member_closes() as closing, self.lock:
            await self._load()
            if kind == "rooms_list":
                await self._publish(
                    ws,
                    features=isinstance(data, dict) and data.get("features") is True,
                    membership=isinstance(data, dict) and data.get("members") is True,
                )
                return
            data = data if isinstance(data, dict) else {}
            action = (
                kind
                if kind in session_chat.ACTIONS
                else members.owner_action(kind, data)
            )
            if kind in ("room_create", "room_session_invite") and "attach" in data:
                action = room_attach.action(data, creating=kind == "room_create")
            rid = members.uuid_string(data.get("request_id"), legacy=action is None)
            if not rid:
                error = dict(request_id="", message="Invalid request_id")
                await self._send(ws, P.frame("room_error", error))
                return
            if (
                action
                and action not in ("room_note", "room_send_many")
                and not self.members_enabled(ws)
            ):
                error = dict(
                    request_id=rid,
                    message="Configure an owner token or Tailscale Serve login first.",
                    code="auth_required",
                )
                await self._send(ws, P.frame("room_error", error))
                return
            conn = self.hub.db.conn
            rows = await conn.execute_fetchall(
                "SELECT body FROM room_records WHERE kind='receipt' AND id=?", (rid,)
            )
            ack = dict(request_id=rid)
            try:
                if rows:
                    reply = await members.owner_retry(
                        conn, self.rooms, action, data, json.loads(rows[0][0])
                    )
                    await self._send(ws, reply)
                    return
                key = await members.new_key(conn, action, data, self.hub.auth_token)
                if kind == "room_session_confirm":
                    current = find(self.rooms, data.get("room_id"), "room")
                    key = await session_chat.confirm(self, ws, current, data)
                room, dispatch = self._change(
                    kind,
                    data,
                    ack,
                    session_chat.login(ws),
                    allow_members=self.members_enabled(ws),
                )
                reply = (
                    await self._dispatch(room, ack, dispatch)
                    if dispatch
                    else P.frame("room_ack", ack)
                )
            except Invalid as exc:
                reply = P.frame("room_error", dict(request_id=rid, message=str(exc)))
                if exc.code:
                    reply["payload"]["code"] = exc.code
                if not rows:
                    await self._save(
                        None, dict(reply, _action=action) if action else reply
                    )
                await self._send(ws, reply)
                return
            if kind in ("room_agent_remove", "room_agent_terminal"):
                previous = find(self.rooms, room["id"], "room")
                removed = session_chat.linked(previous, ack["agent_id"])
            else:
                removed = None
            # A renewal drops the expired invitation and its pairing request.
            replaced = set()
            if kind == "room_session_invite":
                previous = find(self.rooms, room["id"], "room")
                replaced = {m["id"] for m in previous["members"]} - {
                    m["id"] for m in room["members"]
                }
            before = agent_tabs.bindings(
                None if kind == "room_create" else find(self.rooms, room["id"], "room")
            )
            if kind == "room_delete":
                await self._delete(room, reply)
                self.rooms.remove(room)
            else:
                await self._save(
                    room, dict(reply, _action=action) if action else reply, key
                )
                if kind == "room_create":
                    self.rooms.append(room)
                else:
                    find(self.rooms, room["id"], "room").update(room)
                if action in members.ATTACH_FIELDS:
                    await room_attach.notify(self, room, ack)
            await self.tabs.changed(before, None if kind == "room_delete" else room)
            if kind == "room_agent_stop":
                self.runs.pop(ack["agent_id"], None)
            if kind in ("room_delete", "room_archive", "room_close"):
                closing.update(self.detach_members(room["id"]))
                for m in room["members"]:
                    self.chat_proposals.pop(m["id"], None)
            elif kind == "room_member_revoke":
                closing.update(self.detach_members(room["id"], ack["member_id"]))
                self.chat_proposals.pop(ack["member_id"], None)
            elif kind == "room_session_confirm":
                self.chat_proposals.pop(ack["member_id"], None)
            elif removed and not members.member_in(room, removed["id"]):
                closing.update(self.detach_members(room["id"], removed["id"]))
                self.chat_proposals.pop(removed["id"], None)
            for mid in replaced:
                self.chat_proposals.pop(mid, None)
            try:
                await self._send(ws, reply)
            finally:
                await self._publish()

    async def _dispatch(
        self, room: Data, ack: Data, dispatch: Dispatch | list[Dispatch]
    ) -> Data:
        if not isinstance(dispatch, list) and dispatch[1]["type"] == "room_cancel":
            ws, frame = dispatch
            agent = find(room["agents"], ack["agent_id"], "agent")
            machine = self.hub.term.machines.get(agent["machine"])
            if not machine or machine.ws is not ws:
                raise Invalid("Machine disconnected")
            await self._save(
                None,
                P.frame("room_error", dict(**ack, message="Cancellation unconfirmed")),
            )
            try:
                async with asyncio.timeout(DISPATCH_TIMEOUT):
                    await ws.send_text(json.dumps(frame))
            except Exception as exc:
                raise Invalid("Cancellation unconfirmed") from exc
            current = self.hub.term.machines.get(agent["machine"])
            if not current or current.ws is not ws:
                raise Invalid("Machine disconnected")
            return P.frame("room_ack", ack)

        # Reserve the entire selection and one receipt before the first write.
        # A retry after partial delivery must never repeat a successful turn.
        grouped = isinstance(dispatch, list)
        turns = dispatch if grouped else [dispatch]
        agents = {a["id"]: a for a in room["agents"]}
        for ws, frame in turns:
            agent = agents[frame["payload"]["agent_id"]]
            if self._socket(agent) is not ws:
                raise Invalid("Machine disconnected")
            agent.update(state="unconfirmed", error=UNCONFIRMED)
        uncertain = P.frame(
            "room_error", dict(**ack, message=UNCONFIRMED, code="run_unconfirmed")
        )
        if grouped:
            uncertain["payload"]["uncertain_ids"] = [
                f["payload"]["agent_id"] for _, f in turns
            ]
        await self._save(
            room, dict(uncertain, _action="room_send_many") if grouped else uncertain
        )
        await self._deliver(room, turns)
        failed = [
            f["payload"]["agent_id"]
            for _, f in turns
            if agents[f["payload"]["agent_id"]]["state"] == "unconfirmed"
        ]
        if not failed:
            return P.frame("room_ack", ack)
        if grouped:
            uncertain["payload"]["uncertain_ids"] = failed
        return uncertain

    async def _deliver(self, room: Data, turns: list[Dispatch]) -> None:
        """Write saved turns. One that cannot be confirmed stays unconfirmed."""
        agents = {a["id"]: a for a in room["agents"]}
        # Independent connections can progress together. Serialize each socket's
        # writes within a single deadline so a slow connector cannot hold the room.
        batches: dict[WebSocket, list[Data]] = {}
        for ws, frame in turns:
            batches.setdefault(ws, []).append(frame)

        async def deliver(ws: WebSocket, frames: list[Data]) -> None:
            async with asyncio.timeout(DISPATCH_TIMEOUT):
                for frame in frames:
                    payload = frame["payload"]
                    aid = payload["agent_id"]
                    agent = agents[aid]
                    current = self.hub.term.machines.get(agent["machine"])
                    if not current or current.ws is not ws:
                        continue
                    self.runs[aid] = Run(ws, payload["run_id"], room["id"])
                    try:
                        await ws.send_text(json.dumps(frame))
                    except Exception:
                        continue
                    current = self.hub.term.machines.get(agent["machine"])
                    if current and current.ws is ws:
                        agent.update(state="working", error=None)

        async def bounded(ws: WebSocket, frames: list[Data]) -> None:
            try:
                await deliver(ws, frames)
            except TimeoutError:
                pass

        async with asyncio.TaskGroup() as tasks:
            for ws, frames in batches.items():
                tasks.create_task(bounded(ws, frames))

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
            if (
                not agent.get("zellij_session")
                and isinstance(session, str)
                and SESSION_RE.fullmatch(session)
            ):
                agent["session"] = session
            resume = payload.get("resume_id")
            if isinstance(resume, str) and re.fullmatch(r"[\w.-]{1,256}", resume):
                agent["resume_id"] = resume
            agent.update(state=state, error=None)
            if state == "idle":
                text = payload.get("text")
                if isinstance(text, str) and text.strip() and len(text) <= 65536:
                    appearance = payload.get("appearance")
                    if appearance_error(appearance) is None:
                        agent.update(appearance)
                    turn = agent.get("turn", 0)
                    message_id = append(room, agent, agent["name"], text, turn=turn)
                    room_queue.remember(room, turn, room["messages"][-1])
                    raw = payload.get("usage")
                    # A resumed CLI total may include more than this invocation.
                    cost = None
                    if isinstance(raw, dict) and not before.get("resume_id"):
                        cost = raw.get("estimated_cost_usd")
                    usage = P.room_usage(agent["provider"], raw, cost_usd=cost)
                    if usage:
                        agent["usage"] = dict(
                            usage, message_id=message_id, at=room["messages"][-1]["at"]
                        )
                    else:
                        agent.pop("usage", None)
                    if payload.get("needs_input") is True:
                        agent.update(
                            state="question",
                            question=text,
                            question_id=message_id,
                        )
                else:
                    agent.update(state="error", error="Invalid agent response")
            elif state == "error":
                reason = payload.get("error")
                agent["error"] = (
                    reason[:512] if isinstance(reason, str) and reason else "Run failed"
                )
            elif state == "stopped":
                # A stopped agent can only be made available by Start.
                agent["paused"] = False
            if state not in ACTIVE:
                agent["session"] = None
                self.runs.pop(aid)
            if agent["state"] == "error":
                room_queue.hold(agent, room_queue.FAILED)
            elif agent["state"] == "stopped":
                room_queue.hold(agent, room_queue.STOPPED)
            dispatch = None
            if state == "idle":
                if agent["state"] == "idle" and room_queue.recovers(agent):
                    room_queue.release(agent)
                try:
                    dispatch = self._next(room, agent)
                except Invalid as exc:
                    room_queue.hold(agent, str(exc), wait=True)
            if dispatch:
                # One write commits the reply and takes the entry. A restart
                # from here leaves an unconfirmed turn, never a second run.
                agent.update(state="unconfirmed", error=UNCONFIRMED)
                await self._save(room)
                await self._deliver(room, [dispatch])
            if agent != before or dispatch:
                await self._save(room)
                await self._publish()

    async def disconnect(self, ws: WebSocket) -> None:
        async with self.lock:
            changed = False
            for room in self.rooms:
                dirty = False
                for agent in room["agents"]:
                    if self.tabs.disconnect(agent, ws):
                        dirty = changed = True
                    run = self.runs.get(agent["id"])
                    if run and run.ws is ws:
                        self.runs.pop(agent["id"])
                        # Losing the socket cannot resolve uncertain delivery.
                        if agent["state"] == "unconfirmed":
                            continue
                        agent.update(
                            state="offline", session=None, error="Machine disconnected"
                        )
                        room_queue.hold(agent, room_queue.OFFLINE)
                        dirty = changed = True
                if dirty:
                    await self._save(room)
            if changed:
                await self._publish()
