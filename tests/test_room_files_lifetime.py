"""Committed room history owns files, including across failures and restarts."""

import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from test_room_files import (
    AUTH,
    CLEAN_PNG,
    PNG,
    SAMPLE,
    app,
    base,
    delete,
    post,
    refused,
)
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

from server import main, room_file_store, room_files


def test_retry_scope_confirmation_and_restart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder = tmp_path / "room-files"
    rid, remove = str(uuid4()), str(uuid4())
    image = ("drop.png", PNG, "image/png")
    with app(monkeypatch, tmp_path) as client, owner(client) as ui:
        create_id = str(uuid4())
        room = change(ui, "room_create", title="One", request_id=create_id)["room_id"]
        second = change(ui, "room_create", title="Two")["room_id"]
        refused(post(client, room, SAMPLE, rid=create_id), 409, "stale_request")
        ack = post(client, room, SAMPLE, image, rid=rid, text="Caption").json()
        (note,) = snapshot(ui, room)["messages"]
        first, last = note["attachments"]
        path = base(room) + "/" + first["id"]
        other = base(second) + "/" + first["id"]
        assert post(client, room, SAMPLE, image, rid=rid, text="Caption").json() == ack
        assert len(list(folder.iterdir())) == 2
        for target, files, text in (
            (second, [SAMPLE, image], "Caption"),
            (room, [SAMPLE, image], "Changed"),
            (room, [image, SAMPLE], "Caption"),
            (room, [SAMPLE], "Caption"),
            (room, [(SAMPLE[0], b"changed", SAMPLE[2]), image], "Caption"),
            (room, [("changed.txt", SAMPLE[1], SAMPLE[2]), image], "Caption"),
        ):
            refused(
                post(client, target, *files, rid=rid, text=text), 409, "stale_request"
            )
        change(
            ui,
            "room_note",
            request_id=rid,
            room_id=room,
            text="Caption",
            error="stale_request",
        )
        refused(delete(client, path, rid), 409, "stale_request")
        for unknown in (
            other,
            base(room) + "/" + str(uuid4()),
            base(room) + "/invalid",
        ):
            refused(client.get(unknown, headers=AUTH), 404, "not_found")
            refused(client.get(unknown + "/preview", headers=AUTH), 404, "not_found")
            refused(delete(client, unknown), 404, "not_found")
        for fields in (
            {},
            {"confirmed": False},
            {"confirmed": 1},
            {"confirmed": "true"},
            {"confirmed": True, "room_id": second},
        ):
            refused(
                client.request(
                    "DELETE", path, headers=AUTH, json=dict(request_id=remove, **fields)
                ),
                400,
                "invalid_request",
            )
        conflicting = (
            '{"request_id":"' + remove + '","confirmed":false,"confirmed":true}'
        )
        refused(
            client.request(
                "DELETE",
                path,
                headers={**AUTH, "Content-Type": "application/json"},
                content=conflicting,
            ),
            400,
            "invalid_request",
        )
        assert snapshot(ui, room)["messages"] == [note]
        assert snapshot(ui, second)["messages"] == []

    with app(monkeypatch, tmp_path) as client, owner(client) as ui:
        assert post(client, room, SAMPLE, image, rid=rid, text="Caption").json() == ack
        assert snapshot(ui, room)["messages"] == [note]
        deletion = delete(client, path, remove)
        assert deletion.json() == dict(
            request_id=remove, room_id=room, message_id=note["id"], file_id=first["id"]
        )
        refused(client.get(path, headers=AUTH), 410, "unavailable")
        refused(delete(client, path), 410, "unavailable")
        refused(
            post(client, room, SAMPLE, image, rid=rid, text="Caption"),
            409,
            "stale_request",
        )
        assert [p.read_bytes() for p in folder.iterdir()] == [CLEAN_PNG]
    with app(monkeypatch, tmp_path) as client, owner(client) as ui:
        assert delete(client, path, remove).json() == deletion.json()
        remaining = base(room) + "/" + last["id"]
        refused(delete(client, remaining, remove), 409, "stale_request")
        refused(delete(client, other, remove), 409, "stale_request")
        assert client.get(remaining, headers=AUTH).content == CLEAN_PNG
        (saved,) = snapshot(ui, room)["messages"]
        assert saved["id"] == note["id"] and saved["text"] == "Caption"
        removed, still = saved["attachments"]
        assert still == last
        assert (
            removed["status"] == "removed"
            and "id" not in removed
            and not removed["preview"]
        )


def test_closed_archive_delete_and_trim(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with app(monkeypatch, tmp_path) as client, owner(client) as ui:
        room = change(ui, "room_create", title="History")["room_id"]
        other = change(ui, "room_create", title="Keep")["room_id"]
        rid = str(uuid4())
        assert post(client, room, SAMPLE, rid=rid).is_success
        assert post(client, other, SAMPLE).is_success
        file = snapshot(ui, room)["messages"][0]["attachments"][0]
        path = base(room) + "/" + file["id"]
        for rev, transition in enumerate(
            ("room_close", "room_archive", "room_restore")
        ):
            change(ui, transition, room_id=room, expected_revision=rev)
            assert client.get(path, headers=AUTH).content == SAMPLE[1]
            refused(post(client, room, SAMPLE), 409, "room_closed")
            refused(delete(client, path), 409, "room_closed")
            assert len(snapshot(ui, room)["messages"]) == 1
        change(ui, "room_reopen", room_id=room, expected_revision=3)
        creds = invite(ui, room)
        for index in range(99):
            change(ui, "room_note", room_id=room, text=str(index))
        folder = tmp_path / "room-files"
        assert len(list(folder.iterdir())) == 2
        with member(client, creds) as reader:
            call(reader, frame("room_post", text="New message"))
            assert len(snapshot(ui, room)["messages"]) == 100
        assert len(list(folder.iterdir())) == 1
        refused(client.get(path, headers=AUTH), 404, "not_found")
        refused(post(client, room, SAMPLE, rid=rid), 409, "stale_request")
        assert post(client, room, SAMPLE).is_success
        change(ui, "room_delete", room_id=room)
        assert [r["id"] for r in state(ui)["rooms"]] == [other]
        assert len(list(folder.iterdir())) == 1
        refused(post(client, room, SAMPLE), 404, "not_found")
        change(ui, "room_delete", room_id=other)
        assert not state(ui)["rooms"]
        assert not list(folder.iterdir())


@pytest.mark.parametrize("restart", [False, True])
def test_expiry_cannot_be_extended_by_read_or_retry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, restart: bool
) -> None:
    instant = datetime(2026, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(room_file_store, "now", lambda: instant)
    folder = tmp_path / "room-files"
    rid = str(uuid4())
    with app(monkeypatch, tmp_path) as client, owner(client) as ui:
        room = change(ui, "room_create", title="TTL")["room_id"]
        ack = post(client, room, SAMPLE, rid=rid).json()
        original = snapshot(ui, room)["messages"][0]["attachments"][0]
        path = base(room) + "/" + original["id"]
        expiry = datetime.fromisoformat(original["expires_at"])
        assert expiry == instant + timedelta(days=14)
        instant = expiry - timedelta(microseconds=1)
        assert post(client, room, SAMPLE, rid=rid).json() == ack
        assert client.get(path, headers=AUTH).content == SAMPLE[1]
        assert snapshot(ui, room)["messages"][0]["attachments"] == [original]
        instant = expiry
        if not restart:
            client.portal.call(room_files.sweep, main.hub.rooms)
            event = ui.receive_json()
            assert event["type"] == "rooms_state"
            assert "expired" in str(event) and original["id"] not in str(event)
            assert not list(folder.iterdir())
    orphan = folder / (uuid4().hex + "." + uuid4().hex + ".blob")
    orphan.write_bytes(b"uncommitted")
    other = folder / "untouched"
    other.write_bytes(b"not a room blob")
    with app(monkeypatch, tmp_path) as client, owner(client) as ui:
        assert list(folder.iterdir()) == [other]
        assert not main.hub.rooms.loaded
        refused(client.get(path, headers=AUTH), 410, "unavailable")
        refused(delete(client, path), 410, "unavailable")
        refused(post(client, room, SAMPLE, rid=rid), 409, "stale_request")
        (note,) = snapshot(ui, room)["messages"]
        assert note["id"] == ack["message_id"]
        (expired,) = note["attachments"]
        assert expired["status"] == "expired" and not expired["preview"]
        assert "id" not in expired and expired["expires_at"] == original["expires_at"]


@pytest.mark.parametrize(
    "damage", ["gone", "bytes", "larger", "link", "hardlink", "folder"]
)
def test_missing_or_tampered_files_never_serve_changed_bytes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, damage: str
) -> None:
    folder = tmp_path / "room-files"
    private = tmp_path / "unrelated"
    private.write_bytes(b"x" * len(SAMPLE[1]))
    with app(monkeypatch, tmp_path) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Protected")["room_id"]
        rid = str(uuid4())
        assert post(client, room, SAMPLE, rid=rid).is_success
        record = snapshot(ui, room)["messages"][0]["attachments"][0]
        path = base(room) + "/" + record["id"]
        (blob,) = folder.iterdir()
        blob.unlink()
        if damage == "bytes":
            blob.write_bytes(private.read_bytes())
        if damage == "larger":
            blob.write_bytes(SAMPLE[1] + b"x")
        if damage == "link":
            blob.symlink_to(private)
        if damage == "hardlink":
            blob.hardlink_to(private)
        if damage == "folder":
            folder.rmdir()
            folder.symlink_to(tmp_path, target_is_directory=True)
            (tmp_path / blob.name).write_bytes(SAMPLE[1])
            refused(post(client, room, SAMPLE), 503, "unconfirmed")
        refused(client.get(path, headers=AUTH), 410, "unavailable")
        missing = snapshot(ui, room)["messages"][0]["attachments"][0]
        assert missing == dict(record, status="missing", preview=False)
        refused(post(client, room, SAMPLE, rid=rid), 409, "stale_request")
        assert delete(client, path).is_success
        assert private.read_bytes() == b"x" * len(SAMPLE[1])
        if damage == "folder":
            assert (tmp_path / blob.name).read_bytes() == SAMPLE[1]
        else:
            assert not list(folder.iterdir())


def test_failed_writes_roll_back_the_whole_note_and_removal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder = tmp_path / "room-files"
    with app(monkeypatch, tmp_path) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Atomic")["room_id"]
        rid = str(uuid4())
        with sqlite3.connect(os.environ["TETHER_DB"]) as db:
            trigger = """CREATE TRIGGER failed BEFORE INSERT ON room_records
                WHEN NEW.kind='receipt' BEGIN SELECT RAISE(ABORT, 'fail'); END"""
            db.execute(trigger)
            refused(
                post(client, room, SAMPLE, ("b.txt", b"b", "text/plain"), rid=rid),
                503,
                "unconfirmed",
            )
            assert not list(folder.iterdir())
            assert not snapshot(ui, room)["messages"]
            db.execute("DROP TRIGGER failed")
            assert post(client, room, SAMPLE, rid=rid).is_success
            file = snapshot(ui, room)["messages"][0]["attachments"][0]
            path = base(room) + "/" + file["id"]
            db.execute(trigger)
            refused(delete(client, path), 503, "unconfirmed")
            assert client.get(path, headers=AUTH).content == SAMPLE[1]
            assert snapshot(ui, room)["messages"][0]["attachments"] == [file]
            db.execute("DROP TRIGGER failed")
        ids = iter([uuid4(), UUID(file["id"])])
        monkeypatch.setattr(room_file_store, "uuid4", lambda: next(ids))
        refused(
            post(
                client,
                room,
                SAMPLE,
                ("other.bin", b"other", "application/octet-stream"),
            ),
            503,
            "unconfirmed",
        )
        assert len(snapshot(ui, room)["messages"]) == 1
        assert [p.read_bytes() for p in folder.iterdir()] == [SAMPLE[1]]


def test_simultaneous_retries_and_global_capacity(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert room_file_store.CAPACITY == 2 * 1024**3
    monkeypatch.setattr(room_file_store, "CAPACITY", len(SAMPLE[1]))
    with (
        app(monkeypatch, tmp_path) as client,
        owner(client) as ui,
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        room = change(ui, "room_create", title="First")["room_id"]
        other = change(ui, "room_create", title="Second")["room_id"]
        rid = str(uuid4())
        retries = [pool.submit(post, client, room, SAMPLE, rid=rid) for _ in range(2)]
        results = [r.result() for r in retries]
        assert all(r.status_code == 200 for r in results)
        assert results[0].json() == results[1].json()
        (note,) = snapshot(ui, room)["messages"]
        refused(post(client, other, SAMPLE), 413, "storage_full")
        assert delete(
            client, base(room) + "/" + note["attachments"][0]["id"]
        ).is_success
        attempts = [
            pool.submit(post, client, target, SAMPLE) for target in (room, other)
        ]
        assert sorted(r.result().status_code for r in attempts) == [200, 413]
        assert len(list((tmp_path / "room-files").iterdir())) == 1


def test_recover_missing_file_and_retry_failed_unlink(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with app(monkeypatch, tmp_path) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Restored")["room_id"]
        assert post(client, room, SAMPLE).is_success
        file = snapshot(ui, room)["messages"][0]["attachments"][0]
        path = base(room) + "/" + file["id"]
        (stored,) = (tmp_path / "room-files").iterdir()
        stored.unlink()
        assert "missing" in str(snapshot(ui, room))
        stored.write_bytes(b"x" * len(SAMPLE[1]))
        assert "missing" in str(snapshot(ui, room))
        stored.write_bytes(SAMPLE[1])
        assert snapshot(ui, room)["messages"][0]["attachments"] == [file]
        assert client.get(path, headers=AUTH).content == SAMPLE[1]
        with monkeypatch.context() as patch:
            patch.setattr(room_file_store, "_unlink", lambda *_: None)
            assert delete(client, path).is_success
            assert stored.exists()
            refused(client.get(path, headers=AUTH), 410, "unavailable")
        client.portal.call(room_files.sweep, main.hub.rooms)
        assert not stored.exists()


def test_storage_under_static_mount_never_advertised_or_written(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(main, "WEB_DIR", tmp_path)
    with app(monkeypatch, tmp_path / "public") as client, owner(client) as ui:
        room = change(ui, "room_create", title="No static files")["room_id"]
        assert "room_files" not in state(ui)["features"]
        refused(post(client, room, SAMPLE), 503, "unconfirmed")
        assert not (tmp_path / "public" / "room-files").exists()
