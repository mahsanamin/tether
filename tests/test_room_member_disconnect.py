"""Exercise member shutdown while another owner continues using Rooms."""

import asyncio
import json
from pathlib import Path

import pytest
from fastapi import WebSocketDisconnect
from test_room_members import TOKEN, frame, invitation
from test_rooms import Socket, peers

from server.hub import Hub
from server.room_members_ws import MAX_FRAME, serve


class Member(Socket):
    def __init__(self, close_error: Exception | None = None) -> None:
        super().__init__()
        self.close_error = close_error
        self.incoming: asyncio.Queue[str] = asyncio.Queue()
        self.received = asyncio.Event()
        self.sent = asyncio.Event()
        self.closing = asyncio.Event()
        self.release = asyncio.Event()
        self.finished = asyncio.Event()
        self.codes: list[int] = []

    async def accept(self) -> None:
        pass

    async def receive_text(self) -> str:
        raw = await self.incoming.get()
        self.received.set()
        return raw

    async def send_text(self, data: str) -> None:
        await super().send_text(data)
        self.sent.set()

    async def call(self, request: dict) -> dict:
        self.sent.clear()
        self.incoming.put_nowait(json.dumps(request))
        await self.sent.wait()
        assert self.frames[-1]["type"] == "room_ack"
        reply = self.last("room_ack")
        assert reply["request_id"] == request["payload"]["request_id"]
        return reply

    async def close(self, code: int = 1000) -> None:
        self.codes.append(code)
        if self.closing.is_set():
            raise RuntimeError("Already closing")
        self.closing.set()
        try:
            await self.release.wait()
            if self.close_error:
                raise self.close_error
        finally:
            self.finished.set()


async def create(hub: Hub, owner: Socket) -> dict:
    hub.auth_token = TOKEN
    invite = invitation()
    await hub.ui_message(owner, frame("room_create", title="Team", member=invite))
    ack = owner.last("room_ack")
    return dict(
        room_id=ack["room_id"], member_id=ack["member_id"], secret=invite["secret"]
    )


def test_refusal_replies_before_close_and_leaves_rooms_available(
    tmp_path: Path,
) -> None:
    async def check() -> None:
        async with asyncio.timeout(5), peers(tmp_path / "db") as (hub, ui, other, _):
            credentials = await create(hub, ui)
            credentials["secret"] = invitation()["secret"]
            request = frame("room_join", **credentials)
            ws = Member()
            ws.incoming.put_nowait(json.dumps(request))
            session = asyncio.create_task(serve(hub.rooms, ws))
            await ws.closing.wait()
            assert not hub.rooms.lock.locked()
            assert ws.codes == [1008] and not hub.rooms.member_sockets
            assert ws.last("room_error") == dict(
                code="unauthorized",
                message="Room access denied.",
                request_id=request["payload"]["request_id"],
            )
            await hub.ui_message(other, frame("room_create", title="Independent"))
            assert len(other.last("rooms_state")["rooms"]) == 2
            assert not session.done()
            ws.release.set()
            await session

    asyncio.run(check())


def test_leave_detaches_all_sockets_before_cancellable_shutdown(tmp_path: Path) -> None:
    async def check() -> None:
        async with asyncio.timeout(5), peers(tmp_path / "db") as (hub, ui, other, _):
            credentials = await create(hub, ui)
            ws, peer = Member(), Member()
            session = asyncio.create_task(serve(hub.rooms, ws))
            sibling = asyncio.create_task(serve(hub.rooms, peer))
            for member in (ws, peer):
                await member.call(frame("room_join", **credentials))
            await ws.call(frame("room_leave"))
            await peer.closing.wait()
            assert not hub.rooms.lock.locked()
            await ws.closing.wait()
            assert ws.codes == [1000] and peer.codes == [1008]
            assert not ws.finished.is_set() and not peer.finished.is_set()
            assert not hub.rooms.member_sockets
            assert not ui.room["members"] and not other.room["members"]
            await hub.ui_message(
                other, frame("room_note", room_id=ui.room["id"], text="Next")
            )
            assert ui.room["messages"][-1]["text"] == "Next"
            peer.incoming.put_nowait(json.dumps(frame("room_post", text="Late")))
            await sibling
            assert len(peer.frames) == 1 and len(ui.room["messages"]) == 1
            session.cancel()
            with pytest.raises(asyncio.CancelledError):
                await session
            assert ws.finished.is_set() and peer.finished.is_set()
            assert not hub.rooms.member_sockets

    asyncio.run(check())


def test_revoke_keeps_the_other_member_connected(tmp_path: Path) -> None:
    async def check() -> None:
        async with asyncio.timeout(5), peers(tmp_path / "db") as (hub, ui, other, _):
            first = await create(hub, ui)
            room_id = first["room_id"]
            invite = invitation("Writer")
            await hub.ui_message(
                ui, frame("room_member_invite", room_id=room_id, **invite)
            )
            writer_id = ui.last("room_ack")["member_id"]
            removed, writer = Member(WebSocketDisconnect()), Member()
            leaving = asyncio.create_task(serve(hub.rooms, removed))
            staying = asyncio.create_task(serve(hub.rooms, writer))
            await removed.call(frame("room_join", **first))
            await writer.call(
                frame(
                    "room_join",
                    room_id=room_id,
                    member_id=writer_id,
                    secret=invite["secret"],
                )
            )

            revoke = frame(
                "room_member_revoke", room_id=room_id, member_id=first["member_id"]
            )
            # Queue a member frame behind revocation while the socket is still active.
            async with hub.rooms.lock:
                change = asyncio.create_task(hub.ui_message(ui, revoke))
                removed.received.clear()
                removed.incoming.put_nowait(json.dumps(frame("room_post", text="Late")))
                await removed.received.wait()
            await removed.closing.wait()
            await leaving
            assert len(removed.frames) == 1 and removed.codes == [1008]
            assert hub.rooms.member_sockets == {writer: (room_id, writer_id)}
            await hub.ui_message(other, revoke)
            assert other.last("room_ack") == ui.last("room_ack")
            post = frame("room_post", text="Still here")
            ack = await writer.call(post)
            assert await writer.call(post) == ack
            assert not change.done()
            removed.release.set()
            await change
            page = await writer.call(frame("room_read"))
            assert [m["id"] for m in page["messages"]] == [ack["message_id"]]
            writer.release.set()
            await writer.call(frame("room_leave"))
            await staying
            assert writer.codes == [1000] and not hub.rooms.member_sockets

    asyncio.run(check())


@pytest.mark.parametrize("action", ["room_close", "room_archive", "room_delete"])
def test_owner_update_finishes_before_member_shutdown(
    tmp_path: Path, action: str
) -> None:
    async def check() -> None:
        async with asyncio.timeout(5), peers(tmp_path / "db") as (hub, ui, other, _):
            credentials = await create(hub, ui)
            room_id = credentials["room_id"]
            ws = Member()
            session = asyncio.create_task(serve(hub.rooms, ws))
            await ws.call(frame("room_join", **credentials))
            fields = {} if action == "room_delete" else {"expected_revision": 0}
            update = frame(action, room_id=room_id, **fields)
            change = asyncio.create_task(hub.ui_message(ui, update))
            await ws.closing.wait()
            assert not hub.rooms.lock.locked()
            assert ws.codes == [1008] and not hub.rooms.member_sockets
            assert [f["type"] for f in ui.frames[-2:]] == ["room_ack", "rooms_state"]
            assert ui.last("room_ack")["request_id"] == update["payload"]["request_id"]
            assert ui.last("rooms_state") == other.last("rooms_state")
            await hub.ui_message(other, frame("rooms_list"))
            if action == "room_close":
                assert other.room["status"] == "closed"
                await hub.ui_message(
                    other, frame("room_reopen", room_id=room_id, expected_revision=1)
                )
                assert ui.room["status"] == "open"
            # A late frame cannot rejoin a reopened room or start a second close.
            late = (
                "{"
                if action == "room_archive"
                else json.dumps(frame("room_join", **credentials))
            )
            ws.incoming.put_nowait(late)
            await session
            assert ws.codes == [1008] and len(ws.frames) == 1
            assert not hub.rooms.member_sockets
            assert not change.done()
            ws.release.set()
            await change

    asyncio.run(check())


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        pytest.param(json.dumps(frame("room_leave")), 1000, id="leave"),
        pytest.param("{", 1008, id="invalid"),
        pytest.param("x" * (MAX_FRAME + 1), 1009, id="oversize"),
    ],
)
def test_frame_close_is_bounded_and_releases_the_slot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw: str, code: int
) -> None:
    monkeypatch.setattr("server.rooms.MEMBER_CLOSE_TIMEOUT", 0)

    async def check() -> None:
        async with asyncio.timeout(5), peers(tmp_path / "db") as (hub, ui, _, _):
            credentials = await create(hub, ui)
            ws = Member()
            session = asyncio.create_task(serve(hub.rooms, ws))
            await ws.call(frame("room_join", **credentials))
            ws.incoming.put_nowait(raw)
            await session
            assert ws.codes == [code] and ws.finished.is_set()
            assert not ws.release.is_set() and not hub.rooms.member_sockets

    asyncio.run(check())
