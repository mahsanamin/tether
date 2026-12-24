"""The terminal connector: session list parsing, view-only input, and the pty
plumbing (tested with `cat` instead of zellij)."""

import asyncio
import os
import select
import time

from cli.tether_term import Attachment, Connector, Zellij, parse_list_sessions


def test_parse_list_sessions():
    text = (
        "work [Created 2h 5m ago] \n"
        "\x1b[32mnotes\x1b[0m [Created 10s ago] (current)\n"
        "old [Created 3days ago] (EXITED - attach to resurrect)\n"
        "bad;name [Created 1s ago]\n"
        "\n"
    )
    got = parse_list_sessions(text)
    assert [s["name"] for s in got] == ["work", "notes", "old"]
    assert got[0]["created"] == "2h 5m"
    assert got[2]["exited"] is True and got[0]["exited"] is False


def _read(fd, want, seconds=3.0):
    out = b""
    end = time.time() + seconds
    while time.time() < end and want not in out:
        r, _, _ = select.select([fd], [], [], 0.1)
        if r:
            out += os.read(fd, 4096)
    return out


def test_connector_refuses_typing_on_progress_with_an_older_relay() -> None:
    class Echo(Zellij):
        def attach(self, session: str, rows: int, cols: int) -> Attachment:
            return Attachment(["cat"], rows, cols, None)

    async def exercise() -> None:
        conn = Connector("ws://unused", "desk", Echo("unused"))
        name = "room-0123456789abcdef"
        conn.known.add(name)
        stream = {"stream": "s"}
        await conn.handle(
            {"type": "term_attach", "payload": dict(stream, session=name)}
        )
        try:
            await conn.handle({"type": "term_typing", "payload": dict(stream, on=True)})
            assert not conn.streams["s"].typing
        finally:
            await conn.handle({"type": "term_detach", "payload": stream})

    asyncio.run(exercise())


def test_attachment_is_view_only_until_typing_is_on():
    att = Attachment(["cat"], 24, 80, None)
    try:
        att.write("dropped\n")  # Type is off: nothing reaches the program
        assert b"dropped" not in _read(att.master, b"dropped", 0.5)
        att.typing = True
        att.write("hello\n")
        assert b"hello" in _read(att.master, b"hello")
        att.resize(30, 100)  # must not raise
    finally:
        att.close()
    assert att.proc.poll() is not None


def test_proxy_login_requires_tls_and_never_follows_redirects(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock, Mock

    import pytest
    from websockets.datastructures import Headers
    from websockets.exceptions import InvalidStatus
    from websockets.http11 import Response

    from cli import tether_term as t

    headers = Headers({"WWW-Authenticate": 'Basic realm="Private"'})
    challenge = InvalidStatus(Response(401, "Unauthorized", headers))
    redirect = InvalidStatus(
        Response(302, "Found", Headers({"Location": "wss://other"}))
    )
    username = Mock(return_value="desk")
    monkeypatch.setattr("builtins.input", username)
    monkeypatch.setattr(t.getpass, "getpass", lambda _: "example")
    monkeypatch.setattr(t.sys.stdin, "isatty", lambda: True)

    async def check():
        for scheme in ["ws", "wss"]:
            connector = t.Connector(
                f"{scheme}://example.test/ws/terminal", "studio", t.Zellij()
            )
            connector.run_once = AsyncMock(side_effect=challenge)
            with pytest.raises(SystemExit):
                await connector._connect()
            if scheme == "ws":
                username.assert_not_called()
                assert connector.proxy_auth is None
            else:
                username.assert_called_once()
                assert connector.proxy_auth == t.build_authorization_basic(
                    "desk", "example"
                )
                assert connector.run_once.await_count == 2
                assert (
                    t.DirectConnection(connector.url).process_redirect(redirect)
                    is redirect
                )

    asyncio.run(check())
