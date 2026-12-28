"""One-way pane program, copied into a private directory by the connector."""

import os
import select
import sys
import termios
from pathlib import Path


def main(directory: Path) -> None:
    # Never read the terminal or let typed bytes echo over the display.
    attrs = termios.tcgetattr(0)
    attrs[3] &= ~(termios.ECHO | termios.ECHONL | termios.ISIG)
    termios.tcsetattr(0, termios.TCSANOW, attrs)
    pane = int(os.environ["ZELLIJ_PANE_ID"])
    session = os.environ["ZELLIJ_SESSION_NAME"]
    fifo = directory / "events"
    # Keep the read side open between turns. Removing this private FIFO
    # retires just this display, even when no Zellij client is attached.
    fd = os.open(fifo, os.O_RDWR | os.O_NONBLOCK | os.O_NOFOLLOW)
    with (directory / "ready").open("x") as ready:
        ready.write(f"{session}:{pane}")
    while os.fstat(fd).st_nlink:
        if select.select([fd], [], [], 0.25)[0]:
            data = os.read(fd, 65536)
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()


if __name__ == "__main__":
    main(Path(__file__).parent)
