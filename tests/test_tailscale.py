"""Drive the actual app with a synthetic Serve hop and disposable storage."""

import importlib.util
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
import uvicorn
import yaml
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from test_room_members import TOKEN, call, change, frame, invite, register, snapshot

from server import config, main

HOST = "relay.tail.example:8443"
LOCAL = "127.0.0.1:4567"
PEER = ("127.0.0.1", 54321)
KEY = "0123456789abcdef" * 4
PREFIX = "/" + KEY
LOGIN = "reader@example.test"
OTHER = "tester+two@example.test"
SETTINGS = dict(host=HOST, allowed_logins=[LOGIN, OTHER], proxy_key=KEY)
SERVE = {
    "host": HOST,
    "x-forwarded-proto": "https",
    "x-forwarded-host": HOST,
    "x-forwarded-for": "192.0.2.10",
    "tailscale-user-login": LOGIN,
}
BROWSER = {**SERVE, "origin": f"https://{HOST}", "sec-fetch-site": "same-origin"}
DIRECT = {"host": LOCAL}


@pytest.fixture(autouse=True)
def listener(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TETHER_HOST", raising=False)
    monkeypatch.delenv("TETHER_PORT", raising=False)


def write(root: Path, settings: object, **server: object) -> None:
    (root / "config.yaml").write_text(
        yaml.safe_dump({"server": {"tailscale": settings, **server}})
    )


@pytest.mark.parametrize(
    "settings",
    [
        None,
        False,
        "",
        {},
        [],
        "enabled",
        {"host": HOST},
        dict(SETTINGS, unexpected=True),
        *[
            dict(SETTINGS, shared_owner_join=value)
            for value in (None, "true", 1, 0, [], {})
        ],
        *[
            dict(SETTINGS, shared_owner_join=True, allowed_logins=logins)
            for logins in ([LOGIN], [LOGIN, OTHER, "third@example.test"])
        ],
        *[
            dict(SETTINGS, browser_host=h)
            for h in (
                None,
                False,
                [],
                "",
                "localhost",
                "127.0.0.1",
                "relay.tail.example",
                "custom.example:443",
                "https://custom.example",
                "custom.example/",
                "custom.example.",
                "CUSTOM.example",
                "*.example",
                "user@custom.example",
                "custom..example",
                "custom.example\n",
            )
        ],
        *[
            dict(SETTINGS, host=h)
            for h in (
                "",
                None,
                42,
                "https://" + HOST,
                HOST + "/",
                "a@" + HOST,
                "a,b:8443",
                "*.example:8443",
                "127.0.0.1:4444",
                "localhost:4444",
                "box..example:3",
                "relay.example",
                "relay.example:0",
                "relay.example:08443",
                "relay.example:65536",
                "relay.example:443:443",
                " " + HOST,
            )
        ],
        *[
            dict(SETTINGS, allowed_logins=logins)
            for logins in (
                [],
                "",
                LOGIN,
                None,
                {},
                [""],
                [1],
                [LOGIN, LOGIN],
                [LOGIN, LOGIN.upper()],
                ["*@example.test"],
                ["name"],
                ["name@host"],
                [" user@example.test"],
                ["a..b@example.test"],
                ["a@@example.test"],
                ["a@*.test"],
                [LOGIN + "," + OTHER],
                [LOGIN + "\n"],
                [f"Name <{LOGIN}>"],
            )
        ],
        *[
            dict(SETTINGS, proxy_key=key)
            for key in (
                None,
                123,
                "",
                KEY[1:],
                KEY + "0",
                KEY.upper(),
                "x" * 64,
                KEY + "/",
            )
        ],
    ],
)
def test_bad_settings_stop_startup(tmp_path: Path, settings: object) -> None:
    write(tmp_path, settings)
    with pytest.raises(ValueError, match="server.tailscale") as exc:
        config.load(tmp_path)
    assert KEY not in str(exc.value)


@pytest.mark.parametrize(
    "text",
    [
        "server:\n  tailscale: {}\nserver: {}",
        "server:\n  tailscale: null\n  tailscale: {}",
        "server:\n  tailscale:\n    host: first\n    host: second",
        "server:\n  tailscale:\n    proxy_key: " + KEY + "\n    proxy_key: other",
        "server:\n  tailscale:\n    proxy_key: [" + KEY,
        "server:\n  tailscale:\n    proxy_key: !!int " + KEY,
        "server:\n  tailscale:\n    proxy_key: !!bool " + KEY,
        "server: [tailscale]",
        "tailscale: {}",
        "server.tailscale: {}",
    ],
)
def test_bad_yaml_never_prints_values(tmp_path: Path, text: str) -> None:
    (tmp_path / "config.yaml").write_text(text)
    with pytest.raises(ValueError) as exc:
        config.load(tmp_path)
    assert KEY not in str(exc.value)


def test_effective_listener_and_opt_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TETHER_HOST", "0.0.0.0")
    assert "tailscale" not in config.load(tmp_path)["server"]
    write(tmp_path, SETTINGS)
    with pytest.raises(ValueError, match="loopback"):
        config.load(tmp_path)
    monkeypatch.delenv("TETHER_HOST")
    for bind in ("::", "localhost", "192.0.2.1", "", None):
        write(tmp_path, SETTINGS, bind=bind)
        with pytest.raises(ValueError, match="loopback"):
            config.load(tmp_path)
    monkeypatch.setenv("TETHER_HOST", "::1")
    monkeypatch.setenv("TETHER_PORT", "65536")
    with pytest.raises(ValueError, match="port"):
        config.load(tmp_path)
    monkeypatch.setenv("TETHER_PORT", "4567")
    assert config.load(tmp_path)["server"]["port"] == 4567
    monkeypatch.delenv("TETHER_AUTH_TOKEN")
    write(tmp_path, SETTINGS, auth_token=None)
    with pytest.raises(ValueError, match="auth_token"):
        config.load(tmp_path)


@pytest.fixture
def site(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> ModuleType:
    token, legacy = getattr(request, "param", ("", False))
    return load_site(tmp_path, monkeypatch, SETTINGS, token, legacy)


def load_site(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    settings: dict,
    token: str = "",
    legacy: bool = False,
) -> ModuleType:
    """Load a separate server.main so the real middleware order and startup apply."""
    monkeypatch.setenv("TETHER_AUTH_TOKEN", token)
    write(tmp_path, settings, port=4567, legacy_routines=legacy)
    cfg = config.load(tmp_path)
    monkeypatch.setattr(config, "load", lambda root: cfg)
    spec = importlib.util.spec_from_file_location("test_site", main.__file__)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_uvicorn_preserves_the_peer_only_in_serve_mode(
    site: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = Mock()
    monkeypatch.setattr(uvicorn, "run", run)
    site.run()
    args = run.call_args.kwargs
    assert args["proxy_headers"] is args["access_log"] is False
    assert args["http"] == "h11"
    assert args["host"] == PEER[0] and args["port"] == 4567
    main.run()
    assert run.call_args.kwargs["proxy_headers"] is True
    assert run.call_args.kwargs["access_log"] is True


def refuse(client: TestClient, path: str, headers: dict | httpx.Headers) -> None:
    connection = client.websocket_connect(path, headers=httpx.Headers(headers))
    with pytest.raises(WebSocketDisconnect) as exc, connection:
        pytest.fail("WebSocket accepted before authorization")
    assert exc.value.code == 1008
    # Uvicorn logs this same scope when a handshake fails.
    assert KEY not in connection.scope["path"]
    assert KEY.encode() not in connection.scope["raw_path"]
    assert KEY.encode() not in connection.scope["query_string"]


def test_both_logins_open_the_current_app_without_a_token(site: ModuleType) -> None:
    with TestClient(site.app, client=PEER) as client:
        minimal = {
            "Host": HOST,
            "X-Forwarded-Proto": "https",
            "Tailscale-User-Login": LOGIN,
        }
        assert client.get(PREFIX + "/", headers=minimal).status_code == 200
        for login in (LOGIN, OTHER):
            headers = {**BROWSER, "tailscale-user-login": login}
            for path in ("/", "/app.js?v=42", "/status.html", "/docs", "/openapi.json"):
                response = client.get(PREFIX + path, headers=headers)
                assert response.status_code == 200 and KEY not in response.text
                assert KEY not in str(response.headers)
            with client.websocket_connect(PREFIX + "/ws/ui", headers=headers) as ws:
                assert ws.receive_json()["type"] == "welcome"
                assert ws.scope["path"] == "/ws/ui"
                assert ws.scope["raw_path"] == b"/ws/ui"
                assert ws.scope["scheme"] == "wss" and ws.scope["client"] == PEER
        refuse(client, PREFIX + "/ws/routine", SERVE)
        refuse(client, PREFIX + "/ws/ui?private=" + KEY, SERVE)
        refuse(client, "/ws/routine", DIRECT)


@pytest.mark.parametrize("site", [(TOKEN, True)], indirect=True)
def test_disallowed_login_blocks_every_surface_before_dispatch(
    site: ModuleType,
) -> None:
    headers = {
        **BROWSER,
        "tailscale-user-login": "denied@example.test",
        "x-tether-token": TOKEN,
    }
    with TestClient(site.app, client=PEER) as client:
        for path in (
            "/",
            "/app.js",
            "/vendor/xterm/xterm.js",
            "/status.html",
            "/docs",
            "/redoc",
            "/openapi.json",
            "/api/status",
            "/health",
            "/api/widgets",
            "/api/sessions",
            "/attachment/1",
            "/api/rooms/id/files/id",
            "/unknown",
        ):
            result = client.get(PREFIX + path, headers=headers)
            assert result.status_code == 403 and result.text == "Forbidden"
            assert "location" not in result.headers
        for path in ("/upload", "/api/rooms/id/files", "/api/sessions"):
            result = client.post(PREFIX + path, headers=headers)
            assert result.status_code == 403 and result.text == "Forbidden"
        for path in (
            "/ws/ui",
            "/ws/terminal",
            "/ws/room-member",
            "/ws/routine",
            "/unknown",
        ):
            refuse(client, PREFIX + path, headers)
        assert not site.hub.ui and not site.hub.term.machines and not site.hub.routines
        assert not site.hub.rooms.member_sockets


def test_single_exact_serve_headers_required(site: ModuleType) -> None:
    with TestClient(site.app, client=PEER) as client:
        for name, bad in {
            "host": (
                LOCAL,
                "testserver",
                "unrelated.example:8443",
                HOST + ".evil",
                HOST.upper(),
                "relay.tail.example",
                "relay.tail.example:8444",
            ),
            "x-forwarded-proto": ("http", "wss", "HTTPS", "https "),
            "tailscale-user-login": (
                LOGIN.upper(),
                " " + LOGIN,
                LOGIN + ".other",
                "reader",
                "reader+alias@example.test",
                "tester@example.test",
                "*@example.test",
            ),
        }.items():
            other = {k: v for k, v in SERVE.items() if k != name}
            for values in (
                [],
                [""],
                [SERVE[name], SERVE[name]],
                [SERVE[name] + "," + SERVE[name]],
                *[[v] for v in bad],
            ):
                headers = httpx.Headers([*other.items(), *[(name, v) for v in values]])
                assert client.get(PREFIX + "/", headers=headers).status_code == 403
                refuse(client, PREFIX + "/ws/ui", headers)
        for change in (
            {"x-forwarded-host": "testserver"},
            {"forwarded": "host=" + HOST},
            {"tailscale-funnel-request": "?1"},
        ):
            assert (
                client.get(PREFIX + "/", headers={**SERVE, **change}).status_code == 403
            )
    # The forwarded client address cannot replace the actual connection peer.
    with TestClient(site.app, client=("192.0.2.99", 54321)) as outside:
        headers = {**SERVE, "x-forwarded-for": "127.0.0.1"}
        assert outside.get(PREFIX + "/", headers=headers).status_code == 403
        refuse(outside, PREFIX + "/ws/ui", headers)
        assert outside.get("/health", headers=DIRECT).status_code == 403
        refuse(outside, "/ws/terminal", DIRECT)


def test_literal_prefix_only_and_no_private_redirect(
    site: ModuleType, tmp_path: Path
) -> None:
    # Force a real StaticFiles directory redirect without editing web/.
    folder = tmp_path / "public"
    folder.mkdir()
    (folder / "index.html").write_text("placeholder")
    site.app.routes[-1].app = site.StaticFiles(directory=tmp_path, html=True)
    with TestClient(site.app, client=PEER, follow_redirects=False) as client:
        for prefix in (
            "",
            "/wrong",
            "/outer" + PREFIX,
            PREFIX + "0",
            PREFIX[:-1],
            "/%30" + KEY[1:],
            PREFIX + "/",
            PREFIX + PREFIX,
            PREFIX + "/%2e%2e",
            PREFIX + "/https://elsewhere.example",
            PREFIX + "/%2fother",
            PREFIX + "/%5cother",
            PREFIX + "/%252Fother",
            PREFIX + "/%00",
        ):
            response = client.get(prefix + "/health", headers=SERVE)
            assert response.status_code == 403 and KEY not in response.text
            refuse(client, prefix + "/ws/ui", SERVE)
        for path in (PREFIX, PREFIX + "%2Fhealth", PREFIX + "/public?x=" + KEY):
            assert client.get(path, headers=SERVE).status_code == 403
        assert client.get(PREFIX + "/health", headers=SERVE).status_code == 200
        redirect = client.get(PREFIX + "/public?v=1", headers=SERVE)
        assert redirect.status_code == 307
        assert redirect.headers["location"] == f"https://{HOST}/public/?v=1"
        assert KEY not in redirect.text


@pytest.mark.parametrize("site", [("", True)], indirect=True)
def test_writes_and_websockets_check_the_public_origin(site: ModuleType) -> None:
    with TestClient(site.app, client=PEER) as client:
        url = PREFIX + "/api/sessions"
        for extra in (
            [("origin", "null")],
            [("origin", "")],
            [("origin", "http://" + HOST)],
            [("origin", "https://" + HOST + "/")],
            [("origin", "https://relay.tail.example")],
            [("origin", "https://other.example:8443")],
            [("origin", "https://" + HOST)] * 2,
            [("origin", "https://" + HOST), ("sec-fetch-site", "same-site")],
            [("sec-fetch-site", "cross-site")],
            [("sec-fetch-mode", "cors")],
            [("user-agent", "Mozilla/5.0")],
        ):
            headers = httpx.Headers([*SERVE.items(), *extra])
            assert client.post(url, json={}, headers=headers).status_code == 403
            refuse(client, PREFIX + "/ws/ui", headers)
        assert client.get(url, headers=SERVE).json() == []
        for headers in (BROWSER, SERVE):
            assert client.post(url, json={}, headers=headers).status_code == 200
            with client.websocket_connect(
                PREFIX + "/ws/ui", headers=dict(headers)
            ) as ws:
                assert ws.receive_json()["type"] == "welcome"


def test_no_direct_browser_or_owner_access(site: ModuleType) -> None:
    with TestClient(site.app, client=PEER) as client:
        assert client.get("/health", headers=DIRECT).json() == {"status": "ok"}
        for path in (
            "/",
            "/docs",
            "/app.js",
            "/api/status",
            "/api/rooms/id/files",
            "/health?query=1",
            "/%68ealth",
            PREFIX + "/health",
        ):
            assert client.get(path, headers=DIRECT).status_code == 403
        for method in ("HEAD", "OPTIONS", "POST"):
            assert client.request(method, "/health", headers=DIRECT).status_code == 403
        for path in (
            "/ws/ui",
            "/ws/room-member",
            "/ws/routine",
            PREFIX + "/ws/terminal",
        ):
            refuse(client, path, DIRECT)
        for name, value in (
            ("host", "127.0.0.1"),
            ("host", "127.0.0.1:4444"),
            ("host", "localhost:4567"),
            ("host", HOST),
            ("host", LOCAL + ", " + LOCAL),
            ("origin", ""),
            ("origin", f"http://{LOCAL}"),
            ("referer", f"http://{LOCAL}/"),
            ("cookie", "a=b"),
            ("sec-fetch-mode", "navigate"),
            ("sec-ch-ua", "test"),
            ("user-agent", "Mozilla/5.0"),
            ("accept", "text/html"),
            ("x-forwarded-for", "127.0.0.1"),
            ("forwarded", "for=127.0.0.1"),
            ("x-forwarded-proto", "https"),
            ("x-forwarded-host", LOCAL),
            ("x-real-ip", "127.0.0.1"),
            ("tailscale-user-login", LOGIN),
            ("tailscale-user-name", "Tester"),
            ("via", "proxy"),
        ):
            headers = {**DIRECT, name: value}
            assert client.get("/health", headers=headers).status_code == 403
            refuse(client, "/ws/terminal", headers)


@pytest.mark.parametrize("site", [(TOKEN, True)], indirect=True)
def test_service_registrations_still_require_the_token(site: ModuleType) -> None:
    with TestClient(site.app, client=PEER) as client:
        for prefix, headers in (("", DIRECT), (PREFIX, SERVE)):
            for path, kind in (
                ("/ws/terminal", "term_register"),
                ("/ws/routine", "register"),
            ):
                with client.websocket_connect(
                    prefix + path, headers=dict(headers)
                ) as ws:
                    ws.send_json(
                        {"type": kind, "payload": {"machine": "lab", "token": "bad"}}
                    )
                    assert ws.receive_json()["payload"]["code"] == "unauthorized"
            with client.websocket_connect(
                prefix + "/ws/terminal", headers=dict(headers)
            ) as term:
                register(term)
                assert "box" in site.hub.term.machines
            with client.websocket_connect(
                prefix + "/ws/routine", headers=dict(headers)
            ) as routine:
                routine.send_json(
                    {
                        "type": "register",
                        "payload": {"token": TOKEN, "routine_id": "demo"},
                    }
                )
                assert routine.receive_json()["type"] == "registered"
                assert "demo" in site.hub.routines


@pytest.mark.parametrize("site", [(TOKEN, True)], indirect=True)
def test_owner_member_and_files_keep_their_own_auth(site: ModuleType) -> None:
    signed = {**BROWSER, "x-tether-token": TOKEN}
    with TestClient(site.app, client=PEER) as client:
        assert client.get(PREFIX + "/api/widgets", headers=SERVE).status_code == 403
        assert client.get(PREFIX + "/api/widgets", headers=signed).status_code == 200
        with client.websocket_connect(PREFIX + "/ws/ui", headers=dict(BROWSER)) as ui:
            ui.send_json({"type": "hello", "payload": {"token": "wrong"}})
            assert ui.receive_json()["payload"]["code"] == "unauthorized"
        with client.websocket_connect(PREFIX + "/ws/ui", headers=dict(BROWSER)) as ui:
            ui.send_json({"type": "hello", "payload": {"token": TOKEN}})
            assert ui.receive_json()["type"] == "welcome"
            room = change(ui, "room_create", title="Private")["room_id"]
            creds = invite(ui, room)
            path = PREFIX + "/ws/room-member"
            refuse(
                client, path, {**SERVE, "tailscale-user-login": "guest@example.test"}
            )
            with client.websocket_connect(path, headers=dict(SERVE)) as guest:
                wrong = dict(creds, secret="0" * 64)
                call(guest, frame("room_join", **wrong), error="unauthorized")
            with client.websocket_connect(path, headers=dict(SERVE)) as guest:
                ack = call(guest, frame("room_join", **creds))
                assert ack["member"]["id"] == creds["member_id"]
            url = PREFIX + f"/api/rooms/{room}/files"
            data = {"request_id": str(uuid4())}
            files = {"files": ("note.txt", b"private", "text/plain")}
            response = client.post(url, headers=BROWSER, data=data, files=files)
            assert response.status_code == 403
            response = client.post(url, headers=signed, data=data, files=files)
            assert response.status_code == 200
            file = snapshot(ui, room)["messages"][-1]["attachments"][0]
            download = url + "/" + file["id"]
            assert client.get(download, headers=BROWSER).status_code == 403
            assert client.get(download, headers=signed).content == b"private"
