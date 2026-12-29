"""Owner copies of build outputs stay on the original message."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from test_room_files import AUTH, CLEAN_PNG, PNG, app, base, delete, post
from test_room_members import (
    call,
    change,
    frame,
    invite,
    member,
    owner,
    snapshot,
    state,
)

from server import room_file_store

ROOT = "https://github.com/org/repo/blob/main/build/"
APK = b"PK\x03\x04test-package"
LINK = ROOT + "app.apk"
IMAGE = ROOT + "first.png"


def publish(
    client: TestClient,
    room: str,
    mid: str,
    source: str = LINK,
    name: str = "app.apk",
    content: bytes = APK,
    *,
    rid: str | None = None,
    auth: bool = True,
) -> httpx.Response:
    return client.post(
        f"{base(room)}/{mid}/artifacts",
        headers=AUTH if auth else {},
        data={"request_id": rid or str(uuid4()), "source_url": source},
        files={"files": (name, content, "application/octet-stream")},
    )


def test_linked_outputs_are_owner_only_and_preserve_the_original(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with app(monkeypatch, tmp_path) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Artifacts")["room_id"]
        assert "room_artifacts" in state(ui)["features"]
        other = change(ui, "room_create", title="Elsewhere")["room_id"]
        with member(client, invite(ui, room)) as writer:
            text = (
                f"Also {ROOT}bad.exe.apk\nDownload:\n{LINK}\n![First screen]({IMAGE})"
            )
            call(writer, frame("room_post", text=text))
            (original,) = snapshot(ui, room)["messages"]
            mid = original["id"]
            assert publish(client, room, mid, auth=False).status_code == 403
            assert publish(client, other, mid).status_code == 404
            assert (
                publish(client, room, mid, ROOT + "bad.apk", "bad.apk").status_code
                == 400
            )
            assert publish(client, room, mid, LINK, "bad.apk").status_code == 400
            assert publish(client, room, mid, content=b"MZ").status_code == 400
            assert (
                post(
                    client, room, ("app.apk", APK, "application/octet-stream")
                ).status_code
                == 400
            )
            assert (
                publish(
                    client, room, mid, ROOT + "bad.exe.apk", "bad.exe.apk"
                ).status_code
                == 400
            )
            rid = str(uuid4())
            res = publish(client, room, mid, rid=rid)
            assert res.status_code == 200, res.text
            apk = res.json()["artifact_id"]
            assert publish(client, room, mid).status_code == 400
            assert (
                publish(client, room, mid, IMAGE, "first.png", PNG).status_code == 200
            )
            assert publish(client, room, mid, rid=rid).json() == res.json()
            assert (
                publish(client, room, mid, content=APK + b"2", rid=rid).status_code
                == 409
            )
            assert (
                post(
                    client, room, ("a.txt", b"hello", "text/plain"), rid=rid
                ).status_code
                == 409
            )
            (msg,) = snapshot(ui, room)["messages"]
            build, picture = msg.pop("artifacts")
            assert msg == original
            assert build["id"] == apk and build["source_url"] == LINK
            assert not build["preview"] and "digest" not in str(build)
            assert picture["preview"] and picture["source_url"] == IMAGE
            preview = base(room) + "/" + picture["id"] + "/preview"
            assert client.get(preview, headers=AUTH).content == CLEAN_PNG
            url = base(room) + "/" + apk
            result = client.get(url, headers=AUTH)
            assert result.content == APK
            assert (
                result.headers["content-disposition"]
                == 'attachment; filename="app.apk"'
            )
            assert result.headers["content-type"] == "application/octet-stream"
            assert client.get(url).status_code == 403
            assert client.get(base(other) + "/" + apk, headers=AUTH).status_code == 404
            assert client.get(url + "/preview", headers=AUTH).status_code == 410
            assert (
                client.get(
                    url, headers={**AUTH, "Origin": "https://elsewhere.invalid"}
                ).status_code
                == 403
            )
            page = call(writer, frame("room_read", after=None))
            (visible,) = page["messages"]
            assert visible["text"] == text and "artifacts" not in visible
            assert "attachments" not in visible and apk not in str(page)
            assert delete(client, url).status_code == 200
            assert client.get(url, headers=AUTH).status_code == 410
            monkeypatch.setattr(
                room_file_store, "now", lambda: datetime.now(UTC) + timedelta(days=5)
            )
            assert client.get(preview, headers=AUTH).status_code == 410
            assert (
                snapshot(ui, room)["messages"][0]["artifacts"][1]["status"] == "expired"
            )


def test_linked_output_requires_a_matching_standalone_link(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with app(monkeypatch, tmp_path) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Boundaries")["room_id"]
        change(ui, "room_note", room_id=room, text=LINK)
        with member(client, invite(ui, room)) as writer:
            call(
                writer,
                frame(
                    "room_post",
                    text=f"{LINK}?private=1\n{LINK}.exe\nhttps://other.invalid/?u={LINK}",
                ),
            )
            for m in snapshot(ui, room)["messages"]:
                assert publish(client, room, m["id"]).status_code in (400, 404)
            assert not any(m.get("artifacts") for m in snapshot(ui, room)["messages"])


def test_linked_output_needs_owner_authentication(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with app(monkeypatch, tmp_path, token="") as client, owner(client, token="") as ui:
        assert "room_artifacts" not in state(ui)["features"]
        assert (
            publish(client, str(uuid4()), str(uuid4()), auth=False).status_code == 403
        )
