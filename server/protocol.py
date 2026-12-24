"""WebSocket frame envelope and message-type constants (see specs.md section 5).

tether does no processing of message text. These are just the typed frames it
moves between UI clients and routine clients.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from typing import Any

# UI client -> server
HELLO = "hello"
USER_MESSAGE = "user_message"
SUBSCRIBE = "subscribe"
CANCEL = "cancel"
REDISPATCH = "redispatch"
HELP_REQUEST = "help_request"
PING = "ping"

# server -> UI client
WELCOME = "welcome"
MESSAGE_APPENDED = "message_appended"
TASK_STATUS = "task_status"
SESSIONS = "sessions"
WIDGETS = "widgets"
HELP_RESULT = "help_result"
ROUTINES = "routines"  # how many routines are listening right now
ERROR = "error"

# routine client -> server
REGISTER = "register"
CLAIM = "claim"
REPLY = "reply"
STATUS = "status"
HEARTBEAT = "heartbeat"

# server -> routine client
REGISTERED = "registered"
TASK_AVAILABLE = "task_available"
CLAIM_RESULT = "claim_result"
REVOKE = "revoke"


# terminals (see server/terminals.py). tether only relays these; a connector on
# each machine does the attaching.
# connector -> server
TERM_REGISTER = "term_register"
TERM_SESSIONS = "term_sessions"
TERM_OUTPUT = "term_output"  # also server -> UI
TERM_CLOSED = "term_closed"  # also server -> UI
TERM_CREATED = "term_created"  # also server -> UI
TERM_CREATE_FAILED = "term_create_failed"  # also server -> UI
# server -> connector
TERM_REGISTERED = "term_registered"
TERM_ATTACH = "term_attach"
TERM_DETACH = "term_detach"
# UI -> server (input, resize and typing are also passed on to the connector)
TERM_LIST = "term_list"
TERM_CREATE = "term_create"  # also server -> connector
TERM_OPEN = "term_open"
TERM_CLOSE = "term_close"
TERM_INPUT = "term_input"
TERM_RESIZE = "term_resize"
TERM_TYPING = "term_typing"
# server -> UI
TERM_MACHINES = "term_machines"
TERM_OPENED = "term_opened"
TERM_ERROR = "term_error"

# The connector reserves these names for read-only agent displays.
PROGRESS_RE = re.compile(r"room-[a-f0-9]{16}")

# One creation request: chosen by the browser on /ws/ui, and by the server for
# the connector.
REQUEST_RE = re.compile(r"[0-9a-f]{32}")
# Why a creation is not confirmed. A session may exist after "unconfirmed".
CREATE_ERRORS = ("refused", "busy", "limit", "failed", "unconfirmed")


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def frame(
    type_: str,
    payload: dict[str, Any] | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    """Build an envelope frame: {type, id, session_id, ts, payload}."""
    return {
        "type": type_,
        "id": str(uuid.uuid4()),
        "session_id": session_id,
        "ts": now_iso(),
        "payload": payload or {},
    }


TERM_PROMPTS = "term_prompts"  # connector snapshot
TERM_ANSWER = "term_answer"  # one UI answer to one connector
