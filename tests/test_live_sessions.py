"""Provider discovery and one-shot delivery to isolated, same-user test peers."""

import asyncio
import json
import os
import secrets
import sys
import tempfile
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from websockets.asyncio.server import unix_serve

from cli import live_codex, live_invite, live_sessions, session_chat
from cli.room_client import RoomError
from cli.tether_term import Connector, Zellij
from server import protocol as P

START = "Tue Dec 15 11:34:00 2026"
TAB = dict(name="Review $(draft);", id="f" * 32)
TABS = dict(room_tabs=[TAB], tab_providers={TAB["id"]: "claude"})
SESSION = dict(name="team", exited=False, tabs=[TAB["name"]], **TABS)
SERVER = "https://example.test:4443"


@pytest.fixture
def local(monkeypatch):
    # Short paths fit the macOS and Linux Unix socket limits.
    with tempfile.TemporaryDirectory(
        dir="/private/tmp" if sys.platform == "darwin" else "/tmp"
    ) as folder:
        path = Path(folder).resolve()
        monkeypatch.setenv("HOME", str(path))
        monkeypatch.setenv("CODEX_HOME", str(path))
        monkeypatch.setenv("TETHER_PROVIDERS", "codex,claude")
        for key in (
            "CLAUDE_CONFIG_DIR",
            "CLAUDE_CODE_MESSAGING_SOCKET",
            "CLAUDE_CODE_SESSION_ID",
            "CODEX_THREAD_ID",
        ):
            monkeypatch.delenv(key, raising=False)
        yield path


def connector():
    backend = Zellij("/test/zellij")
    backend.sessions = AsyncMock(return_value=([SESSION.copy()], None))
    backend.tab_dirs["team"] = SimpleNamespace(
        live_report=AsyncMock(
            return_value=dict(tabs=SESSION["tabs"], session_tabs=[TAB], **TABS)
        ),
        targets=lambda name, tabs: [SimpleNamespace(tab=TAB, pane=0)],
    )
    client = Connector("wss://example.test:4443/ws/terminal", "office", backend)
    client.ws = AsyncMock()
    client.room_tabs = True
    client.catalog = live_invite.Catalog(client, SERVER)
    return client


def sent(client):
    return [json.loads(c.args[0]) for c in client.ws.send.await_args_list]


def request(row, **extra):
    return P.frame(
        P.TERM_SESSION_INVITE,
        dict(key=row["key"], member_id=str(uuid4()), room_id=str(uuid4()), **extra),
    )


async def deliver(client, frame):
    await client.handle(frame)
    await asyncio.gather(*client.catalog.tasks)


def test_utc_process_start_and_only_exact_coordinates(monkeypatch):
    monkeypatch.setattr(live_sessions.sys, "platform", "darwin")
    command = "/bin/claude -c"
    env = "SECRET=ignore ZELLIJ_PANE_ID=0 ZELLIJ_SESSION_NAME=team"

    def fake(argv, **kw):
        assert kw["env"] == {"LC_ALL": "C", "TZ": "UTC", "PATH": "/usr/bin:/bin"}
        assert argv[0] == "/bin/ps" and "-p" in argv and "42" in argv
        if argv[-1] == "comm=":
            return (START + " /usr/local/bin/claude\n").encode()
        return (command + (" " + env if argv[1] == "eww" else "")).encode()

    monkeypatch.setattr(live_sessions.subprocess, "check_output", fake)
    assert live_sessions._location(42, START) == ("team", 0)
    with pytest.raises(ValueError):
        live_sessions._location(42, "wrong time")
    env += " ZELLIJ_PANE_ID=8"
    with pytest.raises(ValueError):
        live_sessions._location(42, START)
    command += " ZELLIJ_SESSION_NAME=team"
    env = "ZELLIJ_PANE_ID=0"
    with pytest.raises(ValueError):
        live_sessions._location(42, START)


def test_claude_registration_recheck_notification_and_local_identity(
    local, monkeypatch
):
    pid, sid, token = os.getpid(), str(uuid4()), secrets.token_hex(16)
    config = local / ".claude-profiles" / "work"
    sockets = local / "cc-socks"
    sockets.mkdir(mode=0o700)
    path = sockets / f"{pid}.sock"
    registry = config / "sessions" / f"{pid}.json"
    registry.parent.mkdir(parents=True, mode=0o700)
    key = live_sessions.claude_key(registry, path)
    key.write_text(json.dumps(dict(procStart=START, peerToken=token)))
    key.chmod(0o600)
    original = dict(
        pid=pid,
        sessionId=sid,
        procStart=START,
        kind="interactive",
        entrypoint="cli",
        peerProtocol=1,
        messagingSocketPath=str(path),
        name="Private sample title",
        cwd="/private/absolute/path/repo",
        status="idle",
        statusUpdatedAt=1234000,
    )
    registry.write_text(json.dumps(original))
    monkeypatch.setattr(live_sessions, "_location", lambda *_: ("team", 0))
    frames = asyncio.Queue()

    async def peer(reader, writer):
        try:
            frames.put_nowait((await reader.read()).splitlines())
        finally:
            writer.close()
            await writer.wait_closed()

    async def check():
        client = connector()
        async with await asyncio.start_unix_server(peer, str(path)):
            path.chmod(0o600)
            await client.publish_sessions()
            [report] = sent(client)
            assert report["type"] == P.TERM_SESSIONS
            [row] = report["payload"]["conversations"]
            assert row["tab"] == TAB and row["pane"] == 0 and row["folder"] == "repo"
            assert row["updated"] == 1234 and row["name"] == original["name"]
            assert all(
                v not in json.dumps(report)
                for v in (sid, token, str(path), str(config), original["cwd"])
            )
            assert client.catalog.public(client.sessions, 1) == []
            monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
            monkeypatch.setenv("CLAUDE_CODE_MESSAGING_SOCKET", str(path))
            assert session_chat._running_id("claude") == row["id"]
            await client.publish_sessions()
            assert len(sent(client)) == 1
            for more in (
                {"text": "extra"},
                {"alias": "override"},
                {"slot": True},
                {"slot": "foo"},
                {"slot": 0},
                {"slot": 10000},
            ):
                await deliver(client, request(row, **more))
            assert len(sent(client)) == 1 and frames.empty()

            frame = request(row, slot=2)
            await deliver(client, frame)
            assert sent(client)[-1]["payload"]["status"] == "requested"
            auth, message = map(json.loads, await asyncio.wait_for(frames.get(), 2))
            assert auth == dict(type="auth", token=token)
            assert message.keys() == {"type", "msg_id", "message"}
            assert message["type"] == message["message"]["role"] == "user"
            assert message["msg_id"] == frame["payload"]["member_id"].replace("-", "")
            text = message["message"]["content"]
            assert "--as=Review-draft-2 --kind claude --running" in text
            assert SERVER in text and frame["payload"]["room_id"] in text
            assert all(
                v not in text
                for v in (token, sid, original["name"], original["cwd"], TAB["name"])
            )
            await deliver(client, frame)
            assert len(sent(client)) == 2 and frames.empty()
            # A new process or a new conversation in the very same live tab
            # receives neither authentication nor an invitation.
            registry.write_text(json.dumps(dict(original, sessionId=str(uuid4()))))
            await deliver(client, request(row))
            assert sent(client)[-1]["payload"]["status"] == "failed"
            assert await asyncio.wait_for(frames.get(), 2) == []
            registry.write_text(json.dumps(original))
            monkeypatch.setattr(live_invite, "_peer_pid", lambda sock: pid + 1)
            await deliver(client, request(row))
            assert await asyncio.wait_for(frames.get(), 2) == []
            key.chmod(0o644)
            await client.publish_sessions()
            assert sent(client)[-1]["payload"]["conversations"] == []
            assert all(
                f["type"] in (P.TERM_SESSIONS, P.TERM_SESSION_RESULT)
                for f in sent(client)
            )
            assert token not in repr(sent(client))

    asyncio.run(check())


def test_codex_only_loaded_cli_thread_and_no_resume(local, monkeypatch):
    folder = local / "app-server-control"
    folder.mkdir(mode=0o700)
    path = folder / "app-server-control.sock"
    sid = str(uuid4())
    thread = dict(
        id=sid,
        updatedAt=1234,
        cwd="/private/notes/repo",
        source="cli",
        status={"type": "active"},
        name="Private title",
        preview="Private content",
    )
    other = [
        dict(thread, id=str(uuid4()), **kwargs)
        for kwargs in (
            dict(status={"type": "notLoaded"}),
            dict(source="vscode"),
            dict(ephemeral=True),
            dict(parentThreadId=sid),
            dict(canAcceptDirectInput=False),
        )
    ]
    calls = []
    ids = [sid] + [t["id"] for t in other]

    async def peer(ws):
        async for raw in ws:
            event = json.loads(raw)
            method = event["method"]
            calls.append(event)
            if method == "initialized":
                continue
            if method == "initialize":
                result = {}
            elif method == "thread/loaded/list":
                result = dict(data=ids)
            elif method == "thread/list":
                assert event["params"]["includedThreadIds"] == ids
                result = dict(data=[thread, *other, dict(thread, id=str(uuid4()))])
            elif method == "thread/read":
                assert event["params"] == dict(threadId=sid, includeTurns=False)
                result = dict(thread=thread)
            else:
                assert method == "thread/queue/add"
                result = dict(
                    queuedSubmission=dict(
                        clientUserMessageId=event["params"]["clientUserMessageId"]
                    )
                )
            await ws.send(json.dumps(dict(id=event["id"], result=result)))

    async def check():
        client = connector()
        async with unix_serve(peer, str(path)):
            path.chmod(0o600)
            await client.publish_sessions()
            [row] = sent(client)[0]["payload"]["conversations"]
            assert (
                "tab" not in row
                and "terminal" not in row
                and row["provider"] == "codex"
            )
            assert sid not in repr(row) and "Private content" not in repr(row)
            assert row["id"] == live_sessions.identity("codex", sid)
            frame = request(row)
            await deliver(client, frame)
            await deliver(client, frame)
            assert sent(client)[-1]["payload"]["status"] == "requested"
            [queued] = [e["params"] for e in calls if e["method"] == "thread/queue/add"]
            assert queued["threadId"] == sid
            assert queued["clientUserMessageId"] == frame["payload"]["member_id"]
            assert "--as=codex --kind codex --running" in queued["input"][0]["text"]
            assert "Private" not in repr(queued)
            thread["status"] = {"type": "notLoaded"}
            await deliver(client, request(row))
            assert sent(client)[-1]["payload"]["status"] == "failed"
            assert calls[-1]["method"] == "thread/read"
            assert not any("resume" in e["method"] for e in calls)
            monkeypatch.setenv("TETHER_PROVIDERS", "claude")
            assert await live_sessions.discover(client.backend, [SESSION]) == []
        assert await live_codex.codex_sessions() == []

    asyncio.run(check())


def test_running_claim_comes_from_cli_environment_only(local, monkeypatch):
    monkeypatch.setattr(session_chat.tempfile, "gettempdir", lambda: str(local))
    monkeypatch.setattr(session_chat, "_local_tab", lambda: TAB["id"])
    args = Namespace(
        session=str(uuid4()),
        command="join",
        room_id=str(uuid4()),
        member_name="codex",
        kind="codex",
        server=SERVER,
        running=True,
    )
    with pytest.raises(RoomError):
        session_chat.session_member(args)
    sid = str(uuid4())
    monkeypatch.setenv("CODEX_THREAD_ID", sid)
    member = session_chat.session_member(args)
    assert member.claim == dict(
        kind="codex",
        name="codex",
        tab_id=None,
        conversation_id=live_sessions.identity("codex", sid),
    )
    monkeypatch.setenv("CODEX_THREAD_ID", str(uuid4()))
    args.command = "read"
    with pytest.raises(RoomError):
        session_chat.session_member(args)


def test_invitation_origin_uses_connector_or_configured_serve_only():
    assert live_invite.origin({}, "wss://example.test:4443/ws/terminal") == SERVER
    assert live_invite.origin(dict(session_origin=SERVER), "") == SERVER
    assert live_invite.origin({}, "") is None
    for value in (
        "https://example.test/extra",
        "https://server;echo",
        "http://remote",
        "http://user@host",
        3,
    ):
        assert live_invite.origin(dict(session_origin=value), "") is None
