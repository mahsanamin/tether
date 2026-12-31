"""Read this machine's own Codex and Claude Code account limits.

Only the connector runs these, on request from the private UI. Both reads use the
installed CLI's own account query. No prompt is sent, so no model turn starts
and no tokens are spent. Credential files are never opened here. Only numbers
and short validated labels leave this module: no account id, email or plan.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from functools import partial
from pathlib import Path

from cli.room_runner import _env, _provider, _stop, account_env, profile_available
from server.agent_options import ROOM_PROVIDERS

TIMEOUT = 30
# How long one reading is reused, so open browsers share one CLI call. An
# explicit refresh, or a window that has since reset, waits much less.
FRESH = 90
REFRESH_AFTER = 15
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._+-]{0,39}")

CLAUDE_ARGS = (
    "--print",
    "--input-format",
    "stream-json",
    "--output-format",
    "stream-json",
    "--verbose",
    "--safe-mode",
    "--no-session-persistence",
    "--strict-mcp-config",
    "--tools",
    "",
)


class Unreadable(Exception):
    def __init__(self, status: str) -> None:
        super().__init__(status)
        self.status = status


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if 0 <= value < 1e12 else None


def _epoch(value: object) -> int | None:
    if isinstance(value, str):
        try:
            moment = datetime.fromisoformat(value)
        except ValueError:
            return None
        if moment.tzinfo is None:
            return None
        value = moment.timestamp()
    number = _number(value)
    # Both CLIs report seconds. Anything else is not guessed at.
    return int(number) if number and 1e9 <= number < 1e11 else None


def _label(value: object) -> str:
    return value if isinstance(value, str) and _NAME.fullmatch(value) else ""


def _window(group: str, used: object, resets: object, minutes=None, name="") -> dict:
    return {
        "group": group,
        "name": name,
        "minutes": minutes,
        "used": _number(used),
        "resets_at": _epoch(resets),
    }


def codex_reading(result: dict) -> dict:
    """Sanitize an account/rateLimits/read result."""
    buckets = result.get("rateLimitsByLimitId")
    if not isinstance(buckets, dict) or not buckets:
        buckets = {"codex": result.get("rateLimits")}
    windows, blocked = [], False
    # The main Codex bucket goes first: the top bar summarizes it.
    for key in sorted(buckets, key=lambda k: (k != "codex", k)):
        bucket = buckets[key]
        if not isinstance(bucket, dict):
            continue
        name = "" if key == "codex" else _label(bucket.get("limitName") or key)
        if key != "codex" and not name:
            name = "Other limit"
        blocked |= key == "codex" and bool(bucket.get("rateLimitReachedType"))
        for slot in ("primary", "secondary"):
            row = bucket.get(slot)
            if not isinstance(row, dict) or _number(row.get("usedPercent")) is None:
                continue
            minutes = _number(row.get("windowDurationMins"))
            minutes = int(minutes) if minutes else None
            group = "other"
            if minutes:
                group = "session" if minutes <= 1440 else "other"
                if 1440 < minutes <= 10080:
                    group = "weekly"
            windows.append(
                _window(group, row["usedPercent"], row.get("resetsAt"), minutes, name)
            )
    # The backend can refuse ordinary usage whatever the percentages say.
    blocked |= result.get("ordinaryUsageAllowed") is False
    reading = {"windows": windows, "blocked": blocked, "resets": None}
    credits = result.get("rateLimitResetCredits")
    if isinstance(credits, dict):
        count = _number(credits.get("availableCount"))
        if count is not None:
            expires = [
                _epoch(c.get("expiresAt"))
                for c in credits.get("credits") or []
                if isinstance(c, dict) and c.get("status") == "available"
            ]
            reading["resets"] = {
                "available": int(count),
                "expires_at": sorted(e for e in expires if e)[:20],
            }
    return reading


def claude_reading(response: dict) -> dict:
    """Sanitize a get_usage control response."""
    if response.get("rate_limits_available") is not True:
        raise Unreadable("no_limits")
    limits = response.get("rate_limits")
    if not isinstance(limits, dict):
        raise Unreadable("error")
    windows = []
    rows = limits.get("limits")
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict):
                continue
            used = row.get("percent_precise")
            if _number(used) is None:
                used = row.get("percent")
            if _number(used) is None:
                continue
            group = row.get("group")
            group = group if group in ("session", "weekly") else "other"
            scope = row.get("scope")
            name = ""
            if isinstance(scope, dict):
                part = scope.get("model") or scope.get("surface")
                if isinstance(part, dict):
                    name = _label(part.get("display_name"))
                name = name or "Scoped limit"
            minutes = {"session": 300, "weekly": 10080}.get(group)
            windows.append(_window(group, used, row.get("resets_at"), minutes, name))
    else:
        for key, group, minutes, name in (
            ("five_hour", "session", 300, ""),
            ("seven_day", "weekly", 10080, ""),
            ("seven_day_opus", "weekly", 10080, "Opus"),
            ("seven_day_sonnet", "weekly", 10080, "Sonnet"),
        ):
            row = limits.get(key)
            if not isinstance(row, dict):
                continue
            used = row.get("utilization_precise")
            if _number(used) is None:
                used = row.get("utilization")
            if _number(used) is None:
                continue
            windows.append(_window(group, used, row.get("resets_at"), minutes, name))
    # Claude Code reports no free resets, so they stay unknown, not zero.
    return {"windows": windows, "blocked": False, "resets": None}


async def _query(
    command: list[str],
    env: dict[str, str],
    talk: Callable[[Callable, Callable], Awaitable[dict]],
) -> dict:
    with tempfile.TemporaryDirectory(prefix="quota-") as cwd:
        proc = await asyncio.create_subprocess_exec(
            *command,
            cwd=cwd,
            env=env,
            start_new_session=True,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=4 * 1024 * 1024,
        )

        async def send(message: dict) -> None:
            proc.stdin.write((json.dumps(message) + "\n").encode())
            await proc.stdin.drain()

        async def receive(match: Callable[[dict], bool]) -> dict:
            async for line in proc.stdout:
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if isinstance(message, dict) and match(message):
                    return message
            # The CLI quit first, as an old one does on an unknown option.
            raise Unreadable("unsupported")

        try:
            async with asyncio.timeout(TIMEOUT):
                return await talk(send, receive)
        finally:
            proc.stdin.close()
            if proc.returncode is None:
                await _stop(proc)


async def _codex_talk(send, receive, *, details: bool) -> dict:
    async def call(number: int, method: str, params: object) -> dict:
        await send({"id": number, "method": method, "params": params})
        reply = await receive(lambda m: m.get("id") == number and "method" not in m)
        error = reply.get("error")
        if error:
            error = error if isinstance(error, dict) else {}
            text = str(error.get("message", "")).lower()
            if error.get("code") == -32601 or "unknown variant" in text:
                raise Unreadable("unsupported")
            if "chatgpt authentication required" in text:
                raise Unreadable("no_limits")
            if "authentication required" in text or "not logged in" in text:
                raise Unreadable("signed_out")
            raise Unreadable("error")
        if not isinstance(reply.get("result"), dict):
            raise Unreadable("error")
        return reply["result"]

    client = {"name": "tether", "title": "Tether", "version": "1"}
    await call(1, "initialize", {"clientInfo": client})
    await send({"method": "initialized"})
    # Background reads skip the separate lookup of reset expiry dates.
    params = None if details else {"excludeResetCreditDetails": True}
    return codex_reading(await call(2, "account/rateLimits/read", params))


async def _claude_talk(send, receive) -> dict:
    async def call(rid: str, request: dict) -> dict:
        await send({"type": "control_request", "request_id": rid, "request": request})
        reply = await receive(
            lambda m: (
                m.get("type") == "control_response"
                and isinstance(m.get("response"), dict)
                and m["response"].get("request_id") == rid
            )
        )
        response = reply["response"]
        if response.get("subtype") != "success":
            raise Unreadable("unsupported")
        body = response.get("response")
        return body if isinstance(body, dict) else {}

    await call("init", {"subtype": "initialize"})
    return claude_reading(
        await call("usage", {"subtype": "get_usage", "skip_behaviors": True})
    )


async def read_codex(binary: str, *, details: bool = True) -> dict:
    talk = partial(_codex_talk, details=details)
    return await _query([binary, "app-server"], _env(), talk)


async def read_claude(binary: str, profile: Path | None = None) -> dict:
    return await _query([binary, *CLAUDE_ARGS], account_env(profile), _claude_talk)


def _rolled_over(entry: dict) -> bool:
    """A window this reading describes has reset since it was taken."""
    now, read_at = time.time(), entry.get("read_at") or 0
    return any(read_at < (w["resets_at"] or 0) <= now for w in entry.get("windows", ()))


class QuotaReader:
    """Cached readings, one per provider and account profile on this machine."""

    def __init__(
        self,
        profiles: dict[str, Path] | None = None,
        advertised: Callable[[], list[str]] | None = None,
    ) -> None:
        self.profiles = profiles or {}
        # Only accounts the connector offers to rooms are ever read.
        self.advertised = advertised or (lambda: [])
        self.enabled = os.getenv("TETHER_QUOTA", "").lower() not in ("0", "off")
        self._found: dict = {}
        self._entries: dict[tuple[str, str], dict] = {}
        self._tried: dict[tuple[str, str], float] = {}
        self._lock = asyncio.Lock()

    async def _discover(self, name: str):
        found = self._found.get(name)
        # A CLI installed later is picked up on the next read.
        if found is None or not found.binary:
            # The same choice of binary as room turns make.
            found = await asyncio.to_thread(
                _provider, name, prefer_native=name == "claude" and bool(self.profiles)
            )
            self._found[name] = found
        return found

    async def _one(self, provider: str, alias: str, refresh: bool) -> dict:
        key = (provider, alias)
        old = self._entries.get(key)
        age = time.monotonic() - self._tried.get(key, -FRESH)
        if old:
            short = refresh or _rolled_over(old)
            if age < (REFRESH_AFTER if short else FRESH):
                return old
        entry = {"provider": provider, "profile": alias}
        try:
            # A provider the owner turned off is not even probed.
            if provider not in os.getenv("TETHER_PROVIDERS", "codex,claude").split(","):
                raise Unreadable("disabled")
            found = await self._discover(provider)
            if not found.binary:
                raise Unreadable(
                    "missing_cli" if found.code == "missing_cli" else "unsupported"
                )
            if provider == "codex":
                reading = await read_codex(found.binary, details=refresh)
            else:
                profile = self.profiles.get(alias)
                if alias and (profile is None or not profile_available(profile)):
                    # Never answer for a named account from another one.
                    raise Unreadable("profile_unavailable")
                reading = await read_claude(found.binary, profile)
            entry |= {"status": "ok", "read_at": int(time.time()), **reading}
        except Unreadable as exc:
            entry["status"] = exc.status
        except Exception:
            entry["status"] = "error"
        # A passing failure keeps the last numbers, marked stale. A changed
        # login or CLI drops them: they may belong to someone else.
        if entry["status"] == "error" and old and old.get("read_at"):
            entry = {**old, "status": "stale"}
        self._entries[key] = entry
        self._tried[key] = time.monotonic()
        return entry

    async def read(self, refresh: bool = False) -> list[dict]:
        if not self.enabled:
            return []
        async with self._lock:
            accounts = [(provider, "") for provider in ROOM_PROVIDERS]
            accounts += [("claude", alias) for alias in self.advertised()]
            return list(
                await asyncio.gather(*(self._one(p, a, refresh) for p, a in accounts))
            )
