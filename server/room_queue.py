"""Follow-up messages waiting for a busy chat agent. Saved with the room.

Each entry keeps the history that preceded its message, so a later turn never
sees newer posts, even after the message leaves the bounded room history.
Agent records are replaced, never mutated in place, because rooms are staged
with shallow copies.
"""

from __future__ import annotations

from server.room_records import Data, Invalid

LIMIT = 20
HISTORY = 12
ACTIONS = ("room_queue_run", "room_queue_remove")
FAILED = "The last turn failed."
STOPPED = "The agent was stopped."
OFFLINE = "The machine disconnected."
RESTARTED = "Tether restarted."
CLOSED = "The room was closed."
# The target was only away. The last two are refusals saved by older servers.
AWAY = (OFFLINE, RESTARTED, "Machine offline", "Project or provider unavailable")


def history(agent: Data, messages: list[Data], *, waiting: bool = False) -> list[Data]:
    """Recent history for one agent, never including what it has yet to receive.

    A queued entry keeps earlier waiting messages, which run before it.
    """
    start = agent.get("start_from", "recent")
    boundary = agent.get("history_after") if start == "latest" else start
    # Only an existing id can be saved. Once it ages out, everything is newer.
    for i, message in enumerate(messages):
        if message["id"] == boundary:
            messages = messages[i + 1 if start == "latest" else i :]
            break
    skip = set() if waiting else {e["message_id"] for e in agent.get("queue", ())}
    kept = [
        m
        for m in messages
        if m["id"] not in skip and agent["id"] not in m.get("withdrawn", ())
    ]
    return [_item(m) for m in kept[-HISTORY:] if m["text"]]


def _item(message: Data) -> Data:
    return dict(
        id=message["id"],
        author=message["author"],
        text=message["text"][:2000],
        turn=message.get("turn", 0),
    )


def context(items: list[Data]) -> list[Data]:
    return [dict(author=m["author"], text=m["text"]) for m in items]


def add(agent: Data, message_id: str, turn: int, text: str, items: list[Data]) -> None:
    queue = agent.get("queue", [])
    if len(queue) >= LIMIT:
        next_step = (
            "Run or remove a held message, or use Send now."
            if agent.get("queue_hold")
            else "Wait or remove a message."
        )
        raise Invalid(f"The queue is full ({LIMIT} waiting). {next_step}", "queue_full")
    entry = dict(message_id=message_id, turn=turn, text=text, context=items)
    agent["queue"] = [*queue, entry]


def remember(room: Data, turn: int, message: Data) -> None:
    """Give later entries the result of an earlier turn, next to its request."""
    item = _item(message)
    for agent in room["agents"]:
        entries = []
        for entry in agent.get("queue", ()):
            if entry["turn"] > turn:
                items = entry["context"]
                at = next(
                    (i for i, m in enumerate(items) if m["turn"] > turn), len(items)
                )
                items = [*items[:at], item, *items[at:]][-HISTORY:]
                entry = dict(entry, context=items)
            entries.append(entry)
        if entries:
            agent["queue"] = entries


def hold(agent: Data, reason: str, *, wait: bool = False) -> None:
    """Nothing more runs until the owner asks, the target returns or a turn works.

    `wait` marks a refusal by an unavailable target. Losing the connection never
    replaces a stop, a failure or a closed room.
    """
    if not agent.get("queue"):
        return
    if reason in (OFFLINE, RESTARTED) and agent.get("queue_hold") and not away(agent):
        return
    release(agent)
    agent["queue_hold"] = reason
    if wait:
        agent["queue_wait"] = True


def away(agent: Data) -> bool:
    """Held only until the target is ready again."""
    return bool(agent.get("queue_wait")) or agent.get("queue_hold") in AWAY


def recovers(agent: Data) -> bool:
    """A successful new turn also ends a hold left by an earlier failure."""
    return away(agent) or agent.get("queue_hold") == FAILED


def release(agent: Data) -> None:
    agent.pop("queue_hold", None)
    agent.pop("queue_wait", None)


def remove(room: Data, agent: Data, message_id: object) -> None:
    queue = agent.get("queue", [])
    if not any(e["message_id"] == message_id for e in queue):
        raise Invalid("That message is no longer queued.", "stale_request")
    agent["queue"] = [
        dict(e, context=[m for m in e["context"] if m["id"] != message_id])
        for e in queue
        if e["message_id"] != message_id
    ]
    if not agent["queue"]:
        release(agent)
    # Keep the post, marked, so it never reaches this agent as history.
    messages = room["messages"]
    for i, message in enumerate(messages):
        if message["id"] == message_id:
            messages[i] = dict(
                message, withdrawn=[*message.get("withdrawn", ()), agent["id"]]
            )


def public(agent: Data) -> Data:
    """What the owner's browser needs. History snapshots stay on the server."""
    result = {
        k: v
        for k, v in agent.items()
        if k
        not in (
            "resume_id",
            "history_after",
            "_tab_request",
            "turn",
            "queue",
            "queue_wait",
        )
    }
    if away(agent):
        result["queue_away"] = True
    if agent.get("queue"):
        result["queue"] = [
            dict(message_id=e["message_id"], text=e["text"][:200])
            for e in agent["queue"]
        ]
    return result
