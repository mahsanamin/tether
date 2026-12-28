"""One invitation, one endpoint. No owner connection or automatic dispatch."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import uuid4

from websockets.asyncio.client import ClientConnection
from websockets.exceptions import ConnectionClosed

from cli import room_client
from cli.room_client import NOTICE, Data, DirectConnection, RoomError, unique_fields
from cli.room_member_config import Invitation
from cli.room_member_data import (
    HELP,
    RECEIPTS,
    arguments,
    identifier,
    identity,
    intent,
    page,
    roster,
)
from server import protocol as P
from server.agent_options import APPEARANCE, appearance_error

# Allow for JSON escaping of the server's bounded history page.
MAX_FRAME = 8 * 1024 * 1024
# A busy room can keep producing pages even as old messages expire.
MAX_HISTORY = 100
DENIED = "Room access denied. Check the invitation with the room owner."
UNAVAILABLE = (
    "Member access unavailable. Check the connection, server version and invitation."
)
NO_INTENT = "This server does not offer work statements. Nothing was changed."
# Only a literal true in this connection's own join reply counts as an offer.
OFFERS = ("wait_status", "intent_status", "appearance_status")
REFUSALS = {
    "unauthorized": DENIED,
    "room_closed": DENIED,
    "invalid_member": DENIED,
    "auth_required": "The owner must enable authentication for external members.",
    "forbidden": "The room owner has not authorized this action.",
    "invalid_cursor": (
        "Cursor unavailable. Use after: null or --from-start to catch up again."
    ),
    "name_conflict": "That name is unavailable in this room.",
    "limit": "Room limit reached. Ask the owner to review the room.",
    "stale_request": "Request ID unavailable. Check the result with the owner.",
    "invalid_pause": "Cannot pause this agent. Check room_agents and lead status.",
    "invalid_request": "Tether rejected the member request.",
}


class PairingRequired(RoomError):
    """The browser owner must confirm this session's comparison code."""


@dataclass
class Member:
    invitation: Invitation
    expected: tuple[str, str] | None = None
    claim: Data | None = None

    async def _exchange(self, ws: ClientConnection, action: str, data: Data) -> Data:
        request = {"request_id": str(uuid4()), **data}
        await ws.send(json.dumps(P.frame(action, request)))
        raw = await ws.recv()
        if not isinstance(raw, str):
            raise ValueError
        event = json.loads(raw, object_pairs_hook=unique_fields)
        payload = event["payload"]
        if payload["request_id"] != request["request_id"]:
            raise ValueError
        if event["type"] == "room_error":
            if (
                self.claim
                and action == "room_join"
                and payload.get("code") == "join_pending"
            ):
                raise PairingRequired("Check the code in Join room.")
            raise RoomError(
                REFUSALS.get(payload.get("code"), "Member request refused.")
            )
        if (
            event["type"] != "room_ack"
            or payload["room_id"] != self.invitation.room_id
            or payload["member_id"] != self.invitation.member_id
        ):
            raise ValueError
        return payload

    @asynccontextmanager
    async def _joined(self) -> AsyncIterator[tuple[ClientConnection, Data, set[str]]]:
        """Yield what this connection offers separately from the output."""
        invite = self.invitation
        async with DirectConnection(invite.url, max_size=MAX_FRAME) as ws:
            ack = await self._exchange(
                ws,
                "room_join",
                {
                    "room_id": invite.room_id,
                    "member_id": invite.member_id,
                    "secret": invite.secret,
                    **({"claim": self.claim} if self.claim else {}),
                },
            )
            member = identity(ack["member"], invite.member_id)
            pair = member["name"], member["kind"]
            if self.expected is not None and self.expected != pair:
                raise RoomError(DENIED)
            info = {"member": member, "help": HELP, **roster(ack)}
            self.expected = pair
            yield ws, info, {name for name in OFFERS if ack.get(name) is True}

    async def identify(self) -> Data:
        """Confirm a newly created identity without advancing its read position."""
        async with self._joined() as (_, joined, _):
            return joined["member"]

    async def _read(
        self,
        ws: ClientConnection,
        member: Data,
        query: Data,
        *,
        mentions: bool = False,
        extra: Data | None = None,
    ) -> Data:
        try:
            ack = await self._exchange(ws, "room_read", {**query, **(extra or {})})
        except ConnectionClosed as exc:
            if exc.rcvd and exc.rcvd.code == 1008:
                raise RoomError(DENIED) from None
            raise
        history = page(
            ack, query, member, mentions=mentions, secret=self.invitation.secret
        )
        return {"notice": NOTICE, "room_id": self.invitation.room_id, **history}

    async def call(self, action: str, args: Data, *, mentions: bool = False) -> Data:
        query = arguments(action, args)
        if any(
            self.invitation.secret in query.get(key, "") for key in ("text", "reason")
        ):
            raise RoomError("Keep invitation credentials out of room content.")
        room_id = self.invitation.room_id
        sent = False
        try:
            async with (
                asyncio.timeout(room_client.TIMEOUT),
                self._joined() as (ws, info, offers),
            ):
                base = {"notice": NOTICE, "room_id": room_id}
                if action == "room_list":
                    return {"notice": NOTICE, "rooms": [{"room_id": room_id}]}
                member = info["member"]
                if action in ("room_join", "room_read"):
                    history = await self._read(ws, member, query, mentions=mentions)
                    return {**info, **history} if action == "room_join" else history
                if action == "room_agents":
                    ack = await self._exchange(ws, action, query)
                    return {**base, **roster(ack)}
                if action == "room_intent":
                    if "intent_status" not in offers:
                        raise RoomError(NO_INTENT)
                    sent = bool(query)
                    ack = await self._exchange(ws, action, query)
                    return {**base, **intent(ack, query, self.invitation.secret)}
                if action == "room_appearance" and "appearance_status" not in offers:
                    raise RoomError("This server does not offer appearance changes.")
                if action == "room_pause":
                    if not member["lead"]:
                        raise RoomError(
                            "Only the appointed room lead may pause agents."
                        )
                    if not any(a["id"] == query["agent_id"] for a in info["agents"]):
                        raise RoomError("Choose a managed agent from room_agents.")
                field = RECEIPTS[action]
                sent = True
                ack = await self._exchange(ws, action, query)
                if action == "room_pause" and ack[field] != query[field]:
                    raise ValueError
                result = {
                    **base,
                    "request_id": query["request_id"],
                    field: identifier(ack[field]),
                }
                if action == "room_request_agent":
                    result["status"] = "pending_owner_review"
                if action == "room_appearance":
                    fields = {k: ack[k] for k in APPEARANCE}
                    if appearance_error(fields) or any(
                        fields[k] != query[k] for k in APPEARANCE if k in query
                    ):
                        raise ValueError
                    result.update(fields)
                return result
        except RoomError:
            raise
        except Exception:
            # Do not reflect a socket exception, close reason or untrusted payload.
            if sent:
                raise RoomError(
                    "Result unconfirmed. Retry only with identical arguments and "
                    f"request_id {query['request_id']} "
                    f"(shell option --request-id {query['request_id']}).",
                    unconfirmed=True,
                ) from None
            raise RoomError(UNAVAILABLE) from None

    async def leave(self, room_id: str, member_id: str) -> Data:
        """Only the shell can confirm departure. Never replay a lost receipt."""
        if (room_id, member_id) != (self.invitation.room_id, self.invitation.member_id):
            raise RoomError("Confirmation must match both IDs shown by leave.")
        sent = False
        try:
            async with (
                asyncio.timeout(room_client.TIMEOUT),
                self._joined() as (ws, _, _),
            ):
                sent = True
                ack = await self._exchange(ws, "room_leave", {})
                return {
                    "room_id": room_id,
                    "member_id": member_id,
                    "request_id": ack["request_id"],
                    "left": True,
                }
        except RoomError:
            raise
        except Exception:
            if sent:
                raise RoomError(
                    "Leave unconfirmed. Check membership with the room owner. "
                    "Do not retry automatically.",
                    unconfirmed=True,
                ) from None
            raise RoomError(UNAVAILABLE) from None

    async def read_all(self, limit: int) -> Data:
        """Start at the invitation boundary and follow at most one retained window."""
        query = arguments("room_read", {"after": None, "limit": limit})
        messages = []
        seen = set()
        try:
            async with (
                asyncio.timeout(room_client.TIMEOUT),
                self._joined() as (ws, info, _),
            ):
                while True:
                    query["limit"] = min(limit, MAX_HISTORY - len(messages))
                    batch = await self._read(ws, info["member"], query)
                    for message in batch["messages"]:
                        if message["message_id"] in seen:
                            raise ValueError
                        seen.add(message["message_id"])
                        messages.append(message)
                    if not batch["has_more"] or len(messages) == MAX_HISTORY:
                        return {**batch, "messages": messages}
                    query["after"] = batch["cursor"]
        except RoomError:
            raise
        except Exception:
            raise RoomError(
                "History unconfirmed. Check access and repeat read --all."
            ) from None

    async def wait(
        self, args: Data, seconds: int, mentions: bool, *, follow: bool = False
    ) -> Data:
        """Poll in the foreground. Only confirmed pages can advance the next query."""
        if type(seconds) is not int or not 1 <= seconds <= 300:
            raise RoomError("Use --seconds from 1 to 300.")
        query = arguments("room_read", args)
        deadline = asyncio.get_running_loop().time() + seconds
        response_timeout = min(seconds, room_client.TIMEOUT)
        last = None
        try:
            async with (
                asyncio.timeout(response_timeout) as timer,
                self._joined() as (ws, info, offers),
            ):
                # Only a wait reports a mode, and only where this join allows it.
                mode = "mentions" if mentions else "all"
                extra = {"wait_mode": mode} if "wait_status" in offers else {}
                timer.reschedule(None if follow else deadline)
                while True:
                    # An in-flight read may have moved the saved cursor. Never
                    # turn a missing reply into an idle timeout or a fresh poll.
                    last = None
                    async with asyncio.timeout(response_timeout):
                        last = await self._read(
                            ws, info["member"], query, mentions=mentions, extra=extra
                        )
                    if last["messages"]:
                        timer.reschedule(None)
                        return {**last, "timed_out": False}
                    query["after"] = last["cursor"]
                    await asyncio.sleep(
                        0.1 if last["has_more"] else min(1, seconds / 2)
                    )
        except RoomError:
            raise
        except TimeoutError:
            if last is not None and not follow:
                return {**last, "timed_out": True}
            raise RoomError(
                "Wait expired before a read was confirmed. Recover with read --all."
            ) from None
        except Exception:
            raise RoomError(UNAVAILABLE + " Recover with read --all.") from None
