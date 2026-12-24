"""Provider discovery and public registration with disposable CLI fixtures."""

import asyncio
import json
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from cli import room_runner as runner
from cli import tether_term as term
from server.main import app

FLAGS = {
    "codex": b"--ignore-user-config --ignore-rules --sandbox --json",
    "claude": b"--restricted --strict-mcp-config --tools",
}


def register(connector: term.Connector, *, stdio: bool = False) -> dict:
    socket = AsyncMock()
    socket.recv.return_value = json.dumps({"type": "term_registered", "payload": {}})
    connector.backend.sessions = AsyncMock(return_value=([], None))
    asyncio.run(connector.serve(socket, stdio=stdio))
    frame = json.loads(socket.send.await_args_list[0].args[0])
    assert frame["type"] == "term_register"
    return frame["payload"]


@pytest.fixture
def native(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("TETHER_PROVIDERS", "codex,claude")
    monkeypatch.setenv("TETHER_TOKEN", "test-secret")
    monkeypatch.setattr(term, "TOKEN", "local-token")
    for name in FLAGS:
        binary = tmp_path / name
        binary.write_bytes(b"\x7fELF")
        binary.chmod(0o700)
    return tmp_path


@pytest.mark.parametrize("stdio", [False, True])
def test_registration_is_bounded_and_cached(
    native: Path, monkeypatch: pytest.MonkeyPatch, stdio: bool
) -> None:
    calls = []

    def probe(argv: list[str], **kwargs: object) -> bytes:
        name = Path(argv[0]).name
        calls.append((name, argv[1:]))
        assert argv[0] == str(native / name)
        assert kwargs["stdin"] == kwargs["stderr"] == subprocess.DEVNULL
        assert "TETHER_TOKEN" not in kwargs["env"]
        assert 0 < kwargs["timeout"] <= 5
        if argv[1:] == ["--version"]:
            return (
                b"codex-cli 0.85.1\n" if name == "codex" else b"2.1.3 (Claude Code)\n"
            )
        assert argv[1:] == (["exec", "--help"] if name == "codex" else ["--help"])
        return FLAGS[name] + b" /private/path test-secret"

    monkeypatch.setattr(runner.subprocess, "check_output", probe)
    connector = term.Connector(
        "ws://fixture",
        "studio",
        term.Zellij("zellij"),
        {"site": native, "app": native},
        claude_profiles=term.profile_paths([f"work={native}"]),
    )
    payload = register(connector, stdio=stdio)
    assert payload["token"] == ("" if stdio else "local-token")
    assert payload["projects"] == ["site", "app"]
    assert payload["providers"] == ["codex", "claude"]
    assert payload["agent_options"] is True
    assert payload["claude_profiles"] == ["work"]
    assert payload["provider_status"] == {
        "codex": {"code": "available", "version": "0.85.1"},
        "claude": {"code": "available", "version": "2.1.3"},
    }
    assert all(s not in str(payload) for s in (str(native), "private", "test-secret"))
    assert register(connector, stdio=stdio) == payload
    assert len(calls) == 4


def test_no_probe_without_owner_opt_in_or_zellij(
    native: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "_provider", lambda _: pytest.fail("unexpected probe"))
    for projects, zellij, code in [
        ({}, "zellij", "no_projects"),
        ({"app": native}, None, "missing_zellij"),
        ({"app": native}, "zellij", "disabled"),
    ]:
        monkeypatch.setenv(
            "TETHER_PROVIDERS", "" if code == "disabled" else "codex,claude"
        )
        connector = term.Connector(
            "ws://fixture",
            "studio",
            term.Zellij(zellij),
            projects,
            claude_profiles={"work": native},
        )
        payload = register(connector)
        assert not payload["providers"] and not payload["claude_profiles"]
        assert payload["provider_status"] == {p: {"code": code} for p in FLAGS}


def test_old_missing_blocked_and_unresponsive_clis(
    native: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TETHER_PROVIDERS", "codex")

    def probe(binary: str, args: list[str], timeout: float) -> bytes:
        assert binary == str(native / "codex")
        if "--help" in args:
            return b"--ignore-user-config --ignore-rules --sandbox-old --json"
        return b"codex-cli 0.1.2"

    monkeypatch.setattr(runner, "_probe", probe)
    peer = term.Connector("", "studio", term.Zellij("fixture"), {"app": native})
    assert register(peer)["provider_status"] == {
        "codex": {"code": "unsupported_cli", "version": "0.1.2"},
        "claude": {"code": "disabled"},
    }
    assert not peer.runner.providers
    (native / "claude").unlink()
    assert runner._provider("claude").code == "missing_cli"
    (native / "codex").chmod(0o600)
    assert runner._provider("codex").code == "unsupported_cli"
    (native / "codex").chmod(0o700)

    def timeout(*args: object) -> bytes:
        raise subprocess.TimeoutExpired("private", 5)

    monkeypatch.setattr(runner, "_probe", timeout)
    assert runner._provider("codex") == runner.Provider("unknown")


@pytest.mark.parametrize(
    "output",
    [
        b"1.2.3\nsecret",
        b"1.2.3 /tmp/file",
        b"secret 1.2.3",
        b"1.2",
        b"\xff",
        b"1" * 1000,
    ],
)
def test_only_numeric_versions_leave_the_host(
    native: Path, monkeypatch: pytest.MonkeyPatch, output: bytes
) -> None:
    def probe(binary: str, args: list[str], timeout: float) -> bytes:
        return output if "--version" in args else FLAGS["claude"]

    monkeypatch.setattr(runner, "_probe", probe)
    info = runner._provider("claude")
    assert info.code == "available" and info.version is None


def test_machine_registration_is_filtered_and_bound_to_one_socket() -> None:
    with (
        TestClient(app) as client,
        client.websocket_connect("/ws/ui") as ui,
        client.websocket_connect("/ws/terminal") as conn,
    ):
        assert ui.receive_json()["type"] == "welcome"
        details = {
            "machine": "studio",
            "projects": ["app", "site", "/private/path"],
            "providers": ["claude", "custom"],
            "agent_options": True,
            "provider_status": {
                "codex": {"code": "available", "version": "0.1.2"},
                "claude": {"code": "available", "version": "2.0.0", "key": "secret"},
                "custom": {"code": "secret"},
            },
            "claude_profiles": ["work", "work", "../private", 1, "--flag", "a" * 33],
            "backend": "/private/bin",
            "command": "wrapper",
            "env": {"CLAUDE_CONFIG_DIR": "/private/path"},
        }
        conn.send_json({"type": "term_register", "payload": details})
        assert conn.receive_json()["type"] == "term_registered"
        machine = ui.receive_json()["payload"]["machines"][0]
        assert machine["providers"] == ["claude"] and machine["agent_options"]
        assert machine["projects"] == ["app", "site"]
        assert machine["claude_profiles"] == ["work"]
        assert machine["provider_status"] == {
            "codex": {"code": "unknown"},
            "claude": {"code": "available", "version": "2.0.0"},
        }
        assert all(s not in str(machine) for s in ("private", "secret", "wrapper"))
        details.update(claude_profiles=["other"], providers=["codex"])
        conn.send_json({"type": "term_register", "payload": details})
        assert conn.receive_json()["payload"]["code"] == "already_registered"
        with client.websocket_connect("/ws/ui") as second:
            assert second.receive_json()["payload"]["terminals"]["machines"] == [
                machine
            ]


def test_legacy_and_malformed_metadata_never_grant_options() -> None:
    with TestClient(app) as client, client.websocket_connect("/ws/ui") as ui:
        ui.receive_json()
        for fields in (
            {},
            {"agent_options": 1, "claude_profiles": ["work"], "provider_status": []},
            {
                "provider_status": {
                    "codex": {"code": ["available"]},
                    "claude": {"code": "private", "version": "secret"},
                }
            },
        ):
            with client.websocket_connect("/ws/terminal") as conn:
                payload = {"machine": "studio", "providers": ["claude"], **fields}
                conn.send_json({"type": "term_register", "payload": payload})
                assert conn.receive_json()["type"] == "term_registered"
                machine = ui.receive_json()["payload"]["machines"][0]
                assert machine["providers"] == ["claude"]
                assert machine["provider_status"] == {
                    p: {"code": "unknown"} for p in FLAGS
                }
                assert not machine["claude_profiles"] and not machine["agent_options"]
            assert ui.receive_json()["payload"]["machines"] == []


def test_named_profiles_need_native_claude_even_when_npm_shadows_it(
    native: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    npm = native / "npm"
    script = npm / "node_modules/@anthropic-ai/claude-code/cli.js"
    script.parent.mkdir(parents=True)
    script.write_bytes(b"#!/usr/bin/env node\n")
    script.chmod(0o700)
    (npm / "claude").symlink_to(script)
    node = npm / "node"
    node.write_bytes(b"\x7fELF")
    node.chmod(0o700)
    monkeypatch.setenv("PATH", f"{npm}:{native}")
    monkeypatch.setenv("TETHER_PROVIDERS", "claude")

    def probe(binary: str, args: list[str], timeout: float) -> bytes:
        assert binary in (str(script), str(native / "claude"))
        return b"2.1.3" if "--version" in args else FLAGS["claude"]

    monkeypatch.setattr(runner, "_probe", probe)
    assert runner._provider("claude").binary == str(script)
    peer = term.Connector(
        "",
        "studio",
        term.Zellij("fixture"),
        {"app": native},
        claude_profiles={"work": native},
    )
    assert peer.runner.binaries == {"claude": str(native / "claude")}
    assert register(peer)["claude_profiles"] == ["work"]
    monkeypatch.setenv("PATH", str(npm))
    peer = term.Connector(
        "",
        "studio",
        term.Zellij("fixture"),
        {"app": native},
        claude_profiles={"work": native},
    )
    assert peer.runner.providers == ["claude"] and not register(peer)["claude_profiles"]
    node.write_bytes(b"#!/bin/sh\nexit 0")
    monkeypatch.setattr(runner, "_probe", lambda *args: pytest.fail("ran wrapper"))
    assert runner._provider("claude").code == "unsupported_cli"
