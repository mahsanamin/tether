"""M3 acceptance: uploads are stored, served, and reach the routine by path."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_room_files import CLEAN_PNG, PNG

from server.main import app

FAKE_PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 24


pytestmark = pytest.mark.usefixtures("legacy")


def test_upload_and_serve():
    with TestClient(app) as client:
        res = client.post(
            "/upload",
            files={"file": ("x.png", PNG, "image/png")},
            data={"kind": "image"},
        )
        assert res.status_code == 200
        aid = res.json()["attachment_id"]
        got = client.get(f"/attachment/{aid}")
        assert got.status_code == 200
        assert got.content == CLEAN_PNG != PNG


def test_image_reaches_routine():
    with TestClient(app) as client:
        aid = client.post(
            "/upload",
            files={"file": ("x.png", PNG, "image/png")},
            data={"kind": "image"},
        ).json()["attachment_id"]
        with client.websocket_connect("/ws/ui") as ui:
            ui.receive_json()  # welcome
            with client.websocket_connect("/ws/routine") as rt:
                rt.send_json(
                    {"type": "register", "payload": {"routine_id": "t", "name": "t"}}
                )
                assert rt.receive_json()["type"] == "registered"
                ui.send_json(
                    {
                        "type": "user_message",
                        "payload": {"text": "look", "attachment_ids": [aid]},
                    }
                )
                ui.receive_json()  # user echo
                ta = rt.receive_json()
                assert ta["type"] == "task_available"
                atts = ta["payload"]["attachments"]
                assert len(atts) == 1
                assert atts[0]["kind"] == "image"
                assert atts[0]["url"].endswith(aid)
                assert Path(atts[0]["path"]).read_bytes() == CLEAN_PNG


def test_safe_image_served_inline():
    with TestClient(app) as client:
        aid = client.post(
            "/upload", files={"file": ("x.png", PNG, "image/png")}
        ).json()["attachment_id"]
        got = client.get(f"/attachment/{aid}")
        assert got.headers["content-type"].startswith("image/png")
        assert "attachment" not in got.headers.get("content-disposition", "")
        assert got.headers.get("x-content-type-options") == "nosniff"


def test_unsafe_upload_served_as_download():
    with TestClient(app) as client:
        aid = client.post(
            "/upload",
            files={"file": ("x.svg", b"<svg onload=alert(1)></svg>", "image/svg+xml")},
        ).json()["attachment_id"]
        got = client.get(f"/attachment/{aid}")
        assert got.headers["content-type"].startswith("application/octet-stream")
        assert "attachment" in got.headers.get("content-disposition", "")
        assert got.headers.get("x-content-type-options") == "nosniff"


def test_legacy_fake_image_header_rejected() -> None:
    with TestClient(app) as client:
        result = client.post(
            "/upload", files={"file": ("x.png", FAKE_PNG, "image/png")}
        )
        assert result.status_code == 400
        assert "attachment_id" not in result.json()


def test_chat_document_limit_download_and_history(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from server import main

    monkeypatch.setattr(main, "UPLOAD_DIR", tmp_path)
    monkeypatch.setattr(main, "MAX_BYTES", 40 * 1024**2)
    data = b"%PDF-1.7\n".ljust(25 * 1024**2, b"x")
    with TestClient(app) as client, client.websocket_connect("/ws/ui") as ui:
        welcome = ui.receive_json()["payload"]
        assert welcome["upload_bytes"] == len(data)

        def upload(body: bytes):
            return client.post(
                "/upload",
                files={"file": ("notes.pdf", body, "application/pdf")},
                data={"kind": "file"},
            )

        assert upload(data + b"x").status_code == 413
        result = upload(data).json()
        assert result["kind"] == "file" and result["filename"] == "notes.pdf"
        aid = result["attachment_id"]
        item = client.portal.call(main.db.get_attachment, aid)
        path = Path(item["path"])
        assert path.stat().st_mode & 0o777 == 0o600
        assert path.parent.stat().st_mode & 0o777 == 0o700
        assert item["photo_expires"] == 0
        got = client.get("/attachment/" + aid)
        assert got.content == data
        assert got.headers["content-type"] == "application/octet-stream"
        assert got.headers["content-disposition"] == 'attachment; filename="notes.pdf"'
        assert got.headers["x-content-type-options"] == "nosniff"
        assert "no-store" in got.headers["cache-control"]
        sid = welcome["session_id"]
        assert not client.get(f"/api/sessions/{sid}/messages").json()
        ui.send_json({"type": "user_message", "payload": {"attachment_ids": [aid]}})
        echoed = ui.receive_json()["payload"]["attachments"][0]
        assert "path" not in echoed and echoed["filename"] == "notes.pdf"
        (message,) = client.get(f"/api/sessions/{sid}/messages").json()
        assert message["attachments"] == [echoed]
        (attachment,) = client.portal.call(main.hub._attachments_payload, message["id"])
        assert attachment["path"] == str(path)
        assert attachment["url"] == "/attachment/" + aid
        path.write_bytes(b"changed")
        assert client.get(attachment["url"]).status_code == 410
        assert not client.portal.call(main.hub._attachments_payload, message["id"])


def test_chat_files_validate_before_storage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from server import main

    monkeypatch.setattr(main, "UPLOAD_DIR", tmp_path)
    monkeypatch.setattr(main, "MAX_BYTES", 1024)
    with TestClient(app) as client:
        for name, data in (
            ("unsafe.sh.txt", b"x"),
            ("test.pdf", b"no"),
            ("x.bin", b"<html>"),
            ("x.svg", b"<svg/>"),
            ("foo", b"MZ"),
            ("../secret", b"a"),
            ("empty", b""),
        ):
            result = client.post(
                "/upload",
                files={"file": (name, data, "application/octet-stream")},
                data={"kind": "file"},
            )
            assert result.status_code == 400
        assert (
            client.post("/upload", files={"file": ("x.dat", b"x" * 1025)}).status_code
            == 413
        )
        assert not list(tmp_path.iterdir())
        result = client.post(
            "/upload",
            files={"file": ("img.bin", PNG, "application/octet-stream")},
            data={"kind": "file"},
        )
        assert result.json()["kind"] == "image"
        assert (
            client.get("/attachment/" + result.json()["attachment_id"]).content
            == CLEAN_PNG
        )
