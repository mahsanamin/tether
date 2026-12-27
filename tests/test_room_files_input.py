"""Multipart limits, safe display and binary handling."""

import base64
import re
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from PIL import Image
from test_room_files import AUTH, PNG, SAMPLE, app, base, post, refused
from test_room_members import change, owner, snapshot, state

from server import main
from server.room_file_upload import MIB

JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAP////////////////////////////////////"
    "//////////////////////////////////////////////////2wBDAf//////////////"
    "////////////////////////////////////////////////////////////////////////"
    "wAARCAABAAEDASIAAhEBAxEB/8QAFQABAQAAAAAAAAAAAAAAAAAAAAX/xAAUEAEAAAAAA"
    "AAAAAAAAAAAAAAA/8QAFAEBAAAAAAAAAAAAAAAAAAAAAP/EABQRAQAAAAAAAAAAAAAAAA"
    "AAAAD/2gAMAwEAAhEDEQA/AJgA/9k="
)
WEBP = base64.b64decode("UklGRiIAAABXRUJQVlA4IBYAAAAwAQCdASoBAAEADsD+JaQAA3AAAAAA")
BINARY = "application/octet-stream"


def test_file_count_size_and_post_boundaries(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with app(monkeypatch, tmp_path) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Limits")["room_id"]
        data = b"%PDF-1.7\n".ljust(25 * MIB, b"x")
        first = ("first.dat", data[: 12 * MIB], BINARY)
        last = ("last.dat", data[12 * MIB :], BINARY)
        five = [(str(index), b"b", BINARY) for index in range(5)]
        refused(post(client, room, *five, SAMPLE), 413, "limit")
        refused(post(client, room, ("empty", b"", BINARY)), 400, "invalid_file")
        refused(post(client, room, ("big.dat", data + b"x", BINARY)), 413, "limit")
        refused(post(client, room, first, last, ("extra", b"b", BINARY)), 413, "limit")
        refused(post(client, room, SAMPLE, SAMPLE), 400, "duplicate_file")
        assert not snapshot(ui, room)["messages"]
        assert not (tmp_path / "room-files").exists()
        assert post(client, room, *five, text="").is_success
        assert post(client, room, first, last, text="x" * 32768).is_success
        small, big = snapshot(ui, room)["messages"]
        assert len(small["attachments"]) == 5
        assert sum(f["size_bytes"] for f in big["attachments"]) == 25 * MIB
        assert len(big["text"]) == 32768
        rid = str(uuid4())
        pdf = ("file.pdf", data, "application/pdf")
        ack = post(client, room, pdf, rid=rid)
        assert ack.is_success and post(client, room, pdf, rid=rid).json() == ack.json()
        entry = snapshot(ui, room)["messages"][-1]["attachments"][0]
        url = base(room) + "/" + entry["id"]
        assert not entry["preview"] and entry["media_type"] == BINARY
        refused(client.get(url + "/preview", headers=AUTH), 410, "unavailable")
    monkeypatch.setattr(main, "MAX_BYTES", MIB)
    with app(monkeypatch, tmp_path) as client:
        response = client.get(url, headers=AUTH)
        assert response.content == data
        assert (
            response.headers["content-disposition"] == 'attachment; filename="file.pdf"'
        )


def test_lower_configured_limit_and_five_distinct_pastes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(main, "MAX_BYTES", MIB)
    with app(monkeypatch, tmp_path) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Small")["room_id"]
        policy = state(ui)["room_file_limits"]
        assert policy["file_bytes"] == policy["post_bytes"] == MIB
        refused(
            post(client, room, ("text.bin", b"a" * (MIB + 1), BINARY)), 413, "limit"
        )
        part = ("text.bin", b"a" * MIB, BINARY)
        refused(post(client, room, part, SAMPLE), 413, "limit")
        assert post(client, room, part).is_success
        assert post(
            client,
            room,
            *(("paste.txt", str(i).encode(), "text/plain") for i in range(5)),
        ).is_success
        entries = snapshot(ui, room)["messages"][-1]["attachments"]
        assert [
            client.get(base(room) + "/" + f["id"], headers=AUTH).content
            for f in entries
        ] == [b"0", b"1", b"2", b"3", b"4"]


def test_caption_id_and_field_validation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with app(monkeypatch, tmp_path) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Validation")["room_id"]
        valid = ("request_id", (None, str(uuid4())))
        file = ("files", SAMPLE)
        for fields in (
            [valid],
            [file],
            [valid, valid, file],
            [valid, ("files", (None, "link")), file],
            [valid, ("extra", SAMPLE), file],
            [valid, ("agent_id", (None, "other")), file],
            [valid, ("file_id", (None, str(uuid4()))), file],
            [valid, ("text", (None, "one")), ("text", (None, "two")), file],
        ):
            refused(
                client.post(base(room), headers=AUTH, files=fields),
                400,
                "invalid_request",
            )
        for bad in ("not-an-id", str(uuid4()).upper(), "0" * 100):
            refused(post(client, room, SAMPLE, rid=bad), 400, "invalid_request")
        for text in (" ", "a\0b", "\x1b[0m", "x" * 32769):
            refused(post(client, room, SAMPLE, text=text), 400, "invalid_request")
        assert not snapshot(ui, room)["messages"]
        assert not (tmp_path / "room-files").exists()


def test_forbidden_names_mime_and_content_leave_no_partial_note(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with app(monkeypatch, tmp_path) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Blocked")["room_id"]
        for name in (
            "../outside.dat",
            "dir/file.txt",
            r"dir\file.txt",
            "a.exe:report.txt",
            "test.SvG",
            "site.html. ",
            "app.ｅｘｅ",
            "app.js.txt",
            "test.HTA",
            "autorun.inf",
            "doc.docm",
            "data.py",
            ".sh",
            "setup.pkg",
            "open.command",
            "link.lnk",
            "x" * 140 + ".exe",
            "x" * 117 + ".js" + "x" * 40,
        ):
            refused(
                post(client, room, SAMPLE, (name, b"payload", BINARY)),
                400,
                "invalid_file",
            )
        for mime in (
            "text/html",
            "image/svg+xml",
            "application/javascript",
            "application/x-msdownload",
            "application/x-sh",
        ):
            refused(post(client, room, ("odd.bin", b"ok", mime)), 400, "invalid_file")
        for data in (
            b"MZ",
            b"\x7fELF",
            b"\xfe\xed\xfa\xcf",
            b"\0asm",
            b"\xca\xfe\xba\xbe",
            b"\xef\xbb\xbf   \n#!/bin/sh",
            b"<!-- comment --><Html>",
            b"<?xml?><svg/>",
            b"<SCRIPT>alert(1)</SCRIPT>",
            b"<iframe>",
            b"<!DOCTYPE html>",
            "<svg/>".encode("utf-16"),
        ):
            refused(
                post(client, room, ("odd.bin", data, "image/png")), 400, "invalid_file"
            )
        for name, data in (
            ("binary.txt", b"\0\xff"),
            ("not.pdf", b"no"),
            ("not.png", b"not png"),
            ("wrong.png", JPEG),
            ("not.jpg", b"\xff\xd8\xff\xd9"),
            ("bad.png", PNG[:-1]),
            ("bad.png", PNG + b"trailer"),
            ("bad.webp", WEBP[:-1]),
            ("broken.jpeg", JPEG[:-2]),
        ):
            refused(post(client, room, (name, data, BINARY)), 400, "invalid_file")
        assert not snapshot(ui, room)["messages"]
        assert not (tmp_path / "room-files").exists()


def test_bound_names_download_only_and_validated_image_previews(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with app(monkeypatch, tmp_path) as client, owner(client) as ui:
        room = change(ui, "room_create", title="Safe names")["room_id"]
        name = '.   雪"<>; ' + "x" * 400 + ".txt"
        files = [
            (name, b"hello", "image/png"),
            ("CON.bin", b"\x10\x17", "image/jpeg"),
            ("still.jpg", JPEG, BINARY),
            ("still.webp", WEBP, "image/png"),
            ("paste.png", PNG, BINARY),
        ]
        sent = post(client, room, *files)
        assert sent.status_code == 200, sent.text
        entries = snapshot(ui, room)["messages"][0]["attachments"]
        assert (
            entries[0]["filename"].endswith(".txt")
            and len(entries[0]["filename"]) == 120
        )
        assert entries[1]["filename"] == "_CON.bin"
        for item, (_, body, _), mime in zip(
            entries,
            files,
            [BINARY, BINARY, "image/png", "image/png", "image/png"],
            strict=True,
        ):
            name = item["filename"]
            assert re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_. -]{0,119}", name)
            assert item["media_type"] == mime
            url = base(room) + "/" + item["id"]
            preview = client.get(url + "/preview", headers=AUTH)
            if mime == BINARY:
                assert not item["preview"]
                refused(preview, 410, "unavailable")
            else:
                assert item["preview"] and preview.headers["content-type"] == mime
                assert name.endswith(".png")
                with (
                    Image.open(BytesIO(body)) as source,
                    Image.open(BytesIO(preview.content)) as output,
                ):
                    assert output.format == "PNG" and output.mode == "RGB"
                    assert output.size == source.size
                    assert output.tobytes() == source.convert("RGB").tobytes()
                assert preview.content != body
                body = preview.content
            result = client.get(url, headers=AUTH)
            assert result.content == body
            assert (
                result.headers["content-disposition"]
                == f'attachment; filename="{name}"'
            )
