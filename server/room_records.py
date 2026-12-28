"""User-owned room details, shared shortcuts and history. No connector I/O."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from server.agent_options import APPEARANCE, appearance_error
from server.terminals import MACHINE_RE, SESSION_RE, TermRelay

type Data = dict[str, Any]

TEXT_FIELDS = ("brief", "intent", "context", "now", "next")
DETAILS = {
    "title",
    *TEXT_FIELDS,
    "source_url",
    "machine",
    "project",
    "links",
    "outcomes",
}
TRANSITIONS = {
    "room_close": (("open",), "closed"),
    "room_reopen": (("closed",), "open"),
    "room_archive": (("open", "closed"), "archived"),
    "room_restore": (("archived",), "closed"),
}
TERMINAL_ACTIONS = (
    "room_terminal_link",
    "room_terminal_replace",
    "room_terminal_unlink",
)
RECORD_ACTIONS = ("room_update", *TRANSITIONS, *TERMINAL_ACTIONS, "room_mark_read")


class Invalid(ValueError):
    def __init__(self, message: str, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


def check_appearance(changes: Data) -> None:
    if code := appearance_error(changes):
        if code == "invalid_request":
            raise Invalid("Choose an icon, a color or both.", code)
        field = code.removeprefix("invalid_")
        raise Invalid(f"Choose an agent {field} from the list.", code)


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


def with_defaults(room: Data) -> Data:
    """Give old rooms the same defaults as new rooms without a migration."""
    for agent in room["agents"]:
        agent.setdefault("paused", False)
    for record in (*room["agents"], *room.get("members", [])):
        for key, choices in APPEARANCE.items():
            if record.get(key, "") not in choices:
                record.pop(key)
    return {
        **dict.fromkeys(TEXT_FIELDS, ""),
        "purpose": "general",
        "source_url": "",
        "machine": "",
        "project": "",
        "links": [],
        "outcomes": [],
        "terminals": [],
        "live_source": None,
        "status": "open",
        "revision": 0,
        "read_id": None,
        **room,
    }


def _link(value: Any) -> str:
    error = Invalid("Use an HTTP or HTTPS link without login details.", "invalid_link")
    # Check before parsing. urlsplit silently drops some whitespace and controls.
    if (
        not isinstance(value, str)
        or len(value) > 2048
        or not value.isprintable()
        or any(c.isspace() or c in '\\<>"' for c in value)
    ):
        raise error
    try:
        url = urlsplit(value)
        host = url.hostname
        port = url.port
    except ValueError as exc:
        raise error from exc
    if (
        url.scheme not in ("http", "https")
        or not host
        or url.username is not None
        or port == 0
        or url.netloc.endswith(":")
        or "%" in url.netloc
    ):
        raise error
    # A bracketed address can only be followed by a port.
    if "[" in url.netloc:
        if not re.fullmatch(r"\[[0-9a-fA-F:.]+\](?::[0-9]+)?", url.netloc):
            raise error
    elif not re.fullmatch(r"[\w-]+(?:\.[\w-]+)*\.?", host):
        raise error
    return value


def _details(room: Data, data: Data, term: TermRelay) -> None:
    if "title" in data:
        room["title"] = field(data, "title", 160).strip()
    for key in TEXT_FIELDS:
        if key in data:
            room[key] = field(data, key, 4096, "")
    if "source_url" in data:
        value = data["source_url"]
        room["source_url"] = "" if value == "" else _link(value)
    for key in ("links", "outcomes"):
        if key not in data:
            continue
        items = data[key]
        if not isinstance(items, list) or len(items) > 16:
            raise Invalid(f"Use a list of up to 16 {key}.", "invalid_room")
        if key == "links":
            room[key] = [_link(item) for item in items]
        else:
            room[key] = [field({"outcome": item}, "outcome", 1024) for item in items]

    if "machine" in data or "project" in data:
        name = field(data, "machine", 64, "") if "machine" in data else room["machine"]
        project = (
            field(data, "project", 64, "") if "project" in data else room["project"]
        )
        machine = term.machines.get(name)
        if (
            (name and (not MACHINE_RE.fullmatch(name) or not machine))
            or (project and (not machine or project not in machine.projects))
            or (name != room["machine"] and project and "project" not in data)
        ):
            raise Invalid("Choose an available machine and project.", "invalid_project")
        room.update(machine=name, project=project)


def live_session(term: TermRelay, name: str, session: str) -> str:
    machine = term.machines.get(name)
    matches = [s for s in getattr(machine, "sessions", ()) if s["name"] == session]
    if (
        not MACHINE_RE.fullmatch(name)
        or not SESSION_RE.fullmatch(session)
        or getattr(machine, "error", None)
        or len(matches) != 1
        or matches[0]["exited"]
        or term.changing(machine, session)
        or term.is_progress(name, session)
    ):
        raise Invalid("Terminal unavailable on this machine", "terminal_unavailable")
    return session


def _terminal(room: Data, action: str, pair: Data, term: TermRelay) -> None:
    name = field(pair, "machine", 64)
    session = field(pair, "session", 128)
    links = room["terminals"]
    prior = next((link for link in links if link["machine"] == name), None)
    if (
        (action == "room_terminal_link" and prior is not None)
        or (action == "room_terminal_replace" and prior is None)
        or (action == "room_terminal_unlink" and prior != pair)
    ):
        raise Invalid(
            "Check the current terminal for this machine.", "terminal_conflict"
        )
    # Replace the list on the staged snapshot. Never edit a saved pair in place.
    updated = [link for link in links if link["machine"] != name]
    if action != "room_terminal_unlink":
        live_session(term, name, session)
        updated.append(dict(machine=name, session=session))
    room["terminals"] = updated


def new_room(data: Data, term: TermRelay) -> Data:
    purpose = data.get("purpose", "general")
    if (
        purpose not in ("general", "task", "research", "live")
        or "title" not in data
        or data.keys() - DETAILS - {"request_id", "purpose", "agent", "shared_terminal"}
    ):
        raise Invalid("Check the room title and starting point.", "invalid_room")
    room = with_defaults(dict(id=str(uuid4()), purpose=purpose, agents=[], messages=[]))
    _details(room, data, term)
    agent = data.get("agent")
    if isinstance(agent, dict) and agent.get("kind") == "terminal":
        if "shared_terminal" in data:
            raise Invalid("Choose the agent's tab only.", "invalid_room")
        if purpose == "live":
            room["live_source"] = dict(
                machine=field(agent, "machine", 64),
                session=field(agent, "terminal", 128),
            )
    elif "shared_terminal" in data or purpose == "live":
        pair = data.get("shared_terminal")
        if not isinstance(pair, dict) or pair.keys() != {"machine", "session"}:
            raise Invalid("Choose a live terminal.", "terminal_unavailable")
        _terminal(room, "room_terminal_link", pair, term)
        if purpose == "live":
            room["live_source"] = pair.copy()
    return room


def _mark_read(room: Data, data: Data) -> None:
    ids = [m["id"] for m in room["messages"]]
    target = data.get("message_id")
    if data.keys() != {"message_id"} or target not in ids:
        raise Invalid("Choose a message still in this room.", "invalid_message")
    # If the old cursor aged out, every retained message is newer.
    prior = room["read_id"]
    if prior not in ids or ids.index(target) > ids.index(prior):
        room["read_id"] = target


def edit_record(room: Data, action: str, data: Data, term: TermRelay) -> None:
    """Apply one change to a staged snapshot after checking room activity."""
    changes = data.copy()
    del changes["request_id"], changes["room_id"]
    if action == "room_mark_read":
        _mark_read(room, changes)
        return
    if action != "room_rename" or "expected_revision" in changes:
        expected = changes.pop("expected_revision", None)
        if type(expected) is not int or expected != room["revision"]:
            raise Invalid(
                "The room changed. Refresh and review your changes before saving.",
                "stale_revision",
            )
    if action in TRANSITIONS:
        allowed, status = TRANSITIONS[action]
        if changes or room["status"] not in allowed:
            raise Invalid("Check the current room status.", "invalid_transition")
        room["status"] = status
    elif action in TERMINAL_ACTIONS:
        if changes.keys() != {"machine", "session"}:
            raise Invalid("Choose a machine and terminal.", "terminal_unavailable")
        _terminal(room, action, changes, term)
    else:
        allowed_fields = {"title"} if action == "room_rename" else DETAILS
        if not changes or changes.keys() - allowed_fields:
            raise Invalid("Choose room details to edit.", "invalid_room")
        _details(room, changes, term)
    room["revision"] += 1
