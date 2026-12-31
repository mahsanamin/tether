"""Fresh installs and upgrades must leave the legacy queue dormant."""

import os
import sqlite3
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from server import config
from server.main import app, hub


def snapshot():
    with sqlite3.connect(os.environ["TETHER_DB"]) as db:
        return {
            table: db.execute(f"SELECT * FROM {table}").fetchall()
            for table in ("sessions", "messages", "tasks", "attachments", "widgets")
        }


def test_default_never_creates_a_chat(tmp_path):
    assert config.load(tmp_path)["server"]["legacy_routines"] is False
    with TestClient(app) as client, client.websocket_connect("/ws/ui") as ui:
        welcome = ui.receive_json()["payload"]
        assert welcome == {
            "legacy": False,
            "terminals": {"machines": []},
            "quota": True,
        }
        assert not any(snapshot().values())


def test_upgrade_preserves_history_and_blocks_submission_and_replay(monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(hub, "legacy", True)
        with TestClient(app) as client, client.websocket_connect("/ws/ui") as ui:
            sid = ui.receive_json()["payload"]["session_id"]
            aid = client.post(
                "/upload", files={"file": ("old.txt", b"old", "text/plain")}
            ).json()["attachment_id"]
            ui.send_json({"type": "user_message", "payload": {"text": "pending"}})
            assert ui.receive_json()["type"] == "message_appended"
            with sqlite3.connect(os.environ["TETHER_DB"]) as db:
                db.execute(
                    "UPDATE attachments SET kind='audio', transcript='spoken command'"
                )
    before = snapshot()
    tid = before["tasks"][0][0]
    with TestClient(app) as client, client.websocket_connect("/ws/ui") as ui:
        assert "sessions" not in ui.receive_json()["payload"]
        for kind, payload in (
            ("subscribe", {"session_id": sid}),
            ("user_message", {"text": "typed command"}),
            ("user_message", {"attachment_ids": [aid]}),
            ("redispatch", {"task_id": tid}),
            ("cancel", {"task_id": tid}),
            ("help_request", {"command": "ls"}),
        ):
            ui.send_json({"type": kind, "payload": payload})
            assert ui.receive_json()["payload"]["code"] == "legacy_disabled"
        with pytest.raises(WebSocketDisconnect) as refused:
            with client.websocket_connect("/ws/routine"):
                pytest.fail("routine admitted")
        assert refused.value.code == 1008
        for path in ("/api/sessions", f"/api/sessions/{sid}/reply", "/upload"):
            assert client.post(path, json={}).status_code == 403
        for path in (
            "/api/status",
            f"/api/sessions/{sid}/messages",
            f"/attachment/{aid}",
        ):
            assert client.get(path).status_code == 403
    assert snapshot() == before
    monkeypatch.setattr(hub, "legacy", True)
    with TestClient(app) as client, client.websocket_connect("/ws/routine") as routine:
        routine.send_json({"type": "register", "payload": {"routine_id": "test"}})
        assert routine.receive_json()["type"] == "registered"
        assert routine.receive_json()["payload"]["task_id"] == tid
        assert client.get(f"/attachment/{aid}").content == b"old"


def test_fresh_install_loads_only_server_and_connector(tmp_path):
    # Mock all host operations, including process management.
    for name in ("uv", "zellij", "sleep", "curl", "launchctl", "pkill"):
        tool = tmp_path / name
        tool.write_text(f'#!/bin/sh\necho "{name} $*" >> "$HOME/calls"\n')
        tool.chmod(0o755)
    subprocess.run(
        ["bash", "deploy/install.sh"],
        env={"HOME": str(tmp_path), "PATH": f"{tmp_path}:/usr/bin:/bin"},
        check=True,
    )
    calls = (tmp_path / "calls").read_text()
    assert "com.tether.routine" not in calls
    assert "pkill" not in calls
    for name in ("server", "term"):
        plist = Path(tmp_path, "Library", "LaunchAgents", f"com.tether.{name}.plist")
        assert f"launchctl load {plist}" in calls
