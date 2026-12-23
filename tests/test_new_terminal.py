"""New terminals: the browser asks, the server relays one request to one opted-in
connector, and only that connector picks a name and starts a session."""

import asyncio
import json
import os
import sqlite3
import uuid

import pytest
from fastapi.testclient import TestClient

from cli import tether_term as t
from server import protocol as P
from server import terminals
from server.main import app, hub

NAME = "term-0123abcd"


# ---- server relay ----
def _request():
    return uuid.uuid4().hex


def _join(client, conn, machine="desk", create=True):
    payload = {"machine": machine}
    if create is not None:
        payload["create"] = create
    conn.send_json({"type": "term_register", "payload": payload})
    assert conn.receive_json()["type"] == "term_registered"


def _sessions(conn, *names, exited=False):
    sessions = [{"name": n, "tabs": [], "exited": exited} for n in names]
    conn.send_json({"type": "term_sessions", "payload": {"sessions": sessions}})


def _ask(ui, request, machine="desk", **extra):
    payload = {"machine": machine, "request": request, **extra}
    ui.send_json({"type": "term_create", "payload": payload})


def _next(ws, *types):
    for _ in range(20):
        frame = ws.receive_json()
        if frame["type"] in types:
            return frame
    raise AssertionError(f"no {types} frame")


def _answer(ui):
    return _next(ui, "term_created", "term_create_failed")


def _failed(ui, request, code):
    frame = _answer(ui)
    assert frame["type"] == "term_create_failed"
    assert frame["payload"]["request"] == request
    assert frame["payload"]["code"] == code
    assert frame["payload"]["message"]


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def test_confirmed_session_opens_view_only_and_leaves_rooms_alone(client):
    def rooms():
        with sqlite3.connect(os.environ["TETHER_DB"]) as db:
            return db.execute("SELECT * FROM room_records").fetchall()

    with (
        client.websocket_connect("/ws/ui") as ui,
        client.websocket_connect("/ws/terminal") as conn,
    ):
        room = {"request_id": str(uuid.uuid4()), "title": "Demo"}
        ui.send_json({"type": "room_create", "payload": room})
        _next(ui, "room_ack")
        before = rooms()
        _join(client, conn)
        request = _request()
        extra = {"command": "id", "cwd": "/", "session": "mine", "data": "ls\r"}
        _ask(ui, request, **extra)
        frame = conn.receive_json()
        assert frame["type"] == "term_create"
        # Only an id chosen by the server crosses. No name, path or input does.
        assert list(frame["payload"]) == ["request"]
        assert frame["payload"]["request"] != request
        _sessions(conn, NAME)
        done = {"request": frame["payload"]["request"], "session": NAME}
        conn.send_json({"type": "term_created", "payload": done})
        assert _answer(ui)["payload"] == {
            "request": request,
            "machine": "desk",
            "session": NAME,
        }
        assert not hub.term.streams  # confirming attaches nothing
        opening = {"machine": "desk", "session": NAME}
        ui.send_json({"type": "term_open", "payload": opening})
        stream = _next(ui, "term_opened")["payload"]["stream"]
        assert conn.receive_json()["type"] == "term_attach"
        assert hub.term.streams[stream].typing is False
        assert rooms() == before


@pytest.mark.parametrize("create", [None, False, "true", 1])
def test_legacy_or_not_opted_in_connector_is_never_asked(client, create):
    with (
        client.websocket_connect("/ws/ui") as ui,
        client.websocket_connect("/ws/terminal") as conn,
    ):
        _join(client, conn, create=create)
        machines = _next(ui, "term_machines")["payload"]["machines"]
        assert machines[0]["create"] is False
        request = _request()
        _ask(ui, request)
        _failed(ui, request, "refused")
        # Opening a reported session still works, and is the first thing it gets.
        _sessions(conn, "work")
        while not _next(ui, "term_machines")["payload"]["machines"][0]["sessions"]:
            pass
        opening = {"machine": "desk", "session": "work"}
        ui.send_json({"type": "term_open", "payload": opening})
        assert conn.receive_json()["type"] == "term_attach"


def test_offline_machine_and_malformed_requests(client):
    with client.websocket_connect("/ws/ui") as ui:
        for bad in (None, 7, "", "x" * 32, "a" * 33):
            _ask(ui, bad)
        for machine in ("desk", None, ["desk"], "../x"):
            request = _request()
            _ask(ui, request, machine)
            _failed(ui, request, "offline")
        assert not hub.term.creations


def test_only_the_selected_machine_gets_the_request_and_may_answer(client):
    with (
        client.websocket_connect("/ws/ui") as ui,
        client.websocket_connect("/ws/ui") as bystander,
        client.websocket_connect("/ws/terminal") as desk,
        client.websocket_connect("/ws/terminal") as laptop,
    ):
        _join(client, desk, "desk")
        _join(client, laptop, "laptop")
        request = _request()
        _ask(ui, request, "laptop")
        rid = laptop.receive_json()["payload"]["request"]
        # Another connector cannot answer, even with the right id.
        _sessions(desk, NAME)
        forged = {"request": rid, "session": NAME}
        desk.send_json({"type": "term_created", "payload": forged})
        desk.send_json({"type": "term_create", "payload": {"request": rid}})
        second = _request()
        _ask(bystander, second, "desk")
        assert desk.receive_json()["type"] == "term_create"
        _sessions(laptop, NAME)
        laptop.send_json({"type": "term_created", "payload": forged})
        assert _answer(ui)["payload"]["machine"] == "laptop"
        # The other browser hears about its own request only.
        assert [c.ui_request for c in hub.term.creations.values()] == [second]


def test_repeated_taps_and_replays_create_once(client):
    with (
        client.websocket_connect("/ws/ui") as ui,
        client.websocket_connect("/ws/ui") as other,
        client.websocket_connect("/ws/terminal") as conn,
    ):
        _join(client, conn)
        first, again = _request(), _request()
        _ask(ui, first)
        _ask(ui, first)
        _ask(ui, again)
        _failed(ui, again, "busy")
        elsewhere = _request()
        _ask(other, elsewhere)
        _failed(other, elsewhere, "busy")
        rid = conn.receive_json()["payload"]["request"]
        _sessions(conn, NAME)
        done = {"type": "term_created", "payload": {"request": rid, "session": NAME}}
        conn.send_json(done)
        conn.send_json(done)
        assert _answer(ui)["type"] == "term_created"
        _ask(ui, first)
        third = _request()
        _ask(ui, third)
        # The next frame is the new request, so no repeat reached the connector.
        assert conn.receive_json()["payload"]["request"] != rid
        assert [c.ui_request for c in hub.term.creations.values()] == [third]


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({"code": "limit"}, "limit"),
        ({"code": "<b>no</b>"}, "unconfirmed"),
        ({"code": ["limit"]}, "unconfirmed"),
    ],
)
def test_refusal_uses_fixed_text(client, payload, code):
    with (
        client.websocket_connect("/ws/ui") as ui,
        client.websocket_connect("/ws/terminal") as conn,
    ):
        _join(client, conn)
        request = _request()
        _ask(ui, request)
        payload["request"] = conn.receive_json()["payload"]["request"]
        payload["message"] = "from the connector"
        conn.send_json({"type": "term_create_failed", "payload": payload})
        frame = _answer(ui)["payload"]
        assert (frame["request"], frame["code"]) == (request, code)
        assert frame["message"] == terminals.CREATE_MESSAGES[code]


@pytest.mark.parametrize("reported", ["other", "exited", "bad"])
def test_session_must_be_reported_live(client, reported):
    with (
        client.websocket_connect("/ws/ui") as ui,
        client.websocket_connect("/ws/terminal") as conn,
    ):
        _join(client, conn)
        request = _request()
        _ask(ui, request)
        rid = conn.receive_json()["payload"]["request"]
        _sessions(conn, "other" if reported == "other" else NAME, exited=True)
        session = ["x"] if reported == "bad" else NAME
        done = {"request": rid, "session": session}
        conn.send_json({"type": "term_created", "payload": done})
        _failed(ui, request, "unconfirmed")


def test_slow_creation_expires_and_the_late_answer_goes_nowhere(client, monkeypatch):
    monkeypatch.setattr(terminals, "CREATE_SECONDS", 0.05)
    with (
        client.websocket_connect("/ws/ui") as ui,
        client.websocket_connect("/ws/terminal") as conn,
    ):
        _join(client, conn)
        request = _request()
        _ask(ui, request)
        rid = conn.receive_json()["payload"]["request"]
        _failed(ui, request, "unconfirmed")
        assert not hub.term.creations
        done = {"request": rid, "session": NAME}
        _sessions(conn, NAME)
        conn.send_json({"type": "term_created", "payload": done})
        _sessions(conn, NAME, "marker")
        while True:
            frame = _next(ui, "term_machines", "term_created", "term_create_failed")
            assert frame["type"] == "term_machines"
            if len(frame["payload"]["machines"][0]["sessions"]) == 2:
                break


def test_connector_loss_is_unconfirmed_and_not_sent_again(client):
    with client.websocket_connect("/ws/ui") as ui:
        request = _request()
        with client.websocket_connect("/ws/terminal") as conn:
            _join(client, conn)
            _ask(ui, request)
            assert conn.receive_json()["type"] == "term_create"
        _failed(ui, request, "unconfirmed")
        with client.websocket_connect("/ws/terminal") as conn:
            _join(client, conn)
            _sessions(conn, "work")
            opening = {"machine": "desk", "session": "work"}
            while not _next(ui, "term_machines")["payload"]["machines"]:
                pass
            ui.send_json({"type": "term_list", "payload": {}})
            while not _next(ui, "term_machines")["payload"]["machines"][0]["sessions"]:
                pass
            ui.send_json({"type": "term_open", "payload": opening})
            assert conn.receive_json()["type"] == "term_attach"


def test_browser_loss_drops_the_request(client):
    with client.websocket_connect("/ws/terminal") as conn:
        _join(client, conn)
        with client.websocket_connect("/ws/ui") as ui:
            _ask(ui, _request())
            rid = conn.receive_json()["payload"]["request"]
        with client.websocket_connect("/ws/ui") as ui:
            _sessions(conn, NAME)
            done = {"request": rid, "session": NAME}
            conn.send_json({"type": "term_created", "payload": done})
            request = _request()
            _ask(ui, request)
            conn.receive_json()
            assert [c.ui_request for c in hub.term.creations.values()] == [request]


# ---- connector ----
FAKE = """#!/bin/sh
cd "$FAKE_ZELLIJ" || exit 9
case "$1" in
list-sessions)
  [ -f broken ] && { echo "bad socket" >&2; exit 1; }
  [ -s list ] || { echo "No active zellij sessions found." >&2; exit 1; }
  cat list ;;
attach)
  echo "$*" >> calls
  env > env
  [ -f refuse ] && exit 1
  [ -f hang ] && exec sleep 30
  [ -f silent ] && exit 0
  echo "$3 [Created 0s ago]" >> list ;;
esac
"""


@pytest.fixture
def fake(tmp_path, monkeypatch):
    """A stand-in zellij that keeps its session list in a file."""
    binary = tmp_path / "zellij"
    binary.write_text(FAKE)
    binary.chmod(0o755)
    state = tmp_path / "state"
    state.mkdir()
    (state / "list").write_text("")
    monkeypatch.setenv("FAKE_ZELLIJ", str(state))
    return state


def _backend(state):
    return t.Zellij(str(state.parent / "zellij"))


def _code(state):
    with pytest.raises(t.CreateError) as error:
        asyncio.run(_backend(state).create())
    assert error.value.code in P.CREATE_ERRORS
    return error.value.code


def _calls(state):
    path = state / "calls"
    return path.read_text().splitlines() if path.exists() else []


def test_connector_starts_a_fixed_command_without_credentials(fake, monkeypatch):
    monkeypatch.setenv("TETHER_TOKEN", "example-token")
    monkeypatch.setenv("https_proxy", "http://user:example-pass@proxy.test:80")
    monkeypatch.setenv("ALL_PROXY", "user:example-pass@proxy.test:80")
    monkeypatch.setenv("HTTP_PROXY", "http://user:example-pa/ss@proxy.test:80")
    monkeypatch.setenv("http_proxy", "http://proxy.test:80")
    monkeypatch.setenv("ZELLIJ_SESSION_NAME", "outer")
    name = asyncio.run(_backend(fake).create())
    assert t.CREATED_RE.fullmatch(name)
    assert _calls(fake) == [f"attach --create-background {name}"]
    env = (fake / "env").read_text()
    assert "example-" not in env and "TETHER_" not in env and "outer" not in env
    assert "http_proxy=http://proxy.test:80" in env


@pytest.mark.parametrize("state", ["", " (EXITED - attach to resurrect)"])
def test_a_listed_name_is_never_attached(fake, monkeypatch, state):
    (fake / "list").write_text(f"{NAME} [Created 1h ago]{state}\n")
    monkeypatch.setattr(t, "new_session_name", lambda: NAME)
    assert _code(fake) == "failed"
    assert not _calls(fake)


def test_creation_failures_are_reported_and_never_retried(fake):
    (fake / "broken").touch()
    assert _code(fake) == "failed"  # an unknown list is not an empty one
    assert not _calls(fake)
    (fake / "broken").unlink()
    (fake / "refuse").touch()
    assert _code(fake) == "failed"
    assert len(_calls(fake)) == 1
    (fake / "refuse").unlink()
    (fake / "silent").touch()
    assert _code(fake) == "unconfirmed"
    assert len(_calls(fake)) == 2


def test_live_created_sessions_are_limited(fake):
    rows = [f"term-{n:08x} [Created 1h ago]" for n in range(t.MAX_CREATED)]
    (fake / "list").write_text("\n".join(rows) + "\n")
    assert _code(fake) == "limit"
    rows[0] += " (EXITED - attach to resurrect)"
    (fake / "list").write_text("\n".join(rows) + "\n")
    asyncio.run(_backend(fake).create())


def test_missing_zellij_is_not_offered():
    async def check():
        backend = t.Zellij()
        backend.binary = None
        with pytest.raises(t.CreateError):
            await backend.create()

    asyncio.run(check())


class Recorder:
    def __init__(self):
        self.frames = []

    async def send(self, message):
        self.frames.append(json.loads(message))

    def answers(self):
        kinds = ("term_created", "term_create_failed")
        return [f for f in self.frames if f["type"] in kinds]


def _connector(state, allow=True):
    connector = t.Connector("ws://unused", "desk", _backend(state), None, allow)
    connector.ws = Recorder()
    return connector


def _frame(request):
    return {"type": "term_create", "payload": {"request": request, "session": "x"}}


def test_connector_enforces_its_own_opt_in(fake):
    async def check():
        connector = _connector(fake, allow=False)
        await connector.handle(_frame("a" * 32))
        assert connector.ws.answers()[0]["payload"]["code"] == "refused"
        assert connector.creating is None

    asyncio.run(check())
    assert not _calls(fake)


def test_connector_creates_once_and_lists_before_confirming(fake):
    async def check():
        connector = _connector(fake)
        for request in ("a" * 32, "a" * 32, "b" * 32, None, "--help"):
            await connector.handle(_frame(request))
        await connector.creating
        await connector.handle(_frame("a" * 32))  # a replay after it finished
        busy, done = connector.ws.answers()
        assert busy["payload"] == {"request": "b" * 32, "code": "busy"}
        name = done["payload"]["session"]
        assert done["payload"]["request"] == "a" * 32
        assert name in connector.known
        kinds = [f["type"] for f in connector.ws.frames]
        assert kinds.index("term_sessions") < kinds.index("term_created")
        assert not connector.streams

    asyncio.run(check())
    assert len(_calls(fake)) == 1


def test_a_slow_older_poll_neither_delays_nor_hides_the_new_session(fake):
    async def check():
        connector = _connector(fake)
        started, release = asyncio.Event(), asyncio.Event()

        async def slow():
            started.set()
            await release.wait()
            return [{"name": "work", "created": "", "exited": False, "tabs": []}], None

        connector.backend.sessions = slow
        poll = asyncio.create_task(connector.publish_sessions())
        await started.wait()
        await connector.handle(_frame("a" * 32))
        await asyncio.wait_for(connector.creating, 5)
        name = connector.ws.answers()[0]["payload"]["session"]
        release.set()
        await poll
        assert {"work", name} == connector.known
        last = connector.ws.frames[-1]["payload"]["sessions"]
        assert [s["name"] for s in last] == ["work", name]

    asyncio.run(check())


def test_start_work_keeps_its_proxy(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://user:example-pass@proxy.test:80")
    assert "HTTPS_PROXY" in t.clean_env()
    assert "HTTPS_PROXY" not in t.session_env()


def test_disconnect_stops_waiting_and_leaves_no_child(fake):
    (fake / "hang").touch()

    async def check():
        connector = _connector(fake)

        class Peer(Recorder):
            async def recv(self):
                return json.dumps({"type": "term_registered", "payload": {}})

            def __aiter__(self):
                return self._messages()

            async def _messages(self):
                yield json.dumps(_frame("a" * 32))
                while not _calls(fake):
                    await asyncio.sleep(0.01)

        peer = Peer()
        await asyncio.wait_for(connector.serve(peer), 5)
        assert peer.frames[0]["payload"]["create"] is True
        assert connector.creating is None
        assert not peer.answers()

    asyncio.run(check())
    assert len(_calls(fake)) == 1
