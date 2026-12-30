"""Config: defaults <- config.yaml <- environment. No secrets in code.

The optional Serve login check is independent of the shared token.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

from server import tailscale

PACKAGE = Path(__file__).resolve().parent

DEFAULTS: dict[str, Any] = {
    "server": {
        "bind": "127.0.0.1",
        "port": 4444,
        "auth_token": "change-me",
        "allowed_hosts": [],
        "legacy_routines": False,
    },
    "uploads": {
        "dir": "./data/attachments",
        "max_mb": 25,
        "terminal_photo_days": 1,
        "chat_photo_days": 4,
        "room_photo_days": 4,
    },
    "voice": {"provider": "browser", "whisper_url": "http://127.0.0.1:9000"},
}


class _ConfigLoader(yaml.SafeLoader):
    """A second server or tailscale key must never silently replace the first."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict:
        result = super().construct_mapping(node, deep)
        if len(result) != len(node.value):
            raise ValueError("Duplicate key in config.yaml.")
        return result


def home() -> Path:
    """Where config.yaml, the database and uploads live.

    A checkout keeps them beside the code. An installed wheel must not, because
    reinstalling the tool replaces its whole environment.
    """
    checkout = PACKAGE.parent
    if (checkout / "pyproject.toml").is_file():
        return checkout
    return Path.home() / ".tether"


def web_dir() -> Path:
    """The wheel ships the UI inside this package. A checkout keeps it in web/."""
    packaged = PACKAGE / "web"
    return packaged if packaged.is_dir() else PACKAGE.parent / "web"


def load(root: Path) -> dict[str, Any]:
    cfg = {section: dict(vals) for section, vals in DEFAULTS.items()}
    path = root / "config.yaml"
    if path.exists():
        text = path.read_text()
        try:
            data = yaml.load(text, Loader=_ConfigLoader)
        except Exception:
            # Explicit YAML tags can also raise Python conversion errors.
            # Both kinds of error can include the private value.
            raise ValueError("Invalid YAML or duplicate key in config.yaml.") from None
        if data is None:
            data = {}
        if not isinstance(data, dict) or not isinstance(data.get("server", {}), dict):
            raise ValueError("Expected a server mapping in config.yaml.")
        if "tailscale" in data or "server.tailscale" in data:
            raise ValueError("Put tailscale under server in config.yaml.")
        for section, vals in data.items():
            if isinstance(vals, dict):
                cfg.setdefault(section, {}).update(vals)

    cfg["server"]["bind"] = os.environ.get("TETHER_HOST", cfg["server"]["bind"])
    cfg["server"]["port"] = os.environ.get("TETHER_PORT", cfg["server"]["port"])
    cfg["server"]["auth_token"] = os.environ.get(
        "TETHER_AUTH_TOKEN", cfg["server"]["auth_token"]
    )
    if "tailscale" in cfg["server"]:
        tailscale.validate(cfg["server"])
    cfg["server"]["port"] = int(cfg["server"]["port"])
    if os.environ.get("TETHER_ALLOWED_HOSTS"):
        cfg["server"]["allowed_hosts"] = [
            h.strip() for h in os.environ["TETHER_ALLOWED_HOSTS"].split(",") if h
        ]
    if os.environ.get("TETHER_UPLOAD_DIR"):
        cfg["uploads"]["dir"] = os.environ["TETHER_UPLOAD_DIR"]
    cfg["uploads"]["max_mb"] = int(
        os.environ.get("TETHER_MAX_MB", cfg["uploads"]["max_mb"])
    )
    for area in ("terminal", "chat", "room"):
        key = f"{area}_photo_days"
        value = os.environ.get(f"TETHER_{key.upper()}", cfg["uploads"][key])
        if str(value) not in ("0", "1", "2", "3", "4"):
            raise ValueError(f"uploads.{key} must be 0 (keep) or 1 to 4 days.")
        cfg["uploads"][key] = int(value)
    cfg["voice"]["provider"] = os.environ.get("TETHER_VOICE", cfg["voice"]["provider"])
    # bridge voice provider to the env that uploads.transcribe_audio reads
    os.environ["TETHER_VOICE"] = cfg["voice"]["provider"]
    return cfg


def validate(cfg: dict[str, Any], upload_dir: Path) -> list[str]:
    """Return human-readable warnings; the caller decides how loud to be."""
    warnings: list[str] = []
    if "tailscale" in cfg["server"] and not auth_required(cfg["server"]["auth_token"]):
        warnings.append(
            "Tailscale login is on. Token checks are off, including for local "
            "connectors. Room invitations and files use Tailscale login."
        )
    elif not auth_required(cfg["server"]["auth_token"]):
        warnings.append(
            "auth is OFF (no token): anyone who can reach this server can run "
            "commands on this machine. Fine when access is restricted to a "
            "trusted network (Tailscale / an NPM Access List); otherwise set a "
            "token (config.yaml server.auth_token or TETHER_AUTH_TOKEN)."
        )
    if cfg["voice"]["provider"] == "whisper":
        import importlib.util

        if importlib.util.find_spec("faster_whisper") is None:
            warnings.append(
                "voice.provider is whisper but faster-whisper is not installed, so "
                "voice notes will have no transcript. Run: uv sync --extra whisper"
            )
    try:
        upload_dir.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        warnings.append(f"uploads dir {upload_dir} is not writable: {e}")
    return warnings


def auth_required(token: str) -> bool:
    return token not in ("", "change-me")
