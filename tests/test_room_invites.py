"""Local opt-in, invitation file and destination checks. No network access."""

import json
import os
import secrets
from pathlib import Path
from uuid import uuid4

import pytest

from cli import tether_mcp
from cli.room_client import RoomError, Scope
from cli.room_member import Member
from cli.room_member_config import (
    CREATOR_KIND,
    CREATOR_NAME,
    MEMBER_FILE,
    invitation,
    target,
)
from cli.room_member_creator import Creator


@pytest.fixture
def local(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, dict]:
    dest = tmp_path.resolve() / "local.json"
    data = {
        "url": "http://127.0.0.1:4445",
        "room_id": str(uuid4()),
        "member_id": str(uuid4()),
        "secret": secrets.token_hex(32),
    }
    dest.write_text(json.dumps(data))
    dest.chmod(0o600)
    monkeypatch.setenv("TETHER_MCP_URL", "ws://127.0.0.1:4445/ws/ui")
    monkeypatch.setenv(MEMBER_FILE, str(dest))
    return dest, data


def test_file_wins_even_with_owner_settings(
    local: tuple[Path, dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    dest, data = local
    monkeypatch.setenv("TETHER_MCP_ROOMS", "*")
    monkeypatch.setenv("TETHER_TOKEN", "synthetic-owner")
    monkeypatch.setenv(CREATOR_NAME, "Creator")
    monkeypatch.setenv(CREATOR_KIND, "codex")
    member = tether_mcp.access()
    assert isinstance(member, Member)
    assert member.invitation.url == "ws://127.0.0.1:4445/ws/room-member"
    assert member.invitation.secret == data["secret"]
    assert data["secret"] not in repr(member)
    assert "room_create" not in tether_mcp.catalog(member)
    for path in ("", "local.json", str(dest.parent), str(dest) + ".missing"):
        monkeypatch.setenv(MEMBER_FILE, path)
        with pytest.raises(RoomError, match=MEMBER_FILE):
            tether_mcp.access()


def test_strict_json(local: tuple[Path, dict]) -> None:
    dest, data = local
    for invalid in (
        b"\xff",
        b"[" * 2000 + b"]" * 2000,
        json.dumps(data).encode() + b" " * 4096,
        json.dumps(data).replace("{", '{"secret":"ignored",').encode(),
        json.dumps([data]).encode(),
        json.dumps({**data, "other": 0}).encode(),
        json.dumps({**data, "member_id": data["member_id"].replace("-", "")}).encode(),
        json.dumps({**data, "room_id": True}).encode(),
        json.dumps({**data, "room_id": "*"}).encode(),
        json.dumps({**data, "secret": "A" * 64}).encode(),
        json.dumps({**data, "secret": "a" * 63}).encode(),
        json.dumps({k: v for k, v in data.items() if k != "url"}).encode(),
    ):
        dest.write_bytes(invalid)
        with pytest.raises(RoomError, match=MEMBER_FILE) as caught:
            invitation()
        assert data["secret"] not in str(caught.value)
        assert str(dest) not in str(caught.value)


def test_private_owned_regular_file_no_links(
    local: tuple[Path, dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    dest, _ = local
    for mode in (0o644, 0o660, 0o700):
        dest.chmod(mode)
        with pytest.raises(RoomError, match="0600"):
            invitation()
    dest.chmod(0o600)
    with monkeypatch.context() as wrong_user:
        wrong_user.setattr(os, "getuid", lambda: -1)
        with pytest.raises(RoomError, match="0600"):
            invitation()
    folder = dest.parent
    link = folder / "link"
    link.symlink_to(dest)
    parent = folder / "indirect"
    parent.symlink_to(folder, target_is_directory=True)
    pipe = folder / "fifo"
    os.mkfifo(pipe, 0o600)
    for path in (link, parent / dest.name, pipe):
        monkeypatch.setenv(MEMBER_FILE, str(path))
        with pytest.raises(RoomError, match="0600"):
            invitation()
    (folder / "hard").hardlink_to(dest)
    monkeypatch.setenv(MEMBER_FILE, str(dest))
    with pytest.raises(RoomError, match="0600"):
        invitation()


def test_only_an_independently_pinned_origin(
    local: tuple[Path, dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    dest, data = local
    monkeypatch.delenv("TETHER_MCP_URL")
    with pytest.raises(RoomError, match="TETHER_MCP_URL"):
        invitation()
    for bad in (
        "ws://127.0.0.1:4446/ws/ui",
        "ws://127.0.0.1:4445/ws/ui?",
        "ws://127.0.0.1:4445/ws/ui#",
        "ws://127.0.0.1:4445/ws/ui\r\n",
        "ws://127.0.0.1:4445/ws/room-member",
        "ws://tether.example.org/ws/ui",
        "wss://tether.example.org:0/ws/ui",
        "ws://127.0.0.1:4445/ws/ui?secret=" + data["secret"],
        f"wss://user:{data['secret']}@tether.example.org/ws/ui",
    ):
        monkeypatch.setenv("TETHER_MCP_URL", bad)
        with pytest.raises(RoomError) as caught:
            invitation()
        assert data["secret"] not in str(caught.value)
    monkeypatch.setenv("TETHER_MCP_URL", "wss://tether.example.org/ws/ui")
    for suffix in ("/", "/ws/ui", "#fragment", "?query", ":443", ".other"):
        dest.write_text(
            json.dumps({**data, "url": "https://tether.example.org" + suffix})
        )
        with pytest.raises(RoomError, match="origin"):
            invitation()
    assert target() == (
        "wss://tether.example.org/ws/room-member",
        "https://tether.example.org",
    )
    monkeypatch.setenv("TETHER_MCP_URL", "ws://[::1]:4445/ws/ui")
    assert target()[1] == "http://[::1]:4445"


def test_creator_requires_explicit_separate_owner_configuration(
    local: tuple[Path, dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in (MEMBER_FILE, CREATOR_KIND, CREATOR_NAME, "TETHER_MCP_ROOMS"):
        monkeypatch.delenv(name, raising=False)
    assert list(tether_mcp.catalog(tether_mcp.access())) == ["room_create"]
    monkeypatch.setenv(CREATOR_NAME, "Scout")
    monkeypatch.setenv("TETHER_TOKEN", "synthetic-owner")
    with pytest.raises(RoomError):
        tether_mcp.access()
    monkeypatch.setenv(CREATOR_KIND, "claude")
    assert isinstance(tether_mcp.access(), Creator)
    for name, value in (
        (CREATOR_KIND, "other"),
        (CREATOR_NAME, "System"),
        (CREATOR_NAME, "no spaces"),
        (CREATOR_NAME, "a" * 33),
        ("TETHER_TOKEN", " "),
        ("TETHER_TOKEN", "change-me"),
        ("TETHER_MCP_ROOMS", "created"),
    ):
        with monkeypatch.context() as change:
            change.setenv(name, value)
            with pytest.raises(RoomError):
                tether_mcp.access()
    assert (
        "as_member"
        not in tether_mcp.catalog(Scope())["room_create"]["inputSchema"]["properties"]
    )
