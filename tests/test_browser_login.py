"""Two synthetic HTTPS hosts and a real, isolated Tether app."""

import re
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import ModuleType
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from test_room_files import CLEAN_PNG, PNG
from test_room_members import TOKEN, change, snapshot, state
from test_tailscale import (
    BROWSER,
    DIRECT,
    HOST,
    KEY,
    LOGIN,
    OTHER,
    PEER,
    PREFIX,
    SERVE,
    SETTINGS,
    load_site,
    refuse,
)
from test_tailscale import listener as listener

from server import browser_login as login

CUSTOM = "tether.private.example"
ORIGIN = f"https://{CUSTOM}"
PROXY = {"host": CUSTOM, "x-forwarded-proto": "https"}
PAGE = {
    **PROXY,
    "sec-fetch-mode": "navigate",
    "sec-fetch-dest": "document",
    "sec-fetch-site": "none",
    "accept": "text/html",
}
SAME = {**PROXY, "origin": ORIGIN, "sec-fetch-site": "same-origin"}
POST = {**SAME, "content-type": "text/plain"}
CORS = {
    **SERVE,
    "origin": ORIGIN,
    "sec-fetch-site": "cross-site",
    "sec-fetch-mode": "cors",
}
TICKET = PREFIX + "/auth/ticket"
SESSION = "/auth/session"
CONFIG = dict(SETTINGS, browser_host=CUSTOM)


@pytest.fixture
def site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    return load_site(tmp_path, monkeypatch, CONFIG)


@pytest.fixture
def client(site: ModuleType) -> Iterator[TestClient]:
    # Supply cookies explicitly so the test also covers alternate response order.
    with TestClient(site.app, client=PEER, follow_redirects=False) as browser:
        yield browser


def ticket(client: TestClient, user: str = LOGIN) -> str:
    result = client.get(TICKET, headers={**CORS, "tailscale-user-login": user})
    assert result.status_code == 200
    assert result.headers["access-control-allow-origin"] == ORIGIN
    assert result.headers["vary"] == "Origin"
    assert not {"access-control-allow-credentials", "set-cookie", "location"} & set(
        result.headers
    )
    assert "no-store" in result.headers["cache-control"]
    assert KEY not in result.text and user not in result.text
    assert set(result.json()) == {"ticket"}
    value = result.json()["ticket"]
    assert re.fullmatch("[a-zA-Z0-9_-]{43}", value)
    return value


def exchange(client: TestClient, value: str, **extra: str) -> str:
    result = client.post(SESSION, headers={**POST, **extra}, content=value)
    assert result.status_code == 204 and result.content == b""
    assert "no-store" in result.headers["cache-control"]
    assert "access-control-allow-origin" not in result.headers
    cookie, *attributes = result.headers["set-cookie"].lower().split("; ")
    assert cookie.startswith("__host-tether=")
    assert set(attributes) == {
        "httponly",
        "max-age=300",
        "path=/",
        "samesite=strict",
        "secure",
    }
    assert "location" not in result.headers and value not in str(result.headers)
    return result.headers["set-cookie"].split(";")[0]


def denied(result: httpx.Response) -> None:
    assert result.status_code == 403 and "location" not in result.headers
    assert not {"access-control-allow-origin", "set-cookie"} & set(result.headers)
    assert "no-store" in result.headers["cache-control"]


def test_opt_in_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    site = load_site(tmp_path, monkeypatch, SETTINGS)
    with TestClient(site.app, client=PEER) as client:
        denied(client.get("/", headers=PAGE))
        denied(client.post(SESSION, headers=POST, content="invalid"))
        assert client.get(TICKET, headers=CORS).status_code == 404
        assert "tether-serve" not in client.get(PREFIX + "/", headers=SERVE).text


def test_only_public_document_is_the_no_store_login(client: TestClient) -> None:
    result = client.get("/#machines", headers=PAGE)
    assert result.status_code == 200
    assert "no-store" in result.headers["cache-control"]
    assert result.headers["x-frame-options"] == "DENY"
    assert result.headers["referrer-policy"] == "no-referrer"
    csp = result.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in csp and "default-src 'none'" in csp
    assert f"connect-src 'self' https://{HOST}" in csp
    assert "unsafe-inline" not in csp
    nonce = re.search("script-src 'nonce-([^']+)'", csp)
    assert nonce and nonce[1] in result.text
    assert nonce[1] not in client.get("/", headers=PAGE).text
    assert "Signing in with Tailscale" in result.text
    assert "auth/ticket" in result.text and "auth/session" in result.text
    for text in (
        KEY,
        LOGIN,
        OTHER,
        "app.js",
        "app-version",
        "WebSocket",
        "Storage",
        "src=",
    ):
        assert text not in result.text
    assert "set-cookie" not in result.headers and "location" not in result.headers
    assert client.get("/", headers={**PROXY, "accept": "text/html"}).status_code == 200
    denied(client.get("/", headers=PROXY))
    denied(client.get("/", headers={**PAGE, "sec-fetch-dest": "iframe"}))
    denied(client.get("/", headers={**PAGE, "sec-fetch-mode": "cors"}))
    denied(client.get("/?next=https://elsewhere.test", headers=PAGE))
    for path in (
        "/index.html",
        "/status.html",
        "/signin.js",
        "/app.js",
        "/icon.svg",
        "/vendor/xterm/xterm.js",
        "/api/status",
        "/api/widgets",
        "/docs",
        "/openapi.json",
        "/health",
        "/attachment/a",
        "/api/rooms/id/files/id",
        "/auth/ticket",
        SESSION,
        PREFIX + "/",
        "/missing",
    ):
        denied(client.get(path, headers={**PAGE, "x-tether-token": TOKEN}))
    for path in ("/upload", "/api/rooms/id/files", "/api/sessions"):
        denied(client.post(path, headers=SAME))
    for path in ("/ws/ui", "/ws/room-member", "/ws/terminal", "/ws/routine"):
        refuse(client, path, SAME)


def test_ticket_is_the_only_cors_response_after_full_serve_checks(
    client: TestClient,
) -> None:
    for path in (
        "/auth/ticket",
        "/wrong/auth/ticket",
        TICKET + "?ignored",
        PREFIX + "/auth/%74icket",
        PREFIX + "/%2fauth/ticket",
    ):
        denied(client.get(path, headers=CORS))
    for field, changes in {
        "origin": (
            None,
            "null",
            ORIGIN + "/",
            ORIGIN + ":443",
            ORIGIN + ".evil",
            "http://" + CUSTOM,
            "https://" + HOST,
        ),
        "host": (CUSTOM, HOST.upper(), HOST + ".other"),
        "x-forwarded-host": (CUSTOM,),
        "x-forwarded-proto": (None, "http"),
        "tailscale-user-login": (None, LOGIN.upper(), "denied@example.test"),
        "tailscale-funnel-request": ("?1",),
        "forwarded": ("host=" + HOST,),
        "sec-fetch-mode": ("navigate", "no-cors"),
        "cookie": ("example=one",),
        "authorization": ("Basic example",),
    }.items():
        base = {k: v for k, v in CORS.items() if k != field}
        for change_to in changes:
            headers = base if change_to is None else {**base, field: change_to}
            denied(client.get(TICKET, headers=headers))
        if field in CORS:
            twice = httpx.Headers([*CORS.items(), (field, CORS[field])])
            denied(client.get(TICKET, headers=twice))
    for method in ("HEAD", "OPTIONS", "POST"):
        denied(client.request(method, TICKET, headers=CORS))
    result = client.get(PREFIX + "/app.js", headers=CORS)
    assert (
        result.status_code == 200
        and "access-control-allow-origin" not in result.headers
    )
    assert ticket(client) != ticket(client, OTHER)
    assert client.get("/health", headers=DIRECT).status_code == 200


def test_proxy_is_never_an_identity(site: ModuleType, client: TestClient) -> None:
    cookie = exchange(client, ticket(client))
    for field, values in {
        "host": (CUSTOM + ":443", CUSTOM.upper(), CUSTOM + ".invalid", HOST),
        "x-forwarded-proto": (None, "HTTPS", "http", "https,http"),
        "tailscale-user-login": (LOGIN,),
        "tailscale-user-name": ("Tester",),
        "tailscale-funnel-request": ("?1",),
        "forwarded": ("for=127.0.0.1",),
        "x-forwarded-host": (HOST,),
        "x-forwarded-prefix": (PREFIX,),
        "cookie": (None, "invalid", cookie + "; " + cookie, cookie + "x"),
    }.items():
        base = {**SAME, "cookie": cookie}
        for value in values:
            headers = {k: v for k, v in base.items() if k != field}
            if value is not None:
                headers[field] = value
            denied(client.get("/app.js", headers=headers))
            refuse(client, "/ws/ui", headers)
        if field in base:
            twice = httpx.Headers([*base.items(), (field, base[field])])
            denied(client.get("/app.js", headers=twice))
            refuse(client, "/ws/ui", twice)
    headers = {**SAME, "cookie": cookie, "x-forwarded-for": "127.0.0.1"}
    denied(client.get(PREFIX + "/app.js", headers=headers))
    denied(client.get("/app.js?key=" + KEY, headers=headers))
    with TestClient(site.app, client=("192.0.2.20", 8888)) as outside:
        denied(outside.get("/", headers=PAGE))
        denied(outside.get(TICKET, headers={**CORS, "x-forwarded-for": "127.0.0.1"}))
        denied(outside.get("/app.js", headers=headers))
        refuse(outside, "/ws/ui", headers)


def test_exchange_is_body_only_bounded_and_one_use(client: TestClient) -> None:
    value = ticket(client)
    for body in ("", "missing", value * 2, '{"ticket":"' + value + '"}', LOGIN):
        denied(client.post(SESSION, headers=POST, content=body))
    for kind in ("application/json", "application/x-www-form-urlencoded"):
        denied(
            client.post(SESSION, headers={**POST, "content-type": kind}, content=value)
        )
    denied(client.post(SESSION + "?x=y", headers=POST, content=value))
    denied(client.post("/auth/%73ession", headers=POST, content=value))
    denied(client.get(SESSION, headers={**SAME, "cookie": login.COOKIE + "=" + value}))
    with ThreadPoolExecutor(max_workers=2) as workers:
        attempts = list(
            workers.map(
                lambda _: client.post(SESSION, headers=POST, content=value), range(2)
            )
        )
    assert sorted(r.status_code for r in attempts) == [204, 403]
    denied(client.post(SESSION, headers=POST, content=value))


def test_cookie_cannot_authorize_cross_site_access(client: TestClient) -> None:
    cookie = exchange(client, ticket(client))
    value = ticket(client)
    for name, bad in {
        "origin": (
            "",
            "null",
            ORIGIN + "/",
            ORIGIN + ":443",
            ORIGIN + ".test",
            "https://private.example",
            "http://" + CUSTOM,
        ),
        "sec-fetch-site": ("cross-site", "same-site", "none"),
    }.items():
        base = {**POST, "cookie": cookie}
        for header in (*bad, None):
            headers = (
                httpx.Headers([*base.items(), (name, base[name])])
                if header is None
                else {**base, name: header}
            )
            denied(client.get("/app.js", headers=headers))
            denied(client.post(SESSION, headers=headers, content=value))
            denied(client.post("/api/sessions", headers=headers, json={}))
            refuse(client, "/ws/ui", headers)
    no_origin = {**PROXY, "content-type": "text/plain", "cookie": cookie}
    denied(client.post(SESSION, headers=no_origin, content=value))
    denied(client.post("/api/rooms/id/files", headers=no_origin))
    refuse(client, "/ws/ui", no_origin)
    other_site = {**PAGE, "cookie": cookie, "sec-fetch-site": "same-site"}
    assert "Signing in with Tailscale" in client.get("/", headers=other_site).text
    # Invalid origins never consume the ticket.
    assert exchange(client, value, cookie=cookie) != cookie


def test_signed_in_surfaces_and_app_policy(client: TestClient) -> None:
    cookie = exchange(client, ticket(client))
    headers = {**SAME, "cookie": cookie}
    for path in (
        "/",
        "/index.html",
        "/status.html",
        "/app.js?v=68",
        "/signin.js?v=68",
        "/docs",
        "/health",
        "/openapi.json",
    ):
        result = client.get(path, headers=headers)
        assert (
            result.status_code == 200 and "no-store" in result.headers["cache-control"]
        )
        assert "access-control-allow-origin" not in result.headers
        assert KEY not in result.text and cookie not in result.text
    page = client.get("/", headers={**PAGE, "cookie": cookie})
    assert "app-version" in page.text and f'content="https://{HOST}"' in page.text
    assert client.get("/api/sessions", headers=headers).status_code == 403
    assert client.get(SESSION, headers=headers).status_code == 204
    with client.websocket_connect("/ws/ui", headers=dict(headers)) as ws:
        assert ws.receive_json()["type"] == "welcome"
        assert ws.scope["scheme"] == "wss" and ws.scope["client"] == PEER
    for path in ("/ws/ui?query=1", "/ws/terminal", "/ws/routine", "/ws/room-member"):
        refuse(client, path, headers)


def test_existing_owner_token_still_required(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = load_site(tmp_path, monkeypatch, CONFIG, TOKEN, True)
    with TestClient(app.app, client=PEER) as client:
        cookie = exchange(client, ticket(client))
        headers = {**SAME, "cookie": cookie}
        with client.websocket_connect("/ws/ui", headers=dict(headers)) as ui:
            ui.send_json({"type": "hello", "payload": {"token": "wrong"}})
            assert ui.receive_json()["payload"]["code"] == "unauthorized"
        with client.websocket_connect("/ws/ui", headers=dict(headers)) as ui:
            ui.send_json({"type": "hello", "payload": {"token": TOKEN}})
            assert ui.receive_json()["type"] == "welcome"
            room = change(ui, "room_create", title="Private")["room_id"]
            signed = {**headers, "x-tether-token": TOKEN}
            assert client.get("/api/widgets", headers=headers).status_code == 403
            assert client.get("/api/widgets", headers=signed).status_code == 200
            url = f"/api/rooms/{room}/files"
            payload = {"request_id": str(uuid4())}
            files = {"files": ("x.txt", b"hi", "text/plain")}
            assert (
                client.post(
                    url,
                    headers={**headers, "x-tether-csrf": "1"},
                    data=payload,
                    files=files,
                ).status_code
                == 403
            )
            assert (
                client.post(url, headers=signed, data=payload, files=files).status_code
                == 200
            )


@pytest.mark.parametrize("custom", [False, True])
def test_verified_room_files_without_app_token(
    client: TestClient, custom: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    prefix, headers = PREFIX, BROWSER
    if custom:
        prefix, headers = "", {**SAME, "cookie": exchange(client, ticket(client))}
    write = {**headers, "x-tether-csrf": "1"}
    no_origin = {k: v for k, v in write.items() if k != "origin"}
    refused = (
        headers,
        no_origin,
        {**write, "origin": "https://other.example"},
        {**write, "sec-fetch-site": "cross-site"},
        {**write, "x-tether-csrf": "false"},
        [*write.items(), ("x-tether-csrf", "1")],
        [*write.items(), ("origin", headers["origin"])],
    )
    with client.websocket_connect(prefix + "/ws/ui", headers=dict(headers)) as ui:
        assert ui.receive_json()["type"] == "welcome"
        assert "room_files" in state(ui)["features"]
        room = change(ui, "room_create", title="SSO")["room_id"]
        url = prefix + f"/api/rooms/{room}/files"
        for bad in refused:
            assert client.post(url, headers=bad, content=b"bad").status_code == 403
        assert not snapshot(ui, room)["messages"]
        response = client.post(
            url,
            headers=write,
            data={"request_id": str(uuid4())},
            files=[
                ("files", ("x.pdf", b"%PDF-1.7", "application/pdf")),
                ("files", ("x.png", PNG, "image/png")),
            ],
        )
        assert response.status_code == 200, response.text
        pdf, image = snapshot(ui, room)["messages"][0]["attachments"]
        download = url + "/" + pdf["id"]
        preview = url + "/" + image["id"] + "/preview"
        read = {k: v for k, v in headers.items() if k != "origin"}
        result = client.get(download, headers=read)
        assert result.content == b"%PDF-1.7"
        assert result.headers["content-disposition"] == 'attachment; filename="x.pdf"'
        assert client.get(preview, headers=read).content == CLEAN_PNG
        for bad in refused:
            assert client.request("DELETE", download, headers=bad).status_code == 403
        assert (
            client.get(
                download, headers={**read, "sec-fetch-site": "cross-site"}
            ).status_code
            == 403
        )
        assert client.get(download + "?token=x", headers=read).status_code == 403
        assert (
            client.request(
                "DELETE",
                download,
                headers=write,
                json={"request_id": str(uuid4()), "confirmed": True},
            ).status_code
            == 200
        )
        assert client.get(download, headers=read).status_code == 410
    if custom:
        monkeypatch.setattr(login, "monotonic", lambda: float("inf"))
    else:
        write["tailscale-user-login"] = "outsider@example.test"
    denied(client.get(preview, headers=write))
    denied(client.post(url, headers=write, content=b"bad"))


def test_expiry_capacity_and_restart(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 1000
    monkeypatch.setattr(login, "monotonic", lambda: now)
    monkeypatch.setattr(login, "LIMIT", 2)
    a, b = ticket(client), ticket(client)
    denied(client.get(TICKET, headers=CORS))
    now += 30
    denied(client.post(SESSION, headers=POST, content=a))
    denied(client.post(SESSION, headers=POST, content=b))
    a, b = ticket(client), ticket(client)
    # Parallel tabs may both sign in before either sees the other's cookie.
    cookies = [exchange(client, b), exchange(client, a)]
    assert cookies[0] != cookies[1]
    denied(client.post(SESSION, headers=POST, content=ticket(client)))
    for cookie in cookies:
        assert (
            client.get(SESSION, headers={**PROXY, "cookie": cookie}).status_code == 204
        )
    now += 300
    for cookie in cookies:
        denied(client.get(SESSION, headers={**PROXY, "cookie": cookie}))
        refuse(client, "/ws/ui", {**SAME, "cookie": cookie})
    cookie = exchange(client, ticket(client))
    unused = ticket(client)
    restarted = load_site(tmp_path, monkeypatch, CONFIG)
    fresh = TestClient(restarted.app, client=PEER)
    denied(fresh.post(SESSION, headers=POST, content=unused))
    denied(fresh.get(SESSION, headers={**PROXY, "cookie": cookie}))


def test_refresh_keeps_only_the_same_login_connected(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 1000
    monkeypatch.setattr(login, "monotonic", lambda: now)
    cookie = exchange(client, ticket(client))
    headers = {**SAME, "cookie": cookie}
    with client.websocket_connect("/ws/ui", headers=dict(headers)) as ui:
        assert ui.receive_json()["type"] == "welcome"
        now += 200
        assert client.get(SESSION, headers=headers).headers["x-tether-renew-in"] == "0"
        rotated = exchange(client, ticket(client), cookie=cookie)
        assert rotated != cookie
        now += 100
        denied(client.get(SESSION, headers=headers))
        assert (
            client.get(SESSION, headers={**PROXY, "cookie": rotated}).status_code == 204
        )
        ui.send_json({"type": "rooms_list"})
        assert ui.receive_json()["type"] == "rooms_state"
        exchange(client, ticket(client, OTHER), cookie=rotated)
        now += 200
        ui.send_json({"type": "rooms_list"})
        with pytest.raises(WebSocketDisconnect) as closed:
            ui.receive_json()
        assert closed.value.code == 1008
