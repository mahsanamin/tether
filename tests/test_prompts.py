"""Exercise the actual editor through Git, plus both delivery gates."""

import asyncio
import json
import os
import shlex
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from cli.prompt_socket import PromptSocket
from cli.tether_term import Connector, Zellij
from server.prompts import prompt
from server.terminals import TermRelay


def item(pane="1", kind="commit", generation="a"):
    return dict(session="build", pane=pane, kind=kind, generation=generation * 32)


def test_relay_snapshot_and_exactly_one_delivery():
    async def check():
        sent = AsyncMock()
        relay = TermRelay(sent, lambda: [])

        async def report(host, name, **payload):
            await relay.connector_message(
                host, {"type": "term_" + name, "payload": payload}, lambda _: True
            )

        for host in ("desk", "laptop"):
            await report(host, "register", machine=host)
            await report(host, "sessions", sessions=[{"name": "build"}])

        def machines():
            return relay.machines_payload()["machines"]

        assert all(not m["monitored"] and not m["prompts"] for m in machines())
        hidden = dict(item("2", "private"), question="secret", choices=["yes"])
        await report("desk", "prompts", prompts=[item(), item(), hidden])
        await report("laptop", "prompts", prompts=[item("1", "subject")])
        assert [len(m["prompts"]) for m in machines()] == [2, 1]
        assert "secret" not in str(machines())
        sent.reset_mock()
        request = dict(item(), machine="desk", answer="Cancel")
        for override in (
            {"pane": "2"},
            {"session": "other"},
            {"machine": "other"},
            {"answer": "yes"},
            {"generation": "old"},
            {},
            {},
        ):
            await relay.ui_message("ui", "term_answer", request | override)
        calls = [c for c in sent.await_args_list if c.args[0] == "desk"]
        assert len(calls) == 1
        assert calls[0].args[1]["payload"]["answer"] == "Cancel"
        assert machines()[0]["prompts"][0]["sending"]
        await report("desk", "prompts", prompts=[item(), hidden])
        assert machines()[0]["prompts"][0]["sending"]
        await report("desk", "prompts", prompts=[hidden])
        assert [len(m["prompts"]) for m in machines()] == [1, 1]
        await relay.connector_disconnect("desk")
        assert [m["name"] for m in machines()] == ["laptop"]
        duplicate = AsyncMock()
        await report(duplicate, "register", machine="laptop")
        duplicate.close.assert_awaited_once()
        assert len(machines()[0]["prompts"]) == 1
        await relay.connector_disconnect("laptop")
        await report("new", "register", machine="laptop")
        await report("laptop", "prompts", prompts=[item()])
        assert not machines()[0]["prompts"]

    asyncio.run(check())


def test_retired_editor_does_not_reappear_when_session_name_is_reused():
    async def check():
        relay = TermRelay(AsyncMock(), lambda: [])
        c = Connector("", "desk", Zellij())
        c.prompts = PromptSocket(c)

        async def report(kind, payload):
            await relay.connector_message(
                "desk", {"type": kind, "payload": payload}, lambda _: True
            )

        c.send = report
        await report("term_register", {"machine": "desk"})
        await c._snapshot([], None)
        # A short-lived session starts and ends between identical polls.
        writer = Mock()
        c.prompts.pending["build", "1"] = item(), writer
        await c.prompts.publish()
        await c._snapshot([], None)
        writer.close.assert_called_once()
        assert not c.prompts.pending
        await c._snapshot([{"name": "build", "exited": False}], None)
        machine = relay.machines_payload()["machines"][0]
        assert machine["monitored"] and not machine["prompts"]

    asyncio.run(check())


def test_socket_replacement_desktop_disconnect_and_duplicates():
    async def check():
        c = Connector("", "desk", Zellij())
        c.known = {"build"}
        c.prompts = PromptSocket(c)
        updates = asyncio.Queue()

        async def sent(t, p):
            updates.put_nowait(p["prompts"])

        c.send = sent

        async def connect(data):
            a, b = socket.socketpair()
            reader, writer = await asyncio.open_connection(sock=a)
            asyncio.create_task(c.prompts.receive(reader, writer))
            r, w = await asyncio.open_connection(sock=b)
            w.write(json.dumps(data).encode() + b"\n")
            return r, w, await updates.get()

        r1, w1, first = await connect(item())
        r2, w2, both = await connect(item("2", "subject"))
        assert len(both) == 2
        w1.close()
        assert await updates.get() == both[1:]
        r3, w3, new = await connect(item("2", "subject"))
        assert await r2.read() == b""
        assert new[0]["generation"] != both[1]["generation"]

        async def reply(p, **changes):
            await c.handle(
                {
                    "type": "term_answer",
                    "payload": {**p, "machine": "desk", "answer": "public", **changes},
                }
            )

        await reply(first[0], answer="Cancel")
        await reply(both[1])
        for bad in (
            {"machine": "wrong"},
            {"pane": "1"},
            {"session": "else"},
            {"answer": "bad\nline"},
            {"answer": "\x1b"},
        ):
            await reply(new[0], **bad)
        assert not new[0].get("sending")
        await reply(new[0])
        await reply(new[0])
        assert await r3.readline() == b'"public"\n'
        assert updates.empty()
        c.prompts.disconnect()
        assert await r3.read() == b""
        assert not c.prompts.pending
        w2.close()
        w3.close()

    asyncio.run(asyncio.wait_for(check(), 5))


@pytest.mark.parametrize("mode", ["remote", "desk", "private"])
def test_git_editor_real_commit(tmp_path, mode):
    # Give Git a tty without a shell or any real user repository.
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, env=env)

    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "ZELLIJ_SESSION_NAME": "build",
        "ZELLIJ_PANE_ID": "7",
        "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
        "GIT_EDITOR": shlex.quote(sys.executable) + " -m cli.git_editor",
    }
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "TETHER_PRIVATE"):
        env.pop(key, None)
    if mode == "private":
        env["TETHER_PRIVATE"] = "1"
    git("init", "-q")
    master, slave = os.openpty()
    try:
        with socket.socket(socket.AF_UNIX) as listener:
            # pytest temp paths can exceed the Unix socket path limit.

            with tempfile.TemporaryDirectory(dir="/tmp") as directory:
                env["TETHER_INPUT_SOCKET"] = directory + "/editor"
                listener.bind(env["TETHER_INPUT_SOCKET"])
                listener.listen()
                listener.settimeout(5)
                proc = subprocess.Popen(
                    [
                        "git",
                        "-c",
                        "user.name=Test",
                        "-c",
                        "user.email=test@example.org",
                        "commit",
                        "--allow-empty",
                    ],
                    cwd=tmp_path,
                    stderr=slave,
                    stdout=subprocess.DEVNULL,
                    env=env,
                )
                try:
                    if mode != "remote":
                        peer, _ = listener.accept()
                        with peer:
                            peer.settimeout(3)
                            assert json.loads(peer.recv(1024))["kind"] == (
                                "private" if mode == "private" else "commit"
                            )
                            os.write(master, b"x")
                            assert peer.recv(1) == b""
                            os.write(master, b"2\n")
                        assert proc.wait(timeout=5) != 0
                        assert not list(
                            (tmp_path / ".git" / "refs" / "heads").glob("*")
                        )
                        return
                    for kind, answer in [
                        ("commit", "Write subject"),
                        ("subject", "Keep $(echo literal) as text"),
                    ]:
                        peer, _ = listener.accept()
                        with peer:
                            peer.settimeout(3)
                            assert json.loads(peer.recv(1024)) == {
                                "kind": kind,
                                "session": "build",
                                "pane": "7",
                            }
                            peer.sendall(json.dumps(answer).encode() + b"\n")
                            assert peer.recv(1) == b""
                    assert proc.wait(timeout=5) == 0
                    assert git("log", "-1", "--format=%s").decode().strip() == answer
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait(timeout=2)
    finally:
        os.close(master)
        os.close(slave)


def test_fake_prompts_and_unsupported_tools():
    assert prompt("Password:") is None
    assert prompt(item(kind="shell")) is None
    assert prompt(item(pane="1\n")) is None


def test_connector_listener_sends_only_to_the_waiting_editor():
    async def check(path):
        c = Connector("", "desk", Zellij())
        c.known = {"build"}
        c.send = AsyncMock()

        async def connected():
            reader, writer = await asyncio.open_unix_connection(path)
            writer.write(b'{"kind":"subject","session":"build","pane":"8"}\n')
            while not c.send.await_count:
                await asyncio.sleep(0.01)
            current = c.send.await_args.args[1]["prompts"][0]
            await c.handle(
                {
                    "type": "term_answer",
                    "payload": {**current, "machine": "desk", "answer": "literal text"},
                }
            )
            assert await reader.readline() == b'"literal text"\n'
            writer.close()
            while c.prompts.pending:
                await asyncio.sleep(0.01)
            assert c.send.await_args.args[1] == {"prompts": []}

        c._connect = connected
        await c.run(path)
        assert not path.exists()

    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        asyncio.run(asyncio.wait_for(check(Path(directory) / "editor"), 5))


def test_connector_restart_only_replaces_stale_socket():
    from cli.tether_term import bind_prompt_socket

    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        path = Path(directory) / "editor"
        with socket.socket(socket.AF_UNIX) as original:
            bind_prompt_socket(original, path)
            with socket.socket(socket.AF_UNIX) as other:
                with pytest.raises(FileExistsError):
                    bind_prompt_socket(other, path)
        with socket.socket(socket.AF_UNIX) as restarted:
            bind_prompt_socket(restarted, path)
            assert path.is_socket()
        path.unlink()
        path.write_text("keep")
        with socket.socket(socket.AF_UNIX) as other:
            with pytest.raises(FileExistsError):
                bind_prompt_socket(other, path)
        assert path.read_text() == "keep"
