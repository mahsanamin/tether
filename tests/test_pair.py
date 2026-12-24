"""Target-side setup. Only synthetic key formats and a disposable home."""

import base64
import json
import os
import shlex
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from cli import pair
from server import pairing

ID = "a" * 32


def public(byte: int) -> str:
    data = pairing.ED25519 + bytes([byte]) * 32
    return "ssh-ed25519 " + base64.b64encode(data).decode()


@pytest.fixture
def target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(pair.os, "geteuid", lambda: 1234)
    account = SimpleNamespace(pw_name="dev")
    monkeypatch.setattr(pair, "pwd", SimpleNamespace(getpwuid=lambda uid: account))
    monkeypatch.setenv("PATH", f".:{tmp_path}::/usr/bin")
    monkeypatch.setenv("TETHER_PROVIDERS", "codex")
    (tmp_path / "zellij").touch(mode=0o700)
    (tmp_path / "host.pub").write_text(public(1) + " ignore this comment\n")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "tether-pair",
            "grant",
            "--machine",
            "lab",
            "--id",
            ID,
            "--key",
            public(2),
            "--host-key-file",
            str(tmp_path / "host.pub"),
        ],
    )
    return tmp_path


def test_grant_repeat_and_scoped_revoke(
    target: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = target / ".ssh"
    directory.mkdir(mode=0o700)
    keys = directory / "authorized_keys"
    before = b"# personal \xff\n" + public(3).encode() + b" personal"
    keys.write_bytes(before)
    keys.chmod(0o640)
    monkeypatch.setattr(sys, "executable", "/opt/my tools/bin/python")
    project = target / "dev's $(whoami) & stuff"
    project.mkdir()
    sys.argv.extend(
        [
            "--project",
            f"app={project}",
            "--claude-profile",
            f"p={target}",
            "--allow-new-terminals",
            "--allow-manage-terminals",
        ]
    )
    pair.main()
    assert capsys.readouterr().out == f"tether1 {ID} dev {public(1)}\n"
    line, original = keys.read_bytes().split(b"\n", 1)
    assert original == before
    assert stat.S_IMODE(keys.stat().st_mode) == 0o640
    assert line.startswith(b'restrict,command="')
    assert line.endswith(f'" {public(2)} tether-pair-{ID}'.encode())
    assert shlex.split(line.decode().split('"')[1]) == [
        sys.executable,
        "-I",
        "-m",
        "cli.pair",
        "serve",
        "--id",
        ID,
    ]
    cfg = directory / f"tether-{ID}.json"
    assert stat.S_IMODE(cfg.stat().st_mode) == 0o600
    data = json.loads(cfg.read_text())
    assert data["projects"] == [f"app={project.resolve()}"]
    assert data["claude_profiles"] == [f"p={target.resolve()}"]
    assert data["create"] is data["manage"] is True
    saved = keys.read_bytes(), cfg.read_bytes()
    pair.main()
    assert (keys.read_bytes(), cfg.read_bytes()) == saved
    for altered in (dict(data, manage=False), dict(data, key=public(4))):
        with pytest.raises(ValueError):
            pair.update(target, ID, altered)
    with pytest.raises(ValueError):
        pair.update(target, "b" * 32, data)
    assert (keys.read_bytes(), cfg.read_bytes()) == saved
    monkeypatch.setattr(sys, "argv", ["tether-pair", "revoke", "--id", ID])
    pair.main()
    pair.main()
    assert keys.read_bytes() == before and not cfg.exists()


def test_forced_entry_uses_only_the_grant_and_restores_path(
    target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pair.main()
    for command in ("", "sh", "tether-connect-v1\n", "tether-connect-v1; id"):
        monkeypatch.setenv("SSH_ORIGINAL_COMMAND", command)
        with pytest.raises(ValueError, match="only accepts"):
            pair.serve(target, ID)

    seen = []

    async def remote(connector: pair.Connector) -> None:
        assert "SSH_ORIGINAL_COMMAND" not in os.environ
        assert os.environ["PATH"] == f"{target}:/usr/bin"
        assert os.environ["TETHER_PROVIDERS"] == "codex"
        assert connector.backend.binary == str(target / "zellij")
        assert connector.runner is None and not connector.projects
        assert not connector.allow_create and not connector.allow_manage
        seen.append(connector.machine)

    monkeypatch.setenv("PATH", "/bin")
    monkeypatch.delenv("TETHER_PROVIDERS")
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", "tether-connect-v1")
    monkeypatch.setattr(pair, "remote", remote)
    pair.serve(target, ID)
    assert seen == ["lab"]


@pytest.mark.parametrize(
    "bad",
    [
        ["--remote-bin", "/bin/sh"],
        ["--allow-manage-terminals"],
        ["--allow-new"],
        ["--machine", "-flag"],
        ["--machine", "lab\n"],
        ["--id", "../example"],
        ["--key", public(3) + "\n" + public(4)],
        ["--key", "ssh-ed25519 " + "A" * 68],
        ["--project", "p=relative"],
        ["--project", "p=/bad\npath"],
        ["--claude-profile", "dev=/"],
        ["--host-key-file", "host.pub"],
    ],
)
def test_invalid_grants_touch_nothing(target: Path, bad: list[str]) -> None:
    sys.argv.extend(bad)
    with pytest.raises(SystemExit):
        pair.main()
    assert not (target / ".ssh").exists()


def test_missing_host_key_and_tools(
    target: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    host = target / "host.pub"
    for contents in ("", public(1) + "\n" + public(2), "ssh-rsa not-a-key"):
        host.write_text(contents)
        with pytest.raises(SystemExit):
            pair.main()
        assert "Remote Login" in capsys.readouterr().err
    host.write_text(public(1))
    (target / "zellij").unlink()
    with pytest.raises(SystemExit):
        pair.main()
    assert not (target / ".ssh").exists()


@pytest.mark.parametrize(
    "issue",
    ["link", "hardlink", "writable", "conflict", "bad settings", "directory link"],
)
def test_refuse_unsafe_or_conflicting_files(target: Path, issue: str) -> None:
    prior = target / "keep"
    prior.write_bytes(b"untouched")
    directory = target / ".ssh"
    if issue == "directory link":
        (target / "other").mkdir()
        directory.symlink_to(target / "other")
    else:
        directory.mkdir()
    keys = directory / "authorized_keys"
    cfg = directory / f"tether-{ID}.json"
    if issue == "link":
        keys.symlink_to(prior)
    elif issue == "hardlink":
        keys.hardlink_to(prior)
    elif issue == "writable":
        keys.touch()
        keys.chmod(0o666)
    elif issue == "conflict":
        keys.write_text(public(2) + " unrestricted\n")
    elif issue == "bad settings":
        cfg.write_text("null")
        cfg.chmod(0o600)
    snapshot = {p.name: p.read_bytes() for p in directory.iterdir()}
    with pytest.raises(SystemExit):
        pair.main()
    assert {p.name: p.read_bytes() for p in directory.iterdir()} == snapshot
    assert prior.read_bytes() == b"untouched"


def test_failed_update_and_modified_grant_are_safe(
    target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys = target / ".ssh" / "authorized_keys"
    save = pair.write

    def refuse(path: Path, data: bytes, **kwargs: int) -> None:
        if path == keys:
            raise OSError("disk full")
        save(path, data, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(pair, "write", refuse)
        with pytest.raises(SystemExit):
            pair.main()
    assert not list(keys.parent.iterdir())
    pair.main()
    changed = keys.read_bytes().replace(b"restrict,", b"")
    keys.write_bytes(changed)
    with pytest.raises(ValueError):
        pair.update(target, ID, None)
    assert keys.read_bytes() == changed
