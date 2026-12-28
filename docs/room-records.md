# Room records

The Rooms API stores work details, shared terminal shortcuts and conversation
history for one owner. A room can start with just a title. A browser can
add a task, research question, live session or first agent in the same
`room_create` request. Saving a room or a terminal shortcut alone sends
nothing to a connector. Only an explicit [running session attachment](room-members.md#running-session-enrollment)
asks the selected connector to deliver a membership invitation.

## Discover support

Send `rooms_list` on `/ws/ui` with payload `{"features":true}` after welcome.
The `rooms_state` reply includes `rooms` and a `features` array of strings.
Cache the array for this connection. Broadcasts and ordinary list replies
still contain only `rooms`. If the requested array is absent, use the
[original room controls](rooms.md).

The new actions below advertise their exact names. Check `room_update` for
work fields on create and `room_terminal_link` for shared terminals on create.
Check `room_attach_session` for a running conversation. To create a room,
send only `request_id`, `title` and `attach: {machine, key}` from the
current listing. To [invite it to an existing room](room-members.md#running-session-enrollment),
send `room_session_invite` with `room_id` in place of `title`. Include the
saved shortcut's `agent_id` only to invite that existing terminal agent.
The receipt includes the pending `member_id` and, when the
conversation has a verified terminal, its shortcut's `agent_id`.
Check `room_tabs` for terminal agents and tab pins. Older servers may offer
only `room_agent_add_terminal` for a session-only pin on `room_agent_add`. `room_agent_identity` allows the named
[agent colors and extra icons](agent-options.md) on creation, addition,
owner approval and idle edits.

Every change takes a new UUID `request_id`. Include `room_id` after creation
and `agent_id` when addressing an existing agent. The server replies with
`room_ack` containing `request_id`, `room_id` and, for an agent action or
first agent, `agent_id`. It then broadcasts the snapshot. A refusal returns
`room_error` with `request_id`, `message` and an optional `code`. Show the
message. A retry with the same UUID returns only the original receipt,
even for a refusal. Membership retries also check that the same invitation
still exists in the open room. Request a new list if a snapshot was missed.

## Create and edit

Alongside `id`, `title`, `agents` and `messages`, each room has these fields.
Earlier rooms load with the same defaults.

```json
{
  "purpose": "general",
  "brief": "",
  "source_url": "",
  "machine": "",
  "project": "",
  "intent": "",
  "context": "",
  "now": "",
  "next": "",
  "links": [],
  "outcomes": [],
  "terminals": [],
  "live_source": null,
  "status": "open",
  "revision": 0,
  "read_id": null
}
```

`room_create` requires a title. Its optional `purpose` is fixed at creation.
Choose `general`, `task`, `research` or `live`. A new live room uses a terminal
agent as its first agent. Older clients can still send a `shared_terminal`.
A chat agent uses the [agent options](agent-options.md) and can have a tab
pin. The server
checks each choice and saves the room, agent, shortcuts and receipt in one
SQLite statement. Invalid setup leaves only a refusal receipt.

Send any of these fields at the top level on create. To edit, send
`room_update` with just the fields to change and `expected_revision`
from the displayed room. Send an empty string or array to clear an optional
field. Work text never enters message history or provider context. The
server does not fetch links.

| Field | Accepted value |
|---|---|
| `title` | Up to 160 characters, nonblank after trimming |
| `brief`, `intent`, `context`, `now`, `next` | Plain text up to 4096 characters each. Use `brief` for a research question. |
| `source_url`, `links` | One optional URL and an array of up to 16 URLs. Each requires HTTP or HTTPS and a host, up to 2048 characters. Omit credentials, raw whitespace, controls, backslashes, double quotes and angle brackets. |
| `outcomes` | Up to 16 nonblank strings of up to 1024 characters each |
| `machine`, `project` | Current machine name and optional project alias from its connector. A project needs a machine. When changing machines, choose or clear the project. These defaults never move an existing agent. |

Text fields reject NUL. Edits to unrelated fields still work when a saved
machine goes offline. Invalid choices can give `invalid_room`,
`invalid_project` or `invalid_link`.

An edit, shortcut change or status transition requires the exact integer
`expected_revision` and advances `revision` by one. On `stale_revision`,
refresh and review the proposed change before submitting with a fresh UUID.
Legacy `room_rename` still works without the expected revision and increments
the same counter. Agent actions, messages and read markers leave it alone.

## Room tabs

For a dedicated progress tab, send `zellij_session` on a managed agent
instead of a manual pin. Require `agent_tabs` on the selected machine.
An accepted request records the destination. Wait for `terminal` and
`tab` in the snapshot before opening it. Show any `tab_error` and retry
with the same destination via `room_agent_update` while idle. Send
an empty `zellij_session` to return to per-turn displays.


For `room_create.agent` or the settings in `room_agent_add`, a terminal
agent takes exactly these fields.

```json
{
  "kind": "terminal",
  "name": "Designer",
  "machine": "lab",
  "terminal": "games",
  "tab": {"id": "0123456789abcdef0123456789abcdef", "name": "Designer"}
}
```

Copy both tab fields from the matching session's `room_tabs` in the current
machine list. The agent name can differ from the tab name. The stored
`terminal` is the Zellij session. The agent's `session` field is reserved for
read-only progress. A live room keeps the original pair as `live_source`.
Do not include a shared link with a terminal agent.

A terminal agent reserves its machine, session and exact tab ID and name
across all rooms. A new agent or changed pin targeting that tab gets
`session_in_room`. Removing the terminal agent, moving it to a different
tab or deleting its room releases the tab. Closing the room or revoking
the linked membership keeps it reserved. Chat pins and shared session
links do not reserve tabs.

Use `room_agent_terminal` with `terminal` and `tab` to change the saved
target on the same machine. A terminal agent can be removed. Chat, answers,
provider controls and role edits are refused with `terminal_only`.
With `room_agent_appearance`, use `room_agent_update` with just `icon`,
`color` or both to edit the terminal agent and its linked session.
Only chat agents appear in provider lists for external members and MCP.

The protocol accepts the same two pin fields for a chat agent on create,
add, owner approval or idle `room_agent_update`. The browser creates
managed agents without either field. Use the saved agent's card to
[pin a shortcut](rooms.md#pin-a-live-tab). Clear a chat pin with `terminal: ""`
and no `tab`. Existing session-only pins remain readable. A session name
alone cannot overwrite a scoped pin. For `invalid_tab` or `tab_unavailable`,
refresh the machine list and ask for a new selection. Never use a whole
session as a fallback.

## Shared terminals

A `shared_terminal` is a pair such as `{"machine":"lab","session":"demo"}`.
It becomes an entry in `terminals`. For live rooms, `live_source` keeps the
original pair even when the shortcut changes. For later actions send both
`machine` and `session` directly in the payload with the IDs and revision.

| Action | Behavior |
|---|---|
| `room_terminal_link` | Add a shortcut for a machine with no existing link. |
| `room_terminal_replace` | Replace that machine's current shortcut with the selected session. |
| `room_terminal_unlink` | Remove the exact saved pair, even when offline or exited. |

New links and agent pins require one matching live session on the named
local or SSH connector. Failed listings, duplicate names on one machine,
exited sessions and progress displays are unavailable. Check
`term_machines` for current availability. Handle `terminal_unavailable` or
`terminal_conflict` by reviewing the machine and session together.

Legacy shared links stay separate from agent pins. Only the [terminal relay](../specs.md#5-websocket-protocol)
opens a stream, initially with typing disabled. Saving a shortcut never
attaches, sends keys or changes a process.

## History and read position

| Action | From | To |
|---|---|---|
| `room_close` | open | closed |
| `room_archive` | open or closed | archived |
| `room_restore` | archived | closed |
| `room_reopen` | closed | open |

Close, archive and the separate `room_delete` require zero live runs and
every agent idle, stopped, offline or in error, with no pending question.
Otherwise expect `room_active`. Invalid transitions give `invalid_transition`.
Closed and archived rooms retain members, messages, shortcuts, pauses and
read position. Other changes return `room_closed`. Reopening starts nothing.
The existing browser confirmation for deletion still applies to inactive
history. Only deletion removes the room and its messages.

In an open room, send `room_mark_read` with a retained `message_id` to
advance `read_id` across browsers. An older mark cannot move it backwards.
Unknown or expired targets give `invalid_message`. If the cursor itself
ages out, every retained message is newer. Listing, sending and receiving
messages never mark them read.

## Agent availability and permission

Each chat agent has a separate `paused` flag, initially false. Send
`room_agent_pause` or `room_agent_resume` with just the IDs. A pause blocks
new sends, answers and Start immediately with `agent_paused`. A running
turn can finish and a question stays pending. Resume clears the flag and
sends nothing. Stop still abandons the turn or question, clears pause and
requires Start. Repeated or incompatible pause changes give `invalid_pause`.

To change an idle, unpaused agent's permission, send
`room_agent_permission` with `expected_permission`, the other `permission`
and `confirmed: true` after confirmation. The choices are `read-only`
and `workspace-write`. The server checks the current project, provider and
connector options. It preserves history and the provider session.
Handle `agent_not_idle`, `invalid_permission` and `stale_permission` by
reviewing the current agent before trying again. `room_agent_update`
accepts role, icon, color and optional tab pin changes for idle chat agents.
[Appearance changes](agent-options.md) alone can also apply during a turn.
