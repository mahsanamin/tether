"""The manager owns all SSH state. No system SSH, launchd or personal keys."""

import asyncio
import base64
import json
import plistlib
import socket
import subprocess
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
import uvicorn
from websockets.asyncio.client import connect

from cli import pair_store, paired_ssh, ssh, ssh_manager
from cli.pair_files import locked
from cli.pair_store import Store
from cli.ssh_manager import Manager
from server import config, main, pairing
from server import protocol as P
from server.hub import Hub

RID = "a" * 32
URL = "ws://127.0.0.1:4455/ws/terminal"
PUBLIC = "ssh-ed25519 " + base64.b64encode(pairing.ED25519 + bytes(32)).decode()
HOST_KEY = (
    "ssh-ed25519 " + base64.b64encode(pairing.ED25519 + bytes(range(32))).decode()
)
OPTIONS = {
    "host": "office.vpn",
    "machine": "office",
    "port": 2222,
    "projects": [],
    "claude_profiles": [],
    "create": False,
    "manage": False,
}


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Store:
    def fake_keygen(argv: list[str], **options: object) -> None:
        assert argv[0] == "/usr/bin/ssh-keygen" and argv[-2:] == ["-f", "identity"]
        assert options["env"] == {"PATH": "/usr/bin:/bin", "LC_ALL": "C"}
        folder = options["cwd"]
        assert isinstance(folder, Path) and folder.is_relative_to(tmp_path)
        (folder / "identity").write_bytes(b"test-only")
        (folder / "identity").chmod(0o600)
        (folder / "identity.pub").write_text(PUBLIC + " comment\n")

    monkeypatch.setattr(pair_store.subprocess, "run", fake_keygen)
    monkeypatch.setenv("TETHER_DB", str(tmp_path / "relay.db"))
    return Store(tmp_path)


def record(**changes: object) -> dict:
    return {**OPTIONS, "id": RID, "result": f"tether1 {RID} dev {HOST_KEY}", **changes}


@pytest.mark.parametrize(
    "change",
    [
        {"host": h}
        for h in (
            "",
            "-F",
            "u@host",
            "host:22",
            "a..b",
            "x%h",
            "host#opt",
            "10.1.2.888",
            "a\n",
            "host ",
            "[::1]",
            "::1%en0",
            "host;id",
            "ssh://host",
            "/etc/passwd",
            "h" * 64,
        )
    ]
    + [
        {"machine": "-x"},
        {"machine": "a/../b"},
        {"machine": "a\n"},
        {"port": 0},
        {"port": True},
        {"port": 65536},
        {"port": "22"},
        {"manage": True},
        {"create": 1},
        {"projects": ["app=/tmp"]},
        {"projects": ["app", "App"]},
        {"claude_profiles": ["a"]},
        {"projects": ["p"], "claude_profiles": ["../profile"]},
        {"args": ["-X"]},
        {"result": f"tether1 {RID} dev {HOST_KEY}\ncommand"},
        {"result": "garbage"},
        {"result": f"tether1 {RID} root {HOST_KEY}"},
        {"result": f"tether1 {RID} -oProxyCommand {HOST_KEY}"},
        {"result": f"tether1 {'b' * 32} dev {HOST_KEY}"},
    ],
)
def test_invalid_input_never_builds_ssh(change: dict) -> None:
    with pytest.raises(ValueError):
        paired_ssh.command(record(**change))


def test_only_managed_identity_and_pinned_host_are_available(store: Store) -> None:
    store.prepare(record(result=""))
    for host in ("host", "office.example", "192.0.2.6", "2001:db8::1"):
        argv = paired_ssh.command(record(host=host))
        assert argv[:4] == ["/usr/bin/ssh", "-F", "/dev/null", "-T"]
        assert argv[-7:] == ["-p", "2222", "-l", "dev", "--", host, "tether-connect-v1"]
        for value in [
            "BatchMode=yes",
            "StrictHostKeyChecking=yes",
            "UpdateHostKeys=no",
            "UserKnownHostsFile=./known_hosts",
            "GlobalKnownHostsFile=/dev/null",
            "IdentityFile=./identity",
            "IdentityAgent=none",
            "IdentitiesOnly=yes",
            "PreferredAuthentications=publickey",
            "PasswordAuthentication=no",
            "KbdInteractiveAuthentication=no",
            "ClearAllForwardings=yes",
            "ForwardAgent=no",
            "ForwardX11=no",
            "HostKeyAlgorithms=ssh-ed25519",
            f"HostKeyAlias=tether-{RID}",
        ]:
            assert "-o" + value in argv
    directory = store.pin(record())
    pin = directory / "known_hosts"
    assert pin.read_text() == f"tether-{RID} {HOST_KEY}\n"
    pin.write_text("* " + PUBLIC)
    store.pin(record())
    assert PUBLIC not in pin.read_text()
    (directory / "identity").chmod(0o644)
    with pytest.raises(ValueError):
        store.pin(record())


def test_registration_requires_the_expected_computer_and_access(store: Store) -> None:
    async def connected() -> None:
        pytest.fail("Unexpected confirmation")

    ticket = "c" * 32
    bridge = paired_ssh.PairedBridge(URL, store, record(), ticket, connected)
    hello = {
        "machine": "office",
        "projects": [],
        "backend": "zellij",
        "create": False,
        "manage": False,
    }
    for change in (
        {"machine": "other"},
        {"projects": ["other"]},
        {"backend": "shell"},
        {"create": True},
        {"manage": True},
        {"providers": ["claude"]},
        {"claude_profiles": ["work"]},
    ):
        with pytest.raises(ValueError):
            bridge._registration(P.frame(P.TERM_REGISTER, {**hello, **change}))
    payload = dict(hello, token="remote", pair_id="other", pair_ticket="other")
    local = bridge._registration(P.frame(P.TERM_REGISTER, payload))["payload"]
    assert local["pair_id"] == RID and local["pair_ticket"] == ticket
    assert local["token"] == ssh.TOKEN and local["transport"] == "ssh"
    for allowed in (False, True):
        paired = paired_ssh.PairedBridge(
            URL, store, record(create=allowed), ticket, connected
        )
        offer = dict(hello, create=allowed, room_tabs=True, create_tabs=True)
        forwarded = paired._registration(P.frame(P.TERM_REGISTER, offer))
        assert forwarded["payload"]["create_tabs"] is allowed
    with pytest.raises(ValueError):
        asyncio.run(bridge.registered(P.frame(P.TERM_REGISTERED, {"ok": False})))


def test_ssh_diagnostics_only_report_fixed_statuses(
    store: Store, capsys: pytest.CaptureFixture
) -> None:
    async def connected() -> None:
        pytest.fail("Unexpected confirmation")

    async def check() -> None:
        for data, status in [
            (b"Host key verification failed.", "host_key"),
            (b"Permission denied (publickey)", "denied"),
            (b"unexpected output", "offline"),
        ]:
            bridge = paired_ssh.PairedBridge(URL, store, record(), RID, connected)
            stderr = asyncio.StreamReader()
            stderr.feed_data(b"/private/" + b"x" * 4080 + data)
            stderr.feed_eof()
            await bridge._diagnose(stderr)
            assert bridge.failure == status

    asyncio.run(check())
    assert capsys.readouterr() == ("", "")


def test_forget_preserves_unrelated_files_and_bad_records_are_isolated(
    store: Store,
) -> None:
    store.prepare(record(result=""))
    directory = store.directory(RID)
    unrelated = directory / "unrelated"
    unrelated.write_text("keep")
    other = "b" * 32
    store.prepare(record(id=other, machine="other", host="second", result=""))
    broken = store.directory(other) / "pair.json"
    broken.write_text("invalid")
    assert list(store.load()) == [RID]
    manager = Manager(URL, store)
    kind, _ = asyncio.run(
        manager.handle(P.PAIR_FORGET, {"request": RID, "id": RID, "machine": "office"})
    )
    assert kind == P.PAIR_ACK and not manager.rows() and not store.load()
    assert list(directory.iterdir()) == [unrelated] and unrelated.read_text() == "keep"
    assert broken.read_text() == "invalid"


def test_prepare_and_connect_survive_restart_and_do_not_repin(store: Store) -> None:
    async def check() -> None:
        manager = Manager(URL, store)
        prepare = dict(OPTIONS, request=RID)
        kind, ready = await manager.handle(P.PAIR_PREPARE, prepare)
        assert kind == P.PAIR_READY and ready["key"] == PUBLIC
        grant = ready["id"]
        directory = store.directory(grant)
        assert directory.stat().st_mode & 0o777 == 0o700
        assert (directory / "pair.json").stat().st_mode & 0o777 == 0o600
        manager = Manager(URL, store)
        assert manager.rows()[0]["status"] == "pending"
        assert await manager.handle(P.PAIR_PREPARE, prepare) == (kind, ready)
        for change in ({"host": "other"}, {"machine": "other"}, {"create": True}):
            _, error = await manager.handle(P.PAIR_PREPARE, {**prepare, **change})
            assert error["code"] == "duplicate"
        change = {"request": RID, "id": grant}
        result = dict(change, result=f"tether1 {grant} dev {HOST_KEY}")
        assert (await manager.handle(P.PAIR_CONNECT, result))[0] == P.PAIR_ACK
        manager = Manager(URL, store)
        assert manager.rows()[0]["status"] == "connecting"
        assert HOST_KEY not in str(manager.rows())
        wrong = dict(change, result=f"tether1 {grant} dev {PUBLIC}")
        assert (await manager.handle(P.PAIR_CONNECT, wrong))[1]["code"] == "stale"
        assert Store(store.root).load()[grant]["result"] == result["result"]
        for kind, data in [
            (P.PAIR_FORGET, dict(change, machine="other")),
            (P.PAIR_CONNECT, dict(result, command="ls")),
            (P.PAIR_PREPARE, dict(prepare, config="/private")),
        ]:
            assert (await manager.handle(kind, data))[0] == P.PAIR_ERROR
        assert directory.exists()
        forget = dict(change, machine="office")
        assert (await manager.handle(P.PAIR_FORGET, forget))[0] == P.PAIR_ACK
        assert not directory.exists() and not store.load()
        assert (await manager.handle(P.PAIR_FORGET, forget))[0] == P.PAIR_ERROR

    asyncio.run(check())


def test_storage_refuses_unsafe_state_and_failed_key_generation(
    store: Store,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise OSError("keygen failed")

    monkeypatch.setattr(pair_store.subprocess, "run", fail)
    manager = Manager(URL, store)
    _, p = asyncio.run(manager.handle(P.PAIR_PREPARE, dict(OPTIONS, request=RID)))
    assert p["code"] == "storage" and not list(store.root.iterdir())
    store.root.chmod(0o755)
    with pytest.raises(ValueError), locked(store.root):
        pytest.fail("public state was accepted")
    store.root.chmod(0o700)
    with locked(store.root), pytest.raises(BlockingIOError), locked(store.root):
        pytest.fail("two managers accepted")
    foreign = store.root / "other"
    foreign.mkdir()
    (store.root / RID).symlink_to(foreign, target_is_directory=True)
    with pytest.raises(ValueError):
        store.remove(RID)
    assert foreign.exists() and not store.load()


def test_only_the_managers_omitted_url_reads_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def load(root: Path) -> dict:
        assert root == Path(ssh_manager.__file__).resolve().parent.parent
        return {"server": {"bind": "0.0.0.0", "port": 7070}}

    with monkeypatch.context() as patch:
        patch.setattr(config, "load", load)
        assert ssh_manager.local_url(None) == "ws://127.0.0.1:7070/ws/terminal"
    monkeypatch.setenv("TETHER_PORT", "5555")
    assert ssh_manager.local_url(None) == "ws://127.0.0.1:5555/ws/terminal"
    assert ssh_manager.local_url(URL) == URL
    for url in [
        "ws://example:1/ws/terminal",
        URL + "?query",
        URL.replace("4455", "0"),
        URL.replace("127.0.0.1", "dev@127.0.0.1"),
        URL + "\n",
    ]:
        with pytest.raises(ValueError):
            ssh_manager.local_url(url)


def test_launchd_opt_in_and_removal_are_isolated(tmp_path: Path) -> None:
    tools = tmp_path / "bin & <more> | tools"
    tools.mkdir()
    for name in ("uv", "launchctl", "zellij", "curl"):
        binary = tools / name
        binary.write_text(f'#!/bin/sh\necho "{name} $*" >> "$HOME/calls"\n')
        binary.chmod(0o700)
    env = {"HOME": str(tmp_path), "PATH": f"{tools}:/usr/bin:/bin"}
    agents = tmp_path / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    original = agents / "com.tether.term.plist"
    original.write_text("keep")
    subprocess.run(["bash", "deploy/install.sh", "--ssh-only"], env=env, check=True)
    job = agents / "com.tether.ssh.plist"
    plist = plistlib.loads(job.read_bytes())
    assert plist["RunAtLoad"] and plist["KeepAlive"]
    assert plist["EnvironmentVariables"]["PATH"] == f"{tools}:{env['PATH']}"
    assert plist["ProgramArguments"] == [
        str(tools / "uv"),
        "run",
        "python",
        "-m",
        "cli.ssh_manager",
    ]
    subprocess.run(["bash", "deploy/uninstall.sh", "--ssh-only"], env=env, check=True)
    assert not job.exists() and original.read_text() == "keep"
    assert (tmp_path / "calls").read_text().splitlines() == [
        f"launchctl {op} {job}" for op in ("unload", "load", "unload")
    ]


@asynccontextmanager
async def relay(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[str]:
    hub = Hub(main.db)
    hub.auth_token = "test-owner"
    monkeypatch.setattr(main, "hub", hub)
    monkeypatch.setattr(ssh_manager, "TOKEN", hub.auth_token)
    monkeypatch.setattr(ssh, "TOKEN", hub.auth_token)
    config = uvicorn.Config(main.app, log_level="error", ws="websockets-sansio")
    server = uvicorn.Server(config)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    await asyncio.sleep(0.01)
            yield f"ws://127.0.0.1:{sock.getsockname()[1]}/ws/terminal"
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 5)


class Remote:
    """The SSH byte stream has the real connector protocol and no local credentials."""

    def __init__(self, machine: str) -> None:
        self.stdout, self.stderr = asyncio.StreamReader(), asyncio.StreamReader()
        self.stdin = self
        self.closed = False
        self.incoming: list[dict] = []
        self.send(
            P.TERM_REGISTER,
            {
                "machine": machine,
                "backend": "zellij",
                "projects": [],
                "providers": [],
                "create": False,
                "manage": False,
                "token": "",
            },
        )

    def send(self, kind: str, p: dict) -> None:
        self.stdout.feed_data(json.dumps(P.frame(kind, p)).encode() + b"\n")

    def write(self, data: bytes) -> None:
        self.incoming.append(json.loads(data))
        if len(self.incoming) == 1:
            self.send(P.TERM_SESSIONS, {"sessions": []})

    async def drain(self) -> None:
        pass


def test_two_bridges_reconnect_and_forget_independently(
    store: Store,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened: dict[str, list[Remote]] = {"office": [], "second": []}

    @asynccontextmanager
    async def child(
        argv: list[str], *, cwd: Path, env: dict, stderr: int
    ) -> AsyncIterator[Remote]:
        assert env == pair_store.ENV and stderr == asyncio.subprocess.PIPE
        machine = argv[-2].split(".")[0]
        assert cwd.parent == store.root and argv[-1] == "tether-connect-v1"
        peer = Remote(machine)
        opened[machine].append(peer)
        try:
            yield peer
        finally:
            peer.closed = True

    monkeypatch.setattr(ssh, "child", child)

    async def check() -> None:
        async with (
            relay(monkeypatch) as url,
            connect(url.replace("/terminal", "/ui"), proxy=None) as ui,
            asyncio.timeout(12),
        ):

            async def send(kind: str, payload: dict) -> None:
                await ui.send(json.dumps(P.frame(kind, payload)))

            async def expect(kind: str, *, name: str = "", status: str = "") -> dict:
                while True:
                    data = json.loads(await ui.recv())
                    assert "test-owner" not in str(data) and "pair_ticket" not in str(
                        data
                    )
                    assert data["type"] != P.PAIR_ERROR, data
                    if data["type"] != kind:
                        continue
                    p = data["payload"]
                    if not name or any(
                        r.get("machine") == name and r.get("status") == status
                        for r in p["machines"]
                    ):
                        return p

            await send(P.HELLO, {"token": "test-owner"})
            assert "pairing" not in await expect(P.WELCOME)
            capability = pair_store.manager_capability()
            manager = Manager(url, store)
            task = asyncio.create_task(manager.run(capability))
            try:
                assert (await expect(P.PAIR_STATE))["enabled"]
                grants = {}
                for name in opened:
                    await send(
                        P.PAIR_PREPARE,
                        dict(OPTIONS, request=RID, machine=name, host=name + ".vpn"),
                    )
                    ready = await expect(P.PAIR_READY)
                    assert ready["key"] == PUBLIC
                    grant = grants[name] = ready["id"]
                    await send(
                        P.PAIR_CONNECT,
                        {
                            "request": RID,
                            "id": grant,
                            "result": f"tether1 {grant} dev {HOST_KEY}",
                        },
                    )
                    assert (await expect(P.PAIR_ACK))["id"] == grant
                    await expect(P.PAIR_STATE, name=name, status="online")
                first, other = opened["office"][0], opened["second"][0]
                assert first.incoming[0]["type"] == P.TERM_REGISTERED
                assert first.incoming[0]["payload"] == {"ok": True}
                first.stdout.feed_eof()
                await expect(P.PAIR_STATE, name="office", status="offline")
                await expect(P.PAIR_STATE, name="office", status="online")
                assert first.closed and len(opened["office"]) == 2 and not other.closed
                await send(
                    P.PAIR_FORGET,
                    {"request": RID, "id": grants["office"], "machine": "office"},
                )
                await expect(P.PAIR_ACK)
                assert opened["office"][-1].closed and not other.closed
                assert list(store.load()) == [grants["second"]]
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                assert other.closed
                manager = Manager(url, store)
                task = asyncio.create_task(manager.run(capability))
                await expect(P.PAIR_STATE, name="second", status="online")
                await send(P.TERM_LIST, {})
                [machine] = (await expect(P.TERM_MACHINES))["machines"]
                assert (
                    machine["name"] == "second"
                    and machine["pair_id"] == grants["second"]
                )
                assert len(opened["office"]) == len(opened["second"]) == 2
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    asyncio.run(check())
