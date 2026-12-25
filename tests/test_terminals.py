"""Terminal relay: tether carries terminal frames between the browser and a
connector, and never attaches to anything itself."""

from fastapi.testclient import TestClient

from server.main import app, hub


def _register(conn, machine="desk", token=""):
    conn.send_json(
        {"type": "term_register", "payload": {"machine": machine, "token": token}}
    )
    assert conn.receive_json()["type"] == "term_registered"


def _sessions(conn, *names):
    conn.send_json(
        {
            "type": "term_sessions",
            "payload": {
                "sessions": [
                    {"name": n, "tabs": ["main"], "exited": False} for n in names
                ]
            },
        }
    )


def _next(ws, type_):
    """Read frames until one of the given type (skips unrelated broadcasts)."""
    for _ in range(10):
        f = ws.receive_json()
        if f["type"] == type_:
            return f
    raise AssertionError(f"no {type_} frame")


def _open(ui, conn, machine="desk", session="work"):
    ui.send_json(
        {
            "type": "term_open",
            "payload": {"machine": machine, "session": session, "rows": 24, "cols": 80},
        }
    )
    opened = _next(ui, "term_opened")
    attach = conn.receive_json()
    assert attach["type"] == "term_attach"
    assert attach["payload"]["session"] == session
    assert attach["payload"]["stream"] == opened["payload"]["stream"]
    assert (attach["payload"]["rows"], attach["payload"]["cols"]) == (24, 80)
    return opened["payload"]["stream"]


def test_browser_only_sees_supported_room_providers():
    with TestClient(app) as client:
        with client.websocket_connect("/ws/ui") as ui:
            ui.receive_json()
            with client.websocket_connect("/ws/terminal") as conn:
                conn.send_json(
                    {
                        "type": "term_register",
                        "payload": {
                            "machine": "desk",
                            "providers": ["opencode", "claude", "codex"],
                        },
                    }
                )
                assert conn.receive_json()["type"] == "term_registered"
                machines = _next(ui, "term_machines")["payload"]["machines"]
                assert machines[0]["providers"] == ["codex", "claude"]


def test_sessions_reach_the_browser_grouped_by_machine():
    with TestClient(app) as client:
        with client.websocket_connect("/ws/ui") as ui:
            welcome = ui.receive_json()
            assert welcome["payload"]["terminals"] == {"machines": []}
            with client.websocket_connect("/ws/terminal") as conn:
                _register(conn, "desk")
                _sessions(conn, "work", "notes")
                f = _next(ui, "term_machines")
                while not f["payload"]["machines"][0]["sessions"]:
                    f = _next(ui, "term_machines")
                m = f["payload"]["machines"][0]
                assert m["name"] == "desk"
                assert [s["name"] for s in m["sessions"]] == ["work", "notes"]
            # connector leaves: the machine disappears
            f = _next(ui, "term_machines")
            assert f["payload"]["machines"] == []


def test_output_relays_and_input_needs_type_on():
    with TestClient(app) as client:
        with client.websocket_connect("/ws/ui") as ui:
            ui.receive_json()
            with client.websocket_connect("/ws/terminal") as conn:
                _register(conn)
                _sessions(conn, "work")
                stream = _open(ui, conn)

                conn.send_json(
                    {
                        "type": "term_output",
                        "payload": {"stream": stream, "data": "aGk="},
                    }
                )
                out = _next(ui, "term_output")
                assert out["payload"] == {"stream": stream, "data": "aGk="}

                ui.send_json(
                    {
                        "type": "term_typing",
                        "payload": {"stream": stream, "on": "false"},
                    }
                )
                assert conn.receive_json()["payload"]["on"] is False
                # View only: input is dropped before Type is on. The resize sent
                # after it is the next thing the connector sees.
                ui.send_json(
                    {
                        "type": "term_input",
                        "payload": {"stream": stream, "data": "ls\r"},
                    }
                )
                ui.send_json(
                    {
                        "type": "term_resize",
                        "payload": {"stream": stream, "rows": 30, "cols": 90},
                    }
                )
                f = conn.receive_json()
                assert f["type"] == "term_resize"
                assert (f["payload"]["rows"], f["payload"]["cols"]) == (30, 90)

                ui.send_json(
                    {"type": "term_typing", "payload": {"stream": stream, "on": True}}
                )
                f = conn.receive_json()
                assert f["type"] == "term_typing" and f["payload"]["on"] is True
                ui.send_json(
                    {
                        "type": "term_input",
                        "payload": {"stream": stream, "data": "ls\r"},
                    }
                )
                f = conn.receive_json()
                assert f["type"] == "term_input"
                assert f["payload"]["data"] == "ls\r"

                ui.send_json({"type": "term_close", "payload": {"stream": stream}})
                assert conn.receive_json()["type"] == "term_detach"
                assert _next(ui, "term_closed")["payload"]["stream"] == stream


def test_progress_never_accepts_typing_even_if_a_browser_requests_it() -> None:
    session = "room-0123456789abcdef"
    with (
        TestClient(app) as client,
        client.websocket_connect("/ws/ui") as ui,
        client.websocket_connect("/ws/terminal") as conn,
    ):
        _register(conn)
        _sessions(conn, session)
        while not _next(ui, "term_machines")["payload"]["machines"][0]["sessions"]:
            pass
        stream = _open(ui, conn, session=session)
        ui.send_json({"type": "term_typing", "payload": {"stream": stream, "on": True}})
        ui.send_json({"type": "term_input", "payload": {"stream": stream, "data": "x"}})
        ui.send_json({"type": "term_close", "payload": {"stream": stream}})
        detach = conn.receive_json()
        assert detach["type"] == "term_detach"
        assert detach["payload"] == {"stream": stream}


def test_viewer_id_only_reaches_the_selected_standalone_attachment() -> None:
    with (
        TestClient(app) as client,
        client.websocket_connect("/ws/ui") as ui,
        client.websocket_connect("/ws/terminal") as conn,
    ):
        conn.send_json(
            dict(
                type="term_register",
                payload=dict(
                    machine="desk", backend="zellij", room_tabs=True, photos=True
                ),
            )
        )
        assert conn.receive_json()["type"] == "term_registered"
        tab = dict(name="Other", id="d" * 32)
        progress = "room-0123456789abcdef"
        conn.send_json(
            dict(
                type="term_sessions",
                payload=dict(
                    sessions=[
                        dict(
                            name="work", exited=False, tabs=["Other"], room_tabs=[tab]
                        ),
                        dict(name=progress, exited=False),
                        dict(name="old", exited=True),
                    ]
                ),
            )
        )
        while not (m := _next(ui, "term_machines")["payload"]["machines"][0])[
            "sessions"
        ]:
            pass
        normal = dict(machine="desk", session="work", viewer="a" * 32)
        for fields in (
            {},
            {"session": progress},
            {"session": "old"},
            {"photo_epoch": m["photo_epoch"]},
            {"viewer": "bad"},
            {"viewer": {"id": "a" * 32}},
        ):
            ui.send_json(dict(type="term_open", payload=normal | fields))
            opened = _next(ui, "term_opened")["payload"]
            assert "viewer" not in opened
            attach = conn.receive_json()["payload"]
            assert attach.get("viewer") == (None if fields else normal["viewer"])
            ui.send_json(dict(type="term_close", payload={"stream": opened["stream"]}))
            assert conn.receive_json()["type"] == "term_detach"
        ui.send_json(dict(type="term_open_tab", payload=dict(normal, tab=tab)))
        focused = conn.receive_json()
        assert focused["type"] == "term_attach_tab"
        assert focused["payload"]["tab"] == tab and "viewer" not in focused["payload"]


def test_unknown_session_is_refused_and_nothing_attaches():
    with TestClient(app) as client:
        with client.websocket_connect("/ws/ui") as ui:
            ui.receive_json()
            with client.websocket_connect("/ws/terminal") as conn:
                _register(conn)
                _sessions(conn, "work")
                ui.send_json(
                    {
                        "type": "term_open",
                        "payload": {"machine": "desk", "session": "not-listed"},
                    }
                )
                assert _next(ui, "term_error")
                assert not hub.term.streams


def test_connector_leaving_closes_its_streams():
    with TestClient(app) as client:
        with client.websocket_connect("/ws/ui") as ui:
            ui.receive_json()
            with client.websocket_connect("/ws/terminal") as conn:
                _register(conn)
                _sessions(conn, "work")
                stream = _open(ui, conn)
            closed = _next(ui, "term_closed")
            assert closed["payload"]["stream"] == stream
            assert not hub.term.streams


def test_another_machine_cannot_write_to_a_stream():
    with TestClient(app) as client:
        with client.websocket_connect("/ws/ui") as ui:
            ui.receive_json()
            with client.websocket_connect("/ws/terminal") as conn:
                _register(conn, "desk")
                _sessions(conn, "work")
                stream = _open(ui, conn)
                with client.websocket_connect("/ws/terminal") as other:
                    _register(other, "laptop")
                    other.send_json(
                        {
                            "type": "term_output",
                            "payload": {"stream": stream, "data": "ZXZpbA=="},
                        }
                    )
                    # the real machine's output is the only one that arrives
                    conn.send_json(
                        {
                            "type": "term_output",
                            "payload": {"stream": stream, "data": "b2s="},
                        }
                    )
                    assert _next(ui, "term_output")["payload"]["data"] == "b2s="


def test_connector_needs_the_token_when_auth_is_on():
    with TestClient(app) as client:
        hub.auth_token = "s3cret"
        try:
            with client.websocket_connect("/ws/terminal") as conn:
                conn.send_json(
                    {
                        "type": "term_register",
                        "payload": {"machine": "desk", "token": "wrong"},
                    }
                )
                f = conn.receive_json()
                assert f["type"] == "error" and f["payload"]["code"] == "unauthorized"
            assert "desk" not in hub.term.machines
            with client.websocket_connect("/ws/terminal") as conn:
                _register(conn, "desk", token="s3cret")
                assert "desk" in hub.term.machines
        finally:
            hub.auth_token = "change-me"


def test_one_socket_cannot_register_two_machines():
    """A second register on the same connector socket is refused, so a machine
    cannot linger after its connector leaves."""
    with TestClient(app) as c, c.websocket_connect("/ws/terminal") as ws:
        ws.send_json({"type": "term_register", "payload": {"machine": "box-a"}})
        assert ws.receive_json()["type"] == "term_registered"
        ws.send_json({"type": "term_register", "payload": {"machine": "box-b"}})
        assert ws.receive_json()["payload"]["code"] == "already_registered"
        assert set(hub.term.machines) == {"box-a"}


def test_terminal_socket_must_register_first():
    import pytest
    from starlette.websockets import WebSocketDisconnect

    with TestClient(app) as c, c.websocket_connect("/ws/terminal") as ws:
        ws.send_json({"type": "term_sessions", "payload": {"sessions": []}})
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()


def test_duplicate_machine_cannot_take_over_a_session():
    with (
        TestClient(app) as client,
        client.websocket_connect("/ws/terminal") as first,
        client.websocket_connect("/ws/terminal") as duplicate,
        client.websocket_connect("/ws/ui") as ui,
    ):
        _register(first)
        _sessions(first, "build")
        duplicate.send_json({"type": "term_register", "payload": {"machine": "desk"}})
        assert duplicate.receive_json()["payload"]["code"] == "machine_name_taken"
        _open(ui, first, session="build")


def test_same_session_name_routes_to_selected_machine_and_reopens_view_only():
    with (
        TestClient(app) as client,
        client.websocket_connect("/ws/terminal") as desk,
        client.websocket_connect("/ws/terminal") as laptop,
    ):
        for connector, name in ((desk, "desk"), (laptop, "laptop")):
            _register(connector, name)
            _sessions(connector, "build")
        with client.websocket_connect("/ws/ui") as ui:
            stream = _open(ui, laptop, "laptop", "build")
            ui.send_json(
                {"type": "term_typing", "payload": {"stream": stream, "on": True}}
            )
            assert laptop.receive_json()["type"] == "term_typing"
        assert laptop.receive_json()["type"] == "term_detach"
        with client.websocket_connect("/ws/ui") as ui:
            for connector, name in ((desk, "desk"), (laptop, "laptop")):
                stream = _open(ui, connector, name, "build")
                ui.send_json(
                    {"type": "term_input", "payload": {"stream": stream, "data": "x"}}
                )
                ui.send_json({"type": "term_close", "payload": {"stream": stream}})
                assert connector.receive_json()["type"] == "term_detach"
