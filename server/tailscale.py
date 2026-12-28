"""Authenticate the private hop from Tailscale Serve before any app routing."""

import ipaddress
import re
import secrets
from pathlib import Path
from typing import Any
from urllib.parse import unquote_to_bytes

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from server.browser_login import BrowserLogin, forbid

# Native health probes and Python WebSocket clients need only these headers.
# In particular, no proxy, identity, Origin, cookie or fetch metadata is local.
_LOCAL_HEADERS = {
    "host",
    "user-agent",
    "accept",
    "accept-encoding",
    "connection",
    "upgrade",
    "sec-websocket-key",
    "sec-websocket-version",
    "sec-websocket-extensions",
}


def _loopback(address: object) -> bool:
    if not isinstance(address, str) or "%" in address:
        return False
    try:
        return ipaddress.ip_address(address).is_loopback
    except ValueError:
        return False


def _domain(name: str) -> bool:
    labels = name.split(".")
    return (
        len(name) <= 253
        and len(labels) > 1
        and not labels[-1].isdigit()
        and all(
            re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
            for label in labels
        )
    )


def _port(value: str) -> bool:
    return bool(re.fullmatch(r"[1-9][0-9]{0,4}", value)) and int(value) <= 65535


def _login(value: object) -> bool:
    if not isinstance(value, str) or len(value) > 254:
        return False
    local, _, domain = value.partition("@")
    return (
        len(local) <= 64
        and all(re.fullmatch(r"[a-zA-Z0-9_+-]+", part) for part in local.split("."))
        and _domain(domain)
    )


def validate(server: dict[str, Any]) -> None:
    """Validate the effective listener and the entire opt-in, without echoing it."""
    settings = server["tailscale"]
    optional = {"browser_host", "shared_owner_join"}
    if not isinstance(settings, dict) or settings.keys() - optional != {
        "host",
        "allowed_logins",
        "proxy_key",
    }:
        raise ValueError(
            "server.tailscale requires host, allowed_logins and proxy_key."
        )
    if not _loopback(server["bind"]) or not _port(str(server["port"])):
        raise ValueError("Tailscale requires a loopback IP and a valid server port.")
    if not isinstance(server["auth_token"], str):
        raise ValueError("server.auth_token must be a string.")
    host = settings["host"]
    name, _, port = host.partition(":") if isinstance(host, str) else ("", "", "")
    if not _domain(name) or name != name.lower() or not _port(port):
        raise ValueError("server.tailscale.host must be a lowercase DNS name and port.")
    if "browser_host" in settings:
        browser = settings["browser_host"]
        if (
            not isinstance(browser, str)
            or not _domain(browser)
            or browser != browser.lower()
            or browser == name
        ):
            # Cookies are scoped to a host, irrespective of the port.
            raise ValueError(
                "server.tailscale.browser_host must be a separate lowercase DNS "
                "name without a port."
            )
    logins = settings["allowed_logins"]
    if (
        not isinstance(logins, list)
        or not logins
        or not all(map(_login, logins))
        or len({login.lower() for login in logins}) != len(logins)
    ):
        raise ValueError(
            "server.tailscale.allowed_logins needs unique email addresses."
        )
    shared = settings.get("shared_owner_join", False)
    if type(shared) is not bool or (shared and len(logins) != 2):
        raise ValueError(
            "server.tailscale.shared_owner_join must be a boolean and requires "
            "exactly two allowed logins when enabled."
        )
    key = settings["proxy_key"]
    if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{64}", key):
        raise ValueError("server.tailscale.proxy_key must be 64 lowercase hex digits.")


def _browser(headers: Headers) -> bool:
    return (
        any(k.startswith(("sec-fetch-", "sec-ch-")) for k in headers)
        or "referer" in headers
        or "cookie" in headers
        or any("mozilla/" in ua.lower() for ua in headers.getlist("user-agent"))
        or any("text/html" in value.lower() for value in headers.getlist("accept"))
    )


class TailscaleGuard:
    def __init__(self, app: ASGIApp, server: dict[str, Any], web: Path) -> None:
        self.app = app
        settings = server["tailscale"]
        self.host = settings["host"]
        self.browser = (
            BrowserLogin(app, settings["browser_host"], self.host, web)
            if "browser_host" in settings
            else None
        )
        self.logins = frozenset(settings["allowed_logins"])
        self.key = settings["proxy_key"].encode("ascii")
        self.prefix = b"/" + self.key + b"/"
        bind = server["bind"]
        if ":" in bind:
            bind = f"[{bind}]"
        self.local_host = f"{bind}:{server['port']}"
        self.local_sockets = {"/ws/terminal"}
        if server["legacy_routines"] is True:
            self.local_sockets.add("/ws/routine")

    def _local(self, scope: Scope, headers: Headers) -> bool:
        path = scope["path"]
        if scope["type"] == "websocket":
            if path not in self.local_sockets:
                return False
        elif scope["method"] != "GET" or path != "/health":
            return False
        return (
            headers.getlist("host") == [self.local_host]
            and not scope.get("query_string")
            and scope.get("raw_path") == path.encode()
            and set(headers) <= _LOCAL_HEADERS
            and not _browser(headers)
        )

    def _serve(self, scope: Scope, headers: Headers) -> bool:
        login = headers.getlist("tailscale-user-login")
        if (
            headers.getlist("host") != [self.host]
            or headers.getlist("x-forwarded-proto") != ["https"]
            or headers.getlist("x-forwarded-host") not in ([], [self.host])
            or len(login) != 1
            or login[0] not in self.logins
            or "tailscale-funnel-request" in headers
            or "forwarded" in headers
        ):
            return False

        websocket = scope["type"] == "websocket"
        if websocket or scope["method"] not in ("GET", "HEAD", "OPTIONS"):
            origins = headers.getlist("origin")
            if origins != [f"https://{self.host}"] and (origins or _browser(headers)):
                return False
            if headers.getlist("sec-fetch-site") not in ([], ["same-origin"]):
                return False

        # Require a literal first component on the wire and the same decoded
        # path seen by the router. Never put the private prefix in root_path.
        raw = scope.get("raw_path")
        if not raw or not secrets.compare_digest(raw[: len(self.prefix)], self.prefix):
            return False
        if not self._path(scope, len(self.prefix) - 1):
            return False
        # Only the verified Serve hop can supply a native member login.
        scope["tether.login"] = login[0]
        return True

    def _path(self, scope: Scope, offset: int) -> bool:
        raw = scope.get("raw_path")
        path = scope["path"][offset:]
        query = scope.get("query_string", b"")
        if (
            not raw
            or unquote_to_bytes(raw) != scope["path"].encode()
            or not path.startswith("/")
            or "//" in path
            or any(part in (".", "..") for part in path.split("/"))
            or re.search(r"[:\\%?#\x00-\x1f\x7f]", path)
            or self.key in path.encode()
            or self.key in query
            or self.key in unquote_to_bytes(query)
        ):
            return False

        scope["path"] = path
        scope["raw_path"] = raw[offset:]
        scope["scheme"] = "wss" if scope["type"] == "websocket" else "https"
        return True

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        client = scope.get("client")
        scope["headers"] = [(k.lower(), v) for k, v in scope["headers"]]
        headers = Headers(raw=scope["headers"])
        if client and _loopback(client[0]) and not scope.get("root_path"):
            if self.browser and headers.getlist("host") == [self.browser.host]:
                if self._path(scope, 0):
                    await self.browser(scope, receive, send)
                    return
            elif self._local(scope, headers) or self._serve(scope, headers):
                if self.browser and scope["path"] == "/auth/ticket":
                    await self.browser.issue(scope, receive, send)
                else:
                    await self.app(scope, receive, send)
                return
        await forbid(scope, receive, send)
