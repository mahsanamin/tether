"""Exercise the same image and retention rules across the three destinations."""

import os
import sqlite3
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from PIL import Image, PngImagePlugin
from test_room_files import AUTH, CLEAN_PNG, PNG, SAMPLE, app, base, post, refused
from test_room_members import change, owner, snapshot

from server import config, main, photo_store, photos, room_file_store, room_files


def test_orientation_dimensions_and_private_metadata() -> None:
    raw = BytesIO()
    source = Image.new("RGB", (3840, 2160), "red")
    source.paste("blue", (1920, 0, 3840, 2160))
    exif = Image.Exif()
    exif[274], exif[270] = 6, "private description"
    source.save(raw, "JPEG", exif=exif)
    result = photos.convert(raw.getvalue())
    photos.verify(result.data, result.extension)
    with Image.open(BytesIO(result.data)) as saved:
        assert saved.size == (1152, 2048)
        assert not saved.getexif() and b"private description" not in result.data
        assert saved.getpixel((256, 256))[0] > 240
        assert saved.getpixel((256, 1800))[2] > 240


def test_small_screenshot_alpha_and_encoding() -> None:
    raw = BytesIO()
    source = Image.new("RGBA", (195, 85), (0, 0, 0, 0))
    source.paste("black", (20, 15, 21, 51))
    meta = PngImagePlugin.PngInfo()
    meta.add_text("Description", "private description")
    source.save(raw, "PNG", pnginfo=meta)
    result = photos.convert(raw.getvalue())
    assert result.mime == "image/png" and b"private description" not in result.data
    with Image.open(BytesIO(result.data)) as saved:
        assert saved.mode == "RGB" and saved.size == source.size
        assert saved.getpixel((19, 20)) == (255, 255, 255)
        assert saved.getpixel((20, 20)) == (0, 0, 0)
        jpg = BytesIO()
        saved.save(jpg, "JPEG", quality=60, subsampling=0, optimize=True)
        assert len(result.data) < jpg.tell()


@pytest.mark.parametrize("kind", ["GIF", "WEBP", "PNG"])
def test_static_only_and_decode_bounds(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = Image.new("RGB", (10, 12), "blue")
    raw = BytesIO()
    source.save(raw, kind)
    assert photos.convert(raw.getvalue()).extension == "png"
    animated = BytesIO()
    source.save(
        animated,
        kind,
        save_all=True,
        append_images=[Image.new("RGB", source.size, "red")],
    )
    for invalid in (animated.getvalue(), raw.getvalue()[:-4], b"not an image"):
        with pytest.raises(ValueError):
            photos.convert(invalid)
    monkeypatch.setattr(photos, "MAX_PIXELS", 119)
    with pytest.raises(ValueError):
        photos.convert(raw.getvalue())


def test_retention_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    keys = ["terminal_photo_days", "chat_photo_days", "room_photo_days"]
    for key in keys:
        monkeypatch.delenv(f"TETHER_{key.upper()}", raising=False)
    defaults = config.load(tmp_path)["uploads"]
    assert [defaults[key] for key in keys] == [1, 4, 4]
    (tmp_path / "config.yaml").write_text(
        "uploads:\n  room_photo_days: 0\n  chat_photo_days: 2\n"
    )
    monkeypatch.setenv("TETHER_TERMINAL_PHOTO_DAYS", "3")
    assert [config.load(tmp_path)["uploads"][key] for key in keys] == [3, 2, 0]
    for bad in ("-1", "5", "true", "1.5", ""):
        monkeypatch.setenv("TETHER_CHAT_PHOTO_DAYS", bad)
        with pytest.raises(ValueError, match="chat_photo_days"):
            config.load(tmp_path)


@pytest.mark.parametrize("days", [4, 0])
def test_chat_cleanup_preserves_history_and_older_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, days: int
) -> None:
    now = 1_800_000_000
    monkeypatch.setattr(photo_store, "time", SimpleNamespace(time=lambda: now))
    monkeypatch.setitem(main.CFG["uploads"], "chat_photo_days", days)
    old = tmp_path / "before.png"
    old.write_bytes(PNG)
    with sqlite3.connect(os.environ["TETHER_DB"]) as db:
        db.execute("""CREATE TABLE attachments (
            id TEXT PRIMARY KEY, message_id TEXT, kind TEXT, path TEXT,
            mime TEXT, bytes INTEGER, transcript TEXT, created_at TEXT)""")
        db.execute(
            "INSERT INTO attachments VALUES "
            "('old', NULL, 'image', ?, 'image/png', ?, NULL, '2000-01-01')",
            (str(old), len(PNG)),
        )
    with app(monkeypatch, tmp_path, legacy=True) as client:
        result = client.post(
            "/upload", files={"file": ("blob", PNG, "application/octet-stream")}
        )
        assert result.json()["kind"] == "image"
        aid = result.json()["attachment_id"]
        item = client.portal.call(main.db.get_attachment, aid)
        photo = Path(item["path"])
        assert photo.read_bytes() == CLEAN_PNG
        assert item["photo_expires"] == (now + days * 86400 if days else 0)
        session = client.portal.call(main.db.create_session)
        message = client.portal.call(
            main.db.add_message, session["id"], "user", "Keep me"
        )
        client.portal.call(main.db.link_attachments, message["id"], [aid])
        audio = client.post(
            "/upload", files={"file": ("voice.webm", b"voice", "audio/webm")}
        ).json()
        assert audio["kind"] == "audio"
        url = "/attachment/" + aid
        now += 4 * 86400 - 1
        assert client.get(url).content == CLEAN_PNG
        os.utime(photo, (now, now))
        now += 1
        if days:
            assert client.get(url).status_code == 410
            assert not client.portal.call(main.hub._attachments_payload, message["id"])
    monkeypatch.setitem(main.CFG["uploads"], "chat_photo_days", 0 if days else 1)
    with app(monkeypatch, tmp_path):
        assert photo.exists() == (days == 0)  # startup, even with Chat disabled
    with app(monkeypatch, tmp_path, legacy=True) as client:
        assert client.get("/attachment/old").content == PNG == old.read_bytes()
        assert client.get("/attachment/" + audio["attachment_id"]).content == b"voice"
        if not days:
            assert client.get(url).content == CLEAN_PNG
            photo.unlink()
        assert client.get(url).status_code == 410
        (history,) = client.get(f"/api/sessions/{session['id']}/messages").json()
        assert history["content"] == "Keep me"
        assert history["attachments"] == [{"kind": "image", "unavailable": True}]


@pytest.mark.parametrize("days", [4, 0])
def test_room_retry_uses_source_and_original_deadline(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, days: int
) -> None:
    instant = datetime(2026, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(room_file_store, "now", lambda: instant)
    monkeypatch.setitem(main.CFG["uploads"], "room_photo_days", days)
    rid = str(uuid4())
    image = ("picture.png", PNG, "image/png")
    with app(monkeypatch, tmp_path) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Photos")["room_id"]
        ack = post(client, room, image, SAMPLE, rid=rid).json()
        (note,) = snapshot(ui, room)["messages"]
        photo, other = note["attachments"]
        assert photo["expires_at"] == (
            (instant + timedelta(days=days)).isoformat() if days else None
        )
        assert datetime.fromisoformat(other["expires_at"]) == instant + timedelta(
            days=14
        )
        path = base(room) + "/" + photo["id"]
        instant += timedelta(days=3)
        assert client.get(path, headers=AUTH).content == CLEAN_PNG
        assert post(client, room, image, SAMPLE, rid=rid).json() == ack
        # Different original, identical processed pixels. It is still a conflict.
        changed = ("picture.png", CLEAN_PNG, "image/png")
        refused(post(client, room, changed, SAMPLE, rid=rid), 409, "stale_request")
    monkeypatch.setitem(main.CFG["uploads"], "room_photo_days", 0 if days else 1)
    with app(monkeypatch, tmp_path) as client, owner(client) as ui:
        assert snapshot(ui, room)["messages"] == [note]
        instant += timedelta(days=1)
        client.portal.call(room_files.sweep, main.hub.rooms)
        current = snapshot(ui, room)["messages"][0]
        assert current["id"] == ack["message_id"] and current["attachments"][1] == other
        if days:
            assert current["attachments"][0]["status"] == "expired"
            refused(client.get(path, headers=AUTH), 410, "unavailable")
            refused(post(client, room, image, SAMPLE, rid=rid), 409, "stale_request")
            assert [p.read_bytes() for p in (tmp_path / "room-files").iterdir()] == [
                SAMPLE[1]
            ]
        else:
            assert post(client, room, image, SAMPLE, rid=rid).json() == ack
            instant += timedelta(days=11)
            client.portal.call(room_files.sweep, main.hub.rooms)
            assert client.get(path, headers=AUTH).content == CLEAN_PNG
            assert [p.read_bytes() for p in (tmp_path / "room-files").iterdir()] == [
                CLEAN_PNG
            ]
