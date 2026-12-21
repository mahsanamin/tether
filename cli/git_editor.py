"""Opt-in Git editor. Only the local editor touches Git's message file."""

import json
import os
import select
import socket
import sys
import termios
import tty
from pathlib import Path
from typing import TextIO

from cli.prompt_socket import check_directory
from server.prompts import QUESTIONS, accepts


def ask(kind: str, terminal: TextIO) -> str:
    question, choices = QUESTIONS[kind]
    request = {
        "kind": kind,
        "session": os.environ["ZELLIJ_SESSION_NAME"],
        "pane": os.environ["ZELLIJ_PANE_ID"],
    }
    path = Path(os.environ["TETHER_INPUT_SOCKET"])
    check_directory(path)
    print(f"Pane {request['pane']} | {question}", file=sys.stderr, flush=True)
    fd = terminal.fileno()
    original = termios.tcgetattr(fd)
    with socket.socket(socket.AF_UNIX) as peer:
        try:
            tty.setcbreak(fd, termios.TCSANOW)
            peer.connect(str(path))
            peer.sendall(json.dumps(request).encode() + b"\n")
            print("Press any key to answer here.", file=sys.stderr, flush=True)
            ready, _, _ = select.select([fd, peer], [], [])
            if fd in ready:
                os.read(fd, 1)
            elif kind != "private":
                with peer.makefile("rb") as stream:
                    line = stream.readline(4096)
                if line.endswith(b"\n"):
                    answer = json.loads(line)
                    if fd not in select.select([fd], [], [], 0)[0] and accepts(
                        {"kind": kind, "choices": choices}, answer
                    ):
                        return answer
        except (OSError, ValueError):
            pass
        finally:
            termios.tcsetattr(fd, termios.TCSANOW, original)
    if choices:
        print("1 Write subject / 2 Cancel", file=sys.stderr, flush=True)
        return choices[0] if terminal.readline().strip() == "1" else choices[1]
    if kind == "private":
        print(
            "Keep the prepared Git message? Type keep to confirm.",
            file=sys.stderr,
            flush=True,
        )
        return terminal.readline().rstrip("\n")
    print("Subject:", file=sys.stderr, flush=True)
    return terminal.readline().rstrip("\n")


def main() -> int:
    with open(os.dup(sys.stderr.fileno()), encoding="utf-8") as terminal:
        if os.getenv("TETHER_PRIVATE"):
            return 0 if ask("private", terminal) == "keep" else 1
        if ask("commit", terminal) != "Write subject":
            return 1
        subject = ask("subject", terminal)
        if not accepts({"kind": "subject"}, subject):
            return 1
        Path(sys.argv[1]).write_text(subject + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
