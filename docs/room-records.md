# Room records

The Rooms API stores work details, shared terminal shortcuts and conversation
history for one owner. A room can start with just a title. A browser can
add a task, research question, live session or first agent in the same
`room_create` request. Saving a room sends nothing to a connector.

## Discover support

Send `rooms_list` on `/ws/ui` with payload `{"features":true}` after welcome.
The `rooms_state` reply includes `rooms` and a `features` array of strings.
Cache the array for this connection. Broadcasts and ordinary list replies
still contain only `rooms`. If the requested array is absent, use the
[original room controls](rooms.md).

The new actions below advertise their exact names. Check `room_update` for
work fields on create and `room_terminal_link` for shared terminals on create.
Two names advertise capabilities only. `room_agent_add_terminal` allows an
optional pin on `room_agent_add`. `room_agent_identity` allows the named
[agent colors and extra icons](agent-options.md) on creation, addition,
owner approval and idle edits.

Every change takes a new UUID `request_id`. Include `room_id` after creation
and `agent_id` when addressing an existing agent. The server replies with
`room_ack` containing `request_id`, `room_id` and, for an agent action or
first agent, `agent_id`. It then broadcasts the snapshot. A refusal returns
`room_error` with `request_id`, `message` and an optional `code`. Show the
message. A retry with the same UUID returns only the original receipt,
even for a refusal, after a restart or after deletion. Request a new list
if a snapshot was missed.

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
Choose `general`, `task`, `research` or `live`. Only `live` requires a
`shared_terminal`. Any purpose can include an `agent` using the
[agent options](agent-options.md) and optional `terminal` pin. The server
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

Agent pins use a session name on the agent's own machine and remain separate
from shared shortcuts. Only the [terminal relay](../specs.md#5-websocket-protocol)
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

Each agent has a separate `paused` flag, initially false. Send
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
accepts only role, icon and color.
