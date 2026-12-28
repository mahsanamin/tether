"""One running session's scoped member key. No owner config or terminal access."""

import argparse
import asyncio
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from cli import live_sessions
from cli.room_client import Data, RoomError, unique_fields, valid_uuid
from cli.room_member import Member, PairingRequired
from cli.room_member_config import Invitation, _private_bytes, member_target
from cli.room_member_data import KINDS, valid_name
from cli.zellij_tabs import Directory, _blocks, _targets


def _local_tab() -> str | None:
    """Catch a wrong paste using read-only metadata, never attach or send keys."""
    session = os.environ.get("ZELLIJ_SESSION_NAME")
    pane = os.environ.get("ZELLIJ_PANE_ID", "")
    if not session or not re.fullmatch(r"[0-9]{1,10}", pane):
        return None

    def info(*args: str) -> str:
        # Only ask for local version/cache location. No room or pane arguments.
        return subprocess.run(
            ["zellij", *args],
            cwd="/",
            env={
                k: v
                for k, v in os.environ.items()
                if k
                in (
                    "PATH",
                    "HOME",
                    "XDG_CACHE_HOME",
                    "XDG_CONFIG_HOME",
                    "TMPDIR",
                )
            },
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=3,
            text=True,
        ).stdout

    try:
        detected = Directory.detect(info("--version"), info("setup", "--check"))
        if detected:
            directory = detected.bind([{"name": session, "exited": False}])[session]
            identity, text = directory.metadata_for(session)
            names = [json.loads(t["name"]) for t in _blocks(text, "tab")]
            for target in _targets(text, identity, names):
                if target.pane == int(pane):
                    return target.tab["id"]
    except (
        OSError,
        subprocess.SubprocessError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        RecursionError,
    ):
        pass
    return None


def _profile(mid: str) -> Path:
    # Scope the local state to the running agent and pane where available.
    # These identifiers avoid mix-ups. They never authenticate a member.
    context = [
        os.environ.get(k, "")
        for k in (
            "CODEX_THREAD_ID",
            "CLAUDE_CODE_SESSION_ID",
            "ZELLIJ_SESSION_NAME",
            "ZELLIJ_PANE_ID",
        )
    ]
    tag = hashlib.sha256(json.dumps(context).encode()).hexdigest()
    folder = Path(tempfile.gettempdir()).resolve() / f"tether-chat-{os.getuid()}"
    folder.mkdir(mode=0o700, exist_ok=True)
    info = folder.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise ValueError
    return folder / f"{mid}-{tag}.json"


def _endpoint(origin: str) -> str:
    if not re.fullmatch(r"https?://[a-zA-Z0-9.\[\]:-]{1,260}", origin):
        raise RoomError("Use a Tether HTTPS origin or loopback HTTP address.")
    return member_target("ws" + origin[4:] + "/ws/ui")[0]


def _running_id(kind: str) -> str:
    if kind == "codex":
        return live_sessions.identity(kind, os.environ.get("CODEX_THREAD_ID", ""))
    value = os.environ.get("CLAUDE_CODE_SESSION_ID")
    socket = os.environ.get("CLAUDE_CODE_MESSAGING_SOCKET")
    if socket:
        path = Path(socket)
        if not path.is_absolute() or not re.fullmatch(r"[1-9][0-9]*\.sock", path.name):
            raise ValueError
        root = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
        entry = live_sessions.registry_entry(root / "sessions" / (path.stem + ".json"))
        if (
            entry.get("messagingSocketPath") != socket
            or str(entry.get("pid")) != path.stem
            or (value and value != entry.get("sessionId"))
        ):
            raise ValueError
        value = entry.get("sessionId")
    return live_sessions.identity(kind, value or "")


def session_member(args: argparse.Namespace) -> Member:
    mid = args.session
    if not valid_uuid(mid) or mid != mid.lower():
        raise RoomError("Use the session ID from Join room.")
    joining = args.command == "join"
    if joining:
        _endpoint(args.server)
        if (
            not valid_uuid(args.room_id)
            or args.room_id != args.room_id.lower()
            or not valid_name(args.member_name)
        ):
            raise RoomError("Check the room and name in Join room.")
        selected = dict(
            server=args.server,
            room_id=args.room_id,
            member_id=mid,
            name=args.member_name,
            kind=args.kind,
        )
    try:
        if joining and getattr(args, "running", False):
            selected["conversation_id"] = _running_id(args.kind)
        path = _profile(mid)
        if joining:
            try:
                fd = os.open(
                    path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
                )
            except FileExistsError:
                pass  # An identical retry reuses its key, including after a lost reply.
            else:
                with os.fdopen(fd, "w") as out:
                    json.dump(dict(selected, secret=secrets.token_hex(32)), out)
        data = json.loads(_private_bytes(str(path)), object_pairs_hook=unique_fields)
        if (
            not isinstance(data, dict)
            or data.keys() - {"conversation_id"}
            != {"server", "room_id", "member_id", "name", "kind", "secret"}
            or not all(isinstance(v, str) for v in data.values())
            or data["member_id"] != mid
            or not valid_uuid(data["room_id"])
            or not valid_name(data["name"])
            or data["kind"] not in KINDS
            or not re.fullmatch("[0-9a-f]{64}", data["secret"])
            or (
                "conversation_id" in data
                and data["conversation_id"] != _running_id(data["kind"])
            )
            or (
                joining and {k: v for k, v in data.items() if k != "secret"} != selected
            )
        ):
            raise ValueError
    except (ValueError, OSError, RecursionError):
        raise RoomError(
            "Check the private session state. Use the same running session, server "
            "and invitation. If the key was lost, revoke and invite again."
        ) from None
    invitation = Invitation(
        _endpoint(data["server"]), data["room_id"], mid, data["secret"]
    )
    identity = data["name"], data["kind"]
    claim = (
        dict(name=identity[0], kind=identity[1], tab_id=_local_tab())
        if joining
        else None
    )
    if claim and "conversation_id" in data:
        claim["conversation_id"] = data["conversation_id"]
        if data["kind"] == "codex":
            # A loaded Codex thread has no independently verified tab binding.
            claim["tab_id"] = None
    return Member(invitation, identity, claim)


async def join(member: Member, query: Data) -> Data:
    """Reuse the same locally generated key while the owner compares codes."""
    code = hashlib.sha256(("pair:" + member.invitation.secret).encode()).hexdigest()[
        :12
    ]
    shown = False
    try:
        async with asyncio.timeout(180):
            while True:
                try:
                    result = await member.call("room_join", query)
                    result["help"] = (
                        f"Use --session {member.invitation.member_id} before read, "
                        "post --stdin, appearance or wait --follow --mentions. "
                        "Only a running wait listens for new mentions."
                    )
                    return result
                except PairingRequired:
                    if not shown:
                        print(
                            f"Show the owner this code: {code}. Confirm only a match "
                            "in Join room within 3 minutes.",
                            file=sys.stderr,
                            flush=True,
                        )
                        shown = True
                    await asyncio.sleep(2)
    except TimeoutError:
        raise RoomError("Pairing expired. Check Join room and repeat join.") from None
