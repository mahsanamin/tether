"""Streaming transfers through the application without a real network server."""

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from test_room_files import AUTH, SAMPLE, app, base, post, refused
from test_room_members import change, owner, snapshot

from server import main
from server.room_file_upload import MIB


def form(room: str, rid: str) -> tuple[dict[str, str], bytes]:
    request = httpx.Request(
        "POST",
        "http://testserver" + base(room),
        data=dict(request_id=rid, text="My caption"),
        files=[("files", SAMPLE), ("files", ("b.txt", b"second", "text/plain"))],
    )
    return {**AUTH, "Content-Type": request.headers["content-type"]}, request.read()


def connection() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url="http://testserver", transport=httpx.ASGITransport(app=main.app)
    )


def test_truncated_multipart_and_missing_length(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with app(monkeypatch, tmp_path) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Chunked")["room_id"]
        rid = str(uuid4())
        headers, raw = form(room, rid)
        for partial in (raw[:10], raw[: raw.index(b"second")], raw[:-5]):
            refused(
                client.post(base(room), headers=headers, content=partial),
                400,
                "invalid_request",
            )
        for length in (str(len(raw) + 10), "bad"):
            bad = {**headers, "Content-Length": length}
            refused(
                client.post(base(room), headers=bad, content=raw),
                400,
                "invalid_request",
            )
        assert snapshot(ui, room)["messages"] == []
        assert not (tmp_path / "room-files").exists()

        async def fragmented() -> AsyncIterator[bytes]:
            for i in range(0, len(raw), 3):
                yield raw[i : i + 3]

        async def send() -> httpx.Response:
            async with connection() as http:
                request = http.build_request(
                    "POST", base(room), headers=headers, content=fragmented()
                )
                assert "content-length" not in request.headers
                return await http.send(request)

        result = client.portal.call(send)
        assert result.status_code == 200, result.text
        (note,) = snapshot(ui, room)["messages"]
        assert (
            note["id"] == result.json()["message_id"] and note["text"] == "My caption"
        )
        assert len(note["attachments"]) == 2
        assert (
            client.post(base(room), headers=headers, content=raw).json()
            == result.json()
        )


def test_excess_stream_is_refused_before_eof(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(main, "MAX_BYTES", MIB)
    with app(monkeypatch, tmp_path) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Streaming")["room_id"]
        headers, raw = form(room, str(uuid4()))

        async def oversized(prefix: bytes) -> AsyncIterator[bytes]:
            yield prefix
            for _ in range(22):
                yield b"x" * 65536
            raise AssertionError("Read beyond the byte limit")

        async def send() -> None:
            async with connection() as http:
                for start in (raw.split(SAMPLE[1])[0], raw):
                    result = await http.post(
                        base(room), headers=headers, content=oversized(start)
                    )
                    refused(result, 413, "limit")

        client.portal.call(send)
        assert not snapshot(ui, room)["messages"]
        assert not (tmp_path / "room-files").exists()


def test_cancel_slow_post_and_close_before_last_chunk(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with app(monkeypatch, tmp_path) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Race")["room_id"]
        rid = str(uuid4())
        headers, raw = form(room, rid)

        async def check() -> None:
            proceed = asyncio.Event()
            ready = [asyncio.Event(), asyncio.Event()]

            async def paused(index: int) -> AsyncIterator[bytes]:
                yield raw[:-8]
                ready[index].set()
                await proceed.wait()
                yield raw[-8:]

            async with asyncio.timeout(5), connection() as http:
                tasks = [
                    asyncio.create_task(
                        http.post(base(room), headers=headers, content=paused(i))
                    )
                    for i in range(2)
                ]
                await asyncio.gather(*(event.wait() for event in ready))
                refused(
                    await http.post(base(room), headers=headers, content=raw),
                    429,
                    "busy",
                )
                tasks[0].cancel()
                with pytest.raises(asyncio.CancelledError):
                    await tasks[0]
                await asyncio.to_thread(
                    change, ui, "room_close", room_id=room, expected_revision=0
                )
                proceed.set()
                refused(await tasks[1], 409, "room_closed")

        client.portal.call(check)
        assert snapshot(ui, room)["messages"] == []
        assert not (tmp_path / "room-files").exists()
        change(ui, "room_reopen", room_id=room, expected_revision=1)
        assert client.post(base(room), headers=headers, content=raw).is_success
        assert len(snapshot(ui, room)["messages"]) == 1


def test_lost_response_after_commit_replays_without_rewriting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with app(monkeypatch, tmp_path) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Lost response")["room_id"]
        rid = str(uuid4())
        save = main.hub.rooms._save

        async def lose_response(staged: dict, receipt: dict) -> None:
            await save(staged, receipt)
            raise OSError("simulated lost confirmation")

        with monkeypatch.context() as patch:
            patch.setattr(main.hub.rooms, "_save", lose_response)
            refused(post(client, room, SAMPLE, rid=rid), 503, "unconfirmed")
        ack = post(client, room, SAMPLE, rid=rid)
        assert ack.status_code == 200
        (note,) = snapshot(ui, room)["messages"]
        assert ack.json()["message_id"] == note["id"]
        assert len(list((tmp_path / "room-files").iterdir())) == 1


def test_refused_note_preserves_other_pending_writes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with app(monkeypatch, tmp_path, legacy=True) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Shared writer")["room_id"]
        conn = main.hub.db.conn

        async def refuse(staged: dict, receipt: dict) -> None:
            await conn.execute(
                "INSERT INTO widgets(id, name, command, created_at)"
                " VALUES (?, ?, ?, ?)",
                ("pending", "Other writer", "test", "2026-01-01T00:00:00Z"),
            )
            raise OSError("failed before saving")

        with monkeypatch.context() as patch:
            patch.setattr(main.hub.rooms, "_save", refuse)
            refused(post(client, room, SAMPLE), 503, "unconfirmed")
        client.portal.call(conn.commit)
        rows = client.portal.call(conn.execute_fetchall, "SELECT id FROM widgets")
        assert [row[0] for row in rows] == ["pending"]
        assert snapshot(ui, room)["messages"] == []
        assert not list((tmp_path / "room-files").iterdir())


def test_client_cancellation_during_commit_finishes_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with app(monkeypatch, tmp_path) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Confirmation")["room_id"]
        headers, raw = form(room, str(uuid4()))
        save = main.hub.rooms._save

        async def run() -> httpx.Response:
            writing, proceed = asyncio.Event(), asyncio.Event()

            async def pause_save(staged: dict, receipt: dict) -> None:
                writing.set()
                await proceed.wait()
                await save(staged, receipt)

            monkeypatch.setattr(main.hub.rooms, "_save", pause_save)
            async with asyncio.timeout(5), connection() as http:
                first = asyncio.create_task(
                    http.post(base(room), headers=headers, content=raw)
                )
                await writing.wait()
                first.cancel()
                try:
                    with pytest.raises(asyncio.CancelledError):
                        await first
                finally:
                    proceed.set()
                return await http.post(base(room), headers=headers, content=raw)

        ack = client.portal.call(run)
        assert ack.status_code == 200
        (note,) = snapshot(ui, room)["messages"]
        assert note["id"] == ack.json()["message_id"]
        assert len(list((tmp_path / "room-files").iterdir())) == 2
