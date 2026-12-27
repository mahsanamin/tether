"""Real owner and connector sockets, PTY and private connector storage."""

import argparse
import asyncio
import base64
import json
import os
import random
import time
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from PIL import Image
from starlette.testclient import WebSocketTestSession as WS
from test_room_files import CLEAN_PNG, PNG, app
from test_room_members import TOKEN, owner
from test_terminals import _next, _open, _sessions

from cli import ssh, terminal_photos
from cli.tether_term import Attachment, Connector, Zellij
from server import main, photo_store, photos
from server import protocol as P
from server.photo_store import PhotoStore

TARGET = dict(machine="desk", session="work")


def register(
    ws: WS, token: str = TOKEN, offer: object = True, machine: str = "desk"
) -> None:
    ws.send_json(
        P.frame(
            P.TERM_REGISTER,
            dict(machine=machine, token=token, backend="zellij", photos=offer),
        )
    )
    reply = ws.receive_json()
    assert reply["type"] == P.TERM_REGISTERED
    assert reply["payload"].get("photos", False) is (offer is True)
    _sessions(ws, "work")


def chunk(
    sid: str, raw: bytes = PNG, *, offset: int = 0, rid: str | None = None
) -> dict:
    return dict(
        **TARGET,
        stream=sid,
        request=rid or uuid4().hex,
        size=len(raw),
        offset=offset,
        data=base64.b64encode(raw[offset : offset + P.PHOTO_CHUNK]).decode(),
    )


def reject(ui: WS, payload: dict, code: str) -> None:
    ui.send_json(P.frame(P.TERM_PHOTO, payload))
    result = _next(ui, P.TERM_PHOTO_FAILED)["payload"]
    assert result["request"] == payload["request"] and result["code"] == code


class Echo(Zellij):
    def attach(self, session: str, rows: int, cols: int) -> Attachment:
        return Attachment(["cat"], rows, cols, None)


@pytest.mark.parametrize(
    ("token", "remote", "pdf"),
    [("", False, False), (TOKEN, True, False), ("", False, True), (TOKEN, True, True)],
)
def test_delivery_only_to_attached_computer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, token: str, remote: bool, pdf: bool
) -> None:
    home, uploads = tmp_path / "connector", tmp_path / "server"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    connector = Connector("unused", "desk", Echo("unused"))
    data = PNG
    metadata = {}
    if pdf:
        metadata = dict(filename="Private report.PDF", mime="application/pdf")
        data = b"%PDF-1.7\n".ljust(25 * 1024**2 if remote else 256, b"x")
    elif remote:
        # Even the processed image exceeds the bridge's single-frame limit.
        buf = BytesIO()
        Image.frombytes(
            "RGB", (1500, 1200), random.Random(1).randbytes(1500 * 1200 * 3)
        ).save(buf, "PNG")
        data = buf.getvalue()
    with (
        app(monkeypatch, uploads, token=token) as client,
        owner(client, token) as ui,
        owner(client, token) as other,
        client.websocket_connect("/ws/terminal") as conn,
        client.websocket_connect("/ws/terminal") as wrong,
    ):
        register(wrong, token, machine="other")
        hello = P.frame(
            P.TERM_REGISTER,
            dict(
                machine="desk",
                backend="zellij",
                projects=[],
                photos=True,
                terminal_files=pdf,
            ),
        )
        if remote:
            bridge = ssh.Bridge(
                argparse.Namespace(
                    url="unused",
                    machine="desk",
                    host="far",
                    project=[],
                    remote_bin="tether-term",
                    allow_new_terminals=False,
                )
            )
            monkeypatch.setattr(ssh, "TOKEN", token)
            assert not bridge._registration(
                P.frame(P.TERM_REGISTER, dict(machine="desk", projects=[], photos=1))
            )["payload"]["photos"]
            hello = bridge._registration(hello)
        else:
            hello["payload"]["token"] = token
        conn.send_json(hello)
        ack = conn.receive_json()["payload"]
        connector.photos.enabled = ack["photos"]
        connector.photos.files = ack.get("terminal_files", False)
        assert connector.photos.files is pdf

        class Peer:
            async def send(self, message: str) -> None:
                assert len(message.encode()) < ssh.LIMIT
                await asyncio.to_thread(conn.send_text, message)

        connector.ws = Peer()
        connector.sessions = [dict(name="work", exited=False)]
        connector.known.add("work")
        _sessions(conn, "work")
        while True:
            machines = _next(ui, P.TERM_MACHINES)["payload"]["machines"]
            if any(m["name"] == "desk" and m.get("photos") for m in machines):
                break
        machine = next(m for m in machines if m["name"] == "desk")
        assert machine["photo_days"] == 1 and P.opaque_id(machine["photo_epoch"])
        assert machine["transport"] == ("ssh" if remote else "local")
        assert machine.get("terminal_files", False) is pdf
        ui.send_json(
            P.frame(P.TERM_OPEN, dict(**TARGET, photo_epoch=machine["photo_epoch"]))
        )
        sid = _next(ui, P.TERM_OPENED)["payload"]["stream"]

        def handle(msg: dict) -> None:
            client.portal.call(connector.handle, msg)

        handle(conn.receive_json())
        try:
            assert sid in connector.streams and not connector.streams[sid].typing
            reject(other, chunk(sid), "stale")
            reject(ui, dict(chunk(sid), session="wrong"), "stale")
            reject(ui, dict(chunk(sid), machine="other"), "stale")
            if pdf:
                for name, body in (
                    ("x.exe.pdf", data[:32]),
                    ("x.bin", b"MZ"),
                    ("x.bin", PNG),
                    ("a.pdf", b"bad"),
                    ("../a", b"ok"),
                    ("x.zip", b"<svg/>"),
                ):
                    reject(
                        ui,
                        dict(chunk(sid, body), filename=name, mime=""),
                        "invalid_file",
                    )
                reject(
                    ui, dict(chunk(sid), **metadata, size=photos.MAX_INPUT + 1), "limit"
                )
                for ext, body in (
                    ("file.exe", b"ok"),
                    ("file.pdf", b"bad"),
                    ("file.bin", PNG),
                    ("file.txt", b"#!/bin/sh"),
                    ("file../x", b"bad"),
                ):
                    handle(
                        P.frame(
                            P.TERM_PHOTO,
                            dict(chunk(sid, body), extension=ext, expires=0),
                        )
                    )
                assert not connector.photos.store.path.exists()
            else:
                reject(
                    ui,
                    dict(chunk(sid, b"text"), filename="a.txt", mime=""),
                    "photos_only",
                )
            rid = uuid4().hex
            before = int(time.time())
            for offset in range(0, len(data), P.PHOTO_CHUNK):
                msg = P.frame(
                    P.TERM_PHOTO,
                    dict(chunk(sid, data, offset=offset, rid=rid), **metadata),
                )
                assert len(json.dumps(msg)) < ssh.LIMIT
                ui.send_json(msg)
                if offset + P.PHOTO_CHUNK < len(data):
                    assert _next(ui, P.TERM_PHOTO_NEXT)["payload"] == dict(
                        request=rid, stream=sid, offset=offset + P.PHOTO_CHUNK
                    )
            received = bytearray()
            while True:
                msg = conn.receive_json()
                assert msg["type"] == P.TERM_PHOTO
                assert len(json.dumps(msg).encode()) + 1 < ssh.LIMIT
                p = msg["payload"]
                assert p.keys() == P.PHOTO_FIELDS | {"expires", "extension"}
                assert p["stream"] == sid and p["request"] != rid
                if not received:
                    name = f"{p['request']}.{p['expires']}.{p['extension']}"
                    wrong.send_json(
                        P.frame(
                            P.TERM_PHOTO_READY,
                            dict(
                                **TARGET,
                                stream=sid,
                                request=p["request"],
                                path="/other/.tether-photos/" + name,
                            ),
                        )
                    )
                received.extend(P.photo_chunk(p, len(received), p["size"]))
                handle(msg)
                if len(received) == p["size"]:
                    break
                assert not (home / ".tether-photos").exists()
            response = _next(ui, P.TERM_PHOTO_READY)["payload"]
            assert response["request"] == rid and response["stream"] == sid
            assert response["machine"] == "desk" and response["session"] == "work"
            assert before + 86400 <= response["expires"] <= time.time() + 86400
            path = Path(response["path"])
            assert path == home / ".tether-photos" / name
            assert path.read_bytes() == received
            assert path.stat().st_mode & 0o777 == 0o600
            assert path.parent.stat().st_mode & 0o777 == 0o700
            if pdf:
                assert received == data and path.name.endswith(".file.pdf")
                assert "Private" not in name
            else:
                assert received != data
                with Image.open(path) as decoded:
                    decoded.load()
                    assert decoded.size == ((1500, 1200) if remote else (1, 1))
            if remote:
                assert len(received) > ssh.LIMIT
            elif not pdf:
                assert received == CLEAN_PNG
            assert not list(uploads.iterdir())
            assert not connector.streams[sid].typing
            # The other browser sees machine changes only. No path broadcast.
            other.send_json(P.frame(P.TERM_LIST))
            for _ in range(12):
                event = other.receive_json()
                assert event["type"] == P.TERM_MACHINES
                if any(
                    m.get("photos") and m["name"] == "desk"
                    for m in event["payload"]["machines"]
                ):
                    break
            other.send_json(P.frame(P.TERM_LIST))
            assert other.receive_json()["type"] == P.TERM_MACHINES
            ui.send_json(P.frame(P.TERM_PHOTO, chunk(sid, data, rid=rid)))
            ui.send_json(P.frame(P.TERM_CLOSE, {"stream": sid}))
            assert conn.receive_json()["type"] == P.TERM_DETACH
            assert list(path.parent.iterdir()) == [path]
        finally:
            client.portal.call(connector._detach, sid)


@pytest.mark.parametrize("offer", [1, "true", None, False])
def test_old_or_disabled_connector(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, offer: object
) -> None:
    with (
        app(monkeypatch, tmp_path) as client,
        owner(client) as ui,
        client.websocket_connect("/ws/terminal") as conn,
    ):
        register(conn, offer=offer)
        while not _next(ui, P.TERM_MACHINES)["payload"]["machines"][0]["reported"]:
            pass
        sid = _open(ui, conn)
        reject(ui, chunk(sid), "stale")
        ui.send_json(P.frame(P.TERM_CLOSE, dict(stream=sid)))
        assert conn.receive_json()["type"] == P.TERM_DETACH


def test_transfer_refusals_and_stale_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "MAX_BYTES", 1024 * 1024)
    with (
        app(monkeypatch, tmp_path) as client,
        owner(client) as ui,
        client.websocket_connect("/ws/terminal") as conn,
    ):
        register(conn)
        while not _next(ui, P.TERM_MACHINES)["payload"]["machines"][0]["reported"]:
            pass
        sid = _open(ui, conn)
        for patch in (
            dict(path="/tmp/x"),
            dict(data="????"),
            dict(data=[]),
            dict(offset=True),
            dict(offset=2),
            dict(size=1),
        ):
            reject(ui, dict(chunk(sid), **patch), "invalid")
        reject(ui, dict(chunk(sid), size=1024 * 1024 + 1), "limit")
        reject(ui, chunk(sid, b"fake"), "invalid")
        raw = b"x" * (P.PHOTO_CHUNK + 1)
        first = chunk(sid, raw)
        ui.send_json(P.frame(P.TERM_PHOTO, first))
        _next(ui, P.TERM_PHOTO_NEXT)
        reject(ui, chunk(sid), "busy")
        reject(ui, first, "invalid")
        for name in ("$(id)", "test\nls", "..", "file;return"):
            ui.send_json(P.frame(P.TERM_PHOTO, chunk(sid)))
            offer = conn.receive_json()["payload"]
            mocked = f"/{name}/.tether-photos/{offer['request']}.{offer['expires']}.png"
            conn.send_json(
                P.frame(
                    P.TERM_PHOTO_READY,
                    dict(**TARGET, stream=sid, request=offer["request"], path=mocked),
                )
            )
            assert _next(ui, P.TERM_PHOTO_FAILED)["payload"]["code"] == "unconfirmed"
        ui.send_json(P.frame(P.TERM_PHOTO, chunk(sid)))
        old = conn.receive_json()["payload"]
        ui.send_json(P.frame(P.TERM_CLOSE, dict(stream=sid)))
        assert conn.receive_json()["type"] == P.TERM_DETACH
        assert _next(ui, P.TERM_PHOTO_FAILED)["payload"]["code"] == "stale"
        _next(ui, P.TERM_CLOSED)
        conn.send_json(P.frame(P.TERM_PHOTO_READY, dict(**old, path="/tmp/late")))
        _sessions(conn, "room-0123456789abcdef")
        assert ui.receive_json()["type"] == P.TERM_MACHINES
        reject(ui, chunk(sid), "stale")
        progress = _open(ui, conn, session="room-0123456789abcdef")
        reject(ui, dict(chunk(progress), session="room-0123456789abcdef"), "stale")
        assert not main.hub.term.photos.pending


def test_connector_rechecks_and_cleans_while_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(terminal_photos, "SWEEP_SECONDS", 0.01)
    c = Connector("unused", "desk", Echo("unused"))
    store = c.photos.store
    folder = store.path
    folder.mkdir(mode=0o700)
    old = folder / f"{uuid4().hex}.1.png"
    document = folder / f"{uuid4().hex}.1.file.pdf"
    unrelated = folder / f"{uuid4().hex}.1.pdf"
    later = folder / f"{uuid4().hex}.2.jpg"
    temp = folder / f"{uuid4().hex}.0.png.part"
    other = folder / "personal.jpg"
    keep = folder / f"{uuid4().hex}.0.png"
    for path in (old, temp, other, keep, document, unrelated):
        path.write_bytes(CLEAN_PNG)
    os.utime(temp, (1, 1))

    async def offline() -> None:
        assert not old.exists() and not temp.exists() and not document.exists()
        assert unrelated.exists()
        later.write_bytes(CLEAN_PNG)
        async with asyncio.timeout(3):
            while later.exists():
                await asyncio.sleep(0.01)
        assert keep.exists() and other.exists()

    monkeypatch.setattr(c, "_connect", offline)
    asyncio.run(c.run())
    assert not c.photos.enabled
    for body in (b"not an image", PNG):
        with pytest.raises(ValueError):
            photos.verify(body, "png")
    assert photo_store.expired(1) and not photo_store.expired(0)


def test_private_storage_never_follows_links(tmp_path: Path) -> None:
    store = PhotoStore(tmp_path, ".tether-photos")
    outside = tmp_path / "outside"
    outside.mkdir(mode=0o700)
    name = f"{uuid4().hex}.0.png"
    store.path.symlink_to(outside)
    with pytest.raises(OSError):
        store.write(name, CLEAN_PNG)
    store.path.unlink()
    store.path.mkdir(mode=0o700)
    target = outside / "private"
    target.write_bytes(b"original")
    (store.path / name).symlink_to(target)
    with pytest.raises(FileExistsError):
        store.write(name, CLEAN_PNG)
    store.sweep()
    assert target.read_bytes() == b"original"
    assert sorted(store.path.iterdir()) == [store.path / name]
