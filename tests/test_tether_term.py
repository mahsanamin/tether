"""The terminal connector: session list parsing, view-only input, and the pty
plumbing (tested with `cat` instead of zellij)."""

import os
import select
import time

from cli.tether_term import Attachment, parse_list_sessions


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
