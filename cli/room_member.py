"""One invitation, one endpoint. No owner connection or automatic dispatch."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import uuid4

from websockets.asyncio.client import ClientConnection

from cli import room_client
from cli.room_client import NOTICE, Data, DirectConnection, RoomError, unique_fields
from cli.room_member_config import Invitation
from cli.room_member_data import (
    HELP,
    RECEIPTS,
    arguments,
    identifier,
    identity,
    page,
    roster,
)
from server import protocol as P

# Allow for JSON escaping of the server's bounded history page.
MAX_FRAME = 8 * 1024 * 1024
DENIED = "Room access denied. Check the invitation with the room owner."
UNAVAILABLE = (
    "Member access unavailable. Check the connection, server version and invitation."
)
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


@dataclass
class Member:
    invitation: Invitation
    expected: tuple[str, str] | None = None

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
    async def _joined(self) -> AsyncIterator[tuple[ClientConnection, Data]]:
        invite = self.invitation
        async with DirectConnection(invite.url, max_size=MAX_FRAME) as ws:
            ack = await self._exchange(
                ws,
                "room_join",
                {
                    "room_id": invite.room_id,
                    "member_id": invite.member_id,
                    "secret": invite.secret,
                },
            )
            member = identity(ack["member"], invite.member_id)
            pair = member["name"], member["kind"]
            if self.expected is not None and self.expected != pair:
                raise RoomError(DENIED)
            info = {"member": member, "help": HELP, **roster(ack)}
            self.expected = pair
            yield ws, info

    async def identify(self) -> Data:
        """Confirm a newly created identity without advancing its read position."""
        async with self._joined() as (_, joined):
            return joined["member"]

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
                self._joined() as (ws, info),
            ):
                base = {"notice": NOTICE, "room_id": room_id}
                if action == "room_list":
                    return {"notice": NOTICE, "rooms": [{"room_id": room_id}]}
                member = info["member"]
                if action in ("room_join", "room_read"):
                    ack = await self._exchange(ws, "room_read", query)
                    history = page(
                        ack,
                        query,
                        member,
                        mentions=mentions,
                        secret=self.invitation.secret,
                    )
                    return {
                        **base,
                        **(info if action == "room_join" else {}),
                        **history,
                    }
                if action == "room_agents":
                    ack = await self._exchange(ws, action, query)
                    return {**base, **roster(ack)}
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

    async def wait(self, args: Data, seconds: int, mentions: bool) -> Data:
        """An explicit, cancellable shell poll. No MCP operation calls this."""
        if type(seconds) is not int or not 1 <= seconds <= 300:
            raise RoomError("Use --seconds from 1 to 300.")
        query = arguments("room_read", args)
        last = None
        try:
            async with asyncio.timeout(seconds):
                while True:
                    last = await self.call("room_read", query, mentions=mentions)
                    if last["messages"]:
                        return {**last, "timed_out": False}
                    query["after"] = last["cursor"]
                    await asyncio.sleep(
                        0.1 if last["has_more"] else min(1, seconds / 2)
                    )
        except TimeoutError:
            if last is None:
                raise RoomError("Wait expired before a read was confirmed.") from None
            return {**last, "timed_out": True}
