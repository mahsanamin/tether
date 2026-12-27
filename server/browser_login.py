"""Exchange a verified Serve login for short-lived access on one browser host."""

import asyncio
import secrets
from dataclasses import dataclass
from pathlib import Path
from time import monotonic

from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import ClientDisconnect, Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

COOKIE = "__Host-tether"
TICKET_SECONDS = 30
SESSION_SECONDS = 300
LIMIT = 256
PRIVATE = {
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Referrer-Policy": "same-origin",
}


async def forbid(scope: Scope, receive: Receive, send: Send) -> None:
    # Uvicorn reads the original scope when logging HTTP and WS refusals.
    scope.update(path="/", raw_path=b"/", query_string=b"")
    if scope["type"] == "websocket":
        await send({"type": "websocket.close", "code": 1008})
    else:
        response = PlainTextResponse("Forbidden", status_code=403, headers=PRIVATE)
        await response(scope, receive, send)


@dataclass
class _Access:
    login: str
    until: float


def _store[T](table: dict[str, tuple[float, T]], until: float, value: T) -> str | None:
    now = monotonic()
    for key, (expiry, _) in list(table.items()):
        if expiry <= now:
            del table[key]
    if len(table) >= LIMIT:
        return None
    key = secrets.token_urlsafe(32)
    table[key] = until, value
    return key


def _navigation(scope: Scope, headers: Headers) -> bool:
    return (
        scope.get("method") == "GET"
        and scope["raw_path"] == b"/"
        and not scope.get("query_string")
        and headers.getlist("sec-fetch-mode") in ([], ["navigate"])
        and headers.getlist("sec-fetch-dest") in ([], ["document"])
        and (
            headers.get("sec-fetch-mode") == "navigate"
            or "text/html" in headers.get("accept", "").lower()
        )
    )


class BrowserLogin:
    def __init__(self, app: ASGIApp, host: str, serve: str, web: Path) -> None:
        self.app = app
        self.host = host
        self.origin = f"https://{host}"
        self.serve = f"https://{serve}"
        self.web = web
        self.tickets: dict[str, tuple[float, str]] = {}
        self.sessions: dict[str, tuple[float, _Access]] = {}

    async def issue(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Only called after the full Serve guard, including the exact login."""
        headers = Headers(scope=scope)
        if (
            scope.get("method") == "GET"
            and scope["raw_path"] == b"/auth/ticket"
            and not scope.get("query_string")
            and headers.getlist("origin") == [self.origin]
            and headers.getlist("sec-fetch-mode") in ([], ["cors"])
            and not {"cookie", "authorization", "proxy-authorization", "x-tether-token"}
            & set(headers)
        ):
            ticket = _store(
                self.tickets,
                monotonic() + TICKET_SECONDS,
                headers["tailscale-user-login"],
            )
            if ticket:
                response = JSONResponse(
                    {"ticket": ticket},
                    headers={
                        **PRIVATE,
                        "Access-Control-Allow-Origin": self.origin,
                        "Vary": "Origin",
                    },
                )
                await response(scope, receive, send)
                return
        await forbid(scope, receive, send)

    def _session(self, headers: Headers) -> tuple[float, _Access] | None:
        values = [
            part.strip().removeprefix(COOKIE + "=")
            for raw in headers.getlist("cookie")
            for part in raw.split(";")
            if part.strip().startswith(COOKIE + "=")
        ]
        if len(values) == 1:
            entry = self.sessions.get(values[0])
            if entry and entry[0] > monotonic():
                return entry
        return None

    async def _exchange(self, request: Request) -> Response | None:
        if request.headers.getlist("content-type") != ["text/plain"]:
            return None
        body = bytearray()
        try:
            async for chunk in request.stream():
                if len(body) + len(chunk) > 43:  # token_urlsafe(32)
                    return None
                body.extend(chunk)
        except ClientDisconnect:
            return None
        # No await between consuming the single-use ticket and issuing a cookie.
        ticket = self.tickets.pop(body.decode("latin-1"), None)
        now = monotonic()
        if not ticket or ticket[0] <= now:
            return None
        login = ticket[1]
        previous = self._session(request.headers)
        access = (
            previous[1]
            if previous and previous[1].login == login
            else _Access(login, now)
        )
        until = now + SESSION_SECONDS
        cookie = _store(self.sessions, until, access)
        if not cookie:
            return None
        # Refresh open sockets for this login. Each cookie still has its own
        # fixed deadline, so concurrent exchanges can complete in either order.
        access.until = until
        response = Response(status_code=204, headers=PRIVATE)
        response.set_cookie(
            COOKIE,
            cookie,
            max_age=SESSION_SECONDS,
            secure=True,
            httponly=True,
            samesite="strict",
            path="/",
        )
        return response

    async def _page(self, name: str) -> Response:
        # Both origins come from validated DNS settings. Never interpolate a
        # request header, a URL supplied by the browser, or a private prefix.
        if name == "signin.html":
            template = Path(__file__).with_name(name)
            html = await asyncio.to_thread(template.read_text)
            script = await asyncio.to_thread((self.web / "signin.js").read_text)
            nonce = secrets.token_urlsafe(18)
            html = html.replace("{{script}}", script).replace("{{nonce}}", nonce)
            policy = (
                "default-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
                f"form-action 'none'; script-src 'nonce-{nonce}'; "
                f"style-src 'nonce-{nonce}'; connect-src 'self' {self.serve}"
            )
            headers = {
                **PRIVATE,
                "Content-Security-Policy": policy,
                "Referrer-Policy": "no-referrer",
            }
        else:
            html = await asyncio.to_thread((self.web / name).read_text)
            headers = PRIVATE
        meta = f'<meta name="tether-serve" content="{self.serve}" />'
        return HTMLResponse(html.replace("<head>", "<head>" + meta, 1), headers=headers)

    async def _socket(
        self, scope: Scope, receive: Receive, send: Send, access: _Access
    ) -> None:
        scope["tether.login"] = access.login

        # Deliver a normal disconnect to the hub, including on an idle socket.
        async def read() -> Message:
            while (remaining := access.until - monotonic()) > 0:
                try:
                    async with asyncio.timeout(remaining):
                        message = await receive()
                except TimeoutError:
                    continue  # A fresh Serve proof may have extended the deadline.
                if (
                    message["type"] == "websocket.disconnect"
                    or monotonic() < access.until
                ):
                    return message
                break
            await send({"type": "websocket.close", "code": 1008})
            return {"type": "websocket.disconnect", "code": 1008}

        async def write(message: Message) -> None:
            if message["type"] != "websocket.send" or monotonic() < access.until:
                await send(message)

        await self.app(scope, read, write)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """The outer guard has verified the socket peer, Host and unprefixed path."""
        headers = Headers(scope=scope)
        method = scope.get("method")
        origins = headers.getlist("origin")
        sites = headers.getlist("sec-fetch-site")
        navigation = _navigation(scope, headers)
        if (
            headers.getlist("x-forwarded-proto") != ["https"]
            or any(k.startswith("tailscale-") for k in headers)
            or {"forwarded", "x-forwarded-host", "x-forwarded-prefix"} & set(headers)
            or origins != [self.origin]
            and (origins or method not in ("GET", "HEAD"))
            or sites not in ([], ["same-origin"])
            and not navigation
        ):
            await forbid(scope, receive, send)
            return

        session = self._session(headers)
        if navigation and (not session or sites not in ([], ["none"], ["same-origin"])):
            # A link from another site can only open the public sign-in page.
            response = await self._page("signin.html")
        elif scope["path"] == "/auth/session":
            response = None
            if scope["raw_path"] == b"/auth/session" and not scope.get("query_string"):
                if method == "POST":
                    response = await self._exchange(Request(scope, receive))
                elif method == "GET" and session:
                    response = Response(status_code=204, headers=PRIVATE)
                    remaining = int(session[0] - monotonic())
                    response.headers["X-Tether-Renew-In"] = str(max(0, remaining - 120))
        elif not session or scope["path"] == "/auth/ticket":
            response = None
        elif scope["type"] == "websocket":
            if scope["raw_path"] == b"/ws/ui" and not scope.get("query_string"):
                await self._socket(scope, receive, send, session[1])
                return
            response = None
        elif method == "GET" and scope["path"] in ("/", "/index.html", "/status.html"):
            response = await self._page(scope["path"][1:] or "index.html")
        else:
            # Match the verified Serve identity on the HTTP and WebSocket paths.
            scope["tether.login"] = session[1].login

            async def protect(message: Message) -> None:
                if message["type"] == "http.response.start":
                    MutableHeaders(scope=message).update(PRIVATE)
                await send(message)

            await self.app(scope, receive, protect)
            return
        if response is None:
            await forbid(scope, receive, send)
        else:
            await response(scope, receive, send)
