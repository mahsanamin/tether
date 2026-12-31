"""Room invitations, owner decisions and bounded conversation views."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from typing import Any
from uuid import UUID, uuid4

import aiosqlite

from server import protocol as P
from server.agent_options import APPEARANCE, ROOM_PROVIDERS
from server.room_records import Data, Invalid, check_appearance

OWNER_ACTIONS = (
    "room_member_invite",
    "room_member_revoke",
    "room_member_lead",
    "room_member_update",
    "room_agent_request_approve",
    "room_agent_request_reject",
)
# A catalog request can gain a shortcut ID in its reply. Keep its receipt
# distinct from a request that required that ID in the first place.
ATTACH_FIELDS = {
    "room_create_attach": {"title"},
    "room_session_invite_attach": {"room_id", "agent_id"},
    "room_catalog_invite": {"room_id"},
}
LISTED_CHANGES = ("room_post", "room_request_agent", "room_pause", "room_leave")
# Only the private join advertises these self-service operations.
MEMBER_CHANGES = (*LISTED_CHANGES, "room_intent", "room_appearance")
FEATURES = (
    *OWNER_ACTIONS,
    "room_create_member",
    "room_join",
    "room_read",
    "room_agents",
    *LISTED_CHANGES,
)
MEMBER_FIELDS = ("id", "name", "kind", "read_id", "lead")
INTENT_FIELDS = ("text", "at")
MESSAGE_FIELDS = ("id", "author", "author_id", "author_kind", "text", "at")
AGENT_FIELDS = ("id", "name", "provider", "state", "paused")
REQUIRED_AGENT = {"name", "provider", "machine", "project", "permission"}
OPTIONAL_AGENT = {
    "model",
    "role",
    "icon",
    "color",
    "claude_profile",
    "start_from",
    "terminal",
    "tab",
    "zellij_session",
}
RESERVED = ("you", "owner", "human", "user", "system")
MAX_MEMBERS = 32
MAX_REQUESTS = 16
MAX_DECISIONS = 50


def enabled(token: Any) -> bool:
    return isinstance(token, str) and token.strip() not in ("", "change-me")


def uuid_string(value: Any, *, legacy: bool = False) -> str:
    if isinstance(value, str) and len(value) == 36:
        try:
            if str(UUID(value)) == (value.lower() if legacy else value):
                return value
        except ValueError:
            pass
    return ""


def owner_action(kind: str, data: Data) -> str | None:
    if kind == "room_create" and "member" in data:
        return "room_create_member"
    if kind in ("room_note", "room_send_many") or kind in OWNER_ACTIONS:
        return kind
    return None


def initialize(room: Data) -> Data:
    room.setdefault("members", [])
    room.setdefault("agent_requests", [])
    room.setdefault("agent_decisions", [])
    for message in room["messages"]:
        if "author_id" not in message:
            # Older messages have a target agent_id even when the owner wrote them.
            owner = message["author"] == "You"
            message.update(
                author_kind="owner" if owner else "agent",
                author_id="owner" if owner else message["agent_id"],
            )
    return room


def stage(room: Data) -> Data:
    """Edit copies only. Messages, suggestions and decisions are immutable."""
    return {
        **room,
        "agents": [a.copy() for a in room["agents"]],
        "messages": room["messages"].copy(),
        "members": [m.copy() for m in room["members"]],
        "agent_requests": room["agent_requests"].copy(),
    }


def select(record: Data, fields: tuple[str, ...]) -> Data:
    return {key: record[key] for key in fields}


def member_in(room: Data, member_id: Any) -> Data | None:
    return next((m for m in room["members"] if m["id"] == member_id), None)


def check_name(room: Data, name: str, terminal_id: str | None = None) -> None:
    if any(
        item["id"] != terminal_id and item["name"].lower() == name.lower()
        for group in ("agents", "members")
        for item in room[group]
    ):
        raise Invalid("That name is already in use.", "name_conflict")


def _name(room: Data, name: Any, terminal_id: str | None = None) -> str:
    if (
        not isinstance(name, str)
        or not re.fullmatch("[a-zA-Z0-9_-]{1,32}", name)
        or name.lower() in RESERVED
    ):
        raise Invalid("Choose a different display name.", "invalid_member")
    check_name(room, name, terminal_id)
    return name


def plain_text(value: Any) -> str:
    if (
        not isinstance(value, str)
        or len(value) > 32768
        or not value.strip()
        or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]", value)
    ):
        raise Invalid("Use 1 to 32768 characters of plain text.", "invalid_request")
    return value


def intent_text(value: Any) -> str:
    if value == "":
        return ""
    # Check the original line. Stripping first would hide tabs and line breaks.
    if isinstance(value, str) and not re.search(
        r"[\x00-\x1f\x7f-\x9f\ud800-\udfff\u2028\u2029"
        r"\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]",
        value,
    ):
        text = value.strip()
        if 1 <= len(text) <= 300:
            return text
    raise Invalid("Use one line of 1 to 300 characters or clear it.", "invalid_request")


class _KeyParameter(str):
    """aiosqlite includes repr(bound parameters) in debug logs."""

    def __repr__(self) -> str:
        return "<private member key>"


def _key_body(secret: Any) -> str:
    if not isinstance(secret, str) or not re.fullmatch("[0-9a-f]{64}", secret):
        raise Invalid("Use a new random invitation secret.", "invalid_member")
    return _KeyParameter(json.dumps(hashlib.sha256(secret.encode()).hexdigest()))


async def key_matches(conn: aiosqlite.Connection, mid: str, secret: Any) -> bool:
    candidate = _key_body(secret)
    rows = await conn.execute_fetchall(
        "SELECT body FROM room_records WHERE kind='member_key' AND id=?", (mid,)
    )
    saved = rows[0][0] if rows else " " * len(candidate)
    return hmac.compare_digest(saved, candidate)


async def new_key(
    conn: aiosqlite.Connection, action: str | None, data: Data, owner_token: str
) -> str | None:
    if action not in ("room_create_member", "room_member_invite"):
        return None
    invitation = data["member"] if action == "room_create_member" else data
    secret = invitation.get("secret") if isinstance(invitation, dict) else None
    key = _key_body(secret)
    # A removed key must never authorize a different invitation, even after deletion.
    used = await conn.execute_fetchall(
        "SELECT 1 FROM room_records WHERE kind='member_key' AND body=?",
        (key,),
    )
    if used or hmac.compare_digest(secret.encode(), owner_token.encode()):
        raise Invalid("Use a new random invitation secret.", "invalid_member")
    return key


def _valid_fields(agent: Any) -> bool:
    return (
        isinstance(agent, dict)
        and REQUIRED_AGENT <= agent.keys()
        and not agent.keys() - REQUIRED_AGENT - OPTIONAL_AGENT
    )


async def owner_retry(
    conn: aiosqlite.Connection,
    rooms: list[Data],
    action: str | None,
    data: Data,
    reply: Data,
) -> Data:
    """Never confirm a stale invitation or a different operation with an old UUID."""
    original = reply.pop("_action", None)
    if not action and not original:
        return reply
    stale = Invalid(
        "Review current room state and use a new request ID.", "stale_request"
    )
    if original != action:
        raise stale
    if reply["type"] == "room_error":
        return reply
    ack = reply["payload"]
    if action not in ("room_create_member", "room_create_attach") and ack[
        "room_id"
    ] != data.get("room_id"):
        raise stale
    room = next((r for r in rooms if r["id"] == ack["room_id"]), None)
    if not room or room["status"] != "open":
        raise stale
    member = member_in(room, ack.get("member_id"))
    if action in ATTACH_FIELDS:
        if (
            not member
            or "attachment" not in member
            or data.keys() - {"replace"}
            != ATTACH_FIELDS[action] | {"request_id", "attach"}
            or data["attach"] != select(member["attachment"], ("machine", "key"))
            or (
                "title" in data
                and (
                    not isinstance(data["title"], str)
                    or data["title"].strip() != room["title"]
                )
            )
            or (
                "agent_id" in data
                and data["agent_id"] != member.get("terminal_agent_id")
            )
        ):
            raise stale
        return reply
    if action == "room_session_invite":
        if (
            not member
            or any(
                member.get(k) != data.get(k, "latest" if k == "start_from" else None)
                for k in ("name", "kind", "tab_id", "start_from")
            )
            or member.get("terminal_agent_id") != data.get("agent_id")
        ):
            raise stale
        return reply
    if action == "room_session_confirm":
        if (
            not member
            or not (member.get("terminal_agent_id") or member.get("attachment"))
            or data.get("code") != ack.get("code")
        ):
            raise stale
    elif action in ("room_create_member", "room_member_invite"):
        invite = data["member"] if action == "room_create_member" else data
        if (
            not member
            or not isinstance(invite, dict)
            or member["name"] != invite.get("name")
            or member["kind"] != invite.get("kind")
            or member["start_from"] != invite.get("start_from", "latest")
            or not await key_matches(conn, member["id"], invite.get("secret"))
        ):
            raise stale
    elif action == "room_member_lead":
        if not member or member["lead"] is not data.get("lead"):
            raise stale
    elif action == "room_member_update":
        if (
            not member
            or member["state"] != "joined"
            or "terminal_agent_id" in member
            or data != ack
            or any(member.get(k) != ack[k] for k in APPEARANCE if k in ack)
        ):
            raise stale
    elif action == "room_send_many":
        ids = ack["recipient_ids"]
        targets = {item["id"]: item for item in room["agents"] + room["members"]}
        if (
            data.get("recipient_ids") != ids
            or not all(i in targets for i in ids)
            or not isinstance(data.get("text"), str)
        ):
            raise stale
        text = " ".join("@" + targets[i]["name"] for i in ids) + " " + data["text"]
        if not any(
            m["id"] == ack["message_id"]
            and m["text"] == text
            and m.get("recipient_ids") == ids
            for m in room["messages"]
        ):
            raise stale
    elif action in ("room_note", "room_member_message"):
        text = data.get("text")
        if action == "room_member_message":
            if not member or member["state"] != "joined":
                raise stale
            text = f"@{member['name']} {text}"
        if not any(
            m["id"] == ack["message_id"] and m["text"] == text for m in room["messages"]
        ):
            raise stale
    elif action == "room_agent_request_approve":
        agent = next((a for a in room["agents"] if a["id"] == ack["agent_id"]), None)
        choice = data.get("agent")
        if (
            not agent
            or not _valid_fields(choice)
            or any(
                choice.get(key, "recent" if key == "start_from" else "")
                != (agent.get(key) or "")
                for key in REQUIRED_AGENT | OPTIONAL_AGENT
                if not (
                    key in ("terminal", "tab")
                    and agent.get("zellij_session")
                    and key not in choice
                )
            )
        ):
            raise stale
    if action not in ("room_create_member", "room_member_invite"):
        if any(data.get(k) != ack.get(k) for k in ("member_id", "agent_request_id")):
            raise stale
    return reply


def invite(room: Data, data: Any, *, terminal_id: str | None = None) -> str:
    if (
        not isinstance(data, dict)
        or data.keys() - {"name", "kind", "secret", "start_from"}
        or data.get("kind") not in ROOM_PROVIDERS
    ):
        raise Invalid("Check the invitation fields.", "invalid_member")
    if len(room["members"]) >= MAX_MEMBERS:
        raise Invalid("Remove an invitation or member first.", "limit")
    name = _name(room, data.get("name"), terminal_id)
    start = data.get("start_from", "latest")
    ids = [m["id"] for m in room["messages"]]
    if start == "latest":
        offset = len(ids)
    elif start == "recent":
        offset = max(0, len(ids) - 12)
    elif start in ids:
        offset = ids.index(start)
    else:
        raise Invalid("Choose a retained message in this room.", "invalid_start_from")

    # Freeze the last excluded message at invitation time, even for a late join.
    mid = str(uuid4())
    room["members"].append(
        dict(
            id=mid,
            name=name,
            kind=data["kind"],
            start_from=start,
            history_after=ids[offset - 1] if offset else None,
            state="invited",
            read_id=None,
            lead=False,
        )
    )
    return mid


def _resolve(room: Data, request: Data, decision: str, **outcome: Any) -> None:
    """Move one pending request to the bounded history that only owners see."""
    member = member_in(room, request["member_id"])
    record = dict(
        id=request["id"],
        decision=decision,
        at=P.now_iso(),
        member_id=member["id"],
        member_name=member["name"],
        suggested_name=request["name"],
        suggested_provider=request["provider"],
        **outcome,
    )
    # Replace both lists. The staged room still shares the saved history.
    room["agent_requests"] = [
        r for r in room["agent_requests"] if r["id"] != request["id"]
    ]
    room["agent_decisions"] = [*room["agent_decisions"], record][-MAX_DECISIONS:]


def approve(room: Data, request_id: str, agent_id: str) -> None:
    """Record an approval only once its agent is in the same staged room."""
    request = next(r for r in room["agent_requests"] if r["id"] == request_id)
    agent = next(a for a in room["agents"] if a["id"] == agent_id)
    _resolve(room, request, "approved", agent=select(agent, ("id", "name", "provider")))


def remove(room: Data, member: Data, withdrawn_by: str) -> None:
    for request in room["agent_requests"]:
        if request["member_id"] == member["id"]:
            _resolve(room, request, "withdrawn", withdrawn_by=withdrawn_by)
    room["members"].remove(member)


def manage(room: Data, action: str, data: Data, ack: Data) -> Data | None:
    """Return only the fresh agent settings supplied by an approving owner."""
    fields = data.keys() - {"request_id", "room_id"}
    if action == "room_member_invite":
        ack["member_id"] = invite(room, {k: data[k] for k in fields})
        return None
    if action in ("room_member_revoke", "room_member_lead", "room_member_update"):
        member = member_in(room, data.get("member_id"))
        if not member:
            raise Invalid("Check the current member list.", "stale_request")
        ack["member_id"] = member["id"]
        if action == "room_member_update":
            if member["state"] != "joined" or "terminal_agent_id" in member:
                raise Invalid("Choose a joined session without a tab.", "stale_request")
            changes = {k: data[k] for k in fields - {"member_id"}}
            check_appearance(changes)
            member.update(changes)
            ack.update(changes)
            return None
        if action == "room_member_revoke" and fields == {"member_id"}:
            remove(room, member, "revocation")
            return None
        if (
            action != "room_member_lead"
            or fields != {"member_id", "lead"}
            or type(data["lead"]) is not bool
            or member["state"] != "joined"
            or member["lead"] == data["lead"]
            or (data["lead"] and any(m["lead"] for m in room["members"]))
        ):
            raise Invalid("Review the current room lead.", "stale_request")
        member["lead"] = data["lead"]
        return None

    key = data.get("agent_request_id")
    request = next((r for r in room["agent_requests"] if r["id"] == key), None)
    if not request or not member_in(room, request["member_id"]):
        raise Invalid("This request is no longer pending.", "stale_request")
    ack["agent_request_id"] = request["id"]
    if action == "room_agent_request_reject" and fields == {"agent_request_id"}:
        _resolve(room, request, "rejected")
        return None
    agent = data.get("agent")
    if (
        action != "room_agent_request_approve"
        or fields != {"agent_request_id", "agent"}
        or not _valid_fields(agent)
    ):
        raise Invalid("Choose the agent and its permission.", "invalid_request")
    return agent


def request_agent(room: Data, member: Data, data: Data) -> str:
    reason = data.get("reason")
    if (
        data.keys() != {"name", "reason", "provider"}
        or data["provider"] not in ROOM_PROVIDERS
        or not isinstance(reason, str)
        or len(reason) > 512
        or not reason.strip()
        or not reason.isprintable()
    ):
        raise Invalid("Check the name, provider and short reason.", "invalid_request")
    name = _name(room, data["name"])
    pending = room["agent_requests"]
    if any(r["name"].lower() == name.lower() for r in pending):
        raise Invalid("That name is already requested.", "name_conflict")
    if len(pending) >= MAX_REQUESTS:
        raise Invalid("The room has too many pending requests.", "limit")
    key = str(uuid4())
    pending.append(dict(id=key, member_id=member["id"], at=P.now_iso(), **data))
    return key


def _visible(room: Data, member: Data) -> list[Data]:
    messages = room["messages"]
    boundary = member["history_after"]
    for i, message in enumerate(messages):
        if message["id"] == boundary:
            return messages[i + 1 :]
    # Once the boundary ages out, the entire retained window is newer.
    return messages


def intents(room: Data) -> list[Data]:
    return [
        dict(member_id=m["id"], **select(intent, INTENT_FIELDS))
        for m in room["members"]
        if m["state"] == "joined" and (intent := m.get("intent"))
    ]


def progress(room: Data) -> list[Data]:
    """Count what each joined member has yet to fetch, except its own posts."""
    result = []
    for member in room["members"]:
        if member["state"] != "joined":
            continue
        unread = []
        for message in _visible(room, member):
            if message["id"] == member["read_id"]:
                unread = []
            elif message["author_id"] != member["id"]:
                unread.append(message["id"])
        result.append(
            dict(
                member_id=member["id"],
                unread=len(unread),
                oldest_unread_id=unread[0] if unread else None,
            )
        )
    return result


def read_page(room: Data, member: Data, data: Data) -> Data:
    if "wait_mode" in data and data["wait_mode"] not in ("all", "mentions"):
        raise Invalid("Choose all or mentions for wait_mode.", "invalid_request")
    limit = data.get("limit", 12)
    if (
        data.keys() - {"after", "limit", "wait_mode"}
        or type(limit) is not int
        or not 1 <= limit <= 20
    ):
        raise Invalid("Use a page size from 1 to 20.", "invalid_request")
    messages = _visible(room, member)
    visible = [m["id"] for m in messages]
    start = 0
    old = member["read_id"]
    after = data.get("after", old if old in visible else None)
    if after is not None:
        if after not in visible:
            raise Invalid(
                "Choose a visible message or reset the cursor.", "invalid_cursor"
            )
        start = visible.index(after) + 1
    page = []
    size = 0
    for message in messages[start : start + limit]:
        item = select(message, MESSAGE_FIELDS)
        if message.get("attachments") and not item["text"]:
            item["text"] = "[Attachment]"
        size += len(json.dumps(item))
        if page and size > 512 * 1024:
            break
        page.append(item)
    cursor = page[-1]["id"] if page else after
    if page and (old not in visible or visible.index(cursor) > visible.index(old)):
        member["read_id"] = cursor
    return dict(messages=page, cursor=cursor, has_more=start + len(page) < len(visible))
