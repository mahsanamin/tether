"""Keep paired computers connected to a local Tether relay over SSH."""

import argparse
import asyncio
import json
import re
import secrets
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

from websockets.exceptions import WebSocketException

from cli.pair_files import locked
from cli.pair_store import Store, conflict, manager_capability
from cli.paired_ssh import PairedBridge
from cli.ssh import NameTaken
from cli.tether_connect import TOKEN
from cli.tether_term import DirectConnection
from server import config
from server import pair_control as control
from server import protocol as P


class Manager:
    def __init__(self, url: str, store: Store) -> None:
        self.url, self.store = url, store
        self.records = store.load()
        self.status: dict[str, str] = {}
        self.workers: dict[str, asyncio.Task] = {}
        self.ticket = ""
        self.ws: Any = None

    def rows(self) -> list[dict]:
        return [
            {
                "id": grant,
                "machine": r["machine"],
                "host": r["host"],
                "port": r["port"],
                "status": self.status.get(
                    grant, "connecting" if r["result"] else "pending"
                ),
            }
            for grant, r in self.records.items()
        ]

    async def send(self, kind: str, payload: dict) -> None:
        await self.ws.send(json.dumps(P.frame(kind, payload)))

    async def _state(self) -> None:
        await self.send(P.PAIR_STATE, {"machines": self.rows()})

    async def watch(self, grant: str) -> None:
        delay = 1

        async def connected() -> None:
            nonlocal delay
            delay = 1
            self.status[grant] = "online"
            await self._state()

        while True:
            bridge = PairedBridge(
                self.url, self.store, self.records[grant], self.ticket, connected
            )
            try:
                await bridge.run_once()
            except NameTaken:
                bridge.failure = "taken"
            except (OSError, EOFError, WebSocketException):
                pass
            except (ValueError, KeyError, TypeError, RecursionError):
                if bridge.failure != "storage":
                    bridge.failure = "mismatch"
            if self.status.get(grant) != bridge.failure:
                self.status[grant] = bridge.failure
                await self._state()
            await asyncio.sleep(delay)
            delay = min(30, 2 * delay)

    def start(self) -> None:
        for grant, record in self.records.items():
            if record["result"] and grant not in self.workers:
                self.workers[grant] = asyncio.create_task(self.watch(grant))

    async def stop(self, grant: str) -> None:
        if task := self.workers.pop(grant, None):
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.status.pop(grant, None)

    async def handle(self, kind: str, p: dict) -> tuple[str, dict]:
        """Serialize explicit owner changes. Never replay a command on reconnect."""
        rid = p.get("request") if isinstance(p, dict) else None

        def error(code: str) -> tuple[str, dict]:
            return P.PAIR_ERROR, {
                "request": rid if P.opaque_id(rid) else "",
                "code": code,
            }

        if not control.request(kind, p):
            return error("invalid")
        try:
            if kind == P.PAIR_PREPARE:
                options = {k: p[k] for k in control.OPTIONS}
                existing = conflict(self.records, options)
                if existing:
                    if existing["result"] or any(
                        existing[k] != v for k, v in options.items()
                    ):
                        return error("duplicate")
                    grant = existing["id"]
                    key = await asyncio.to_thread(self.store.key, grant)
                else:
                    if len(self.records) >= control.MAX_MACHINES:
                        return error("limit")
                    grant = secrets.token_hex(16)
                    record = dict(options, id=grant, result="")
                    key = await asyncio.to_thread(self.store.prepare, record)
                    self.records[grant] = record
                return P.PAIR_READY, {"request": rid, "id": grant, "key": key}

            grant = p["id"]
            record = self.records.get(grant)
            if not record:
                return error("stale")
            if kind == P.PAIR_CONNECT:
                if record["result"] and record["result"] != p["result"]:
                    return error("stale")
                updated = dict(record, result=p["result"])
                await asyncio.to_thread(self.store.save, updated)
                self.records[grant] = updated
            elif kind == P.PAIR_FORGET:
                if record["machine"] != p["machine"]:
                    return error("stale")
                await self.stop(grant)
                await asyncio.to_thread(self.store.remove, grant)
                del self.records[grant]
            return P.PAIR_ACK, {"request": rid, "id": grant}
        except (OSError, ValueError, subprocess.SubprocessError):
            return error("storage")

    async def session(self, ws: Any, capability: str) -> None:
        self.ws = ws
        await self.send(
            P.PAIR_MANAGER,
            {"token": TOKEN, "capability": capability, "machines": self.rows()},
        )
        hello = json.loads(await asyncio.wait_for(ws.recv(), 10))
        if (
            not control.envelope(hello)
            or hello["type"] != P.PAIR_REGISTERED
            or hello["payload"].keys() != {"ticket"}
            or not P.opaque_id(hello["payload"]["ticket"])
        ):
            raise ValueError("Manager registration refused")
        self.ticket = hello["payload"]["ticket"]
        self.start()
        try:
            async for raw in ws:
                data = json.loads(raw)
                if not control.envelope(data):
                    raise ValueError("Invalid manager frame")
                kind, reply = await self.handle(data.get("type"), data.get("payload"))
                if kind != P.PAIR_ERROR:
                    await self._state()
                await self.send(kind, reply)
                self.start()
        finally:
            await asyncio.gather(*(self.stop(g) for g in list(self.workers)))
            self.ticket = ""
            self.ws = None

    async def run(self, capability: str) -> None:
        delay = 1
        while True:
            try:
                async with DirectConnection(self.url, proxy=None) as ws:
                    await self.session(ws, capability)
                    delay = 1
            except (OSError, ValueError, WebSocketException):
                print(
                    "Check the local relay, token and pairing capability. "
                    f"Retrying in {delay}s.",
                    file=sys.stderr,
                    flush=True,
                )
            await asyncio.sleep(delay)
            delay = min(30, delay * 2)


async def run(manager: Manager, capability: str) -> None:
    task = asyncio.create_task(manager.run(capability))
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
    try:
        await task
    except asyncio.CancelledError:
        pass


def local_url(url: str | None) -> str:
    if url is None:
        port = config.load(Path(__file__).resolve().parent.parent)["server"]["port"]
        url = f"ws://127.0.0.1:{port}/ws/terminal"
    address = re.fullmatch(
        r"ws://(?:127\.0\.0\.1|\[::1\]):([0-9]{1,5})/ws/terminal", url
    )
    if not address or not 1 <= int(address[1]) <= 65535:
        raise ValueError("Use the direct loopback WebSocket address of the local relay")
    return url


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--url", help="Local /ws/terminal URL (default: configured port)"
    )
    parser.add_argument("--state-dir", type=Path, default=Path.home() / ".tether-ssh")
    args = parser.parse_args()
    try:
        url = local_url(args.url)
        with locked(args.state_dir):
            asyncio.run(run(Manager(url, Store(args.state_dir)), manager_capability()))
    except KeyboardInterrupt:
        pass
    except BlockingIOError:
        parser.error("An SSH manager already owns this state directory")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
