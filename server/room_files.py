"""Owner-only HTTP operations on room notes. No connector or routine dispatch."""

import asyncio
import hmac
import json
import logging
import re
import sqlite3

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from starlette.requests import ClientDisconnect

from server import room_file_upload as upload
from server import room_members as members
from server.room_file_store import Store
from server.room_records import Data, Invalid
from server.rooms import Rooms, append

HEADERS = {
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; sandbox",
    "Cross-Origin-Resource-Policy": "same-origin",
}
STATUS = {
    "unauthorized": 403,
    "not_found": 404,
    "stale_request": 409,
    "room_closed": 409,
    "unavailable": 410,
    "limit": 413,
    "storage_full": 413,
    "busy": 429,
    "unconfirmed": 503,
}


def _authorize(rooms: Rooms, request: Request) -> None:
    if request.scope.get("query_string"):
        # Uvicorn builds its access log from this scope when the response starts.
        # A caller may have accidentally put a credential in the rejected URL.
        request.scope["query_string"] = b""
        raise Invalid("Omit query strings. Use the owner token header.", "unauthorized")
    token = rooms.hub.auth_token
    headers = request.headers
    supplied = headers.getlist("x-tether-token")
    origin = f"{request.scope['scheme']}://{headers.get('host', '')}".lower()
    origins = headers.getlist("origin")
    # Only the Serve guard and its authenticated browser session set this
    # scope value. Never accept a login copied from a request header.
    verified = bool(
        rooms.serve_host
        and request.scope.get("tether.login")
        and request.scope["scheme"] == "https"
    )
    if members.enabled(token):
        authorized = len(supplied) == 1 and hmac.compare_digest(
            supplied[0].encode(), token.encode()
        )
    else:
        authorized = verified and token in ("", "change-me")
        if request.method != "GET":
            authorized = (
                authorized
                and origins == [origin]
                and headers.getlist("x-tether-csrf") == ["1"]
            )
    if (
        not authorized
        or (rooms.serve_host and not verified)
        or len(headers.getlist("host")) != 1
        or [o.lower() for o in origins] not in ([], [origin])
        or headers.getlist("sec-fetch-site") not in ([], ["same-origin"])
    ):
        raise Invalid("Sign in as the owner to access room files.", "unauthorized")


def _room(rooms: Rooms, request: Request) -> Data:
    room_id = request.path_params["room_id"]
    for room in rooms.rooms:
        if room["id"] == room_id:
            if request.method != "GET" and room["status"] != "open":
                raise Invalid("Reopen this room before making changes.", "room_closed")
            return room
    raise Invalid("Room or file not found.", "not_found")


def _find(room: Data, file_id: str) -> tuple[Data, Data]:
    for message in room["messages"]:
        for file in message.get("attachments", ()):
            if file["id"] == file_id:
                return message, file
    raise Invalid("Room or file not found.", "not_found")


async def _download(
    rooms: Rooms, store: Store, room: Data, request: Request
) -> Response:
    _, file = _find(room, request.path_params["file_id"])
    preview = request.url.path.endswith("/preview")
    view = store.public(room["id"], file)
    if view["status"] != "available" or (preview and not view["preview"]):
        if await store.refresh(rooms.rooms):
            await rooms._publish()
        raise Invalid("This file or preview is unavailable.", "unavailable")
    data = await store.read(room["id"], file)
    if data is None:
        await rooms._publish()
        raise Invalid("This file is missing or changed.", "unavailable")
    disposition = "inline" if preview else "attachment"
    return Response(
        data,
        media_type=view["media_type"] if preview else "application/octet-stream",
        headers={
            **HEADERS,
            "Content-Disposition": f'{disposition}; filename="{view["filename"]}"',
        },
    )


async def _receipt(rooms: Rooms, rid: str) -> Data | None:
    rows = await rooms.hub.db.conn.execute_fetchall(
        "SELECT body FROM room_records WHERE kind='receipt' AND id=?", (rid,)
    )
    return json.loads(rows[0][0]) if rows else None


def _artifact_target(
    room: Data, mid: str, source: str, upload_file: upload.Upload
) -> Data:
    """Match one supplied URL. It is never fetched or used as a path."""
    message = next((m for m in room["messages"] if m["id"] == mid), None)
    if not message or message.get("author_kind") not in ("agent", "member"):
        raise Invalid("Choose a message from an agent or joined session.", "not_found")
    if (
        not re.fullmatch(
            r"https://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?/(?:[a-zA-Z0-9_+~.-]+/)*[a-zA-Z0-9_+~.-]+",
            source,
        )
        or source.rsplit("/", 1)[1] != upload_file.filename
        or not re.search(
            r"(?<![^\s(<])" + re.escape(source) + r"(?=$|[\s)>]|[.,;!](?:\s|$))",
            message["text"],
        )
    ):
        raise Invalid("Use the exact HTTPS file link and filename from the message.")
    return message


async def _retry(
    store: Store,
    room: Data,
    saved: Data,
    file_id: str | None,
    message_id: str | None,
    text: str,
    files: list[upload.Upload],
) -> Data:
    stale = Invalid(
        "Review the room before posting again with a new request ID.", "stale_request"
    )
    ack = saved["payload"]
    if (
        saved.get("_action") != "room_files"
        or ack["room_id"] != room["id"]
        or ack.get("file_id") != file_id
        or bool(ack.get("artifact_id")) != bool(message_id)
        or (message_id and ack["message_id"] != message_id)
    ):
        raise stale
    message = next((m for m in room["messages"] if m["id"] == ack["message_id"]), None)
    if not message:
        raise stale
    entries = message["attachments"]
    if message_id:
        item = next((f for f in entries if f["id"] == ack["artifact_id"]), None)
        if (
            not item
            or item.get("source_url") != text
            or item.get("source_digest", item["digest"]) != files[0].source_digest
            or await store.read(room["id"], item) is None
        ):
            raise stale
    elif file_id:
        if not any(f["id"] == file_id and f.get("removed") for f in entries):
            raise stale
    else:
        if message["text"] != text or len(entries) != len(files):
            raise stale
        for old, new in zip(entries, files, strict=True):
            if (
                old.get("source_name", old["filename"]) != new.filename
                or old.get("source_digest", old["digest"]) != new.source_digest
                or await store.read(room["id"], old) is None
            ):
                raise stale
    return ack


async def _commit(
    rooms: Rooms,
    store: Store,
    request: Request,
    rid: str,
    text: str,
    files: list[upload.Upload],
) -> Response:
    # A close, deletion or concurrent retry may have won during the transfer.
    async with rooms.lock:
        _authorize(rooms, request)
        original = _room(rooms, request)
        file_id = request.path_params.get("file_id")
        message_id = request.path_params.get("message_id")
        saved = await _receipt(rooms, rid)
        if saved:
            ack = await _retry(store, original, saved, file_id, message_id, text, files)
            return JSONResponse(ack, headers=HEADERS)
        room = members.stage(original)
        ack = dict(room_id=room["id"], request_id=rid)
        if file_id:
            message, file = _find(room, file_id)
            if store.public(room["id"], file)["status"] not in ("available", "missing"):
                raise Invalid("This file is no longer available.", "unavailable")
            entries = [
                dict(f, removed=True) if f is file else f
                for f in message["attachments"]
            ]
            room["messages"][room["messages"].index(message)] = dict(
                message, attachments=entries
            )
            ack.update(message_id=message["id"], file_id=file_id)
        else:
            if message_id:
                message = _artifact_target(room, message_id, text, files[0])
                previous = message.get("attachments", [])
                if any(
                    f["source_url"] == text
                    and store.public(room["id"], f)["status"] == "available"
                    for f in previous
                ):
                    raise Invalid("This link already has a download.", "duplicate_file")
                previous = [f for f in previous if f["source_url"] != text]
                if len(previous) >= 20:
                    raise Invalid("Share up to 20 outputs per message.", "limit")
            else:
                message_id = append(room, None, "You", text)
                message = room["messages"][-1]
                previous = []
            ack["message_id"] = message_id
            await store.refresh(rooms.rooms)
            entries = await asyncio.to_thread(store.write, room["id"], files)
            if "message_id" in request.path_params:
                entries[0]["source_url"] = text
                ack["artifact_id"] = entries[0]["id"]
            room["messages"][room["messages"].index(message)] = dict(
                message, attachments=previous + entries
            )
        try:
            await rooms._save(room, dict(_action="room_files", payload=ack))
        except (sqlite3.Error, OSError):
            # The single statement writes the note and receipt together.
            # End any open transaction. A rollback here could discard unrelated
            # work on the shared writer, even after SQLite aborted our statement.
            await rooms.hub.db.conn.commit()
            if await _receipt(rooms, rid):
                original.update(room)
                await rooms._publish()
            elif files:
                await asyncio.to_thread(store.discard, room["id"], entries)
            raise
        original.update(room)
        await rooms._publish()
        return JSONResponse(ack, headers=HEADERS)


async def _handle(rooms: Rooms, store: Store, request: Request) -> Response:
    async with rooms.lock:
        await rooms._load()
        room = _room(rooms, request)
        if request.method == "GET":
            return await _download(rooms, store, room, request)
    if request.method == "DELETE":
        rid, text, files = await upload.confirmation(request), "", []
    else:
        if store.uploading + len(store.pending) >= 2:
            raise Invalid("Other uploads are in progress. Try again shortly.", "busy")
        store.uploading += 1
        try:
            rid, text, files = await upload.note(request, store.policy)
        finally:
            store.uploading -= 1
    # Only complete requests reach disk. Keep a strong reference until the
    # note and receipt have settled, even if the HTTP listener goes away.
    task = asyncio.create_task(_commit(rooms, store, request, rid, text, files))

    def settled(done: asyncio.Task) -> None:
        store.pending.discard(done)
        if not done.cancelled():
            done.exception()  # The client may have disconnected before the reply.

    store.pending.add(task)
    task.add_done_callback(settled)
    return await asyncio.shield(task)


async def handle(rooms: Rooms, request: Request) -> Response:
    # Accept only Request, never a FastAPI body parameter. Authenticate before
    # even starting to parse a form or a confirmation.
    try:
        _authorize(rooms, request)
        if rooms.files is None:
            raise Invalid("Room file storage is unavailable.", "unconfirmed")
        return await _handle(rooms, rooms.files, request)
    except Invalid as exc:
        code, message = exc.code or "invalid_request", str(exc)
    except (ValueError, ClientDisconnect, RecursionError):
        code, message = "invalid_request", "Check the request and retry the transfer."
    except (OSError, sqlite3.Error):
        code, message = (
            "unconfirmed",
            "Save not confirmed. Retry with the same request ID.",
        )
    return JSONResponse(
        dict(code=code, message=message),
        status_code=STATUS.get(code, 400),
        headers=HEADERS,
    )


async def sweep(rooms: Rooms) -> None:
    """Also expire dormant rooms without triggering agent recovery on startup."""
    async with rooms.lock:
        snapshots = rooms.rooms
        if not rooms.loaded:
            if not rooms.files or not await asyncio.to_thread(
                (rooms.files.root / "room-files").exists, follow_symlinks=False
            ):
                return
            conn = rooms.hub.db.conn
            if not await conn.execute_fetchall(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='room_records'"
            ):
                return
            rows = await conn.execute_fetchall(
                "SELECT body FROM room_records WHERE kind='room'"
            )
            snapshots = [json.loads(row[0]) for row in rows]
        if (
            rooms.files
            and await rooms.files.refresh(snapshots, sweep=True)
            and rooms.loaded
        ):
            await rooms._publish()


async def maintain(rooms: Rooms) -> None:
    while True:
        await asyncio.sleep(60)
        try:
            await sweep(rooms)
        except sqlite3.Error:
            logging.getLogger(__name__).warning("Room file cleanup postponed.")
