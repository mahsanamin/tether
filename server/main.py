"""tether FastAPI app: a private bridge between you and your Claude routines.

Serves the chat UI and a WebSocket hub. tether runs no LLM: it persists and
streams messages, and hands routines the raw message + context. See AGENTS.md
and docs/ai-rules/01-guardrails.md.
"""

import asyncio
import os
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import (
    FastAPI,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.formparsers import MultiPartException

from server import config as config_mod
from server import (
    photos,
    room_attach,
    room_files,
    room_members_ws,
    session_chat,
    tailscale,
    uploads,
)
from server import protocol as P
from server.chat_photos import ChatPhotos
from server.db import Database
from server.hosts import TrustedHostGuard
from server.hub import Hub
from server.room_file_store import Store as RoomFileStore
from server.room_file_types import InvalidFile

ROOT = config_mod.home()
WEB_DIR = config_mod.web_dir()
DB_PATH = Path(os.environ.get("TETHER_DB") or (ROOT / "tether.db"))

CFG = config_mod.load(ROOT)
HOST = CFG["server"]["bind"]
PORT = CFG["server"]["port"]
AUTH_TOKEN = CFG["server"]["auth_token"]
TAILSCALE = "tailscale" in CFG["server"]
_upload = Path(CFG["uploads"]["dir"])
UPLOAD_DIR = _upload if _upload.is_absolute() else (ROOT / _upload)
MAX_BYTES = CFG["uploads"]["max_mb"] * 1024 * 1024

db = Database(DB_PATH)
hub = Hub(db)
hub.legacy = CFG["server"]["legacy_routines"] is True
hub.auth_token = AUTH_TOKEN
if TAILSCALE:
    serve = CFG["server"]["tailscale"]
    hub.rooms.serve_host = serve["host"]
    if serve.get("shared_owner_join") is True and not config_mod.auth_required(
        AUTH_TOKEN
    ):
        hub.rooms.shared_owner_logins = frozenset(
            map(session_chat.login_digest, serve["allowed_logins"])
        )
hub.voice_provider = CFG["voice"]["provider"]


@asynccontextmanager
async def lifespan(app: FastAPI):
    # An installed copy may be starting for the first time, with no data folder.
    await asyncio.to_thread(DB_PATH.parent.mkdir, 0o700, True, True)
    for warning in config_mod.validate(CFG, UPLOAD_DIR):
        print(f"[tether] WARNING: {warning}")
    await db.connect()
    tasks = []
    try:
        # A static mount would bypass every file authorization check.
        hub.rooms.files = None
        hub.chat_photos = None
        hub.term.photos.limit = min(MAX_BYTES, photos.MAX_INPUT)
        hub.term.photos.days = CFG["uploads"]["terminal_photo_days"]
        if not (await asyncio.to_thread(UPLOAD_DIR.resolve)).is_relative_to(WEB_DIR):
            hub.rooms.files = RoomFileStore(
                UPLOAD_DIR, MAX_BYTES, CFG["uploads"]["room_photo_days"]
            )
            hub.chat_photos = ChatPhotos(
                db, UPLOAD_DIR, CFG["uploads"]["chat_photo_days"]
            )
            await hub.chat_photos.sweep()
            tasks.append(asyncio.create_task(hub.chat_photos.maintain()))
            await room_files.sweep(hub.rooms)
            tasks.append(asyncio.create_task(room_files.maintain(hub.rooms)))
        if hub.legacy:
            tasks.append(asyncio.create_task(hub.watchdog()))
        yield
    finally:
        for task in tasks:
            task.cancel()
        if hub.rooms.files:
            tasks.extend(hub.rooms.files.pending)
        await asyncio.gather(*tasks, return_exceptions=True)
        await db.close()


app = FastAPI(title="tether", lifespan=lifespan)
if not TAILSCALE:
    app.add_middleware(
        TrustedHostGuard, allowed=CFG["server"].get("allowed_hosts") or []
    )


@app.middleware("http")
async def no_cache_assets(request: Request, call_next):
    """Make the UI shell revalidate every load. Browsers heuristically cache
    .css/.js without a Cache-Control header, which served a stale stylesheet; this
    forces a conditional check (ETag -> 304 when unchanged, fresh when changed) so
    a deploy is always picked up. The assets are tiny and local, so the cost is
    negligible."""
    path = request.url.path
    if re.fullmatch(
        r"/api/rooms/[^/]+/files(?:/[^/]+(?:/(?:preview|artifacts))?)?", path
    ):
        return await call_next(request)
    if not hub.legacy and path.startswith(("/api/", "/upload", "/attachment/")):
        return JSONResponse({"detail": "Legacy routines disabled"}, status_code=403)
    response = await call_next(request)
    if path == "/" or path.endswith(
        (".html", ".js", ".css", ".svg", ".webmanifest", ".ico", ".png")
    ):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response


def _rest_authed(request: Request) -> bool:
    """REST auth gate for sensitive endpoints (open unless a real token is set)."""
    if not config_mod.auth_required(AUTH_TOKEN):
        return True
    return request.headers.get("x-tether-token") == AUTH_TOKEN


def _clean_params(raw) -> list:
    """Sanitize a widget's ask-on-click param spec. Each entry is a plain
    {key, label, default, required} of simple values; the key matches a {{key}}
    placeholder in the command. `required` (default False) makes the client refuse
    to run until the field is filled. tether only stores this; the client fills,
    validates, and substitutes it."""
    out = []
    seen = set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key", "")).strip()
        if not re.fullmatch(r"\w+", key) or key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "key": key,
                "label": str(item.get("label", key))[:80],
                "default": str(item.get("default", ""))[:2000],
                "required": bool(item.get("required", False)),
            }
        )
    return out


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/rooms/{room_id}/files")
@app.post("/api/rooms/{room_id}/files/{message_id}/artifacts")
@app.get("/api/rooms/{room_id}/files/{file_id}")
@app.get("/api/rooms/{room_id}/files/{file_id}/preview")
@app.delete("/api/rooms/{room_id}/files/{file_id}")
async def room_file(request: Request) -> Response:
    return await room_files.handle(hub.rooms, request)


@app.get("/api/widgets")
async def list_widgets(request: Request):
    if not _rest_authed(request):
        return JSONResponse({"error": "unauthorized"}, status_code=403)
    return await db.list_widgets()


@app.post("/api/widgets")
async def create_widget(request: Request, body: dict):
    if not _rest_authed(request):
        return JSONResponse({"error": "unauthorized"}, status_code=403)
    name = (body or {}).get("name", "").strip()
    command = (body or {}).get("command", "").strip()
    if not name or not command:
        return JSONResponse({"error": "name and command required"}, status_code=400)
    widget = await db.create_widget(
        name, command, _clean_params((body or {}).get("params"))
    )
    await hub.broadcast_widgets()
    return widget


@app.put("/api/widgets/{widget_id}")
async def update_widget(request: Request, widget_id: str, body: dict):
    if not _rest_authed(request):
        return JSONResponse({"error": "unauthorized"}, status_code=403)
    name = (body or {}).get("name", "").strip()
    command = (body or {}).get("command", "").strip()
    if not name or not command:
        return JSONResponse({"error": "name and command required"}, status_code=400)
    widget = await db.update_widget(
        widget_id, name, command, _clean_params((body or {}).get("params"))
    )
    if widget is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    await hub.broadcast_widgets()
    return widget


@app.delete("/api/widgets/{widget_id}")
async def delete_widget(request: Request, widget_id: str):
    if not _rest_authed(request):
        return JSONResponse({"error": "unauthorized"}, status_code=403)
    await db.delete_widget(widget_id)
    await hub.broadcast_widgets()
    return {"ok": True}


@app.get("/api/status")
async def status() -> dict:
    return await hub.get_status()


@app.get("/api/dirs")
async def list_dirs(request: Request, path: str | None = Query(default=None)):
    """List subdirectories of a host path so the UI can pick a folder. Returns
    directory names only (no file contents, no file reads). Gated by the auth
    token when auth is enabled."""
    if config_mod.auth_required(AUTH_TOKEN):
        if request.headers.get("x-tether-token") != AUTH_TOKEN:
            return JSONResponse({"error": "unauthorized"}, status_code=403)
    base = Path(path).expanduser() if path else Path.home()
    try:
        base = base.resolve()
    except Exception:
        return JSONResponse({"error": "bad path"}, status_code=400)
    if not base.is_dir():
        return JSONResponse({"error": "not a directory"}, status_code=400)
    dirs: list[str] = []
    try:
        # non-hidden folders first, then dotfolders; each alphabetical
        ordered = sorted(
            base.iterdir(), key=lambda p: (p.name.startswith("."), p.name.lower())
        )
        for entry in ordered:
            try:
                if entry.is_dir():
                    dirs.append(entry.name)
            except OSError:
                continue
            if len(dirs) >= 1000:
                break
    except PermissionError:
        return JSONResponse(
            {"error": "permission denied", "path": str(base)}, status_code=403
        )
    parent = str(base.parent) if base.parent != base else None
    return {"path": str(base), "parent": parent, "dirs": dirs}


_cmd_cache: dict = {"ts": 0.0, "cmds": []}


def _scan_path_commands() -> list[str]:
    found: set[str] = set()
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if not d:
            continue
        try:
            for name in os.listdir(d):
                full = os.path.join(d, name)
                if os.path.isfile(full) and os.access(full, os.X_OK):
                    found.add(name)
        except OSError:
            continue
    return sorted(found)


@app.get("/api/commands")
async def list_commands(request: Request, q: str | None = Query(default=None)):
    """Command names for the /c picker. Prefers the list the connected routine
    reported (executable files + shell functions + aliases, the full surface it
    can actually run); falls back to a PATH-file scan (cached 60s) when no routine
    has supplied one. tether never runs a shell to build this. Token-gated when
    auth is enabled."""
    if config_mod.auth_required(AUTH_TOKEN):
        if request.headers.get("x-tether-token") != AUTH_TOKEN:
            return JSONResponse({"error": "unauthorized"}, status_code=403)
    cmds = hub.routine_commands
    if not cmds:
        now = time.monotonic()
        if not _cmd_cache["cmds"] or now - _cmd_cache["ts"] > 60:
            _cmd_cache["cmds"] = await asyncio.to_thread(_scan_path_commands)
            _cmd_cache["ts"] = now
        cmds = _cmd_cache["cmds"]
    if q:
        ql = q.lower()
        cmds = [c for c in cmds if c.lower().startswith(ql)]
    return {"commands": cmds[:5000]}


@app.get("/api/sessions")
async def list_sessions() -> list[dict]:
    return await db.list_sessions()


@app.post("/api/sessions")
async def create_session(body: dict | None = None) -> dict:
    session = await db.create_session((body or {}).get("title", "New chat"))
    await hub.broadcast_sessions()
    return session


@app.patch("/api/sessions/{session_id}")
async def rename_session(session_id: str, body: dict) -> dict:
    await db.rename_session(session_id, (body or {}).get("title", "New chat"))
    await hub.broadcast_sessions()
    return {"ok": True}


@app.delete("/api/sessions/{session_id}")
async def delete_session(session_id: str) -> dict:
    await db.delete_session(session_id)
    await hub.broadcast_sessions()
    return {"ok": True}


async def _enrich(msgs: list[dict]) -> list[dict]:
    for m in msgs:
        m["attachments"] = await hub._attachments_payload(m["id"], history=True)
    return msgs


@app.get("/api/sessions/{session_id}/messages")
async def session_messages(
    session_id: str,
    after: str | None = Query(default=None),
    limit: int = Query(default=0),
) -> list[dict]:
    """Full history, the last `limit` messages, or messages after an ISO
    timestamp (incremental read for a routine following a chat by reference)."""
    if after:
        msgs = await db.get_messages_after(session_id, after)
    elif limit and limit > 0:
        msgs = await db.get_recent_messages(session_id, limit)
    else:
        msgs = await db.get_messages(session_id)
    return await _enrich(msgs)


@app.post("/api/sessions/{session_id}/reply")
async def post_reply(session_id: str, body: dict) -> dict:
    """A routine replies into a chat by its reference (no socket needed)."""
    msg = await hub.append_routine_reply(session_id, (body or {}).get("content", ""))
    return {"ok": True, "message_id": msg["id"]}


@app.post("/upload")
async def upload(request: Request) -> Response:
    if hub.uploading >= 2:
        return JSONResponse({"error": "other uploads in progress"}, status_code=429)
    hub.uploading += 1
    try:
        if not hub.chat_photos:
            raise OSError
        limit = min(MAX_BYTES, photos.MAX_INPUT)
        data, name, mime, requested = await uploads.receive(request, limit)
        kind, name, mime = await asyncio.to_thread(
            uploads.classify, data, name, mime, requested
        )
        if kind == "audio":
            dest = await asyncio.to_thread(uploads.save_audio, UPLOAD_DIR, name, data)
            att = await db.create_attachment(kind, str(dest), mime, len(data))
        else:
            att = await hub.chat_photos.save(
                data, limit, name if kind == "file" else None
            )
    except OverflowError:
        return JSONResponse({"error": "file too large"}, status_code=413)
    except InvalidFile as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except (ValueError, MultiPartException):
        return JSONResponse({"error": photos.INVALID}, status_code=400)
    except OSError:
        return JSONResponse({"error": "storage unavailable"}, status_code=503)
    finally:
        hub.uploading -= 1
    return JSONResponse(
        {
            "attachment_id": att["id"],
            "kind": att["kind"],
            "mime": att["mime"],
            "bytes": att["bytes"],
            **({"filename": name} if kind == "file" else {}),
        }
    )


@app.get("/attachment/{attachment_id}")
async def get_attachment(attachment_id: str):
    att = await db.get_attachment(attachment_id)
    if not att:
        return JSONResponse({"error": "not found"}, status_code=404)
    headers = {
        "Content-Security-Policy": "default-src 'none'; sandbox",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store",
        "Cross-Origin-Resource-Policy": "same-origin",
    }
    if att["photo_expires"] is not None:
        data = hub.chat_photos and await asyncio.to_thread(hub.chat_photos.read, att)
        if data is None:
            return JSONResponse({"error": "attachment unavailable"}, status_code=410)
        if att["filename"]:
            headers["Content-Disposition"] = f'attachment; filename="{att["filename"]}"'
            return Response(
                data, media_type="application/octet-stream", headers=headers
            )
        return Response(data, media_type=att["mime"], headers=headers)
    if att["mime"] in uploads.INLINE_MIMES:
        return FileResponse(att["path"], media_type=att["mime"], headers=headers)
    # Unknown/unsafe type: force a download so the browser never renders it inline.
    headers["Content-Disposition"] = "attachment"
    return FileResponse(
        att["path"], media_type="application/octet-stream", headers=headers
    )


def _cross_site(ws: WebSocket) -> bool:
    """True when a browser page from another site opened this socket. Browsers do
    not apply the same-origin rule to WebSockets, so without this any web page
    you visit could talk to tether on 127.0.0.1. Browsers always send Origin;
    routines and connectors send none, and are let through to the token check."""
    origin = ws.headers.get("origin")
    if not origin:
        return False
    return urlparse(origin).netloc.lower() != (ws.headers.get("host") or "").lower()


@app.websocket("/ws/ui")
async def ws_ui(ws: WebSocket) -> None:
    if _cross_site(ws):
        await ws.close(code=1008)
        return
    await hub.ui_connect(ws)
    try:
        while True:
            data = await ws.receive_json()
            await hub.ui_message(ws, data)
    except WebSocketDisconnect:
        await hub.ui_disconnect(ws)
    except Exception:
        await hub.ui_disconnect(ws)


@app.websocket("/ws/room-member")
async def ws_room_member(ws: WebSocket) -> None:
    if _cross_site(ws) or ws.scope.get("query_string"):
        await ws.close(code=1008)
        return
    await room_members_ws.serve(hub.rooms, ws)


@app.websocket("/ws/routine")
async def ws_routine(ws: WebSocket) -> None:
    if not hub.legacy or _cross_site(ws):
        await ws.close(code=1008)
        return
    await hub.routine_connect(ws)
    try:
        while True:
            data = await ws.receive_json()
            await hub.routine_message(ws, data)
    except WebSocketDisconnect:
        await hub.routine_disconnect(ws)
    except Exception:
        await hub.routine_disconnect(ws)


@app.websocket("/ws/terminal")
async def ws_terminal(ws: WebSocket) -> None:
    """A terminal connector (tether-term) on some machine. tether only relays its
    frames to and from the browser; see server/terminals.py."""
    if _cross_site(ws):
        await ws.close(code=1008)
        return
    await ws.accept()
    try:
        # The first frame must be a register, and soon: an idle or unknown
        # socket is closed rather than left open.
        data = await asyncio.wait_for(ws.receive_json(), timeout=10)
        if isinstance(data, dict) and data.get("type") == P.PAIR_MANAGER:
            await hub.pairs.serve(ws, data)
            return
        if not isinstance(data, dict) or data.get("type") != P.TERM_REGISTER:
            await ws.close(code=1008)
            return
        payload = data.get("payload")
        if not isinstance(payload, dict):
            await ws.close(code=1008)
            return
        if {"pair_id", "pair_ticket"} & payload.keys() and not hub.pairs.bridge(
            ws, payload
        ):
            await ws.close(code=1008)
            return
        while True:
            if not isinstance(data, dict):
                await ws.close(code=1008)
                return
            if data.get("type") == P.TERM_SESSION_RESULT:
                payload = data.get("payload")
                if ws in hub.term.by_ws and isinstance(payload, dict):
                    await room_attach.result(hub.rooms, ws, payload)
            elif data.get("type") == "room_event":
                payload = data.get("payload")
                if ws in hub.term.by_ws and isinstance(payload, dict):
                    await hub.rooms.event(ws, payload)
            else:
                await hub.term.connector_message(ws, data, hub.term_token_ok)
                if ws not in hub.term.by_ws:
                    return
            data = await ws.receive_json()
    except (WebSocketDisconnect, TimeoutError, ValueError):
        pass
    finally:
        if ws in hub.term.by_ws:
            try:
                await hub.rooms.disconnect(ws)
            finally:
                await hub.term.connector_disconnect(ws)


# The static UI shell is mounted last so explicit routes win.
app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")

# Register last so login and path stripping precede even the HTTP middleware.
if TAILSCALE:
    app.add_middleware(tailscale.TailscaleGuard, server=CFG["server"], web=WEB_DIR)


def run() -> None:
    """Entry point for `uv run tether`."""
    import uvicorn

    # h11 preserves the complete request target for the private prefix check.
    uvicorn.run(
        "server.main:app",
        host=HOST,
        port=PORT,
        proxy_headers=not TAILSCALE,
        http="h11" if TAILSCALE else "auto",
        access_log=not TAILSCALE,
    )
