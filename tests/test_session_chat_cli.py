"""Run the installed shell command outside the checkout, against real member sockets."""

import asyncio
import hashlib
import json
import stat
import sys
from argparse import Namespace
from pathlib import Path
from uuid import uuid4

import pytest
from test_room_attach import CODEX, invitation, listing, register
from test_room_members import MEMBER, TOKEN, change, owner, server, snapshot
from test_session_chat import pinned, reserve
from websockets.asyncio.server import serve

from cli import live_sessions, session_chat
from cli.room_client import RoomError

CLI = Path(sys.executable).with_name("tether-room")


@pytest.mark.parametrize("running", [False, True])
def test_join_from_another_project_pair_post_read_and_wait(
    tmp_path, monkeypatch, running
):
    project = tmp_path / "another project"
    project.mkdir()
    env = dict(
        TMPDIR=str(tmp_path),
        PATH="/usr/bin:/bin",
        CODEX_THREAD_ID=str(uuid4()),
        TETHER_TOKEN=TOKEN,
        TETHER_MCP_URL="ws://bad.invalid/ws/ui",
        TETHER_ROOM_MEMBER_FILE="must-not-read-this",
    )
    with (
        server(monkeypatch) as client,
        owner(client) as ui,
        client.websocket_connect("/ws/terminal") as term,
    ):
        if running:
            register(term)
            row = dict(
                CODEX, id=live_sessions.identity("codex", env["CODEX_THREAD_ID"])
            )
            listing(ui, term, row)
            creds = change(
                ui,
                "room_create",
                title="New room",
                attach=dict(machine="box", key=row["key"]),
            )
            invitation(term, creds, row)
        else:
            target = pinned(ui, term)
            creds = reserve(ui, target)
        mid, room = creds["member_id"], creds["room_id"]
        joins, frames = [], []

        # The isolated app runs on TestClient's loop. Relay only one member
        # exchange at a time so the installed client has a real loopback URL.
        async def relay(ws):
            assert ws.request.path == MEMBER
            assert (
                "cookie" not in ws.request.headers
                and "authorization" not in ws.request.headers
            )
            with client.websocket_connect(MEMBER) as sock:
                async for raw in ws:
                    assert TOKEN not in raw
                    event = json.loads(raw)
                    frames.append(event["type"])
                    if event["type"] == "room_join":
                        joins.append(event["payload"])
                    sock.send_json(event)
                    reply = sock.receive_json()
                    await ws.send(json.dumps(reply))
                    if reply["type"] == "room_error":
                        return

        async def start(*args, context=env):
            return await asyncio.create_subprocess_exec(
                CLI,
                "--session",
                mid,
                *args,
                env=context,
                cwd=project,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                stdin=asyncio.subprocess.PIPE,
            )

        async def result(proc, body=None, code=0):
            try:
                out, err = await asyncio.wait_for(proc.communicate(body), 8)
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
            assert all(
                s.encode() not in out + err
                for s in (TOKEN, joins[0]["secret"], "Traceback")
            )
            assert proc.returncode == code, err
            if code:
                assert not out
                return err.decode()
            assert not err
            return out.decode()

        async def check():
            async with serve(relay, "127.0.0.1", 0) as sock:
                url = f"http://127.0.0.1:{sock.sockets[0].getsockname()[1]}"
                name = "codex" if running else "Designer"
                join = (
                    "join",
                    room,
                    "--server",
                    url,
                    "--as=" + name,
                    "--kind",
                    "codex",
                    *(["--running"] if running else []),
                )
                proc = await start(*join)
                line = await asyncio.wait_for(proc.stderr.readline(), 6)
                claim = joins[0]
                expected = dict(name=name, kind="codex", tab_id=None)
                if running:
                    expected["conversation_id"] = row["id"]
                assert claim["claim"] == expected
                secret = claim["secret"]
                assert secret.encode() not in line and TOKEN.encode() not in line
                code = hashlib.sha256(("pair:" + secret).encode()).hexdigest()[:12]
                assert code in line.decode()
                assert snapshot(ui, room)["members"][0]["join_code"] == code
                change(
                    ui, "room_session_confirm", room_id=room, member_id=mid, code=code
                )
                joined = await result(proc)
                assert "Joined as @" + name in joined and "--session " + mid in joined
                assert "wait --follow --mentions" in joined
                [folder] = list(tmp_path.glob("tether-chat-*"))
                [key] = list(folder.iterdir())
                assert stat.S_IMODE(folder.stat().st_mode) == 0o700
                assert stat.S_IMODE(key.stat().st_mode) == 0o600
                assert not list(project.iterdir())
                assert "appearance" in joined
                look = json.loads(
                    await result(
                        await start(
                            "appearance", "--icon", "flask", "--color", "gold", "--json"
                        )
                    )
                )
                assert look["icon"] == "flask" and look["color"] == "gold"
                assert look["member_id"] == mid and look["room_id"] == room
                saved = snapshot(ui, room)
                assert not saved["messages"]
                assert saved["members"][0]["icon"] == "flask"
                assert saved["members"][0]["color"] == "gold"
                if running:
                    assert not saved["agents"]
                    change(
                        ui,
                        "room_member_update",
                        room_id=room,
                        member_id=mid,
                        color="teal",
                    )
                else:
                    assert saved["agents"][0]["icon"] == "flask"
                    assert saved["agents"][0]["color"] == "gold"
                    change(
                        ui,
                        "room_member_update",
                        room_id=room,
                        member_id=mid,
                        color="rose",
                        error="stale_request",
                    )
                    change(ui, "room_agent_update", **target, color="teal")
                assert snapshot(ui, room)["members"][0]["color"] == "teal"
                reset = await result(await start("appearance", "--icon", ""))
                assert "default" in reset and "teal" in reset
                assert snapshot(ui, room)["members"][0]["icon"] == ""
                assert "Posted message" in await result(
                    await start("post", "--stdin"), b"Hello $HOME\nPlain text."
                )
                assert (
                    snapshot(ui, room)["messages"][-1]["text"]
                    == "Hello $HOME\nPlain text."
                )
                assert "Hello $HOME" in await result(await start("read"))
                listening = await start("wait", "--follow", "--mentions", "--json")
                async with asyncio.timeout(6):
                    while not snapshot(ui, room)["member_waits"]:
                        await asyncio.sleep(0.05)
                change(ui, "room_note", room_id=room, text="Unaddressed note")
                change(
                    ui,
                    "room_member_message",
                    member_id=mid,
                    room_id=room,
                    text="Are you there?",
                )
                answer = json.loads(await result(listening))
                assert [m["text"] for m in answer["messages"]] == [
                    f"@{name} Are you there?"
                ]
                assert "Joined as" in await result(await start(*join))
                assert all(j["secret"] == secret for j in joins)
                assert set(frames) == {
                    "room_join",
                    "room_post",
                    "room_read",
                    "room_appearance",
                }
                count = len(joins)
                assert "private session state" in await result(
                    await start("read", context=env | {"CODEX_THREAD_ID": "other"}),
                    code=1,
                )
                assert "private session state" in await result(
                    await start(*join[:3], "https://other.invalid", *join[4:]), code=1
                )
                await result(await start("create", "other"), code=2)
                await result(await start("post", "--stdin"), secret.encode(), code=1)
                key.chmod(0o644)
                await result(await start("read"), code=1)
                assert len(joins) == count

        asyncio.run(check())


@pytest.mark.parametrize(
    "server",
    [
        "http://remote.example",
        "https://a:0",
        "https://a:99999",
        "https://user:pass@a",
        "wss://a",
        "https://a/path",
        "https://a?secret",
        "https://a#x",
    ],
)
def test_no_untrusted_origin_or_private_path_in_errors(tmp_path, monkeypatch, server):
    monkeypatch.setattr(session_chat.tempfile, "gettempdir", lambda: str(tmp_path))
    args = Namespace(
        session=str(uuid4()),
        command="join",
        server=server,
        room_id=str(uuid4()),
        kind="claude",
        member_name="Review",
    )
    with pytest.raises(RoomError) as failed:
        session_chat.session_member(args)
    assert server not in str(failed.value)
    assert not list(tmp_path.iterdir())


def test_never_follow_session_state_symlinks(tmp_path, monkeypatch):
    monkeypatch.setattr(session_chat.tempfile, "gettempdir", lambda: str(tmp_path))
    mid = str(uuid4())
    args = Namespace(
        session=mid,
        command="join",
        server="https://relay.tail.example:8443",
        room_id=str(uuid4()),
        kind="claude",
        member_name="Review",
    )
    path = session_chat._profile(mid)
    target = tmp_path / "other"
    path.symlink_to(target)
    with pytest.raises(RoomError):
        session_chat.session_member(args)
    assert not target.exists()
    path.unlink()
    path.parent.rmdir()
    path.parent.symlink_to(tmp_path)
    with pytest.raises(RoomError):
        session_chat.session_member(args)
    assert not list(tmp_path.glob("*.json"))
