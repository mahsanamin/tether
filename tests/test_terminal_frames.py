"""A Zellij repaint reaches the browser in one message, however the PTY cuts it."""

import asyncio
import base64
import sys

import pytest

from cli.terminal_frames import (
    BEGIN,
    END,
    HANDSHAKE,
    MAX_FRAME,
    QUERY,
    SUPPORTED,
    Frames,
)
from cli.tether_term import Attachment, Connector

FRAME = BEGIN + b"\x1b[?25l\x1b[1;1Hfloating\x1b[2;1Hpreview" + END
STREAM = (
    b"hello" + HANDSHAKE + QUERY + b"\x1b[?1049h" + FRAME + b"echo" + FRAME + b"\x1b[0m"
)


@pytest.mark.parametrize("size", [1, 2, 3, 5, 7, 8, 9, 13, 1024, len(STREAM)])
def test_any_read_size_keeps_frames_whole(size):
    frames = Frames(negotiate=True)
    sent, asked = [], 0
    for pos in range(0, len(STREAM), size):
        data, query = frames.feed(STREAM[pos : pos + size])
        asked += query
        if data:
            sent.append(data)
    assert asked == 1
    assert b"".join(sent) + frames.flush() == STREAM.replace(QUERY, b"")
    for message in sent:
        assert message.count(BEGIN) == message.count(END)


def test_ordinary_output_is_not_held():
    frames = Frames()
    for data in (b"x", b"prompt $ ", b"\x1b[1;1H", b"\x1b[?25h"):
        assert frames.feed(data) == (data, False)


def test_only_the_client_handshake_is_answered():
    ignored = (
        (Frames(), HANDSHAKE + QUERY),  # not a Zellij client
        (Frames(negotiate=True), QUERY),
        (Frames(negotiate=True), b"text" + QUERY),
        (Frames(negotiate=True), HANDSHAKE + b"$ " + QUERY),
        (Frames(negotiate=True), BEGIN + HANDSHAKE + QUERY + END),
    )
    for frames, data in ignored:
        assert frames.feed(data) == (data, False)
    frames = Frames(negotiate=True)
    assert frames.feed(HANDSHAKE + QUERY) == (HANDSHAKE, True)
    assert frames.feed(FRAME + QUERY) == (FRAME + QUERY, False)
    # A session switch inside the client repeats the handshake.
    assert frames.feed(HANDSHAKE + QUERY) == (HANDSHAKE, True)


def test_one_handshake_gets_one_reply():
    # A bare repeat, in the same read and in a later one.
    frames = Frames(negotiate=True)
    assert frames.feed(HANDSHAKE + QUERY + QUERY) == (HANDSHAKE + QUERY, True)
    assert frames.feed(QUERY) == (QUERY, False)
    frames = Frames(negotiate=True)
    assert frames.feed(HANDSHAKE + QUERY) == (HANDSHAKE, True)
    assert frames.feed(QUERY) == (QUERY, False)


def test_an_oversized_or_unfinished_frame_is_bounded_and_not_lost():
    frames = Frames()
    body = BEGIN + b"y" * (MAX_FRAME * 2) + END + b"after"
    sent = [frames.feed(body[i : i + 16384])[0] for i in range(0, len(body), 16384)]
    assert len(base64.b64encode(max(sent, key=len))) < 256 * 1024
    assert b"".join(sent) + frames.flush() == body
    frames.feed(BEGIN + b"cut off")
    assert frames.flush() == BEGIN + b"cut off"
    # After giving up, later output is not held for the missing end.
    assert frames.feed(b"later") == (b"later", False)


PROGRAM = """
import os, sys, time, tty
tty.setraw(0)
os.write(1, b"\\x1b[14t\\x1b[16t\\x1b]11;?\\x1b\\\\\\x1b]10;?\\x1b\\\\")
os.write(1, b"\\x1b[?2026$p")
reply = b""
while not reply.endswith(b"$y"):
    reply += os.read(0, 64)
os.write(1, b"\\x1b[?2026h" + reply[2:] + b"z" * 9000 + b"\\x1b[?2026l")
os.write(1, b"\\x1b[?2026hnever ends")
time.sleep(30)
"""


def test_view_only_stream_sends_one_repaint_and_releases_an_unfinished_one():
    async def run():
        sent = []
        connector = Connector.__new__(Connector)
        connector.senders, connector.streams = {}, {}

        async def send(kind, payload):
            sent.append(base64.b64decode(payload["data"]))

        connector.send = send
        att = Attachment([sys.executable, "-c", PROGRAM], 24, 80, None)
        att.zellij = True
        try:
            connector.streams["s"] = att
            connector._pump("s", att)
            async with asyncio.timeout(10):
                while not any(b"never ends" in data for data in sent):
                    await asyncio.sleep(0.01)
            assert not att.typing
        finally:
            asyncio.get_running_loop().remove_reader(att.master)
            connector.senders.pop("s").cancel()
            await att.stop()
        assert b"".join(sent[:-2]) == HANDSHAKE
        assert sent[-2:] == [
            BEGIN + SUPPORTED[2:] + b"z" * 9000 + END,
            BEGIN + b"never ends",
        ]

    asyncio.run(run())
