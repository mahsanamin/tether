"""Only answer requests addressed to a host name tether is really served under.

This stops DNS rebinding: a hostile web page on a domain it controls can make
that domain resolve to 127.0.0.1, and the browser then treats tether as part of
that site (so an Origin check alone passes). Such a request still carries the
attacker's domain in its Host header, so refusing unknown hosts closes the gap.

Allowed without any config: localhost, IP addresses (loopback, LAN, Tailscale
100.x), this machine's own name and its .local name, and Tailscale *.ts.net
names. Anything else, such as a reverse-proxy domain, goes in
server.allowed_hosts (config.yaml) or TETHER_ALLOWED_HOSTS (comma-separated).
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Iterable

from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send


def _hostname(host_header: str) -> str:
    """The name part of a Host header, without the port or IPv6 brackets."""
    h = host_header.strip().lower()
    if h.startswith("["):
        return h[1 : h.find("]")] if "]" in h else ""
    return h.rsplit(":", 1)[0] if h.count(":") == 1 else h


def _is_ip(name: str) -> bool:
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return False


def default_hosts() -> set[str]:
    me = socket.gethostname().lower().removesuffix(".local")
    return {"localhost", me, f"{me}.local"}


def host_allowed(host_header: str, allowed: Iterable[str]) -> bool:
    name = _hostname(host_header).rstrip(".")
    if not name:
        return False
    if _is_ip(name) or name == "localhost" or name.endswith(".ts.net"):
        return True
    for entry in allowed:
        entry = entry.strip().lower()
        if entry.startswith("*.") and name.endswith(entry[1:]):
            return True
        if name == entry:
            return True
    return False


class TrustedHostGuard:
    """ASGI middleware applying host_allowed to HTTP and WebSocket requests."""

    def __init__(self, app: ASGIApp, allowed: Iterable[str]) -> None:
        self.app = app
        self.allowed = set(default_hosts()) | {a.lower() for a in allowed if a}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        host = dict(scope.get("headers") or []).get(b"host", b"").decode("latin-1")
        if host_allowed(host, self.allowed):
            await self.app(scope, receive, send)
            return
        print(
            f"[tether] refused a request for host {host!r}. If that is how you "
            "reach tether, add it to server.allowed_hosts in config.yaml."
        )
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        await PlainTextResponse(
            "This host name is not allowed. Add it to server.allowed_hosts in "
            "tether's config.yaml.",
            status_code=403,
        )(scope, receive, send)
