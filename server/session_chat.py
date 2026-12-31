"""Bind a pending room membership to a running session, never a terminal stream."""

from __future__ import annotations

import hashlib
import sys
from dataclasses import dataclass
from pathlib import Path
from time import monotonic, time
from typing import TYPE_CHECKING

from fastapi import WebSocket

from server import room_attach
from server import room_members as members
from server.agent_options import APPEARANCE
from server.room_records import Data, Invalid

if TYPE_CHECKING:
    from server.rooms import Rooms

ACTIONS = ("room_session_invite", "room_session_confirm", "room_member_message")
# room_session_invite accepts "replace" to renew one expired invitation.
REJOIN = "room_session_rejoin"
# A deployed checkout's CLI also works when the agent is in another project.
# Only publish a fixed executable, never a path from a room or a connector.
_BIN = Path(sys.prefix) / "bin" / "tether-room"
CLI = str(_BIN) if _BIN.is_absolute() and _BIN.is_file() else "tether-room"


# A renewed invitation can read exactly what the expired one could.
KEPT = ("start_from", "history_after")


def login_digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest() if value else ""


def login(ws: WebSocket) -> str:
    # Set only by the authenticated Serve hop or its browser ticket exchange.
    return login_digest(getattr(ws, "scope", {}).get("tether.login", ""))


def linked(room: Data, aid: str) -> Data | None:
    return next((m for m in room["members"] if m.get("terminal_agent_id") == aid), None)


def expired(member: Data) -> bool:
    """Only a running-session invitation expires. It can never be used again."""
    return (
        member["state"] == "invited"
        and "invited_by" in member
        and member["join_until"] <= time()
    )


def renewable(rooms: Rooms, member: Data, actor: str) -> bool:
    """Expired, and renewed by the login that invited or its configured pair."""
    if not expired(member):
        return False
    inviter = member["invited_by"]
    return actor == inviter or {actor, inviter} == rooms.shared_owner_logins


def replaceable(rooms: Rooms, room: Data, mid: object, actor: str) -> Data:
    """The exact expired invitation the owner asked to renew."""
    member = members.member_in(room, mid)
    if not member or not renewable(rooms, member, actor):
        raise Invalid("This invitation changed. Check the room.", "stale_request")
    return member


def _saved_target(room: Data, aid: str, tab: str) -> Data | None:
    for agent in room["agents"]:
        if (
            agent["id"] == aid
            and agent.get("kind") == "terminal"
            and agent["tab"]["id"] == tab
        ):
            return agent
    return None


def appearance_source(room: Data, member: Data) -> Data | None:
    """Resolve the saved shortcut even when the computer is offline."""
    if "terminal_agent_id" not in member:
        return member
    return _saved_target(room, member["terminal_agent_id"], member.get("tab_id", ""))


def target(rooms: Rooms, room: Data, aid: str, tab: str) -> Data:
    agent = _saved_target(room, aid, tab)
    if agent and rooms.hub.term.has_tab(
        agent["machine"], agent["terminal"], agent["tab"]
    ):
        return agent
    raise Invalid("Check the running session and its saved tab.", "tab_unavailable")


def reserve(rooms: Rooms, room: Data, data: Data, actor: str) -> str:
    fields = {"request_id", "room_id", "agent_id", "tab_id", "name", "kind"}
    if data.keys() - {"start_from", "replace"} != fields:
        raise Invalid("Check the session and chat name.", "invalid_member")
    agent = target(rooms, room, data["agent_id"], data["tab_id"])
    old = None
    if "replace" in data:
        old = replaceable(rooms, room, data["replace"], actor)
        # An invitation Tether delivered is never renewed as a pasted prompt.
        if (
            "attachment" in old
            or old.get("terminal_agent_id") != agent["id"]
            or any(
                data.get(k, "latest") != old.get(k)
                for k in ("name", "kind", "start_from")
            )
        ):
            raise Invalid("This invitation changed. Check the room.", "stale_request")
    if stale := linked(room, agent["id"]):
        if not renewable(rooms, stale, actor):
            raise Invalid("Check the existing chat invitation.", "stale_request")
        members.remove(room, stale, "revocation")
    invite = {k: data[k] for k in ("name", "kind", "start_from") if k in data}
    if old:
        # The boundary may name a message. Keep the original one, not a new one.
        invite.pop("start_from", None)
    # A terminal shortcut and its own participant can share one display name.
    # They never share an ID. No managed agent can use either name.
    mid = members.invite(room, invite, terminal_id=agent["id"])
    if old:
        room["members"][-1].update(members.select(old, KEPT))
    room["members"][-1].update(
        terminal_agent_id=agent["id"],
        tab_id=data["tab_id"],
        invited_by=actor,
        join_until=int(time()) + 900,
    )
    return mid


def message(room: Data, data: Data) -> str:
    if data.keys() != {"request_id", "room_id", "member_id", "text"}:
        raise Invalid("Choose one session and a message.", "invalid_request")
    member = members.member_in(room, data["member_id"])
    if not member or member["state"] != "joined":
        raise Invalid("Choose a joined session.", "stale_request")
    text = members.plain_text(data["text"])
    return members.plain_text(f"@{member['name']} {text}")


@dataclass(frozen=True)
class Proposal:
    code: str
    key: str
    until: float


def proposal(rooms: Rooms, mid: str) -> Proposal | None:
    entry = rooms.chat_proposals.get(mid)
    if entry and entry.until <= monotonic():
        del rooms.chat_proposals[mid]
        return None
    return entry


def public(rooms: Rooms, room: Data, member: Data) -> Data:
    info = members.select(member, (*members.MEMBER_FIELDS, "start_from", "state"))
    if source := appearance_source(room, member):
        info.update({key: source[key] for key in APPEARANCE if key in source})
    if "terminal_agent_id" in member:
        info["terminal_agent_id"] = member["terminal_agent_id"]
    if "attachment" in member:
        info["attachment"] = members.select(
            member["attachment"], ("id", "machine", "status")
        )
    if "invited_by" in member:
        if member["state"] == "invited":
            info["join_until"] = member["join_until"]
            if entry := proposal(rooms, member["id"]):
                info["join_code"] = entry.code
    return info


def check_pending(rooms: Rooms, room: Data, member: Data) -> None:
    if member["state"] != "invited" or member["join_until"] <= time():
        raise Invalid(
            "The invitation expired. Choose Join again in the room.", "stale_request"
        )
    row = room_attach.check(rooms, member) if "attachment" in member else None
    if "terminal_agent_id" in member:
        agent = target(rooms, room, member["terminal_agent_id"], member["tab_id"])
        if row and not room_attach.same_tab(
            agent, member["attachment"]["machine"], row
        ):
            raise Invalid("Check the running conversation.", "session_unavailable")


async def confirm(rooms: Rooms, ws: WebSocket, room: Data, data: Data) -> str:
    if data.keys() != {"request_id", "room_id", "member_id", "code"}:
        raise Invalid("Check the confirmation code.", "invalid_request")
    member = members.member_in(room, data["member_id"])
    if (
        member
        and "invited_by" in member
        and member["state"] == "invited"
        and member["invited_by"] == login(ws)
    ):
        entry = proposal(rooms, member["id"])
        if entry and data["code"] == entry.code:
            check_pending(rooms, room, member)
            # Another invitation may have consumed this key during comparison.
            if not await rooms.hub.db.conn.execute_fetchall(
                "SELECT 1 FROM room_records WHERE kind='member_key' "
                "AND (body=? OR id=?)",
                (entry.key, member["id"]),
            ):
                return entry.key
    raise Invalid("The request changed. Run join again.", "stale_request")


def check_claim(ws: WebSocket, member: Data, data: Data) -> None:
    # A bound key always belongs to one login, even when the opt-in is on.
    if "invited_by" in member and login(ws) != member.get(
        "joined_by", member["invited_by"]
    ):
        raise Invalid("Room access denied.", "unauthorized")
    _check_fields(member, data)


def _check_fields(member: Data, data: Data) -> None:
    denied = Invalid("Room access denied.", "unauthorized")
    if "invited_by" not in member:
        if "claim" in data:
            raise denied
        return
    if "claim" not in data:
        if "attachment" in member and member["state"] == "invited":
            raise denied
        return
    claim = data["claim"]
    fields = {"name", "kind", "tab_id"}
    if "attachment" in member:
        fields.add("conversation_id")
        if (
            not isinstance(claim, dict)
            or claim.get("conversation_id") != member["attachment"]["id"]
        ):
            raise denied
    if (
        not isinstance(claim, dict)
        or claim.keys() != fields
        or claim["name"] != member["name"]
        or claim["kind"] != member["kind"]
        or claim["tab_id"] not in (None, member.get("tab_id"))
    ):
        raise denied


async def enroll(
    rooms: Rooms, ws: WebSocket, room: Data, member: Data, data: Data
) -> str:
    """Stage a first key on a copy of the invited member.

    Room and member IDs are public. They never authorize a first key. A token
    deployment never asks the agent for the owner's credential.
    """
    denied = Invalid("Room access denied.", "unauthorized")
    if "invited_by" not in member or member["state"] != "invited":
        raise denied
    _check_fields(member, data)
    # The locally reported tab catches a paste in the wrong session. It is
    # public metadata, never a credential or a substitute for the login.
    direct = (
        rooms.serve_host
        and not members.enabled(rooms.hub.auth_token)
        and data["claim"]["tab_id"]
        and member["invited_by"]
    )
    actor = login(ws)
    if actor != member["invited_by"]:
        # Only this exact configured pair may share an unclaimed, live
        # attachment. Never turn a different login into a pairing proposal.
        if not (
            direct
            and {actor, member["invited_by"]} == rooms.shared_owner_logins
            and "attachment" in member
            and "terminal_agent_id" in member
            and not proposal(rooms, member["id"])
        ):
            raise denied
        member["joined_by"] = actor
    check_pending(rooms, room, member)
    conn = rooms.hub.db.conn
    key = await members.new_key(conn, "room_member_invite", data, rooms.hub.auth_token)
    if direct:
        return key
    # No matching local tab or owner login. The CLI displays a comparison code.
    # Keep only the key digest in memory and wait for the authenticated owner.
    mid = member["id"]
    entry = proposal(rooms, mid)
    if entry and entry.key != key:
        raise denied
    if not entry:
        code = hashlib.sha256(("pair:" + data["secret"]).encode()).hexdigest()[:12]
        rooms.chat_proposals[mid] = Proposal(code, key, monotonic() + 180)
        await rooms._publish()
    raise Invalid("Confirm the matching code in Join room.", "join_pending")
