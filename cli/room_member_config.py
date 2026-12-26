"""Select a single trusted local invitation, never a model-supplied address."""

import json
import os
import re
import stat
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from cli.room_client import RoomError, endpoint, unique_fields, valid_uuid

MEMBER_FILE = "TETHER_ROOM_MEMBER_FILE"
CREATOR_NAME = "TETHER_MCP_CREATOR_NAME"
CREATOR_KIND = "TETHER_MCP_CREATOR_KIND"
MAX_FILE = 4096


@dataclass(frozen=True)
class Invitation:
    url: str
    room_id: str
    member_id: str
    secret: str = field(repr=False)


def target() -> tuple[str, str]:
    """Derive both the member endpoint and the expected origin from local config."""
    if "TETHER_MCP_URL" not in os.environ:
        raise RoomError("Set TETHER_MCP_URL to the trusted Tether UI WebSocket URL.")
    return member_target(endpoint())


def member_target(url: str) -> tuple[str, str]:
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise RoomError("Check the Tether server address.") from None
    if (
        parts.scheme not in ("ws", "wss")
        or url != f"{parts.scheme}://{parts.netloc}/ws/ui"
        or not re.fullmatch(
            r"(?:[a-zA-Z0-9._-]+|\[[a-fA-F0-9:]+\])(?::[0-9]+)?", parts.netloc
        )
        or port == 0
    ):
        raise RoomError("Check the configured Tether UI WebSocket URL.")
    if parts.scheme == "ws" and parts.hostname not in ("127.0.0.1", "::1", "localhost"):
        raise RoomError("Use wss for room membership outside loopback.")
    scheme = "https" if parts.scheme == "wss" else "http"
    return url.removesuffix("/ui") + "/room-member", f"{scheme}://{parts.netloc}"


def _private_bytes(path: str) -> bytes:
    # Walk from root with openat so no component can be swapped for a symlink.
    # Open nonblocking before fstat so a FIFO cannot hang adapter startup.
    if os.name != "posix" or not path.startswith("/") or ".." in path.split("/"):
        raise ValueError
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open("/", flags | os.O_DIRECTORY)
    try:
        parts = path.split("/")[1:]
        for index, part in enumerate(parts):
            mode = flags if index == len(parts) - 1 else flags | os.O_DIRECTORY
            previous, fd = fd, os.open(part, mode, dir_fd=fd)
            os.close(previous)
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or not 0 < info.st_size <= MAX_FILE
        ):
            raise ValueError
        content = os.read(fd, MAX_FILE + 1)
        if len(content) != info.st_size or os.fstat(fd).st_ctime_ns != info.st_ctime_ns:
            raise ValueError
        return content
    finally:
        os.close(fd)


def invitation() -> Invitation:
    url, origin = target()
    try:
        raw = _private_bytes(os.environ[MEMBER_FILE])
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)
        if (
            not isinstance(data, dict)
            or data.keys() != {"url", "room_id", "member_id", "secret"}
            or not all(isinstance(value, str) for value in data.values())
            or not all(
                valid_uuid(data[key]) and data[key] == data[key].lower()
                for key in ("room_id", "member_id")
            )
            or not re.fullmatch("[0-9a-f]{64}", data["secret"])
        ):
            raise ValueError
    except (KeyError, OSError, ValueError, RecursionError, AttributeError):
        raise RoomError(
            f"Check {MEMBER_FILE}. Use an absolute path without symlinks to your "
            "own 0600 regular file with one valid invitation (up to 4096 bytes)."
        ) from None
    if data["url"] != origin:
        raise RoomError("The invitation origin does not match TETHER_MCP_URL.")
    return Invitation(url, data["room_id"], data["member_id"], data["secret"])
