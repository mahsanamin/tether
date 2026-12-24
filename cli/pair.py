"""Authorize or revoke one persistent Tether connector on this computer."""

import argparse
import asyncio
import json
import os
import pwd
import shlex
import shutil
import stat
import sys
from pathlib import Path

from cli.pair_files import locked, read, write
from cli.ssh import remote
from cli.tether_term import Connector, Zellij, profile_paths, project_paths
from server import pairing
from server.protocol import opaque_id

HOST_KEY = Path("/etc/ssh/ssh_host_ed25519_key.pub")


def _host_key(path: Path) -> str:
    if path.is_absolute() and path.is_file():
        with path.open("rb") as file:
            data = file.read(4097)
        parts = data.strip().split(None, 2)
        key = b" ".join(parts[:2]).decode("ascii")
        if len(data) <= 4096 and b"\n" not in data.strip() and pairing.public_key(key):
            return key
    raise ValueError(
        "No Ed25519 host key. Enable Remote Login on Mac or start sshd on Linux. "
        "For a custom installation use --host-key-file /path/to/host_key.pub"
    )


def _paths(values: list[str], *, profiles: bool = False) -> dict[str, Path]:
    if any(
        not v.isprintable() or not v.partition("=")[2].startswith("/") or v != v.strip()
        for v in values
    ):
        raise ValueError("Use full paths without control characters")
    return profile_paths(values) if profiles else project_paths(values)


def _settings(args: argparse.Namespace) -> dict:
    projects = _paths(args.project)
    profiles = _paths(args.claude_profile, profiles=True)
    cfg = {
        "machine": args.machine,
        "create": args.allow_new_terminals,
        "manage": args.allow_manage_terminals,
        "projects": list(projects),
        "claude_profiles": list(profiles),
    }
    if not pairing.settings(cfg) or not pairing.public_key(args.key):
        raise ValueError("Invalid key, name or access options")
    # A noninteractive login often lacks Homebrew and the user's CLI directories.
    path = os.pathsep.join(p for p in os.get_exec_path() if p.startswith("/"))
    zellij = shutil.which("zellij", path=path)
    if not zellij:
        raise ValueError("Install Zellij and make it available on PATH first")
    return {
        **cfg,
        "key": args.key,
        "python": sys.executable,
        "zellij": zellij,
        "path": path,
        "providers": os.environ.get("TETHER_PROVIDERS", "codex,claude"),
        "projects": [f"{k}={v}" for k, v in projects.items()],
        "claude_profiles": [f"{k}={v}" for k, v in profiles.items()],
    }


def _line(grant: str, cfg: dict) -> bytes:
    python = cfg["python"]
    if (
        not os.path.isabs(python)
        or not python.isprintable()
        or '"' in python
        or "\\" in python
        or not pairing.public_key(cfg["key"])
    ):
        raise ValueError("Invalid connector installation or public key")
    # Only a fixed entry point and a validated ID enter the login shell.
    # Isolated mode keeps the working directory and PYTHONPATH out of imports.
    command = shlex.join([python, "-I", "-m", "cli.pair", "serve", "--id", grant])
    command = command.replace('"', r"\"")
    return f'restrict,command="{command}" {cfg["key"]} tether-pair-{grant}'.encode()


def _keys(path: Path) -> tuple[bytes, int]:
    try:
        return read(path, private=False), stat.S_IMODE(path.lstat().st_mode)
    except FileNotFoundError:
        return b"", 0o600


def update(home: Path, grant: str, cfg: dict | None) -> None:
    """Create the private settings before the grant. Remove them after revoking."""
    if not opaque_id(grant):
        raise ValueError("Invalid pairing ID")
    directory = home / ".ssh"
    if cfg is None and not directory.exists():
        return
    path = directory / f"tether-{grant}.json"
    keys = directory / "authorized_keys"
    with locked(directory, private=False):
        raw, mode = _keys(keys)
        try:
            saved = json.loads(read(path))
            if not isinstance(saved, dict) or cfg is not None and saved != cfg:
                raise ValueError("Conflicting settings. Check the saved grant first")
        except FileNotFoundError:
            saved = None
        marker = f"tether-pair-{grant}".encode()
        if saved is None and marker in raw:
            raise ValueError("Conflicting grant in authorized_keys")
        settings = cfg if cfg is not None else saved
        if settings is None:
            return
        line = _line(grant, settings)
        blob = settings["key"].split()[1].encode()
        lines = raw.split(b"\n")
        matches = [item for item in lines if marker in item or blob in item]
        if matches and matches != [line]:
            raise ValueError("Conflicting key or marker in authorized_keys")
        if cfg is None:
            if matches:
                lines.remove(line)
                write(keys, b"\n".join(lines), mode=mode)
            path.unlink()
            return
        if matches:
            return
        # Prepend so a file without a trailing newline survives a round trip.
        amended = line + b"\n" + raw
        if len(amended) > 1024 * 1024 or len(line) > 8192:
            raise ValueError("SSH grant or authorized_keys is too large")
        if saved is None:
            body = json.dumps(cfg).encode()
            if len(body) > 1024 * 1024:
                raise ValueError("Too many settings for one grant")
            write(path, body)
        try:
            if _keys(keys) != (raw, mode):
                raise ValueError("authorized_keys changed. Try again")
            write(keys, amended, mode=mode)
        except (OSError, ValueError):
            if saved is None:
                path.unlink()
            raise


def serve(home: Path, grant: str) -> None:
    if (
        not opaque_id(grant)
        or os.environ.pop("SSH_ORIGINAL_COMMAND", "") != pairing.COMMAND
    ):
        raise ValueError("This key only accepts the Tether connector")
    path = home / ".ssh" / f"tether-{grant}.json"
    cfg = json.loads(read(path))
    projects = _paths(cfg["projects"])
    profiles = _paths(cfg["claude_profiles"], profiles=True)
    if (
        not pairing.settings(
            {**cfg, "projects": list(projects), "claude_profiles": list(profiles)}
        )
        or cfg["projects"] != [f"{k}={v}" for k, v in projects.items()]
        or cfg["claude_profiles"] != [f"{k}={v}" for k, v in profiles.items()]
        or not os.path.isabs(cfg["zellij"])
        or not os.access(cfg["zellij"], os.X_OK)
    ):
        raise ValueError("Invalid connector settings or missing Zellij")
    os.environ["PATH"] = cfg["path"]
    providers = os.environ.get("TETHER_PROVIDERS", "codex,claude").split(",")
    os.environ["TETHER_PROVIDERS"] = ",".join(
        p for p in cfg["providers"].split(",") if p in providers
    )
    connector = Connector(
        "",
        cfg["machine"],
        Zellij(cfg["zellij"]),
        projects,
        cfg["create"],
        profiles,
        allow_manage=cfg["manage"],
    )
    asyncio.run(remote(connector))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    sub = parser.add_subparsers(dest="action", required=True)
    grant = sub.add_parser("grant", allow_abbrev=False)
    for action in (
        grant,
        sub.add_parser("revoke", allow_abbrev=False),
        sub.add_parser("serve", allow_abbrev=False),
    ):
        action.add_argument("--id", required=True)
    grant.add_argument("--key", required=True, help="Tether's dedicated public key")
    grant.add_argument("--machine", required=True)
    grant.add_argument("--host-key-file", type=Path, default=HOST_KEY)
    grant.add_argument("--project", action="append", default=[])
    grant.add_argument("--claude-profile", action="append", default=[])
    grant.add_argument("--allow-new-terminals", action="store_true")
    grant.add_argument("--allow-manage-terminals", action="store_true")
    args = parser.parse_args()
    try:
        if os.geteuid() == 0:
            raise ValueError("Run as your own unprivileged account")
        home = Path.home()
        if args.action == "serve":
            serve(home, args.id)
        elif args.action == "revoke":
            update(home, args.id, None)
            print("Tether grant removed. An existing connection may still be open.")
        else:
            user = pwd.getpwuid(os.getuid()).pw_name
            line = f"tether1 {args.id} {user} {_host_key(args.host_key_file)}"
            pairing.result(line, args.id)
            update(home, args.id, _settings(args))
            print(line)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
