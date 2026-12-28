"""Room options shared by the relay, SSH bridge and connector."""

import re
from typing import Any

ROOM_PROVIDERS = ("codex", "claude")
STATUS_CODES = (
    "available",
    "disabled",
    "no_projects",
    "missing_zellij",
    "missing_cli",
    "unsupported_cli",
    "unknown",
)
VERSION_RE = re.compile(r"[0-9]{1,6}(?:\.[0-9]{1,6}){2}")
PROFILE_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,31}")
MAX_PROFILES = 32
ICONS = (
    "",
    "bot",
    "code",
    "search",
    "shield",
    "bug",
    "pen",
    "terminal",
    "spark",
    "flask",
    "layers",
)
COLORS = ("", "blue", "orange", "teal", "purple", "rose", "gold")
APPEARANCE = {"icon": ICONS, "color": COLORS}


def appearance_error(changes: Any) -> str | None:
    """Accept only a nonempty, cosmetic-only patch. Empty strings reset a field."""
    if (
        not isinstance(changes, dict)
        or not changes
        or changes.keys() - APPEARANCE.keys()
    ):
        return "invalid_request"
    for key, choices in APPEARANCE.items():
        if key in changes and changes[key] not in choices:
            return f"invalid_{key}"
    return None


def valid_model(provider: str, model: Any) -> bool:
    if not isinstance(model, str) or len(model) > 128:
        return False
    if not model:
        return True
    if provider == "claude":
        model = model.removesuffix("[1m]")
    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]*", model))


def valid_role(role: Any) -> bool:
    return isinstance(role, str) and len(role) <= 240 and role.isprintable()


def capabilities(payload: dict[str, Any]) -> dict[str, Any]:
    """Copy only public registration fields. Diagnostics never grant access."""
    raw = payload.get("providers")
    providers = [p for p in ROOM_PROVIDERS if isinstance(raw, list) and p in raw]
    statuses = payload.get("provider_status")
    public = {}
    for name in ROOM_PROVIDERS:
        item = statuses.get(name) if isinstance(statuses, dict) else None
        item = item if isinstance(item, dict) else {}
        code = item.get("code")
        if code not in STATUS_CODES or (code == "available") != (name in providers):
            code = "unknown"
        public[name] = {"code": code}
        version = item.get("version")
        if (
            code in ("available", "unsupported_cli")
            and isinstance(version, str)
            and VERSION_RE.fullmatch(version)
        ):
            public[name]["version"] = version

    options = payload.get("agent_options") is True
    aliases = payload.get("claude_profiles")
    profiles = []
    if options and "claude" in providers and isinstance(aliases, list):
        for alias in aliases[:MAX_PROFILES]:
            if (
                isinstance(alias, str)
                and PROFILE_RE.fullmatch(alias)
                and alias not in profiles
            ):
                profiles.append(alias)
    return {
        "providers": providers,
        "provider_status": public,
        "agent_options": options,
        "claude_profiles": profiles,
    }
