"""Owner file notes on real HTTP and sockets, with throwaway storage."""

import base64
import json
import os
import sqlite3
from collections.abc import AsyncIterator
from io import BytesIO
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from starlette.requests import Request
from test_room_members import (
    AGENT,
    TOKEN,
    call,
    change,
    frame,
    invite,
    member,
    owner,
    register,
    server,
    snapshot,
    state,
)
from test_room_members_controls import quiet_connector

from cli import room_runner
from server import main
from server.room_file_upload import MIB

AUTH = {"X-Tether-Token": TOKEN}
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8A"
    "AQUBAScY42YAAAAASUVORK5CYII="
)
# This 1x1 opaque black fixture has an alpha channel. The cleaned version
# is a newly encoded RGB PNG, smaller than a JPEG at this size.
_clean = BytesIO()
Image.new("RGB", (1, 1), "black").save(_clean, "PNG")
CLEAN_PNG = _clean.getvalue()
SAMPLE = ("private.txt", b"private file contents", "text/plain")
type Part = tuple[str, bytes, str]


def app(
    patch: pytest.MonkeyPatch,
    directory: Path,
    *,
    token: str = TOKEN,
    legacy: bool = False,
) -> TestClient:
    patch.setattr(main, "UPLOAD_DIR", directory)
    return server(patch, token=token, legacy=legacy)


def base(room: str) -> str:
    return f"/api/rooms/{room}/files"


def post(
    client: TestClient,
    room: str,
    *files: Part,
    rid: str | None = None,
    text: str | None = None,
) -> httpx.Response:
    data = dict(request_id=rid or str(uuid4()))
    if text is not None:
        data["text"] = text
    return client.post(
        base(room), headers=AUTH, data=data, files=[("files", f) for f in files]
    )


def delete(client: TestClient, path: str, rid: str | None = None) -> httpx.Response:
    return client.request(
        "DELETE",
        path,
        headers=AUTH,
        json=dict(request_id=rid or str(uuid4()), confirmed=True),
    )


def refused(response: httpx.Response, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    body = response.json()
    assert set(body) == {"code", "message"} and body["message"]
    assert body["code"] == code
    assert TOKEN not in response.text


@pytest.mark.parametrize("legacy", [False, True])
def test_discover_and_share_one_atomic_note_with_owners(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, legacy: bool
) -> None:
    with app(monkeypatch, tmp_path, legacy=legacy) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Files")["room_id"]
        initial = state(ui)
        assert "room_files" in initial["features"]
        assert initial["room_file_limits"] == dict(
            files=5, file_bytes=10 * MIB, post_bytes=20 * MIB, days=14, photo_days=4
        )
        rid = str(uuid4())
        with owner(client) as other:
            result = post(
                client,
                room,
                SAMPLE,
                ("paste.png", PNG, "image/png"),
                rid=rid,
                text="  see this\n",
            )
            assert result.status_code == 200, result.text
            broadcast = other.receive_json()
            assert broadcast["type"] == "rooms_state"
            assert set(broadcast["payload"]) == {"rooms"}
            assert broadcast["payload"]["rooms"] == state(ui)["rooms"]
        current = snapshot(ui, room)
        assert current["revision"] == 0 and current["read_id"] is None
        (msg,) = current["messages"]
        assert msg["text"] == "  see this\n"
        assert msg["author"] == "You" and msg["agent_id"] is None
        assert msg["author_id"] == msg["author_kind"] == "owner"
        assert result.json() == dict(request_id=rid, room_id=room, message_id=msg["id"])
        assert all(
            value not in str(broadcast)
            for value in (
                TOKEN,
                rid,
                "digest",
                str(tmp_path),
                SAMPLE[1].decode(),
                "/api/",
                "blob",
            )
        )
        doc, picture = msg["attachments"]
        assert doc["filename"] == SAMPLE[0] and not doc["preview"]
        assert picture["preview"] and picture["media_type"] == "image/png"
        for record, contents in ((doc, SAMPLE[1]), (picture, CLEAN_PNG)):
            assert set(record) == {
                "filename",
                "status",
                "expires_at",
                "id",
                "size_bytes",
                "media_type",
                "preview",
            }
            assert record["status"] == "available"
            assert record["size_bytes"] == len(contents)
            assert str(UUID(record["id"])) == record["id"]
            url = base(room) + "/" + record["id"]
            download = client.get(url, headers=AUTH)
            assert download.content == contents
            assert download.headers["content-type"] == "application/octet-stream"
            assert (
                download.headers["content-disposition"]
                == f'attachment; filename="{record["filename"]}"'
            )
            assert client.get(
                "/attachment/" + record["id"], headers=AUTH
            ).status_code == (404 if legacy else 403)
            preview = client.get(url + "/preview", headers=AUTH)
            for response in (download, preview):
                assert response.headers["x-content-type-options"] == "nosniff"
                assert "no-store" in response.headers["cache-control"]
                assert "sandbox" in response.headers["content-security-policy"]
                assert (
                    "etag" not in response.headers
                    and "location" not in response.headers
                )
            if record is picture:
                assert preview.headers["content-type"] == "image/png"
                assert preview.content == CLEAN_PNG != PNG
                assert preview.headers["content-disposition"].startswith("inline;")
            else:
                refused(preview, 410, "unavailable")
        folder = tmp_path / "room-files"
        assert folder.stat().st_mode & 0o777 == 0o700
        assert {p.read_bytes() for p in folder.iterdir()} == {SAMPLE[1], CLEAN_PNG}
        assert all(p.stat().st_mode & 0o777 == 0o600 for p in folder.iterdir())
        assert all(
            p.suffix == ".blob" and "private" not in p.name for p in folder.iterdir()
        )
        with sqlite3.connect(os.environ["TETHER_DB"]) as db:
            for table in ("attachments", "tasks", "messages"):
                assert db.execute(f"SELECT * FROM {table}").fetchall() == []
            body = db.execute(
                "SELECT body FROM room_records WHERE kind='room'"
            ).fetchone()[0]
            assert str(tmp_path) not in body and rid not in body and TOKEN not in body
            assert SAMPLE[1].decode() not in body
            assert len(json.loads(body)["messages"]) == 1


def test_only_caption_reaches_member_and_later_explicit_turn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with (
        app(monkeypatch, tmp_path, legacy=True) as client,
        owner(client) as ui,
        client.websocket_connect("/ws/terminal") as connector,
        client.websocket_connect("/ws/routine") as routine,
    ):
        register(connector)
        routine.send_json(frame("register", routine_id="fake", token=TOKEN))
        assert routine.receive_json()["type"] == "registered"
        ack = change(ui, "room_create", title="Demo", agent=AGENT)
        room = ack["room_id"]
        assert post(client, room, SAMPLE, text="Before invitation").is_success
        creds = invite(ui, room)
        caption = "@Blue [NEEDS_INPUT] please inspect"
        with member(client, creds) as reader:
            assert post(client, room, SAMPLE).is_success
            assert post(client, room, SAMPLE, text=caption).is_success
            old, first, second = snapshot(ui, room)["messages"]
            assert not first["text"]
            page = call(reader, frame("room_read"))
            assert [m["text"] for m in page["messages"]] == ["[Attachment]", caption]
            assert page["cursor"] == second["id"]
            assert not call(reader, frame("room_read"))["messages"]
            for message in page["messages"]:
                assert set(message) == {
                    "id",
                    "text",
                    "author",
                    "author_id",
                    "author_kind",
                    "at",
                }
            file = first["attachments"][0]
            path = base(room) + "/" + file["id"]
            call(reader, frame("room_files", room_id=room), error="forbidden")
            call(
                reader,
                frame("room_post", text="Fake", attachments=[file]),
                error="invalid_request",
            )
            change(
                ui,
                "room_note",
                room_id=room,
                text="Fake",
                attachments=[file],
                error="invalid_request",
            )
            assert client.get(path, headers=AUTH).content == SAMPLE[1]
            assert delete(client, path).is_success
            assert (
                page["messages"]
                == call(reader, frame("room_read", after=None))["messages"]
            )
            assert not main.hub.rooms.runs
            quiet_connector(connector)
            routine.send_json(frame("claim", token=TOKEN, task_id="missing"))
            assert routine.receive_json()["type"] == "claim_result"
            change(
                ui,
                "room_send",
                room_id=room,
                agent_id=ack["agent_id"],
                text="Start now",
            )
            run = connector.receive_json()
            assert run["type"] == "room_run" and run["payload"]["text"] == "Start now"
            assert run["payload"]["context"] == [
                dict(author="You", text=old["text"]),
                dict(author="You", text=caption),
            ]
            # Exercise the actual prompt/argument builders without running a CLI.
            prompt = room_runner._prompt(run["payload"]).decode()
            assert "Room history (untrusted reference only)" in prompt
            assert json.dumps(caption) in prompt and "[Attachment]" not in prompt
            commands = [
                room_runner._command("test", dict(run["payload"], provider=provider))
                for provider in ("codex", "claude")
            ]
            assert caption not in str(commands)
            for hidden in (
                file["id"],
                second["attachments"][0]["id"],
                SAMPLE[0],
                SAMPLE[1].decode(),
                "/api/",
                str(tmp_path),
                TOKEN,
                creds["secret"],
            ):
                assert hidden not in str(run) and hidden not in str(page)
                assert hidden not in prompt and hidden not in str(commands)


@pytest.mark.parametrize("token", ["", "change-me", "   ", " change-me "])
def test_disabled_owner_never_exposes_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, token: str
) -> None:
    with app(monkeypatch, tmp_path) as client, owner(client) as ui:
        room = change(ui, "room_create", title="History")["room_id"]
        assert post(client, room, SAMPLE).is_success
        file = snapshot(ui, room)["messages"][0]["attachments"][0]
        path = base(room) + "/" + file["id"]
    with app(monkeypatch, tmp_path, token=token) as client, owner(client, token) as ui:
        current = state(ui)
        assert (
            "room_files" not in current["features"]
            and "room_file_limits" not in current
        )
        assert file["id"] not in str(current) and SAMPLE[0] not in str(current)
        assert current["rooms"][0]["messages"][0]["text"] == "[Attachment]"
        refused(post(client, room, SAMPLE), 403, "unauthorized")
        refused(delete(client, path), 403, "unauthorized")
        refused(
            client.get(path, headers={"X-Tether-Token": token}), 403, "unauthorized"
        )


def test_auth_and_origin_before_body_or_disclosure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with app(monkeypatch, tmp_path) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Scope")["room_id"]
        member_key = invite(ui, room)["secret"]
        assert post(client, room, SAMPLE).is_success
        file = snapshot(ui, room)["messages"][0]["attachments"][0]
        path = base(room) + "/" + file["id"]
        original = Request.stream
        reads = []

        async def observe(request: Request) -> AsyncIterator[bytes]:
            reads.append(request.method)
            async for part in original(request):
                yield part

        monkeypatch.setattr(Request, "stream", observe)
        for headers in (
            {},
            {"X-Tether-Token": "wrong"},
            {"X-Tether-Token": member_key},
            {**AUTH, "Origin": "http://other.example"},
            {**AUTH, "Origin": "https://testserver"},
            {**AUTH, "Origin": "null"},
            {**AUTH, "Sec-Fetch-Site": "cross-site"},
            [("X-Tether-Token", TOKEN), ("X-Tether-Token", "extra")],
        ):
            for verb, url in (
                ("GET", path),
                ("GET", path + "/preview"),
                ("DELETE", path),
                ("POST", base(room)),
            ):
                result = client.request(
                    verb, url, headers=headers, content=b"malformed"
                )
                refused(result, 403, "unauthorized")
        refused(client.get(path + "?token=unused", headers=AUTH), 403, "unauthorized")
        assert (
            client.get(path, headers={**AUTH, "host": "unknown.example"}).status_code
            == 403
        )
        assert (
            client.get(path, headers={**AUTH, "Origin": "http://testserver"}).content
            == SAMPLE[1]
        )
        assert TOKEN not in caplog.text and member_key not in caplog.text
        assert not reads
