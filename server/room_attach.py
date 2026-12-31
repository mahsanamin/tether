"""Owner-only attachment to a connector-advertised running conversation."""

from __future__ import annotations

from time import time
from typing import TYPE_CHECKING

from server import protocol as P
from server import room_members as members
from server import session_chat
from server.room_records import Data, Invalid, new_room

if TYPE_CHECKING:
    from fastapi import WebSocket

    from server.rooms import Rooms

FEATURE = "room_attach_session"


def action(data: Data, *, creating: bool) -> str:
    if creating:
        return "room_create_attach"
    return "room_session_invite_attach" if "agent_id" in data else "room_catalog_invite"


def resolve(rooms: Rooms, selection: object) -> Data:
    if (
        isinstance(selection, dict)
        and selection.keys() == {"machine", "key"}
        and isinstance(selection["machine"], str)
        and P.opaque_id(selection["key"])
    ):
        term = rooms.hub.term
        machine = term.machines.get(selection["machine"])
        if machine and machine.session_catalog and machine.complete:
            for row in machine.conversations:
                if row["key"] == selection["key"] and (
                    "tab" not in row
                    or term.has_tab(machine.name, row["terminal"], row["tab"])
                ):
                    return row
    raise Invalid(
        "This session changed or went offline. Choose it again.", "session_unavailable"
    )


def same_tab(agent: Data, machine: str, target: Data) -> bool:
    return (
        agent.get("kind") == "terminal"
        and agent["machine"] == machine
        and agent["terminal"] == target.get("terminal")
        and agent["tab"] == target.get("tab")
    )


def reserve(
    rooms: Rooms, data: Data, ack: Data, actor: str, room: Data | None = None
) -> Data:
    """Stage one membership and its optional shortcut in the chosen room."""
    fields = members.ATTACH_FIELDS[action(data, creating=room is None)]
    optional = {"replace"} if room else set()
    if data.keys() - optional != fields | {"request_id", "attach"}:
        raise Invalid("Choose a running session and a room.", "invalid_request")
    selection = data["attach"]
    row = resolve(rooms, selection)
    name, kind = selection["machine"], row["provider"]
    # Only Join room on a specific saved card may upgrade that shortcut.
    aid = data.get("agent_id")
    if "agent_id" in data and not (
        room and any(a["id"] == aid and same_tab(a, name, row) for a in room["agents"])
    ):
        raise Invalid("Check the saved session and its tab.", "session_unavailable")
    old = None
    if "replace" in data:
        old = session_chat.replaceable(rooms, room, data["replace"], actor)
        saved = old.get("terminal_agent_id")
        if (
            old["kind"] != kind
            or saved != aid
            # The same conversation, never whatever now runs on the saved tab.
            or ("attachment" in old and old["attachment"]["id"] != row["id"])
        ):
            raise Invalid("This invitation changed. Check the room.", "stale_request")
    stale: list[Data] = [old] if old else []
    for other in rooms.rooms:
        pins = {a["id"] for a in other["agents"] if same_tab(a, name, row)}
        for m in other["members"]:
            if (
                m.get("attachment", {}).get("id") != row["id"]
                and m.get("terminal_agent_id") not in pins
            ):
                continue
            # An expired invitation holds nothing. Only this room drops its own.
            here = room is not None and other["id"] == room["id"]
            if not (
                session_chat.renewable(rooms, m, actor)
                if here
                else session_chat.expired(m)
            ):
                raise Invalid(
                    "This session already has a room invitation or membership.",
                    "session_in_room",
                )
            if here and m["id"] != (old or {}).get("id"):
                stale.append(m)
    for m in stale:
        # Keep the saved shortcut of the invitation being dropped.
        if room and not aid and m.get("terminal_agent_id"):
            if any(
                a["id"] == m["terminal_agent_id"] and same_tab(a, name, row)
                for a in room["agents"]
            ):
                aid = m["terminal_agent_id"]
        members.remove(room, members.member_in(room, m["id"]), "revocation")

    shortcut = None
    if "tab" in row:
        shortcut = dict(
            kind="terminal", machine=name, terminal=row["terminal"], tab=row["tab"]
        )
    if room is None:
        setup = dict(title=data["title"], machine=name)
        if shortcut:
            setup.update(purpose="live", agent=shortcut)
        room = members.initialize(new_room(setup, rooms.hub.term))

    taken = {
        item["name"].lower()
        for item in (*room["agents"], *room["members"])
        if item["id"] != aid
    }
    taken.update(members.RESERVED)
    slot = 1
    while (
        (alias := P.session_alias(kind, row.get("tab"), slot)).lower() in taken
        # The connector derives the chat name, so a renewal must reach the old one.
        or (old and alias != old["name"])
    ):
        if slot == P.MAX_SESSION_SLOT:
            if old:
                raise Invalid("The tab was renamed.", "session_unavailable")
            raise Invalid("No available alias for this session.", "limit")
        slot += 1
    if shortcut and not aid:
        aid = rooms._add_agent(room, dict(shortcut, name=alias))
    mid = members.invite(room, dict(name=alias, kind=kind), terminal_id=aid)
    member = room["members"][-1]
    if old:
        member.update(members.select(old, session_chat.KEPT))
    member.update(
        attachment=dict(selection, id=row["id"], status="unconfirmed", slot=slot),
        invited_by=actor,
        join_until=int(time()) + 900,
    )
    if aid:
        member.update(terminal_agent_id=aid, tab_id=row["tab"]["id"])
        ack["agent_id"] = aid
    ack.update(room_id=room["id"], member_id=mid)
    return room


def check(rooms: Rooms, member: Data) -> Data:
    attachment = member["attachment"]
    row = resolve(rooms, members.select(attachment, ("machine", "key")))
    if row["id"] != attachment["id"] or row["provider"] != member["kind"]:
        raise Invalid("Check the running conversation.", "session_unavailable")
    return row


async def notify(rooms: Rooms, room: Data, ack: Data) -> None:
    # The receipt was committed first. A lost reply must never cause another send.
    member = members.member_in(room, ack["member_id"])
    attachment = member["attachment"]
    try:
        check(rooms, member)
    except Invalid:
        attachment["status"] = "failed"
        await rooms._save(room)
        return
    machine = rooms.hub.term.machines[attachment["machine"]]
    payload = dict(room_id=room["id"], member_id=member["id"], key=attachment["key"])
    if attachment["slot"] != 1:
        payload["slot"] = attachment["slot"]
    await rooms._send(machine.ws, P.frame(P.TERM_SESSION_INVITE, payload))


async def result(rooms: Rooms, ws: WebSocket, data: Data) -> None:
    if data.keys() != {"room_id", "member_id", "key", "status"} or data[
        "status"
    ] not in ("requested", "failed"):
        return
    async with rooms.lock:
        room = next((r for r in rooms.rooms if r["id"] == data["room_id"]), None)
        member = members.member_in(room, data["member_id"]) if room else None
        if not member or member["state"] != "invited" or "attachment" not in member:
            return
        attachment = member["attachment"]
        machine = rooms.hub.term.machines.get(attachment["machine"])
        if (
            machine
            and machine.ws is ws
            and attachment["key"] == data["key"]
            and attachment["status"] == "unconfirmed"
        ):
            attachment["status"] = data["status"]
            await rooms._save(room)
            await rooms._publish()
