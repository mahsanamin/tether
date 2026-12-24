"""Real Zellij, in a fresh Unix socket namespace with no host configuration."""

import asyncio
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from test_new_terminal import Recorder

from cli import tether_term as term
from server import protocol as P


class Sandbox:
    def __init__(self, root: Path, binary: str) -> None:
        self.root = root
        self.binary = binary

    def run(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [self.binary, *args],
            cwd=self.root,
            env=dict(os.environ),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=8,
        )

    def live(self) -> set[str]:
        result = self.run("list-sessions", "-n")
        if result.returncode:
            assert result.returncode == 1
            assert result.stderr.strip() == "No active zellij sessions found."
            return set()
        return {
            row.split()[0] for row in result.stdout.splitlines() if "EXITED" not in row
        }

    def wait_for(self, name: str, *, present: bool) -> None:
        for _ in range(30):
            if (name in self.live()) == present:
                return
            time.sleep(0.05)
        pytest.fail(f"Zellij did not report {name} present={present}")

    def replace(self, name: str) -> None:
        self.run("kill-session", name).check_returncode()
        self.wait_for(name, present=False)
        self.run("attach", "--create-background", name).check_returncode()
        # The socket can exist before Zellij answers its first list query.
        self.wait_for(name, present=True)


@pytest.fixture
def sandbox(monkeypatch: pytest.MonkeyPatch) -> Iterator[Sandbox]:
    binary = shutil.which("zellij")
    if not binary:
        pytest.skip("Requires the Zellij CLI")
    # pytest's regular tmp_path can be longer than the Unix socket path limit.
    with tempfile.TemporaryDirectory(prefix="tz.", dir="/tmp") as temp:
        root = Path(temp)
        for name in ("home", "s", "cfg", "tmp"):
            (root / name).mkdir(mode=0o700)
        config = root / "cfg/config.kdl"
        config.write_text(
            'default_shell "/bin/sh"\nsession_serialization false\n'
            "show_startup_tips false\nshow_release_notes false\n"
        )
        monkeypatch.setattr(
            os,
            "environ",
            dict(
                HOME=str(root / "home"),
                TMPDIR=str(root / "tmp"),
                ZELLIJ_SOCKET_DIR=str(root / "s"),
                ZELLIJ_CONFIG_DIR=str(config.parent),
                ZELLIJ_CONFIG_FILE=str(config),
                SHELL="/bin/sh",
                USER="fixture",
                PATH="/usr/bin:/bin",
                TERM="xterm-256color",
                LANG="en_US.UTF-8",
            ),
        )
        monkeypatch.chdir(root)
        box = Sandbox(root, binary)
        assert box.live() == set()
        try:
            yield box
        finally:
            for name in box.live():
                assert P.CREATED_RE.fullmatch(name) or name in ("unrelated", "build")
                box.run("kill-session", name).check_returncode()
            for _ in range(30):
                if not box.live():
                    break
                time.sleep(0.05)
            assert box.live() == set()


def change(name: str, identity: str, *, rename: bool = False) -> dict:
    pair = dict(session=name, manage_id=identity)
    data = dict(
        machine="box", generation="a" * 32, request=uuid4().hex, **pair, confirm=pair
    )
    if rename:
        return dict(data, action="rename", new_name="build")
    return dict(data, action="end")


def test_real_rename_limit_and_end(
    sandbox: Sandbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    sandbox.run("attach", "--create-background", "unrelated").check_returncode()
    sandbox.wait_for("unrelated", present=True)

    async def exercise() -> None:
        backend = term.Zellij(sandbox.binary)
        conn = term.Connector("", "box", backend, allow_create=True, allow_manage=True)
        conn.ws = Recorder()
        conn.generation = "a" * 32
        await conn.publish_sessions()
        await conn.handle(P.frame(P.TERM_CREATE, dict(request=uuid4().hex)))
        await conn.creating
        initial = conn.ws.answers()[0]["payload"]["session"]
        instance = backend.owned[initial]
        assert term.count_created(conn.sessions, instance.directory) == 1
        assert sandbox.live() == {"unrelated", initial}
        for row in conn.sessions:
            assert row.get("manage_id") == (
                instance.manage_id if row["name"] == initial else None
            )
        await conn.handle(
            P.frame(
                P.TERM_ATTACH,
                dict(stream="view", session=initial, manage_id=instance.manage_id),
            )
        )
        await conn.handle(P.frame(P.TERM_TYPING, dict(stream="view", on=True)))
        view = conn.streams["view"]
        assert view.typing
        payload = change(initial, instance.manage_id, rename=True)
        await conn.handle(P.frame(P.TERM_MANAGE, payload))
        await conn.managing
        assert view.closed and not view.typing and not conn.streams
        snapshot, done = conn.ws.frames[-2:]
        assert snapshot["payload"]["managed_request"] == payload["request"]
        assert done["type"] == P.TERM_MANAGED
        assert sandbox.live() == {"unrelated", "build"}
        new = backend.owned["build"]
        assert new.manage_id != instance.manage_id and new.inode == instance.inode
        assert term.count_created([], new.directory) == 1
        # A new process can count this socket but can never adopt its authority.
        monkeypatch.setattr(term, "MAX_CREATED", 1)
        fresh = term.Zellij(sandbox.binary)
        with pytest.raises(term.CreateError, match="limit"):
            await fresh.create()
        with pytest.raises(term.ManageError, match="stale"):
            await fresh.manage(change("build", new.manage_id))
        await conn.handle(P.frame(P.TERM_MANAGE, change("build", new.manage_id)))
        await conn.managing
        assert conn.ws.frames[-1]["type"] == P.TERM_MANAGED
        assert not backend.owned and sandbox.live() == {"unrelated"}
        assert [s["name"] for s in conn.sessions] == ["unrelated"]
        print(
            "Verified rename, fresh identity, stream revocation, cap, end and survivor"
        )

    asyncio.run(exercise())


def test_unsafe_socket_aliases_fail_closed(sandbox: Sandbox) -> None:
    async def exercise() -> None:
        backend = term.Zellij(sandbox.binary)
        name = await backend.create(manage=True)
        pin = backend.owned[name]
        request = change(name, pin.manage_id)
        root = pin.directory.parent
        root.chmod(0o777)
        try:
            with pytest.raises(term.ManageError, match="stale"):
                await backend.manage(request)
        finally:
            root.chmod(0o700)
        pin.control.unlink()
        pin.control.symlink_to(pin.directory / name)
        with pytest.raises(term.ManageError, match="stale"):
            await backend.manage(request)
        assert sandbox.live() == {name}
        print("Rejected writable socket root and symlink in place of a private socket")

    asyncio.run(exercise())


@pytest.mark.parametrize("during_dispatch", [False, True])
def test_reused_name_never_reaches_a_replacement(
    sandbox: Sandbox, monkeypatch: pytest.MonkeyPatch, during_dispatch: bool
) -> None:
    async def exercise() -> None:
        backend = term.Zellij(sandbox.binary)
        name = await backend.create(manage=True)
        pin = backend.owned[name]
        actual = asyncio.create_subprocess_exec
        dispatches = []

        async def swap(*args: str, **kwargs: object) -> asyncio.subprocess.Process:
            if "kill-session" in args:
                dispatches.append(args)
                assert args == (sandbox.binary, "kill-session", pin.control.name)
                assert name not in args and "shell" not in kwargs
                assert (
                    kwargs["env"]["ZELLIJ_SOCKET_DIR"]
                    != os.environ["ZELLIJ_SOCKET_DIR"]
                )
                sandbox.replace(name)
            return await actual(*args, **kwargs)

        if not during_dispatch:
            sandbox.replace(name)
        monkeypatch.setattr(asyncio, "create_subprocess_exec", swap)
        with pytest.raises(
            term.ManageError, match="unconfirmed" if during_dispatch else "stale"
        ):
            await backend.manage(change(name, pin.manage_id))
        assert len(dispatches) == int(during_dispatch)
        assert sandbox.live() == {name} and not pin.check(name)
        print(
            "Replacement survived",
            "during dispatch" if during_dispatch else "before dispatch",
        )

    asyncio.run(exercise())


@pytest.mark.parametrize("unsupported", ["hard link", "private alias"])
def test_missing_socket_support_keeps_plain_session(
    sandbox: Sandbox, monkeypatch: pytest.MonkeyPatch, unsupported: str
) -> None:
    def no_link(*args: object, **kwargs: object) -> None:
        raise OSError("hard links unsupported")

    async def exercise() -> None:
        backend = term.Zellij(sandbox.binary)
        if unsupported == "hard link":
            monkeypatch.setattr(os, "link", no_link)
        else:
            # Model a wrapper that always uses the public socket directory.
            monkeypatch.setattr(term.Instance, "environment", lambda self, env: env)
        name = await backend.create(manage=True)
        assert not backend.owned and sandbox.live() == {name}
        with pytest.raises(term.ManageError, match="stale"):
            await backend.manage(change(name, "b" * 32))
        view = backend.attach(name, 20, 80)
        try:
            assert view.proc.args == [sandbox.binary, "attach", name]
            assert not view.typing
        finally:
            view.close()
        assert sandbox.live() == {name}
        print(
            f"No {unsupported} support. Creation and view available without ownership"
        )

    asyncio.run(exercise())


def test_no_retry_after_real_command_times_out(
    sandbox: Sandbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def exercise() -> None:
        backend = term.Zellij(sandbox.binary)
        conn = term.Connector("", "box", backend, allow_create=True, allow_manage=True)
        conn.ws = Recorder()
        conn.generation = "a" * 32
        name = await backend.create(manage=True)
        await conn.publish_sessions()
        p = change(name, backend.owned[name].manage_id)
        finish = term._finish
        spawn = asyncio.create_subprocess_exec
        commands = []

        async def dispatch(*args: str, **kwargs: object) -> asyncio.subprocess.Process:
            proc = await spawn(*args, **kwargs)
            if "kill-session" in args:
                commands.append(proc)
            return proc

        async def late(proc: asyncio.subprocess.Process, timeout: float) -> tuple:
            result = await finish(proc, timeout)
            if proc in commands:
                # The command reached the server but the acknowledgement was lost.
                raise TimeoutError
            return result

        monkeypatch.setattr(asyncio, "create_subprocess_exec", dispatch)
        monkeypatch.setattr(term, "_finish", late)
        await conn.handle(P.frame(P.TERM_MANAGE, p))
        await conn.managing
        await conn.handle(P.frame(P.TERM_MANAGE, p))
        assert conn.ws.frames[-1]["payload"] == dict(
            request=p["request"], code="unconfirmed"
        )
        assert len(commands) == 1 and not backend.owned
        sandbox.wait_for(name, present=False)
        assert not sandbox.live()
        print("Lost acknowledgement after end. One command, unconfirmed, no replay")

    asyncio.run(exercise())
