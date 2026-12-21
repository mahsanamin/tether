"""One-way Zellij display. Never read terminal input or start a provider."""

import sys
import time
from pathlib import Path


def main(directory: Path) -> None:
    with (directory / "output").open("rb") as stream:
        (directory / "ready").touch()
        while directory.exists():
            data = stream.read(65536)
            if data:
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()
            elif (directory / "done").exists():
                # Drain the last write even if it raced the EOF check.
                sys.stdout.buffer.write(stream.read())
                sys.stdout.buffer.flush()
                (directory / "flushed").touch()
                return
            else:
                time.sleep(0.1)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
