"""The `tether` command: start the server, show the version or update the install.

Arguments are handled before anything imports the server, so help, version and
update work without loading config or binding a port.

`update` only refreshes the copy it runs from, and only when that copy is an
ordinary `uv tool install` of this project's official GitHub repository. It
never asks a package registry for "tether": the name there is someone else's.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
import urllib.request
from importlib import metadata
from pathlib import Path

REPO = "https://github.com/mahsanamin/tether"
MAIN_API = "https://api.github.com/repos/mahsanamin/tether/commits/main"
ARCHIVE = re.compile(
    re.escape(REPO) + r"/archive/"
    r"(?:(?P<sha>[0-9a-f]{40})|refs/heads/main|refs/tags/[\w.-]+)\.(?:zip|tar\.gz)"
)
GIT = re.compile(
    re.escape(REPO) + r"(?:\.git)?(?:\?(?:rev=[\w.-]+|tag=[\w.-]+|branch=main))?"
)
# Receipt settings that do not change where code comes from.
HARMLESS_OPTIONS = {"link-mode", "compile-bytecode"}


class UpdateError(Exception):
    pass


def receipt_revision(prefix: Path) -> str | None:
    """The commit named by uv's receipt, when it pins an official archive.

    uv can record a temporary wheel in direct_url.json, so this comes first.
    """
    try:
        receipt = tomllib.loads((prefix / "uv-receipt.toml").read_text())
        for requirement in receipt["tool"]["requirements"]:
            if requirement["name"] == "tether":
                archive = ARCHIVE.fullmatch(requirement.get("url", ""))
                return archive["sha"] if archive else None
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def revision() -> str:
    """The commit or source this copy was installed from."""
    if pinned := receipt_revision(Path(sys.prefix)):
        return pinned
    try:
        text = metadata.distribution("tether").read_text("direct_url.json")
        source = json.loads(text)
        url = source["url"]
    except (metadata.PackageNotFoundError, TypeError, ValueError, KeyError):
        return "unknown"
    commit = source.get("vcs_info", {}).get("commit_id")
    if commit:
        return commit
    archive = ARCHIVE.fullmatch(url)
    if archive and archive["sha"]:
        return archive["sha"]
    if source.get("dir_info", {}).get("editable"):
        return "local checkout"
    return "unknown"


def version_line() -> str:
    try:
        version = metadata.version("tether")
    except metadata.PackageNotFoundError:
        version = "unknown"
    return f"tether {version} (revision {revision()})"


def latest_revision() -> str:
    request = urllib.request.Request(
        MAIN_API,
        headers={
            "Accept": "application/vnd.github.sha",
            "User-Agent": "tether-update",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            sha = response.read(100).decode().strip()
    except (OSError, UnicodeError) as exc:
        raise UpdateError(
            f"Could not read the latest revision from GitHub ({exc}). "
            "Check your network or try again later. Nothing was changed."
        ) from None
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise UpdateError("GitHub sent an unexpected answer. Nothing was changed.")
    return sha


def installation(prefix: Path) -> tuple[str, str, Path]:
    """Check that prefix is ours to replace. Return extras, Python and bin dir."""
    if any(part.startswith(".tether-pair-") for part in prefix.parts):
        raise UpdateError(
            "This copy belongs to an SSH pairing. `tether update` leaves pairings "
            "alone. To replace one, forget it in Tether and pair again."
        )
    try:
        tool = tomllib.loads((prefix / "uv-receipt.toml").read_text())["tool"]
    except FileNotFoundError:
        raise UpdateError(
            "This copy was not installed with `uv tool install`. In a checkout, "
            "run `git pull && uv sync`. Otherwise update it the way you "
            "installed it."
        ) from None
    except (OSError, ValueError, KeyError):
        raise UpdateError("The uv receipt for this install is unreadable.") from None

    def custom(reason: str) -> UpdateError:
        return UpdateError(
            f"This is a custom installation ({reason}), so `tether update` will "
            "not replace it. Update it with the uv command you installed it with."
        )

    requirements = tool.get("requirements", [])
    if len(requirements) != 1 or requirements[0].get("name") != "tether":
        raise custom("it has extra packages")
    requirement = requirements[0]
    if set(requirement) == {"name", "url"} or set(requirement) == {
        "name",
        "url",
        "extras",
    }:
        official = ARCHIVE.fullmatch(requirement["url"])
    elif set(requirement) - {"extras"} == {"name", "git"}:
        official = GIT.fullmatch(requirement["git"])
    else:
        official = None
    if not official:
        raise custom("it was not installed from " + REPO)
    if set(tool) - {"requirements", "python", "entrypoints", "options"}:
        raise custom("it has constraints or overrides")
    if set(tool.get("options", {})) - HARMLESS_OPTIONS:
        raise custom("it has its own uv settings")
    if prefix.name != "tether":
        raise custom("its environment has another name")

    entrypoints = tool.get("entrypoints", [])
    directories = set()
    for entry in entrypoints:
        if entry.get("from", "tether") != "tether":
            raise custom("it exposes commands from other packages")
        path = Path(entry["install-path"])
        directories.add(path.parent)
        # uv would replace whatever sits at this path, ours or not.
        ours = path.resolve().is_relative_to(prefix.resolve())
        if (path.exists() or path.is_symlink()) and not ours:
            raise UpdateError(
                f"{path} now belongs to something else. Nothing was changed. "
                "Move it aside, then run `tether update` again."
            )
    if len(directories) != 1:
        raise custom("its commands are not in one folder")

    extras = ",".join(requirement.get("extras", []))
    python = tool.get("python") or "{}.{}".format(*sys.version_info[:2])
    return extras, python, directories.pop()


def update(check: bool) -> None:
    current = revision()
    if check:
        latest = latest_revision()
        print(f"Installed: {current}\nLatest:    {latest}")
        print(
            "Up to date."
            if current == latest
            else "Run `tether update` to move to the latest revision."
        )
        return
    prefix = Path(sys.prefix)
    extras, python, bin_dir = installation(prefix)
    uv = shutil.which("uv")
    if not uv:
        raise UpdateError("uv is not on PATH. Add it and run `tether update` again.")
    latest = latest_revision()
    if current == latest:
        print(f"Already up to date (revision {latest}).")
        return
    name = f"tether[{extras}]" if extras else "tether"
    command = [
        uv,
        "tool",
        "install",
        "--no-config",
        "--reinstall",
        "--python",
        python,
        f"{name} @ {REPO}/archive/{latest}.zip",
    ]
    # Aim uv at this exact install, whatever the shell's uv variables say.
    env = {
        **os.environ,
        "UV_TOOL_DIR": str(prefix.parent),
        "UV_TOOL_BIN_DIR": str(bin_dir),
    }
    print(f"Updating {current} -> {latest}", flush=True)
    if subprocess.run(command, env=env).returncode:
        raise UpdateError(
            "uv could not install the update. Its message is above. Run "
            "`tether --version` to see what is installed now."
        )
    print(f"Updated to {latest}. Restart running tether processes to use it.")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="tether",
        description="Run with no command to start the Tether server.",
        allow_abbrev=False,
    )
    parser.add_argument("--version", action="store_true", help="show the revision")
    commands = parser.add_subparsers(dest="command", metavar="command")
    commands.add_parser("version", help="show the installed version and revision")
    updater = commands.add_parser(
        "update",
        help="update a `uv tool install` copy from official GitHub main",
        description="Update this uv tool install from " + REPO + " (main). "
        "It does not start or restart the server.",
        allow_abbrev=False,
    )
    updater.add_argument(
        "--check", action="store_true", help="compare revisions, change nothing"
    )
    args = parser.parse_args(argv)

    if args.version or args.command == "version":
        print(version_line())
    elif args.command == "update":
        try:
            update(args.check)
        except UpdateError as exc:
            sys.exit(f"tether update: {exc}")
    else:
        from server.main import run

        run()


if __name__ == "__main__":
    main()
