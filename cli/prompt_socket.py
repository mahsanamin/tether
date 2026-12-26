"""One private local connection per Git editor question."""

import asyncio
import json
import os
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from websockets.exceptions import ConnectionClosed

from server import protocol as P
from server.prompts import matches, prompt

if TYPE_CHECKING:
    from cli.tether_term import Connector


def check_directory(path: Path) -> None:
    info = path.parent.stat()
    if not path.is_absolute() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("Use an absolute socket path in your own mode 700 directory")


class PromptSocket:
    def __init__(self, connector: "Connector") -> None:
        self.connector = connector
        self.pending: dict[tuple, tuple[dict, asyncio.StreamWriter]] = {}

    async def publish(self) -> None:
        try:
            await self.connector.send(
                P.TERM_PROMPTS, {"prompts": [p for p, _ in self.pending.values()]}
            )
        except ConnectionClosed:
            self.disconnect()

    async def receive(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        key = None
        try:
            line = await asyncio.wait_for(reader.readline(), 3)
            raw = json.loads(line)
            if not isinstance(raw, dict):
                return
            item = prompt({**raw, "generation": uuid.uuid4().hex})
            if not item or len(self.pending) >= 64:
                return
            key = item["session"], item["pane"]
            if key in self.pending:
                self.pending[key][1].close()
            self.pending[key] = item, writer
            await self.publish()
            # EOF means the editor accepted an answer, cancelled or took over locally.
            await reader.read(1)
        except (ValueError, OSError, TimeoutError):
            pass
        finally:
            writer.close()
            if key in self.pending and self.pending[key][1] is writer:
                del self.pending[key]
                await self.publish()

    def answer(self, request: dict) -> None:
        for item, writer in self.pending.values():
            if (
                item["session"] in self.connector.known
                and not item.get("sending")
                and not writer.is_closing()
                and matches(item, request, self.connector.machine)
            ):
                item["sending"] = True
                writer.write(json.dumps(request["answer"]).encode() + b"\n")
                return

    def retire_missing(self, live: set[str]) -> bool:
        before = len(self.pending)
        for key in list(self.pending):
            if key[0] not in live:
                self.pending.pop(key)[1].close()
        return len(self.pending) != before

    def disconnect(self) -> None:
        for _, writer in self.pending.values():
            writer.close()
        self.pending.clear()
