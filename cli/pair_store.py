"""Private state owned by the SSH manager. Never imported by the web server."""

import errno
import json
import os
import secrets
import stat
import subprocess
import sys
from pathlib import Path

from cli.pair_files import read, write
from server import pair_control as control
from server import pairing
from server import protocol as P

ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C"}


def manager_capability() -> str:
    """Opt in once, with a capability separate from normal connector auth."""
    try:
        return control.capability()
    except FileNotFoundError:
        path = control.capability_path()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as file:
            file.write(secrets.token_hex(32).encode())
        return control.capability()


def valid(record: dict) -> bool:
    if (
        not isinstance(record, dict)
        or record.keys() != control.OPTIONS | {"id", "result"}
        or not P.opaque_id(record["id"])
        or not control.options(record)
    ):
        return False
    if record["result"] != "":
        try:
            pairing.result(record["result"], record["id"])
        except ValueError:
            return False
    return True


def conflict(records: dict[str, dict], options: dict) -> dict | None:
    for r in records.values():
        if r["machine"].lower() == options["machine"].lower() or (
            r["host"].lower() == options["host"].lower()
            and r["port"] == options["port"]
        ):
            return r
    return None


class Store:
    def __init__(self, root: Path) -> None:
        self.root = root

    def directory(self, grant: str) -> Path:
        if not P.opaque_id(grant):
            raise ValueError("Invalid pairing ID")
        directory = self.root / grant
        info = directory.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            raise ValueError("Unsafe pairing directory")
        return directory

    def load(self) -> dict[str, dict]:
        records = {}
        for path in sorted(self.root.iterdir()):
            if not P.opaque_id(path.name):
                continue
            try:
                record = json.loads(read(self.directory(path.name) / "pair.json"))
                if (
                    not valid(record)
                    or record["id"] != path.name
                    or conflict(records, record)
                    or len(records) >= control.MAX_MACHINES
                ):
                    raise ValueError("Invalid pairing")
                records[path.name] = record
            except FileNotFoundError:
                # A forgotten setup may still contain unrelated files.
                continue
            except (OSError, ValueError, RecursionError):
                print(f"Check saved pairing {path.name}. Skipping it.", file=sys.stderr)
        return records

    def key(self, grant: str) -> str:
        directory = self.directory(grant)
        if not read(directory / "identity", limit=16384):
            raise ValueError("Missing SSH identity")
        data = read(directory / "identity.pub", private=False, limit=1024)
        key = " ".join(data.decode().split()[:2])
        if not pairing.public_key(key):
            raise ValueError("Invalid public key")
        return key

    def prepare(self, record: dict) -> str:
        grant = record["id"]
        if not valid(record) or record["result"]:
            raise ValueError("Invalid pairing")
        directory = self.root / grant
        directory.mkdir(mode=0o700)
        try:
            subprocess.run(
                [
                    "/usr/bin/ssh-keygen",
                    "-q",
                    "-t",
                    "ed25519",
                    "-N",
                    "",
                    "-C",
                    f"tether-pair-{grant}",
                    "-f",
                    "identity",
                ],
                cwd=directory,
                env=ENV,
                check=True,
                timeout=10,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            key = self.key(grant)
            self.save(record)
            return key
        except (OSError, ValueError, subprocess.SubprocessError):
            self.remove(grant)
            raise

    def save(self, record: dict) -> None:
        if not valid(record):
            raise ValueError("Invalid pairing")
        write(self.directory(record["id"]) / "pair.json", json.dumps(record).encode())

    def remove(self, grant: str) -> None:
        directory = self.directory(grant)
        for name in ("identity", "identity.pub", "known_hosts", "pair.json"):
            (directory / name).unlink(missing_ok=True)
        try:
            directory.rmdir()
        except OSError as exc:
            if exc.errno != errno.ENOTEMPTY:
                raise

    def pin(self, record: dict) -> Path:
        """Rebuild the isolated known_hosts file only from the saved public result."""
        grant = record["id"]
        _, key = pairing.result(record["result"], grant)
        self.key(grant)
        directory = self.directory(grant)
        write(directory / "known_hosts", f"tether-{grant} {key}\n".encode())
        return directory
