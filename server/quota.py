"""Relay each connector's sanitized account limits to the private UI.

The server never reads a quota itself. It asks connectors that offered the
feature, copies only known numeric fields from their answer and keeps the last
answer in memory. Nothing is stored on disk.
"""

from __future__ import annotations

import re
from typing import Any

from server.agent_options import MAX_PROFILES, PROFILE_RE, ROOM_PROVIDERS

STATUSES = (
    "ok",
    "stale",
    "no_limits",
    "signed_out",
    "unsupported",
    "missing_cli",
    "profile_unavailable",
    "disabled",
    "error",
)
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._+-]{0,39}")
MAX_WINDOWS = 12


def _number(value: Any, top: float = 1e12) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if 0 <= value <= top else None


def _whole(value: Any) -> int | None:
    number = _number(value)
    return None if number is None else int(number)


def _window(raw: Any) -> dict | None:
    if not isinstance(raw, dict) or raw.get("group") not in (
        "session",
        "weekly",
        "other",
    ):
        return None
    used = _number(raw.get("used"), 1000)
    if used is None:
        return None
    name = raw.get("name")
    return {
        "group": raw["group"],
        "name": name if isinstance(name, str) and _NAME.fullmatch(name) else "",
        "minutes": _whole(raw.get("minutes")),
        "used": used,
        "resets_at": _whole(raw.get("resets_at")),
    }


def entries(raw: Any) -> list[dict]:
    """Copy one answer per provider and profile. Unknown fields are dropped."""
    result: dict[tuple[str, str], dict] = {}
    rows = raw if isinstance(raw, list) else []
    for row in rows[: len(ROOM_PROVIDERS) + MAX_PROFILES]:
        if not isinstance(row, dict):
            continue
        provider, profile = row.get("provider"), row.get("profile")
        status = row.get("status")
        if provider not in ROOM_PROVIDERS or status not in STATUSES:
            continue
        if not isinstance(profile, str) or (
            profile and (provider != "claude" or not PROFILE_RE.fullmatch(profile))
        ):
            continue
        entry = {"provider": provider, "profile": profile, "status": status}
        if status in ("ok", "stale"):
            windows = row.get("windows")
            windows = windows if isinstance(windows, list) else []
            entry["windows"] = [w for w in map(_window, windows[:MAX_WINDOWS]) if w]
            entry["read_at"] = _whole(row.get("read_at"))
            entry["blocked"] = row.get("blocked") is True
            resets = row.get("resets")
            entry["resets"] = None
            if isinstance(resets, dict) and _whole(resets.get("available")) is not None:
                expires = resets.get("expires_at")
                expires = expires if isinstance(expires, list) else []
                entry["resets"] = {
                    "available": _whole(resets["available"]),
                    "expires_at": [
                        e for e in map(_whole, expires[:20]) if e is not None
                    ],
                }
        result[provider, profile] = entry
    return list(result.values())
