"""Optional owner creation with a single process-local first member."""

import asyncio
import json
import os
import secrets
from dataclasses import dataclass, field

from cli import room_client
from cli.room_client import NOTICE, CreationRejected, Data, RoomError
from cli.room_member import Member
from cli.room_member_config import CREATOR_KIND, CREATOR_NAME, Invitation, target
from cli.room_member_data import HELP, KINDS, identifier, valid_name
from server import protocol as P


@dataclass
class Attempt:
    title: str
    request_id: str
    secret: str = field(default_factory=lambda: secrets.token_hex(32), repr=False)
    candidate: Member | None = None


@dataclass
class Creator:
    name: str
    kind: str
    url: str
    attempt: Attempt | None = None
    member: Member | None = None
    creating: asyncio.Lock = field(default_factory=asyncio.Lock)

    @classmethod
    def from_env(cls) -> "Creator":
        name = os.environ.get(CREATOR_NAME)
        kind = os.environ.get(CREATOR_KIND)
        if not valid_name(name) or kind not in KINDS:
            raise RoomError(
                f"Set {CREATOR_NAME} to a valid session name and {CREATOR_KIND} "
                "to codex or claude."
            )
        if os.environ.get("TETHER_MCP_ROOMS", "").strip():
            raise RoomError("Use a separate adapter for TETHER_MCP_ROOMS reads.")
        if os.environ.get("TETHER_TOKEN", "").strip() in ("", "change-me"):
            raise RoomError("Creator membership requires an owner TETHER_TOKEN.")
        return cls(name, kind, target()[0])

    async def call(self, action: str, args: Data) -> Data:
        if action != "room_create":
            if self.member is None:
                raise RoomError("First create a room with as_member set to true.")
            return await self.member.call(action, args)
        options = args.copy()
        participate = options.pop("as_member", False)
        if type(participate) is not bool:
            raise RoomError("Use true or false for as_member.")
        title, rid = room_client.creation(options)
        async with self.creating:
            if target()[0] != self.url:
                raise RoomError("Restart the creator adapter after changing its URL.")
            if not participate:
                if self.attempt and self.attempt.request_id == rid:
                    raise RoomError("Retry with the same title and as_member setting.")
                return {"room_id": await room_client.create_room(options)}
            if self.attempt and (title, rid) != (
                self.attempt.title,
                self.attempt.request_id,
            ):
                raise RoomError(
                    "One first member per adapter. To retry, use the original title "
                    f"and request_id {self.attempt.request_id}."
                )
            return await self._participate(self.attempt or Attempt(title, rid))

    async def _participate(self, attempt: Attempt) -> Data:
        try:
            async with asyncio.timeout(room_client.TIMEOUT):
                if attempt.candidate is None:
                    await self._create(attempt)
                # A caller-supplied UUID could replay an older receipt. Never use
                # that receipt as a grant. Prove the fresh secret on the member
                # endpoint, including on a retry, before returning even a room ID.
                candidate = attempt.candidate
                member = await candidate.identify()
                self.member = candidate
                return {
                    "notice": NOTICE,
                    "room_id": candidate.invitation.room_id,
                    "request_id": attempt.request_id,
                    "member": member,
                    "help": HELP,
                }
        except CreationRejected:
            self.attempt = None
            raise
        except RoomError as exc:
            if self.attempt is None:
                raise
            detail = str(exc)
        except Exception:
            detail = "Check the connection and server version."
        if self.attempt is None:
            raise RoomError("Could not verify creator support. " + detail) from None
        raise RoomError(
            "Creation or join unconfirmed. "
            + detail
            + " Check Rooms or retry in this process with as_member true, "
            f"the same title and request_id {attempt.request_id}.",
            unconfirmed=True,
        ) from None

    async def _create(self, attempt: Attempt) -> None:
        async with room_client.ui_socket() as ws:
            await ws.send(
                json.dumps(P.frame("rooms_list", {"features": True, "members": True}))
            )
            async for event, payload in room_client.events(ws):
                if event == "rooms_state":
                    state = payload
                    break
            else:
                raise ConnectionError
            features = state.get("features")
            if (
                not isinstance(features, list)
                or not all(isinstance(feature, str) for feature in features)
                or "room_create_member" not in features
            ):
                raise RoomError(
                    "Server does not offer authenticated creator membership."
                )
            # Pin the secret before sending. Cancellation or a lost ack must not
            # let a later call replace it or start another creation.
            first = self.attempt is None
            self.attempt = attempt
            ack = await room_client.create_receipt(
                ws,
                attempt.title,
                attempt.request_id,
                member={"name": self.name, "kind": self.kind, "secret": attempt.secret},
            )
            room_id = identifier(ack["room_id"])
            if first and any(room["id"] == room_id for room in state.get("rooms", [])):
                self.attempt = None
                raise RoomError("This request ID cannot create a new membership.")
            invitation = Invitation(
                self.url, room_id, identifier(ack["member_id"]), attempt.secret
            )
            attempt.candidate = Member(invitation, (self.name, self.kind))
