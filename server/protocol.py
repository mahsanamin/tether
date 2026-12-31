"""WebSocket frame envelope and message-type constants (see specs.md section 5).

tether does no processing of message text. These are just the typed frames it
moves between UI clients and routine clients.
"""

from __future__ import annotations

import base64
import re
import uuid
from datetime import UTC, datetime
from typing import Any

# UI client -> server
HELLO = "hello"
USER_MESSAGE = "user_message"
SUBSCRIBE = "subscribe"
CANCEL = "cancel"
REDISPATCH = "redispatch"
HELP_REQUEST = "help_request"
PING = "ping"

# server -> UI client
WELCOME = "welcome"
PONG = "pong"
MESSAGE_APPENDED = "message_appended"
TASK_STATUS = "task_status"
SESSIONS = "sessions"
WIDGETS = "widgets"
HELP_RESULT = "help_result"
ROUTINES = "routines"  # how many routines are listening right now
ERROR = "error"

# routine client -> server
REGISTER = "register"
CLAIM = "claim"
REPLY = "reply"
STATUS = "status"
HEARTBEAT = "heartbeat"

# server -> routine client
REGISTERED = "registered"
TASK_AVAILABLE = "task_available"
CLAIM_RESULT = "claim_result"
REVOKE = "revoke"

# Persistent SSH pairing. Only the local manager uses the control connection.
PAIR_MANAGER = "pair_manager"
PAIR_REGISTERED = "pair_registered"
PAIR_STATE = "pair_state"
PAIR_PREPARE = "pair_prepare"
PAIR_READY = "pair_ready"
PAIR_CONNECT = "pair_connect"
PAIR_FORGET = "pair_forget"
PAIR_ACK = "pair_ack"
PAIR_ERROR = "pair_error"


# terminals (see server/terminals.py). tether only relays these; a connector on
# each machine does the attaching.
# connector -> server
TERM_REGISTER = "term_register"
TERM_SESSIONS = "term_sessions"
# A connector reports its private display request IDs with its session list.
# These are independent of both chat run IDs and public tab IDs.
ROOM_TAB_CREATE = "room_tab_create"
ROOM_TAB_RELEASE = "room_tab_release"
ROOM_TAB_FAILED = "room_tab_failed"
TERM_SESSION_RESULT = "term_session_result"
TERM_TAB_READY = "term_tab_ready"
TERM_TAB_CREATED = "term_tab_created"  # also server -> UI
TERM_TAB_CREATE_FAILED = "term_tab_create_failed"  # also server -> UI
TERM_OUTPUT = "term_output"  # also server -> UI
TERM_CLOSED = "term_closed"  # also server -> UI
TERM_CREATED = "term_created"  # also server -> UI
TERM_CREATE_FAILED = "term_create_failed"  # also server -> UI
TERM_MANAGED = "term_managed"  # also server -> UI
TERM_MANAGE_FAILED = "term_manage_failed"  # also server -> UI
# server -> connector
TERM_REGISTERED = "term_registered"
TERM_SESSION_INVITE = "term_session_invite"
TERM_ATTACH = "term_attach"
TERM_ATTACH_TAB = "term_attach_tab"
TERM_DETACH = "term_detach"
# UI -> server (input, resize and typing are also passed on to the connector)
TERM_LIST = "term_list"
TERM_CREATE = "term_create"  # also server -> connector
TERM_CREATE_TAB = "term_create_tab"  # also server -> connector
TERM_MANAGE = "term_manage"  # also server -> connector
TERM_OPEN = "term_open"
TERM_OPEN_TAB = "term_open_tab"
TERM_CLOSE = "term_close"
TERM_INPUT = "term_input"
TERM_RESIZE = "term_resize"
TERM_TYPING = "term_typing"
# server -> UI
TERM_MACHINES = "term_machines"
TERM_OPENED = "term_opened"
TERM_ERROR = "term_error"

# The connector reserves these names for read-only agent displays.
PROGRESS_RE = re.compile(r"room-[a-f0-9]{16}")

# One creation request: chosen by the browser on /ws/ui, and by the server for
# the connector.
REQUEST_RE = re.compile(r"[0-9a-f]{32}")
# Why a creation is not confirmed. A session may exist after "unconfirmed".
CREATE_ERRORS = ("refused", "busy", "limit", "failed", "unconfirmed")

CREATED_RE = re.compile(r"term-[0-9a-f]{8}")
MAX_MANAGE_REQUESTS = 4096  # per registration, no eviction or replay
MAX_ROOM_TABS = 50
MAX_SESSION_TABS = 200
MAX_TAB_REQUESTS = 4096  # per registration, no eviction or replay
MAX_CONVERSATIONS = 100
MAX_SESSION_SLOT = 9999
TAB_CREATE_ERRORS = ("refused", "stale", "unavailable", "busy", "limit", "unconfirmed")
MANAGE_ERRORS = (
    "invalid",
    "refused",
    "stale",
    "conflict",
    "busy",
    "failed",
    "unconfirmed",
)
MANAGE_FIELDS = {"request", "machine", "generation", "action", "session", "manage_id"}


def opaque_id(value: object) -> bool:
    return isinstance(value, str) and REQUEST_RE.fullmatch(value) is not None


def tab_session(name: object) -> bool:
    return bool(
        isinstance(name, str)
        and re.fullmatch(r"[A-Za-z0-9._][A-Za-z0-9._-]{0,127}", name)
        and name not in (".", "..", "help", "options", "web_server_bus")
        and not PROGRESS_RE.fullmatch(name)
    )


def agent_tab_name(name: str, titles: list[str]) -> str:
    """Choose a new title. A title is never proof of display ownership."""
    base = "agent" + name if name.startswith("-") else name
    taken = {title.casefold() for title in titles}
    title = base
    slot = 1
    while title.casefold() in taken:
        slot += 1
        title = f"{base}-{slot}"
    return title


def valid_create_tab(p: dict) -> bool:
    """Only a live stream can request a shell tab. No name, path or command."""
    return (
        p.keys() == {"request", "machine", "session", "stream"}
        and opaque_id(p["request"])
        and opaque_id(p["stream"])
        and isinstance(p["machine"], str)
        and re.fullmatch(r"[A-Za-z0-9._-]{1,64}", p["machine"]) is not None
        and tab_session(p["session"])
    )


def valid_tab_name(name: object) -> bool:
    return (
        isinstance(name, str)
        and 0 < len(name) <= 80
        and name == name.strip()
        and name.isprintable()
    )


def valid_tab(value: object) -> bool:
    """An exact display name and the connector's identity for this live tab."""
    return (
        isinstance(value, dict)
        and value.keys() == {"name", "id"}
        and opaque_id(value["id"])
        and valid_tab_name(value["name"])
    )


def session_alias(provider: str, tab: dict | None, slot: int = 1) -> str:
    """Derive the same bounded alias at both ends without relaying prompt text."""
    label = tab["name"] if tab else ""
    base = re.sub(r"[^a-zA-Z0-9_-]+", "-", label).strip("-") or provider
    suffix = "" if slot == 1 else f"-{slot}"
    return base[: 32 - len(suffix)] + suffix


def conversations(rows: object, sessions: list[dict]) -> list[dict]:
    """Only complete, unambiguous provider identities with public display fields."""
    if not isinstance(rows, list) or len(rows) > MAX_CONVERSATIONS:
        return []
    fields = {"key", "id", "name", "provider", "folder", "status", "updated"}
    targets = {
        (s["name"], tab["id"]): (tab, s["tab_providers"].get(tab["id"]))
        for s in sessions
        if s.get("tab_providers") and not s.get("exited")
        for tab in s.get("room_tabs", ())
    }
    keys, ids, tabs, panes = set(), set(), set(), set()
    for row in rows:
        if (
            not isinstance(row, dict)
            or not fields <= row.keys()
            or not opaque_id(row["key"])
            or not opaque_id(row["id"])
            or row["key"] in keys
            or row["id"] in ids
            or row["provider"] not in ("claude", "codex")
            or row["status"] not in ("idle", "busy", "unknown")
            or type(row["updated"]) is not int
            or not 0 <= row["updated"] < 10**11
            or not all(
                isinstance(row[k], str) and len(row[k]) <= 160 and row[k].isprintable()
                for k in ("name", "folder")
            )
            or not row["name"].strip()
            or "/" in row["folder"]
        ):
            return []
        keys.add(row["key"])
        ids.add(row["id"])
        if row["provider"] == "codex" and row.keys() == fields:
            continue  # A loaded thread does not establish a Zellij address.
        if (
            row.keys() != fields | {"terminal", "tab", "pane"}
            or not valid_tab(row["tab"])
            or not isinstance(row["terminal"], str)
            or type(row["pane"]) is not int
            or not 0 <= row["pane"] < 2**32
        ):
            return []
        tab = (row["terminal"], row["tab"]["id"])
        pane = (row["terminal"], row["pane"])
        if (
            targets.get(tab) != (row["tab"], row["provider"])
            or tab in tabs
            or pane in panes
        ):
            return []
        tabs.add(tab)
        panes.add(pane)
    return rows


def listed_tabs(item: dict) -> list[dict]:
    """Never turn a truncated, duplicate or malformed label into an address."""
    names, tabs = item.get("tabs"), item.get("room_tabs")
    if (
        item.get("exited") is not False
        or not isinstance(names, list)
        or not isinstance(tabs, list)
        or not 0 < len(tabs) <= len(names) <= MAX_ROOM_TABS
        or not all(isinstance(n, str) for n in names)
        or not all(valid_tab(t) and names.count(t["name"]) == 1 for t in tabs)
        or any(len({t[key] for t in tabs}) != len(tabs) for key in ("id", "name"))
    ):
        return []
    return [t.copy() for t in tabs]


def session_tabs(item: dict) -> list[dict]:
    """An ordered standalone list. A name without an ID is display only."""
    names, tabs = item.get("tabs"), item.get("session_tabs")
    if (
        item.get("exited") is not False
        or not isinstance(names, list)
        or not isinstance(tabs, list)
        or not 0 < len(tabs) == len(names) <= MAX_SESSION_TABS
    ):
        return []
    seen = set()
    for name, tab in zip(names, tabs, strict=True):
        if (
            not valid_tab_name(name)
            or not isinstance(tab, dict)
            or tab.get("name") != name
        ):
            return []
        if tab.keys() == {"name"}:
            continue
        if not valid_tab(tab) or tab["id"] in seen:
            return []
        seen.add(tab["id"])
    return [t.copy() for t in tabs]


def tab_providers(item: dict, tabs: list[dict]) -> dict[str, str]:
    """Only known kinds for current room tab IDs, separate from tab addresses."""
    hints = item.get("tab_providers")
    if not isinstance(hints, dict):
        return {}
    standalone = session_tabs(item) if "session_tabs" in item else tabs
    return {
        tab["id"]: kind
        for tab in tabs
        if tab in standalone and (kind := hints.get(tab["id"])) in ("codex", "claude")
    }


def tab_reasons(item: dict, tabs: list[dict]) -> list[str | None]:
    """Optional display hints for disabled rows. Never part of a tab address."""
    hints = item.get("tab_reasons")
    if not isinstance(hints, list) or len(hints) != len(tabs):
        return []
    allowed = ("held", "exited", "floating", "split", "synchronized")
    return [
        hint if "id" not in tab and hint in allowed else None
        for hint, tab in zip(hints, tabs, strict=True)
    ]


def managed_name(name: object, *, destination: bool = False) -> bool:
    """Only a generated original name or an exact, safe rename."""
    if not isinstance(name, str):
        return False
    if not destination and CREATED_RE.fullmatch(name):
        return True
    return (
        re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,31}", name) is not None
        and not name.lower().startswith(("room-", "term-"))
        and name.lower() not in ("help", "options", "web_server_bus")
    )


def valid_management(p: dict) -> bool:
    """Both peers require the operator's confirmation of this exact target."""
    action = p.get("action")
    machine = p.get("machine")
    keys = MANAGE_FIELDS | {"confirm"}
    if action == "rename":
        keys.add("new_name")
        if not managed_name(p.get("new_name"), destination=True):
            return False
    return (
        action in ("rename", "end")
        and p.keys() == keys
        and isinstance(machine, str)
        and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}", machine) is not None
        and managed_name(p["session"])
        and all(opaque_id(p[k]) for k in ("request", "generation", "manage_id"))
        and p["confirm"] == {"session": p["session"], "manage_id": p["manage_id"]}
    )


def manage_result(p: dict) -> dict:
    return {k: v for k, v in p.items() if k != "confirm"}


def target_error(p: dict, sessions: list[dict]) -> str | None:
    """Reject case aliases even on filesystems that distinguish them."""
    matches = [s for s in sessions if s["name"].lower() == p["session"].lower()]
    if (
        len(matches) != 1
        or matches[0]["name"] != p["session"]
        or matches[0].get("exited") is not False
    ):
        return "stale"
    if "new_name" in p and any(
        s["name"].lower() == p["new_name"].lower() for s in sessions
    ):
        return "conflict"
    return None


def room_usage(
    provider: str, raw: object, *, cost_usd: object = None
) -> dict[str, Any]:
    """Copy only bounded measurements, both at CLI output and on relay input."""

    def counts(source: object, *fields: str) -> dict[str, int]:
        if not isinstance(source, dict):
            return {}
        return {
            key: value
            for key in fields
            if type(value := source.get(key)) is int and 0 <= value <= 1_000_000_000
        }

    if provider not in ("codex", "claude"):
        return {}
    result: dict[str, Any] = counts(raw, "input_tokens", "output_tokens")
    if provider == "codex":
        result.update(counts(raw, "cached_input_tokens", "reasoning_output_tokens"))
    else:
        result.update(
            counts(raw, "cache_creation_input_tokens", "cache_read_input_tokens")
        )
        if isinstance(raw, dict):
            cache = counts(
                raw.get("cache_creation"),
                "ephemeral_5m_input_tokens",
                "ephemeral_1h_input_tokens",
            )
            if cache:
                result["cache_creation"] = cache
        if type(cost_usd) in (int, float) and 0 <= cost_usd <= 1_000_000:
            result["estimated_cost_usd"] = cost_usd
    return result


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def frame(
    type_: str,
    payload: dict[str, Any] | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    """Build an envelope frame: {type, id, session_id, ts, payload}."""
    return {
        "type": type_,
        "id": str(uuid.uuid4()),
        "session_id": session_id,
        "ts": now_iso(),
        "payload": payload or {},
    }


TERM_QUOTA_GET = "term_quota_get"  # UI -> server: read every connector's limits
TERM_QUOTA_REQUEST = "term_quota_request"  # server -> connector
TERM_QUOTA = "term_quota"  # connector -> server, then server -> UI
TERM_PROMPTS = "term_prompts"  # connector snapshot
TERM_ANSWER = "term_answer"  # one UI answer to one connector

# A file only travels over an existing terminal stream. Both hops stay well
# below the 1 MiB connector WebSocket and SSH line limits, including base64.
TERM_PHOTO = "term_photo"  # UI -> relay -> connector, one chunk
TERM_PHOTO_NEXT = "term_photo_next"  # relay -> UI, next byte offset
TERM_PHOTO_READY = "term_photo_ready"  # connector -> relay -> requesting UI
TERM_PHOTO_FAILED = "term_photo_failed"
PHOTO_CHUNK = 192 * 1024
PHOTO_FIELDS = {"machine", "session", "stream", "request", "size", "offset", "data"}
FILE_FIELDS = PHOTO_FIELDS | {"filename", "mime"}  # browser to relay only


def photo_chunk(payload: dict, received: int, size: int) -> bytes:
    """Accept only the exact next full chunk or the final remainder."""
    data = payload.get("data")
    count = min(PHOTO_CHUNK, size - received)
    if (
        type(payload.get("size")) is not int
        or payload["size"] != size
        or type(payload.get("offset")) is not int
        or payload["offset"] != received
        or count <= 0
        or not isinstance(data, str)
        or len(data) != 4 * ((count + 2) // 3)
    ):
        raise ValueError("Invalid chunk")
    chunk = base64.b64decode(data, validate=True)
    if len(chunk) != count:
        raise ValueError("Invalid chunk")
    return chunk
