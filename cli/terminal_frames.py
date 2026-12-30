"""Keep each Zellij repaint in one terminal output message.

A pseudo-terminal returns a repaint in small pieces (1 KiB on macOS). Sending
each piece alone lets the browser paint a half drawn screen, which blinks.
Zellij marks the start and end of a repaint (synchronized output) once the
terminal says it supports the markers, so the connector answers that question
and holds the bytes between the two markers. Nothing depends on timing.
"""

from __future__ import annotations

PREFIX = b"\x1b[?2026"
BEGIN = PREFIX + b"h"
END = PREFIX + b"l"
QUERY = PREFIX + b"$p"
SUPPORTED = PREFIX + b";2$y"  # "recognized, currently off"
# What the Zellij client writes right before it asks, when it attaches and again
# when it switches session. It draws pane text as cells, never as these bytes.
HANDSHAKE = b"\x1b[14t\x1b[16t\x1b]11;?\x1b\\\x1b]10;?\x1b\\"
# Raw bytes held for one repaint. With one more read on top, a message as base64
# stays under the server's 256K limit.
MAX_FRAME = 128 * 1024
# A repaint that never ends must not hold output back. Zellij writes one in
# milliseconds, so this only runs when something went wrong.
MAX_HOLD_SECONDS = 0.5


class Frames:
    """Cut a program's output into messages that do not split a repaint."""

    def __init__(self, negotiate: bool = False) -> None:
        self._held = bytearray()
        self._inside = False
        self._negotiate = negotiate
        self._recent = b""  # the end of what was already returned

    @property
    def holding(self) -> bool:
        return bool(self._held)

    def feed(self, data: bytes) -> tuple[bytes, bool]:
        """Take one read. Return the bytes that are ready to send, and whether
        to answer the client's question about synchronized output. Only the
        question in its startup handshake is answered, and it is then removed so
        the browser terminal cannot answer it too."""
        held, out, asked = self._held, bytearray(), False
        used = 0  # output that already answered for its handshake
        held += data
        while held:
            if self._inside:
                end = held.find(END)
                if end < 0:
                    break
                self._inside = False
                cut = end + len(END)
            else:
                start = held.find(PREFIX)
                if start < 0:
                    cut = len(held) - _partial(held)
                    out += held[:cut]
                    del held[:cut]
                    break
                out += held[:start]
                del held[:start]
                split_query = len(held) < len(QUERY) and QUERY.startswith(held)
                if split_query or len(held) < len(BEGIN):
                    break  # the rest of the marker is in the next read
                before = (self._recent + out[used:])[-len(HANDSHAKE) :]
                if held.startswith(QUERY) and self._negotiate and before == HANDSHAKE:
                    del held[: len(QUERY)]
                    asked = True
                    # One handshake earns one reply.
                    self._recent, used = b"", len(out)
                    continue
                self._inside = held.startswith(BEGIN)
                cut = len(BEGIN) if self._inside else len(PREFIX)
                if self._inside:
                    continue  # find its end before anything is sent
            out += held[:cut]
            del held[:cut]
        if len(held) >= MAX_FRAME:
            out += self.flush()
        self._recent = (self._recent + out[used:])[-len(HANDSHAKE) :]
        return bytes(out), asked

    def flush(self) -> bytes:
        """Give up waiting: return everything held, unchanged."""
        rest = bytes(self._held)
        self._recent = (self._recent + rest)[-len(HANDSHAKE) :]
        self._held.clear()
        self._inside = False
        return rest


def _partial(data: bytearray) -> int:
    """How many trailing bytes could be the start of a marker."""
    for size in range(min(len(data), len(PREFIX) - 1), 0, -1):
        if PREFIX.startswith(data[-size:]):
            return size
    return 0
