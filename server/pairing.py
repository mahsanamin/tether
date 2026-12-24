"""Public fields shared by the setup helper, relay and SSH manager."""

import base64
import ipaddress
import re

from server.agent_options import MAX_PROFILES, PROFILE_RE
from server.protocol import opaque_id

COMMAND = "tether-connect-v1"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
ACCOUNT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}")
LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
ED25519 = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20"


def public_key(value: object) -> bool:
    """Exactly one OpenSSH Ed25519 public key, without options or a comment."""
    return (
        isinstance(value, str)
        and re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{68}", value) is not None
        and base64.b64decode(value[12:], validate=True).startswith(ED25519)
    )


def result(value: object, grant: str) -> tuple[str, str]:
    """Read the account and host key directly from the target's public line."""
    if isinstance(value, str) and len(value) <= 200:
        parts = value.split(" ", 3)
        if (
            len(parts) == 4
            and parts[:2] == ["tether1", grant]
            and opaque_id(grant)
            and ACCOUNT.fullmatch(parts[2])
            and parts[2] != "root"
            and public_key(parts[3])
        ):
            return parts[2], parts[3]
    raise ValueError("Use the complete pairing result from this setup")


def destination(host: object, port: object) -> bool:
    if type(port) is not int or not 1 <= port <= 65535:
        return False
    if not isinstance(host, str) or not 1 <= len(host) <= 253 or "%" in host:
        return False
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return not re.fullmatch(r"[\d.]+", host) and all(
            LABEL.fullmatch(part) for part in host.split(".")
        )
    return True


def settings(p: dict) -> bool:
    machine, projects = p.get("machine"), p.get("projects")
    profiles = p.get("claude_profiles")
    return (
        isinstance(machine, str)
        and NAME.fullmatch(machine) is not None
        and isinstance(projects, list)
        and len(projects) <= 100
        and all(isinstance(a, str) and NAME.fullmatch(a) for a in projects)
        and len({a.lower() for a in projects}) == len(projects)
        and isinstance(profiles, list)
        and len(profiles) <= MAX_PROFILES
        and all(isinstance(a, str) and PROFILE_RE.fullmatch(a) for a in profiles)
        and len(set(profiles)) == len(profiles)
        and (not profiles or bool(projects))
        and type(p.get("create")) is bool
        and type(p.get("manage")) is bool
        and (not p["manage"] or p["create"])
    )
