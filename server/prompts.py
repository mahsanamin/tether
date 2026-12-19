"""Closed vocabulary for opt-in Git editor requests. Never relay tool output."""

import re
from typing import Any

QUESTIONS = {
    "commit": ("How should Git proceed with this commit?", ["Write subject", "Cancel"]),
    "subject": ("Enter a public commit subject", []),
    "private": ("Private input required", []),
}


def prompt(data: Any) -> dict | None:
    if not isinstance(data, dict):
        return None
    kind = data.get("kind")
    if not isinstance(kind, str) or kind not in QUESTIONS:
        return None
    result = {"kind": kind}
    for key, pattern in (
        ("session", r"[A-Za-z0-9._][A-Za-z0-9._-]{0,127}"),
        ("pane", r"[0-9]{1,10}"),
        ("generation", r"[0-9a-f]{32}"),
    ):
        value = data.get(key)
        if not isinstance(value, str) or not re.fullmatch(pattern, value):
            return None
        result[key] = value
    question, choices = QUESTIONS[kind]
    return {**result, "question": question, "choices": choices}


def accepts(item: dict, value: Any) -> bool:
    if not isinstance(value, str):
        return False
    if item["kind"] == "subject":
        return 0 < len(value) <= 200 and value.isprintable() and bool(value.strip())
    return value in item["choices"]


def matches(item: dict, request: dict, machine: str) -> bool:
    return (
        request.get("machine") == machine
        and all(request.get(k) == item[k] for k in ("session", "pane", "generation"))
        and accepts(item, request.get("answer"))
    )
