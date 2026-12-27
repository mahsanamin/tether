import argparse
import asyncio
import json
import shlex
from itertools import pairwise

import pytest

from cli import ssh, tether_term
from cli.ssh import command
from cli.tether_term import project_paths


def test_ssh_uses_verified_host_and_quotes_remote_argv():
    project = "app=/work/my folder; example"
    args = command("user@studio", "studio", [project], "/opt/tools/tether-term")
    assert args[-3:-1] == ["--", "user@studio"]
    for opt in [
        "StrictHostKeyChecking=yes",
        "BatchMode=yes",
        "ForwardAgent=no",
        "ClearAllForwardings=yes",
    ]:
        assert "-o" + opt in args
    assert shlex.split(args[-1]) == [
        "/opt/tools/tether-term",
        "--stdio",
        "--machine",
        "studio",
        "--project",
        project,
    ]


def test_the_machines_guide_command_survives_the_shell(monkeypatch, tmp_path):
    """The quoting web/terminals.js uses, as asserted in tests/rooms_ui.html."""
    folders = [tmp_path / "dev's app", tmp_path / "my site"]
    for folder in folders:
        folder.mkdir()
    first, second = (str(f).replace("'", "'\\''") for f in folders)
    line = (
        "tether-ssh dev@far --machine far --url 'ws://127.0.0.1:9/ws/terminal'"
        " --remote-bin '/opt/dev'\\''s app/tether-term'"
        f" --project 'dev-s-app={first}/' --project 'site={second}'"
        " --allow-new-terminals"
    )
    seen = []

    class Recorder(ssh.Bridge):
        async def _connect(self):
            seen.append(self)

    monkeypatch.setattr(ssh, "Bridge", Recorder)
    monkeypatch.setattr("sys.argv", shlex.split(line))
    ssh.main()
    [bridge] = seen
    assert bridge.argv[-2] == "dev@far"
    assert bridge.allow_create and bridge.aliases == ["dev-s-app", "site"]
    # The remote shell splits the last argument once more.
    remote = shlex.split(bridge.argv[-1])
    assert remote[0] == "/opt/dev's app/tether-term"
    values = [v for k, v in pairwise(remote) if k == "--project"]
    assert project_paths(values) == {
        "dev-s-app": folders[0].resolve(),
        "site": folders[1].resolve(),
    }


def test_the_folder_limit_in_the_machines_guide(tmp_path):
    entries = [f"p{i}={tmp_path}" for i in range(100)]
    assert len(project_paths(entries)) == 100
    with pytest.raises(ValueError):
        project_paths([*entries, f"last={tmp_path}"])


@pytest.mark.parametrize("host", ["-V", "box; echo", "user@host x"])
def test_reject_ssh_options(host):
    with pytest.raises(ValueError):
        command(host, "machine", [], "tether-term")


def test_projects_require_existing_directories_and_unique_aliases(tmp_path):
    entry = f"sample={tmp_path}"
    assert project_paths([entry]) == {"sample": tmp_path.resolve()}
    for args in [[entry, entry], ["bad=./"], [entry + "/absent"], ["=missing"]]:
        with pytest.raises(ValueError):
            project_paths(args)


class Finished(Exception):
    """Ends the reconnect loop once the scripted attempts are used up."""


class FakeStdin:
    def __init__(self):
        self.lines = []
        self.closed = False

    def write(self, data):
        self.lines.append(data)

    async def drain(self):
        pass

    def close(self):
        self.closed = True


class FakeProcess:
    """Stands in for the ssh child: says hello, then closes its output."""

    def __init__(self, machine, aliases, offered=None, extra=None):
        hello = {
            "type": "term_register",
            "payload": {"machine": machine, "projects": aliases, "token": ""},
        }
        if offered is not None:
            hello["payload"]["create"] = offered
        hello["payload"].update(extra or {})
        self.stdout = asyncio.StreamReader()
        self.stdout.feed_data(json.dumps(hello).encode() + b"\n")
        self.stdout.feed_eof()
        self.stdin = FakeStdin()
        self.waited = False
        self.killed = False

    async def wait(self):
        self.waited = True
        return 0

    def kill(self):
        self.killed = True


class FakeSocket:
    """Stands in for the Tether websocket: one scripted reply, then closes."""

    def __init__(self, reply):
        self.reply = json.dumps(reply)
        self.sent = []
        self.exited = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.exited = True

    async def send(self, message):
        self.sent.append(json.loads(message))

    async def recv(self):
        return self.reply

    def __aiter__(self):
        return self

    async def __anext__(self):
        raise StopAsyncIteration


def run_bridge(
    monkeypatch, replies, allow=False, offered=None, *, profiles=(), extra=None
):
    """Drive Bridge._connect against scripted server replies, with no real I/O."""
    args = argparse.Namespace(
        url="ws://tether.invalid/ws",
        machine="studio",
        host="user@studio",
        project=["app=/work/app"],
        claude_profile=list(profiles),
        remote_bin="tether-term",
        allow_new_terminals=allow,
    )
    bridge = ssh.Bridge(args)
    processes, sockets, delays = [], [], []

    async def spawn(*argv, **kwargs):
        assert list(argv) == bridge.argv
        if len(processes) == len(replies):
            raise Finished
        processes.append(FakeProcess("studio", ["app"], offered, extra))
        return processes[-1]

    def connect(url, **kwargs):
        sockets.append(FakeSocket(replies[len(sockets)]))
        return sockets[-1]

    async def sleep(delay):
        delays.append(delay)

    monkeypatch.setattr(ssh.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(ssh, "DirectConnection", connect)
    monkeypatch.setattr(tether_term.asyncio, "sleep", sleep)
    error = None
    try:
        asyncio.run(asyncio.wait_for(bridge._connect(), 5))
    except Exception as exc:  # noqa: BLE001 - the caller asserts on the type
        error = exc
    return error, processes, sockets, delays


TAKEN = {"type": "error", "payload": {"code": "machine_name_taken"}}
REGISTERED = {"type": "term_registered", "payload": {"machine": "studio"}}


def test_ssh_retries_stale_registration_then_connects(monkeypatch):
    error, processes, sockets, delays = run_bridge(
        monkeypatch, [TAKEN, TAKEN, REGISTERED]
    )
    assert isinstance(error, Finished)
    assert len(processes) == len(sockets) == 3
    # Two refusals back off 1s then 2s. The successful run resets the delay.
    assert delays == [1.0, 2.0, 1.0]
    for sock in sockets:
        payload = sock.sent[0]["payload"]
        assert sock.sent[0]["type"] == "term_register"
        assert payload["machine"] == "studio"
        assert payload["transport"] == "ssh"
    # Only the accepted reply reaches the remote connector.
    assert [p.stdin.lines for p in processes[:2]] == [[], []]
    assert processes[2].stdin.lines == [json.dumps(REGISTERED).encode() + b"\n"]


@pytest.mark.parametrize(
    ("allow", "offered", "expected"),
    [
        (True, True, True),
        (True, None, False),  # an older remote connector does not offer it
        (True, "yes", False),
        (False, True, False),  # the remote side cannot add what was not allowed
        (False, None, False),
    ],
)
def test_ssh_offers_new_terminals_only_when_both_sides_do(
    monkeypatch, allow, offered, expected
):
    _, _, sockets, _ = run_bridge(monkeypatch, [REGISTERED], allow, offered)
    assert sockets[0].sent[0]["payload"]["create"] is expected


@pytest.mark.parametrize(
    ("offer", "supported"),
    [
        ({"backend": "zellij", "room_tabs": True}, True),
        ({"backend": "zellij"}, False),
        ({"backend": "zellij", "room_tabs": 1}, False),
        ({"backend": "other", "room_tabs": True}, False),
    ],
)
def test_ssh_scoped_tabs_require_an_explicit_zellij_offer(
    monkeypatch, offer, supported
):
    reply = dict(
        type="term_registered", payload=dict(machine="studio", room_tabs=supported)
    )
    _, processes, sockets, _ = run_bridge(monkeypatch, [reply], extra=offer)
    assert sockets[0].sent[0]["payload"]["room_tabs"] is supported
    assert [json.loads(line) for line in processes[0].stdin.lines] == [reply]


@pytest.mark.parametrize(
    ("local", "remote", "tabs", "offer", "ack", "expected"),
    [
        (True, True, True, True, True, True),
        (False, True, True, True, True, False),
        (True, False, True, True, True, False),
        (True, 1, True, True, True, False),
        (True, True, False, True, True, False),
        (True, True, True, None, True, False),
        (True, True, True, 1, True, False),
        (True, True, True, True, False, False),
        (True, True, True, True, 1, False),
    ],
)
def test_ssh_new_tab_requires_both_grants_and_a_negotiated_route(
    monkeypatch, local, remote, tabs, offer, ack, expected
):
    create = dict(type="term_create_tab", payload=dict(request="a" * 32))

    async def frames(self):
        yield json.dumps(create)

    monkeypatch.setattr(FakeSocket, "__aiter__", frames)
    reply = dict(
        type="term_registered", payload=dict(ok=True, room_tabs=True, create_tabs=ack)
    )
    extra = dict(backend="zellij", room_tabs=tabs, create_tabs=offer)
    error, processes, sockets, _ = run_bridge(
        monkeypatch, [reply], local, remote, extra=extra
    )
    assert isinstance(error, Finished)
    advertised = local and remote is True and tabs and offer is True
    assert sockets[0].sent[0]["payload"]["create_tabs"] is advertised
    first, *rest = [json.loads(line) for line in processes[0].stdin.lines]
    assert first["payload"].get("create_tabs", False) is expected
    assert rest == ([create] if expected else [])


def test_ssh_passes_the_opt_in_as_a_fixed_flag():
    plain = command("studio", "studio", [], "tether-term")
    allowed = command("studio", "studio", [], "tether-term", True)
    assert "--allow-new-terminals" not in plain[-1]
    assert shlex.split(allowed[-1])[-1] == "--allow-new-terminals"


def test_ssh_stale_registration_cleans_up_each_attempt(monkeypatch):
    _, processes, sockets, _ = run_bridge(monkeypatch, [TAKEN, REGISTERED])
    assert len(processes) == 2
    for proc, sock in zip(processes, sockets, strict=True):
        assert sock.exited
        assert proc.stdin.closed
        assert proc.waited
        assert not proc.killed


@pytest.mark.parametrize(
    "reply",
    [
        {"type": "error", "payload": {"code": "unauthorized"}},
        {"type": "error", "payload": {}},
        {"type": "term_sessions", "payload": {"sessions": []}},
    ],
)
def test_ssh_other_registration_failures_stay_fatal(monkeypatch, reply):
    error, processes, sockets, delays = run_bridge(monkeypatch, [reply, REGISTERED])
    assert isinstance(error, ValueError)
    assert "Registration failed" in str(error)
    assert len(processes) == len(sockets) == 1
    assert delays == []
    assert sockets[0].exited
    assert processes[0].stdin.closed
    assert processes[0].waited
    assert processes[0].stdin.lines == []


def test_profiles_are_explicit_and_checked_on_the_execution_host(
    tmp_path,
) -> None:
    entry = f"work={tmp_path}"
    assert tether_term.profile_paths([entry]) == {"work": tmp_path.resolve()}
    (tmp_path / "file").touch()
    (tmp_path / "link").symlink_to(tmp_path)
    for entries in (
        [entry, entry],
        ["bad name=/tmp"],
        ["-flag=/tmp"],
        ["../alias=/tmp"],
        ["a" * 33 + "=/tmp"],
        ["work=relative"],
        ["work=~/user"],
        [entry + "/missing"],
        [entry + "/file"],
        [entry + "/link"],
        [f"work{i}={tmp_path}" for i in range(33)],
    ):
        with pytest.raises(ValueError, match="--claude-profile") as exc:
            tether_term.profile_paths(entries)
        assert str(tmp_path) not in str(exc.value)
    remote = ["home=/remote/a; $(false)", "team=/remote/other dir"]
    profiles = tether_term.profile_paths(remote, remote=True)
    argv = command(
        "host", "lab", ["a=/first", "b=/second"], "tether-term", False, profiles
    )
    assert shlex.split(argv[-1])[4:] == [
        "--project",
        "a=/first",
        "--project",
        "b=/second",
        "--claude-profile",
        remote[0],
        "--claude-profile",
        remote[1],
    ]
    with pytest.raises(ValueError):
        tether_term.profile_paths(["work=./bad"], remote=True)


def test_ssh_only_forwards_requested_aliases_and_public_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ssh, "TOKEN", "local-token")
    extra = {
        "agent_options": True,
        "claude_profiles": ["work"],
        "providers": ["claude", "wrapper"],
        "provider_status": {
            "codex": {"code": "disabled", "version": "1.2.3"},
            "claude": {"code": "available", "version": "2.1.0", "path": "/private"},
        },
        "token": "remote-secret",
        "key": "remote-secret",
        "binary": "/private",
    }
    error, procs, sockets, _ = run_bridge(
        monkeypatch, [REGISTERED], profiles=["work=/private/config"], extra=extra
    )
    assert isinstance(error, Finished)
    payload = sockets[0].sent[0]["payload"]
    assert payload["transport"] == "ssh" and payload["token"] == "local-token"
    assert payload["providers"] == ["claude"] and payload["agent_options"] is True
    assert payload["claude_profiles"] == ["work"]
    assert payload["provider_status"] == {
        "codex": {"code": "disabled"},
        "claude": {"code": "available", "version": "2.1.0"},
    }
    assert all(s not in str(payload) for s in ("remote-secret", "/private", "wrapper"))
    assert procs[0].stdin.lines == [json.dumps(REGISTERED).encode() + b"\n"]


@pytest.mark.parametrize(
    "extra",
    [
        {"claude_profiles": ["other"]},
        {"claude_profiles": ["work", "other"]},
        {"claude_profiles": "work"},
        {"claude_profiles": [{}]},
        {"projects": ["app", "other"]},
        {"machine": "other"},
    ],
)
def test_ssh_rejects_unrequested_offers_before_connecting(
    monkeypatch: pytest.MonkeyPatch, extra: dict
) -> None:
    error, procs, sockets, _ = run_bridge(
        monkeypatch, [REGISTERED], profiles=["work=/remote/config"], extra=extra
    )
    assert isinstance(error, ValueError)
    assert not sockets and procs[0].waited and not procs[0].stdin.lines


@pytest.mark.parametrize(
    ("offer", "ack", "expected"),
    [
        (True, True, True),
        (1, True, False),
        (True, 1, False),
        (None, True, False),
        (True, None, False),
    ],
)
def test_ssh_files_require_explicit_offer_and_ack(
    monkeypatch: pytest.MonkeyPatch, offer: object, ack: object, expected: bool
) -> None:
    photo = dict(type="term_photo", payload=dict(extension="jpg"))
    document = dict(type="term_photo", payload=dict(extension="file.pdf"))

    async def frames(self):
        yield json.dumps(photo)
        yield json.dumps(document)

    monkeypatch.setattr(FakeSocket, "__aiter__", frames)
    reply = dict(
        type="term_registered", payload=dict(ok=True, photos=True, terminal_files=ack)
    )
    extra = dict(backend="zellij", photos=True, terminal_files=offer)
    error, processes, sockets, _ = run_bridge(monkeypatch, [reply], extra=extra)
    assert isinstance(error, Finished)
    assert sockets[0].sent[0]["payload"]["terminal_files"] is (offer is True)
    first, *rest = [json.loads(line) for line in processes[0].stdin.lines]
    assert first["payload"].get("terminal_files", False) is expected
    assert rest == ([photo, document] if expected else [photo])
