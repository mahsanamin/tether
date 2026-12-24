"""The manager and relay accept only bounded, public pairing data."""

import os
import re
import stat
from pathlib import Path

from server import pairing
from server import protocol as P

MAX_MACHINES = 32
STATUSES = (
    "pending",
    "connecting",
    "online",
    "offline",
    "denied",
    "host_key",
    "mismatch",
    "taken",
    "storage",
)
ERRORS = ("invalid", "duplicate", "limit", "storage", "stale", "unconfirmed")
OPTIONS = {"machine", "host", "port", "create", "manage", "projects", "claude_profiles"}


def capability_path() -> Path:
    db = (
        os.environ.get("TETHER_DB")
        or Path(__file__).resolve().parent.parent / "tether.db"
    )
    return Path(f"{db}.pair-token")


def capability() -> str:
    """The only file the relay reads, at a fixed location in the database store."""
    fd = os.open(capability_path(), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == 0o600
        ):
            token = os.read(fd, 65)
            if re.fullmatch(b"[a-f0-9]{64}", token):
                return token.decode()
        raise ValueError("Check ownership and mode 0600 of the pairing capability")
    finally:
        os.close(fd)


def options(p: dict) -> bool:
    return pairing.settings(p) and pairing.destination(p.get("host"), p.get("port"))


def envelope(data: object) -> bool:
    return (
        isinstance(data, dict)
        and data.keys() <= {"type", "payload", "id", "ts", "session_id"}
        and isinstance(data.get("type"), str)
        and isinstance(data.get("payload"), dict)
    )


def request(kind: str, p: dict) -> bool:
    if not isinstance(p, dict) or not P.opaque_id(p.get("request")):
        return False
    if kind == P.PAIR_PREPARE:
        return p.keys() == OPTIONS | {"request"} and options(p)
    if not P.opaque_id(p.get("id")):
        return False
    if kind == P.PAIR_CONNECT and p.keys() == {"request", "id", "result"}:
        try:
            pairing.result(p["result"], p["id"])
            return True
        except ValueError:
            return False
    return (
        kind == P.PAIR_FORGET
        and p.keys() == {"request", "id", "machine"}
        and isinstance(p["machine"], str)
        and pairing.NAME.fullmatch(p["machine"]) is not None
    )


def machines(rows: object) -> bool:
    return (
        isinstance(rows, list)
        and len(rows) <= MAX_MACHINES
        and all(
            isinstance(row, dict)
            and row.keys() == {"id", "machine", "host", "port", "status"}
            and P.opaque_id(row["id"])
            and isinstance(row["machine"], str)
            and pairing.NAME.fullmatch(row["machine"])
            and pairing.destination(row["host"], row["port"])
            and row["status"] in STATUSES
            for row in rows
        )
        and len({r["id"] for r in rows}) == len(rows)
        and len({r["machine"].lower() for r in rows}) == len(rows)
    )
