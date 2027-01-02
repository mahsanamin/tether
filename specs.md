# tether: Specification (design doc)

See the [milestone history](task-sequence.md), [technology choices](docs/tech-stack.md)
and [contributor guidance](docs/ai-rules/README.md).

Tether is a self-hosted control panel for one trusted operator. The browser
opens on Rooms. The legacy routine path requires explicit opt-in.

- **[Rooms](docs/rooms.md)** stores conversations, notes and posts from
  [invited sessions](docs/room-members.md). The server forwards one turn
  per chat agent explicitly chosen by the owner. Only the connector launches the coding CLI.
  A terminal agent opens an existing Zellij tab for direct interaction.
- **Terminals** opens existing Zellij sessions through a connector on each
  machine. A direct connector can allow shell tabs in those sessions with
  `--allow-new-tabs`. The broader `--allow-new-terminals` permits both tabs
  and new sessions. Adding `--allow-manage-terminals` permits confirmed
  [rename and end requests](docs/terminal-management.md) for new sessions
  whose identity the connector can still verify.
- **Legacy Chat and Taps** create tasks for external routines. A chat session is a
  stored thread. Selecting a terminal does not select a routine.

See the [setup guide](README.md) for a first connection and the
[routine protocol](ROUTINE_PROTOCOL.md) for a worker implementation.

## 1. Principles

- **A pure bridge, no LLM inside.** tether carries messages and media between you
  and routines. It never runs a model to interpret, decide, route, or answer. A
  routine can be a script, a launcher or an external assistant.
- **Separate execution.** In legacy mode the server queues tasks until a routine claims them.
  The shell routine can execute any message it receives.
- **Terminal access.** The connector reports sessions and attaches on behalf
  of the browser. The relay starts each stream with keyboard input disabled.
- **Private access.** Restrict the network path to trusted operators. Token
  checks cover only part of the HTTP API. See section 9.
- **Configurable, not hardcoded.** Voice mode, auth token, upload limits, and
  bind address come from one config file.

## 2. Non-goals (v1)

- **No LLM / intent processing inside tether.** No normalizer, no routing, no
  classification, no summarization-for-meaning. The routine does all of that.
- No action execution inside tether.
- **No chat-platform bridges.** Discord, Telegram, WhatsApp, and similar were
  evaluated and deliberately rejected: routing your messages through a third
  party breaks the private premise (see section 15). The client is ours.
- No multi-user accounts / RBAC (single trusted operator over Tailscale).
- No persistent message broker or distributed deployment.
- No agent orchestration logic. tether does not decide which routine does what;
  the first successful claim wins.

---

## 3. Architecture

```mermaid
graph TD
    subgraph Devices["Your devices: anywhere on Tailscale"]
        UI["Web client<br/>terminals, chat, taps<br/>multiple sessions"]
    end

    subgraph Machine["24/7 Local Machine"]
        subgraph Tether["tether-server: FastAPI, one native process, NO LLM"]
            WS["WebSocket Hub<br/>UI, routines, connectors"]
            HTTP["HTTP: static, health, uploads, history"]
            DB[("SQLite<br/>sessions / messages / tasks / attachments")]
            FILES[("Attachments on disk<br/>images, voice notes")]
        end
        WHISPER["Whisper STT<br/>(optional, media transform only)"]
        R1["Task routine"]
        R2["Terminal connector<br/>Zellij"]
    end

    UI <-->|"WebSocket: messages + live updates"| WS
    UI -.->|"REST: upload media, hydrate history"| HTTP
    WS --> DB
    HTTP --> DB
    HTTP --> FILES
    WS -->|"raw text + media + context"| R1
    R1 <-->|WebSocket| WS
    R2 <-->|"/ws/terminal"| WS
    HTTP -.->|"voice = whisper"| WHISPER

    style WS fill:#1d4ed8, stroke:#1e3a8a, color:#ffffff, stroke-width:2px
    style R1 fill:#1f7a3a, stroke:#0f4d24, color:#ffffff, stroke-width:2px
    style R2 fill:#1f7a3a, stroke:#0f4d24, color:#ffffff, stroke-width:2px
    style DB fill:#334155, stroke:#1e293b, color:#ffffff, stroke-width:2px
    style FILES fill:#334155, stroke:#1e293b, color:#ffffff, stroke-width:2px
```

### Components

| Component | Responsibility |
|---|---|
| **WebSocket Hub** | The core. Maintains two connection registries (UI clients keyed by session, Routine clients keyed by routine id). Routes messages between them, broadcasts task and reply events. |
| **HTTP + static** | Serves the buildless frontend, `/health`, media **uploads/downloads**, and REST endpoints for session list and message history (so a fresh tab can hydrate before the socket connects). |
| **SQLite** | Single source of truth for sessions, messages, tasks, and attachment metadata. Survives restarts. |
| **Attachments on disk** | Image and voice-note bytes stored on the local filesystem; SQLite holds the metadata and path. |
| **Whisper (optional)** | Optional native speech-to-text, used only when `voice = whisper`. A **media transform** (audio to text), never intent. Off by default; the default voice path transcribes client-side. |
| **Terminal relay** | Keeps the zellij session list each `tether-term` connector reports and relays terminal bytes between a browser and that connector. Never starts or attaches a session itself. See section 5. |
| **Routines** | External clients claim tasks and report results. The repository includes an echo example, a shell runner and a session launcher. |

### Tech stack

Pinned in [`docs/tech-stack.md`](./docs/tech-stack.md). In short:

- **Backend:** Python 3.12+, FastAPI + Starlette WebSockets, `aiosqlite`, run with
  `uv`. **No LLM library** in tether.
- **Frontend:** Buildless. Plain HTML/CSS/JS served as static assets, one
  WebSocket connection, the browser MediaRecorder API for voice notes, no npm and
  no build step.
- **Run model:** Native process, **not Docker**. One command via `uv`, kept alive
  as a `launchd` user service on the always-on machine. See section 8.

### Browser navigation

The client reads one validated fragment for the whole page. `#rooms`,
`#terminals`, `#machines`, `#input` and `#chats` select sections.
`#room=<uuid>` and `#room=<uuid>&m=<uuid>` retain their original meaning.
Filters and panels use fixed names. Cards, pending questions, saved tabs
and chats use their existing IDs. For computers, standalone sessions,
progress and Git prompts the browser derives opaque lookup keys from the
identifying fields in the live lists. A key can select only a unique
current match. It carries no authority.

Each user navigation records its final destination once. Initial data,
reconnects and history traversal resolve the current destination without
pushing another entry. Only startup without a fragment uses the last room.
Generated links omit credentials, query parameters and form data.
Following a link or traversing history never submits an action or attaches
a terminal. A document reload can restore a standalone session as described
in section 5.

The [Work panel](docs/rooms.md#catch-up-on-room-work) uses the existing
room destinations `panel=details` for Overview, `panel=links` for Links and
`panel=results` for Outcomes. The browser reads the owner's room snapshot.
It displays `context` as the current summary. When that field is empty, it
shows an attributed excerpt of the latest message. Excerpts, session
statements and reported outcomes never populate the saved fields.

---

## 4. Core flow: message round-trip

```mermaid
sequenceDiagram
    participant U as Web client
    participant S as tether-server (no LLM)
    participant R as Routine

    R->>S: WS connect + register {routine_id, capabilities, token}
    U->>S: POST /upload (optional image / voice note) -> attachment_id
    U->>S: WS user_message {text, attachment_ids, session_id}
    S->>S: persist message + attachments, create task (ready)
    S-->>U: message_appended (echo to all this session's clients)
    S->>R: task_available {task_id, session_id, text, attachments, context}
    R->>S: claim {task_id}
    S-->>U: task_status {claimed by R}
    R->>S: reply {task_id, session_id, content}  (may stream chunks)
    S->>S: persist reply
    S-->>U: message_appended {role: routine, content}
    R->>S: status {task_id, completed}
    S-->>U: task_status {completed}
```

The hub offers a task to connected routines and replays ready tasks on
registration. The first successful claim wins. The server looks up the chat
from the task ID when it receives a reply. Replies to a launch describe the
launch itself. Terminal output follows a separate stream.

## 5. WebSocket protocol

Browsers connect to `/ws/ui`. Connectors use `/ws/terminal`. Invited sessions
use `/ws/room-member`. The optional legacy routine endpoint is `/ws/routine`.

### Rooms

After welcome, `rooms_list` requests a `rooms_state` snapshot. The server
broadcasts changes to connected browsers. Provider resume IDs stay private.
Send `{"features":true}` in the list payload to include the supported
[room record controls](docs/room-records.md) in that reply. Ordinary
lists and broadcasts retain the `{rooms}` payload.

- `room_create` takes a `title` and optional purpose, work details,
  `member` invitation and `agent`. A live room starts with a terminal agent
  and remembers its original machine and session. The compatibility form
  accepts `shared_terminal` in place of a terminal agent.
  Chat agents take `name`, `machine`, `project`, `provider`, optional `model`,
  `permission`, `claude_profile`, `role`, `icon`, `color`, `start_from` and an
  optional `terminal` with `tab` on that same machine.
  The server checks machine choices against live connectors and saves
  setup and receipt together. If any check fails it saves no room. The ack
  carries `room_id`, plus `agent_id` and `member_id` when applicable.
  Creation sends nothing to the connector.
- `room_update` edits the title and work details. It requires the current
  `expected_revision`, as do shared terminal changes and room transitions.
  Existing clients can still send `room_rename` with just the title and IDs.
  `room_mark_read` advances a shared cursor to a retained message.
- `room_close` and `room_archive` require inactive agents and zero runs.
  Closed and archived rooms preserve history and reject edits and turns.
  `room_restore` returns an archive to closed. `room_reopen` opens a closed
  room. Neither starts an agent or attaches a terminal.
- With the `room_tabs` feature, `room_create.agent` and `room_agent_add`
  accept a [terminal agent](docs/room-records.md#room-tabs) with exactly
  `{kind:"terminal", name, machine, terminal, tab}`. The name identifies
  the member. The machine, session name in `terminal` and exact `tab` identify
  its process. No project, provider or permission is implied. Only removal
  and `room_agent_terminal` retargeting change the terminal agent. Its
  optional chat participant has a separate scoped member ID. The terminal
  never receives chat, provider controls or external member requests.
  A terminal agent reserves its exact machine, session, tab ID and tab name
  across all rooms, regardless of room or invitation state. The relay
  rejects a new agent or changed pin targeting a reserved tab under the room
  lock with `session_in_room`. A chat pin alone does not reserve a tab.
- For a chat agent, `room_agent_add` selects a connector and project.
  The browser shows the first saved agent tab's Zellij session for
  context and suggests its machine. A single project alias appears as
  the configured workspace. Multiple aliases require a choice unless a
  valid room default or copied setting supplies one. Managed creation,
  duplication, copying and request approval omit `terminal` and `tab`.
  On machines reporting `agent_tabs`, a managed agent can specify the name
  of a live `zellij_session` for a dedicated progress tab. The connector
  creates and verifies a fresh tab and reports its exact address. The
  browser suggests the room's first linked session on the chosen computer.
  Without a destination each turn has a temporary progress display.
  A manual pin is only a shortcut. The browser shows
  the new agent in chat after the receipt and room snapshot, keeping
  any existing draft addressed as before.
  Duplicating an agent copies its choices into a new add request. Each
  addition gets a fresh agent ID, history boundary and provider session.
  `room_agent_update` accepts `room_id`, `agent_id` and at least one of
  `role`, `icon`, `color`, `zellij_session` and a tab pin while the agent is idle. Empty strings
  clear those fields. Use `terminal: ""` without a tab to unpin.
  The owner feature `room_agent_identity` enables named colors and the
  additional icons. Trait presets fill in the editable role and icon locally.
  With `room_agent_appearance`, icon and color alone can change while
  busy or on terminal agents. Joined sessions can edit their own appearance
  through [member commands](docs/room-members.md#member-appearance).
  See [Agent options](docs/agent-options.md) for field limits and errors.
  `room_agent_terminal` pins or clears a chat agent's Zellij shortcut.
  Legacy session-only links survive loading. A name alone cannot replace a
  verified tab. A terminal agent always requires a verified tab.
  `room_agent_stop` and `room_agent_start` control availability.
  `room_agent_pause` blocks new turns without interrupting a run or losing a
  question. `room_agent_resume` releases that block. `room_agent_permission`
  requires an idle, unpaused agent, explicit confirmation and the expected
  prior permission.
- `room_agent_remove` takes `room_id` and `agent_id` and preserves prior messages.
  `room_delete` takes `room_id` and removes the room with its message history.
  Both reject active turns, pending questions and unconfirmed delivery.
  Replaying a request ID returns its saved receipt even after deletion.
- With the `room_queue` feature, `room_send` and `room_send_many` accept a
  working agent, or one that already has queued messages. The message is
  posted and acknowledged at once and saved in the agent's queue, at most 20.
  Paused, stopped and unconfirmed agents still refuse. The owner `rooms_state`
  gives each agent `queue` (`message_id` and a 200 character `text` preview,
  in order) and `queue_hold`. Messages carry `turn`, the receipt number that a
  reply shares with its request, and `withdrawn`, the agent IDs it was removed
  for. History snapshots are never published.
  Each entry keeps the history that preceded it and gains only the results of
  earlier turns, so later posts never enter its prompt. The server sends the
  head after an `idle` result without a question, or on `room_agent_resume`.
  It saves the entry's removal before writing `room_run`, so a lost write
  leaves the turn unconfirmed and is never repeated. An error, stop,
  disconnect, restart, close or unavailable machine holds the queue.
  `room_queue_run` (`room_id`, `agent_id`) releases it.
  Disconnect, restart and unavailable target holds also end by themselves: on
  connector registration or a session report the server starts the head of
  each ready agent, once. `rooms_state` marks these holds `queue_away`. A
  successful `idle` result ends them and a failure hold. Stop and closed room
  holds need the owner. Pause, a question, a closed room and unconfirmed
  delivery start nothing.
  With the `room_send_now` feature, `send_now: true` on `room_send` or
  `room_send_many` starts the new message beside a held queue. The held
  entries and their order do not change and stay out of that turn's history.
  `queue_hold` does not change until the turn's result. Every chosen agent starts now or the whole request is
  refused: paused, stopped, unconfirmed, offline, busy, `question` or a queue
  that is not held. It never falls back to queueing. Without the field,
  behavior is unchanged, so older clients keep working.
  `room_queue_remove` also takes `message_id`. `room_answer` runs ahead of the
  queue. A queued agent refuses removal, permission changes and
  `room_agent_update` for anything but icon and color. `room_agent_terminal`
  can still change its tab shortcut.
- `room_send` targets one chat agent. `room_answer` also checks the question ID.
  A mutation carries a request UUID and receives `room_ack` or `room_error`.
  A managed agent may prepend an [appearance line](docs/agent-options.md)
  to a final reply. Only its own icon and color can change.
  After removing a valid line, a final reply beginning with `[NEEDS_INPUT]` and a nonempty question
  makes the connector set `needs_input` on the result. **Needs input**
  counts open rooms' chat agents in `question` state with a question,
  plus current Git editor prompts. A `waiting` run is still active.
- With the `room_send_many` feature, the owner can send a single message
  to multiple recipients. The browser resolves consecutive leading names
  against the current room before adding a quote. It sends `room_id`,
  `request_id`, two or more distinct ordered `recipient_ids` and the remaining
  `text`. The server checks every ID, including joined session access,
  before posting or dispatching. A terminal ID alone is never a recipient.
  The owner message has `agent_id: null`, `recipient_ids` and the canonical
  names prefixed to its text. Joined sessions can read it as usual.
  Each selected managed agent receives the same body with its own project,
  history boundary, permissions and run ID. No reply starts another turn.
  The server reserves one receipt and all pending turns before dispatch.
  Acknowledgements include `room_id`, `request_id`, `message_id` and
  `recipient_ids`. A partial delivery returns `run_unconfirmed` with the
  affected `uncertain_ids`. Repeating the request never replays a turn.
- The server sends `room_run` or `room_cancel` to the chosen connector.
  A run includes a nonempty `role` or `claude_profile` only on a connector
  advertising `agent_options: true`. The relay selects `context` using
  `start_from`. The icon, color and history boundary stay with the room.
  A `room_event` must match the active socket, agent and run ID. Only the
  connector launches the coding CLI. See [Rooms](docs/rooms.md).
- An `idle` result may carry a [usage object](docs/agent-options.md#last-reply-usage).
  The relay validates it for the selected provider only when accepting a
  reply or question. It copies the reply's `id` and UTC `at` into
  `agent.usage.message_id` and `agent.usage.at` in the owner `rooms_state`.
  Measurements stay out of messages, member responses and future runs.
  Older connectors can omit the field and older relays ignore it.

### Room members

Discover the [member protocol](docs/room-members.md) with `rooms_list`
and `{"features":true,"members":true}`. An owner can write `room_note`
without a recipient. With owner authentication enabled, the owner can
invite or revoke a session, appoint one joined member as lead and review
pending suggestions. Approval requires an explicit agent configuration
and runs the same checks as adding an agent. It never starts a turn.

The owner can also [invite a running session](docs/room-members.md#running-session-enrollment)
with `room_session_invite` for a verified terminal tab. Verified Tailscale
Serve login or app token authentication enables membership. Both browser
origins use the configured Serve host for the native CLI. With Serve alone,
the inviting login and matching tab allow a direct join. The optional
[`server.tailscale.shared_owner_join`](docs/setup.md#join-a-running-session-with-two-owner-logins)
also permits the other of exactly two allowed logins for a verified
running attachment with the same conversation and exact live tab.
Subsequent sockets require the joining login and key. Different logins
are refused in all other session claims. If the CLI reports a null tab ID
or an app token is active, the owner compares codes and confirms with
`room_session_confirm`. A mismatched tab ID is refused. The public tab ID
cannot authenticate a client. The copyable prompt
contains no credential. The CLI generates and keeps the scoped key locally.
After the member actually joins, `room_member_message` posts an owner
@mention with a stable `recipient_id`. A group post uses `recipient_ids` instead.
Neither enrollment nor addressing a joined session opens a stream or
launches a process for that session.

The owner UI [shows activity](docs/rooms.md#join-room-from-a-running-session)
for the latest addressed post per joined member in an open room. A later
member post with the matching `author_id` clears it. The browser compares
the member's `read_id` with the addressed post in retained message order.
After pickup it shows **Picked up** for the first 30 seconds after sending,
then **Awaiting reply**. Only a tracked managed turn shows **Working**.
A provider's busy signal, an open wait and a read cursor cannot establish
that a joined session is acting on a particular post. A missing machine shows **Machine offline**.
The browser clears activity on disconnect and recomputes it from fresh
snapshots. Each post expires from this display after 15 minutes.

With `room_attach_session` advertised, New room and Add agent share a search
and review for verified running conversations across machines. The Zellij
session selector identifies a session by machine and name. Add agent
initially selects the first saved agent tab's session when present. The
machine filter limits both the session menu and All sessions, including
tabless threads. All machines restores the global conversation list.
A specific session lists its tabs in Zellij order. Reserved tabs show a
status and cannot be invited twice. If the connector identifies the app
without a verified conversation, an explicit action saves the tab and
opens the manual invitation flow. Only verified conversations use direct
delivery. The global list excludes reserved or invited conversations. Add agent retains status and actions for
members in the current room. Matches use the conversation ID or the exact
terminal agent tab. Reviewing and refreshing only read state.

`room_create` takes `title` and `attach: {machine, key}`. In an existing
open room, `room_session_invite` takes `room_id` and the same `attach`.
Only an explicit `agent_id` can invite a saved terminal agent in this room.
It must match the verified machine, session and tab. For an unused tab
the server creates a shortcut with the same alias as the new member.
Both the server and connector derive that alias from the verified tab
name and numeric slot, following the [member name rules](docs/room-members.md#running-session-enrollment).
Tabless Codex threads use the provider name and get no shortcut.
Both requests require the owner and save a pending member
with the receipt before notifying the connector once. The browser selects
room chat. Only the separate Terminal only option opens a tab on save.
A CLI claim must still match the selected conversation.
An unused invitation times out after 15 minutes. With `room_session_rejoin`,
`room_session_invite` takes `replace` to renew it with the same name, app and
history boundary and a new member ID. See
[the member protocol](docs/room-members.md#running-session-enrollment).
Only a successful `room_join` enables messaging. A connector result, a
comparison code or a saved shortcut alone leaves the invitation pending.

The separate member socket accepts `room_join` with a room ID, member ID
and invitation secret. It receives no UI broadcasts. The session can
read bounded history, list public agent status, post as itself, suggest
an agent for review and leave. The lead can use `room_pause` on one
managed agent at a time. A current turn can finish. Only the owner can
resume it. Closing or archiving a room disconnects members. Access,
including lead permission, is checked before replaying a mutation.

The private `room_join` acknowledgement includes `wait_status: true` in
the `room_ack` payload. Only that literal boolean on this connection
enables a client to include `wait_mode` on its existing `room_read`
requests during a wait. The only valid values are `"all"` and
`"mentions"`. A successful read sets the connection's mode or clears it
when omitted. A refused read changes neither the mode nor the cursor.
This adds no requests or message filtering.

Only authenticated owner browsers receive `room.member_waits` in
`rooms_state`. Each entry has `member_id` and `mode`. A member appears
once if any connection reports a wait. An `"all"` wait takes precedence
over `"mentions"`. An empty list means no reported waits. An absent field
means unknown. A report describes a request on an open connection and
proves nothing about agent activity or delivery. It lives only in memory
and ends on disconnect, loss of access or server restart.

Each room in an owner `rooms_state` also has two lists that no member reply
or prompt includes. Older rooms start with an empty decision history.

- `agent_decisions` keeps the last 50 resolved suggestions, oldest first.
  Each has the request `id`, `decision`, time `at`, `member_id`,
  `member_name`, `suggested_name` and `suggested_provider`. An `approved`
  entry adds the created `agent` with its `id`, `name` and `provider`.
  `rejected` means the owner declined. `withdrawn` means the requester's
  access ended first, with `withdrawn_by` set to `revocation` or `departure`.
  The history is saved in the room snapshot in the same statement as the
  change and its receipt. It omits the reason and all other settings.
  `agent_requests` remains the list of pending requests.
- `member_progress` has one entry per joined member with `member_id`,
  `unread` and `oldest_unread_id`, null when nothing is unread. It counts
  retained messages from others within that member's history boundary and
  after its saved cursor. An expired cursor counts from the first visible
  message, as `room_read` does. The server calculates this for each snapshot.
  It does not show that anyone read a message or that a session is online.

### Room files

A configured owner token or verified Tailscale owner login enables
`room_files` and `room_file_limits` in a requested feature list. An
explicit multipart HTTP post appends one owner note with an optional
caption. Up to five files share a 25 MiB limit. A lower `uploads.max_mb`
applies both per file and to the combined note. Only an authenticated owner
can preview, download or remove files. See the [room file protocol](docs/room-files.md)
for the request fields, retry rules and visibility of each message.
Posting a file sends no turn, task or terminal input.

With `room_artifacts`, the owner may also supply one local file for a
matching HTTPS link in an agent or joined session message. The relay
never fetches a link. It stores the file with that message under the
existing file policy and returns its descriptor and `source_url` only
in the owner snapshot's `artifacts` list. Linked APKs are download only.
Work can show a direct Android build link as a reported outcome without
modifying the saved plan or sending anything to the agent.

The following message, media and routine examples describe legacy mode.

### Envelope

Every frame is JSON:

```json
{ "type": "user_message", "id": "<uuid>", "session_id": "<uuid|null>", "ts": "<iso8601>", "payload": { } }
```

### Legacy Chat media upload (HTTP)

`POST /upload` (multipart) stores an image, voice note, or file and returns
`{ attachment_id, kind, mime, bytes, filename? }`. The browser uploads one
file per request with `kind=file` for the picker, including still photos.
The server checks names and contents, processes detected images and
reserves `kind=audio` for voice recording. New documents get a safe
display filename. `GET /attachment/{id}` serves them as octet-stream
attachments with sniffing disabled. Uploading does not send a message.
An explicit `user_message` supplies the selected IDs.

All file inputs are capped at 25 MiB or the lower `uploads.max_mb` value.
The HTTP body allowance adds 64 KiB for Chat multipart fields or 256 KiB
for Room fields and captions. A proxy limit of 26 MiB covers both.

### UI client to server

| type | payload | meaning |
|---|---|---|
| `hello` | `{ token, session_id? }` | authenticate, optionally subscribe to a session |
| `user_message` | `{ text, attachment_ids[] }` | a new message (text, voice, images or files) |
| `subscribe` | `{ session_id }` | switch the live feed to another session |
| `cancel` | `{ task_id }` | abort an in-flight task |
| `ping` | `{}` | check the admitted UI connection |

### Server to UI client

| type | payload | meaning |
|---|---|---|
| `welcome` | `{ legacy, terminals, pairing? }` plus `session_id, sessions[], voice, widgets[], routines, upload_bytes` in legacy mode | accepted, here is your context (`routines` is `{ count, names[] }`, `terminals` is the `term_machines` list) |
| `pong` | `{}` | reply only to the admitted UI that sent `ping` |
| `routines` | `{ count, names[] }` | the routines listening right now changed (one registered or left) |
| `message_appended` | `{ message_id, role, content, attachments[], ts }` | a user or routine message landed in the session |
| `task_status` | `{ task_id, state, claimed_by? }` | lifecycle update for a task |
| `error` | `{ code, message }` | rejected frame or server error |

The visible browser allows 15 seconds to connect and receive `welcome`.
It probes 20 seconds after each successful check and 250 ms after returning
to the foreground, restoring a cached page or coming online. It waits eight
seconds for `pong`. For older relays, a socket that has never returned
`pong` gets five more seconds for `term_list` to return `term_machines`.
On failure the browser retires the socket without waiting for a close
event. Retries start at 1.5 seconds and double up to 15 seconds until
`welcome`. Checks pause while hidden. A missing initial `rooms_state`
retries only the read every 15 seconds while visible.

### Routine client to server

When authentication is enabled, every routine frame needs `payload.token`,
including claims, replies, status updates and heartbeats.

| type | payload | meaning |
|---|---|---|
| `register` | `{ token, routine_id, name, capabilities[], commands[]? }` | announce identity and what it can do; optional `commands[]` is the command surface it can run (files + shell functions + aliases), served to the `/c` picker |
| `claim` | `{ task_id }` | take ownership of a ready task |
| `reply` | `{ task_id, session_id, content, final? }` | send a result chunk or final answer |
| `status` | `{ task_id, state }` | report `running` / `completed` / `failed` |
| `heartbeat` | `{}` | liveness |

### Server to routine client

| type | payload | meaning |
|---|---|---|
| `registered` | `{ ok, since }` | registration accepted |
| `task_available` | `{ task_id, session_id, text, attachments[], context[] }` | a task is ready: the raw message, its media (urls + transcript), and recent session history |
| `claim_result` | `{ task_id, granted }` | claim accepted or lost to another routine |
| `revoke` | `{ task_id, reason }` | task pulled back (e.g. cancelled, or claimed routine died) |

`attachments[]` entries look like `{ id, kind, mime, url, path, transcript?, filename? }`.
`url` is for browser display; `path` is the **real host filesystem path** so a
host-native routine can open the file directly, with no HTTP fetch and no
container path translation. Images are read natively by a multimodal routine;
voice notes carry both the audio and the text `transcript`.

### Optional SSH pairing

One local manager runs outside the server. It connects directly over
loopback to `/ws/terminal`. It must present the usual connector token and
a separate random capability, even when a private proxy handles user
authentication. The manager creates the capability beside the database
as `<TETHER_DB>.pair-token` with mode 0600. The relay accepts only a regular,
single-link file owned by its user. It rejects browser origins on manager
and managed bridge registrations.

| Direction | Type | Payload |
| --- | --- | --- |
| Manager to relay, first frame | `pair_manager` | `{ token, capability, machines[] }` |
| Relay to manager | `pair_registered` | `{ ticket }` |
| Manager to relay | `pair_state` | `{ machines[] }` |
| Relay to owner UI, also in `welcome.pairing` | `pair_state` | `{ enabled, machines[] }` |
| Owner UI through relay to manager | `pair_prepare` | `{ request, machine, host, port, projects[], claude_profiles[], create, manage }` |
| Manager through relay to requester | `pair_ready` | `{ request, id, key }` |
| Owner UI through relay to manager | `pair_connect` | `{ request, id, result }` |
| Owner UI through relay to manager | `pair_forget` | `{ request, id, machine }` |
| Manager through relay to requester | `pair_ack` | `{ request, id }` |
| Relay or manager to requester | `pair_error` | `{ request, code }` |

Requests and pairing IDs are 32 lowercase hex digits. Only admitted owner
sockets can request changes. The relay replaces request IDs in transit and
routes each reply to its requester. It allows one outstanding change per UI,
32 in total, for 20 seconds. A timeout or manager disconnect leaves the
change unconfirmed. Nothing replays it. Both ends validate exact payload
fields, names, DNS or IP destinations, ports from 1 to 65535, aliases and
boolean permissions. Management requires creation.

Preparing generates one dedicated Ed25519 key pair. Only the public key
returns to the browser. The browser builds a pinned, isolated installation
command for the target account. Paths appear only in this command and on
that computer. The target's [restricted authorized key](https://man.openbsd.org/sshd.8#AUTHORIZED_KEYS_FILE_FORMAT)
forces a fixed connector entry point which accepts only the literal
`tether-connect-v1` request. The operator copies `tether1 ID USER ssh-ed25519 BASE64`
from the target. Connect pins that host key before the first SSH attempt.
The manager uses an isolated identity and known hosts file, with strict
host checking and no personal SSH config, agent, forwarding or password.
The remote connector speaks the terminal protocol over standard I/O.

The manager saves up to 32 setups in a private directory. It resumes each
confirmed setup independently, retrying with delays of 1 to 30 seconds.
The relay keeps only public rows `{ id, machine, host, port, status }` in
memory. It marks them offline on manager disconnect. A managed bridge adds
`pair_id` and the current manager's private `pair_ticket` to its local
`term_register`. The ticket expires on manager disconnect. Only `pair_id`
appears in `term_machines`. The UI checks the live SSH registration and
session report before showing **Online**. Forget stops one bridge and
removes its local identity. [Remote revocation](docs/rooms.md#keep-a-computer-connected)
is a separate action on the target.

### Terminal relay (`/ws/terminal` and `term_*` frames)

The Terminals view shows zellij sessions from every connected machine. The work is
done by `tether-term`, a connector process that runs on each machine as the user,
connects directly or through an SSH bridge to `/ws/terminal`, and lists its
Zellij sessions. It uses a PTY for whole sessions and the local Zellij socket
for scoped tabs. The server keeps the list and relays bytes between a browser and the
connector that owns the session. The connector requires explicit permission
for new shell tabs, new sessions and management. Output is base64 text.
A PTY returns a repaint in small pieces, so the connector sends each repaint in
one output frame where it fits. To get repaint markers from Zellij it writes one
fixed reply to the synchronized output question in the `zellij attach` client's
startup handshake, also on view-only streams. No pane receives it. An
unfinished repaint is released after 0.5 seconds or 128 KiB.
Every stream starts with typing off. Only a `term_typing` request can enable
input for that stream.

| direction | type | payload | meaning |
|---|---|---|---|
| connector to server | `term_register` | `{ token, machine, backend?, create?, create_tabs?, manage?, photos?, terminal_files?, room_tabs?, session_catalog?, transport?, projects?, providers?, provider_status?, agent_options?, claude_profiles?, pair_id?, pair_ticket? }` | the connector uses the routine token rule. `create`, `create_tabs`, `manage`, `photos`, `room_tabs` and `session_catalog` are separate offers |
| connector to server | `term_sessions` | `{ sessions[], conversations?, error?, managed_request?, tab_request? }` | each session has `{ name, tabs[], exited, created, manage_id?, room_tabs?, session_tabs?, tab_reasons?, tab_providers? }`. Management and tab creation results follow their tagged lists |
| connector to server | `term_output` | `{ stream, data }` | bytes from an attached session |
| connector to server | `term_closed` | `{ stream, reason? }` | the attachment ended |
| connector to server | `term_created` | `{ request, session }` | a new session is running and listed |
| connector to server | `term_create_failed` | `{ request, code }` | no new session is confirmed |
| server to connector | `term_create` | `{ request }` | start one new session; `request` is chosen by the server |
| server to connector | `term_registered` | `{ ok, generation?, photos?, terminal_files?, room_tabs?, create_tabs?, session_catalog?, session_origin? }` | registration accepted. Only management registrations get a generation |
| server to connector | `term_session_invite` | `{ room_id, member_id, key, slot? }` | send one fixed enrollment invitation to the exact live provider. Optional numeric slot disambiguates the locally derived tab or provider alias |
| connector to server | `term_session_result` | `{ room_id, member_id, key, status }` | `requested` or `failed` for this connector's pending invitation |
| server to connector | `term_attach` / `term_detach` | `{ stream, session, cols, rows, manage_id?, viewer? }` / `{ stream }` | open or close an attachment |
| server to connector | `term_attach_tab` | `{ stream, session, tab, cols, rows, manage_id?, standalone? }` | verify a scoped tab before use |
| connector to server | `term_tab_ready` | `{ stream, session, tab }` | exact checked target, required before output |
| server to connector | `term_input` / `term_resize` / `term_typing` | `{ stream, data }` / `{ stream, cols, rows }` / `{ stream, on }` | keys, size, and whether keys are allowed |
| UI to server | `term_list` | `{}` | ask for the machine list again |
| UI to server | `term_create` | `{ machine, request }` | ask one machine for a new session; `request` is 32 random hex digits |
| UI to server to connector | `term_create_tab` | `{ request, machine, session, stream }` | request one shell tab on an open standalone stream. The relay substitutes its own request ID |
| connector to server to UI | `term_tab_created` | `{ request, machine, session, stream, tab }` | exact verified target after a fresh list. The relay restores the browser request ID |
| connector to server | `term_tab_create_failed` | `{ request, code }` | refused or unconfirmed |
| server to UI | `term_tab_create_failed` | `{ request, machine, session, stream, code, message }` | fixed explanation for the requester |
| UI to server | `term_open` / `term_close` | `{ machine, session, cols, rows, generation?, manage_id?, photo_epoch?, viewer? }` / `{ stream }` | open a reported session or detach a stream |
| UI to server | `term_open_tab` | `{ machine, session, tab, cols, rows, generation?, manage_id?, standalone? }` | open only a verified tab |
| UI to server to connector | `term_photo` | `{ request, machine, session, stream, offset, size, data, filename?, mime? }` | one base64 chunk. The relay adds `extension` and `expires` on the connector hop |
| server to UI | `term_photo_next` | `{ request, stream, offset }` | send the next chunk at this byte offset |
| connector to server to UI | `term_photo_ready` | `{ request, machine, session, stream, path }` | the relay adds `expires` to the private acknowledgement |
| connector to server | `term_photo_failed` | `{ request, machine, session, stream }` | the computer could not confirm storage |
| server to UI | `term_photo_failed` | `{ request, code, message }` | fixed explanation for the requesting browser |
| UI to server to connector | `term_manage` | `{ request, machine, generation, action, session, manage_id, confirm, new_name? }` | `rename` requires `new_name`. `end` forbids it. `confirm` repeats `{ session, manage_id }` |
| connector to server to UI | `term_managed` | `{ request, machine, generation, action, session, manage_id, new_name? }` | confirmed against the refreshed session list, only for the requester |
| connector to server | `term_manage_failed` | `{ request, code }` | refused or uncertain outcome |
| server to UI | `term_manage_failed` | `{ request, machine, code, message }` | fixed explanation for the requester |
| UI to server | `term_input` / `term_resize` / `term_typing` | as above | forwarded to the owning connector |
| connector to server | `term_prompts` | `{ prompts[] }` | [Git editor](docs/needs-input.md) snapshot for live panes |
| UI to server to connector | `term_answer` | `{ machine, session, pane, generation, answer }` | one answer for a current prompt |
| server to UI | `term_machines` | `{ machines[] }` | machines and their sessions changed (also in `welcome.terminals`) |
| server to UI | `term_opened` / `term_output` / `term_closed` | `{ stream, machine, session, tab? }` / `{ stream, data }` / `{ stream, reason }` | stream lifecycle and bytes |
| server to UI | `term_created` | `{ request, machine, session }` | the session this browser asked for can be opened |
| server to UI | `term_create_failed` | `{ request, machine, code, message }` | the request was refused or is not confirmed |
| server to UI | `term_error` | `{ message }` | an open was refused (unknown session, too many open) |

Limits: four open streams per browser, 16K characters per input frame, 256K per
output frame. A browser can only open a session its machine reported, and only
the owning connector can write to a stream. One socket registers one machine, and the first frame on
`/ws/terminal` must be `term_register` or the separate `pair_manager`
registration within 10 seconds. If a browser falls more
than 64 output frames behind, its stream is closed so other streams keep moving;
the connector stops reading a session while its own send queue is full.

**Git editor reporting.** The first `term_prompts` snapshot, even an empty
one, sets `monitored` for that connector registration. The UI shows which
computers report, which have reporting off and which lack a usable report.
The relay keeps prompts only for live sessions on each session report.
An editor retired between identical polls forces a new session report so
reusing the name cannot revive the old question.

**Standalone sessions.** The picker shows one computer at a time, with eight
sessions per page. Search and starred results span computers and include
the computer name. Computer controls appear in the sidebar or above the
picker on phones. Each computer has a separate link to its details.
**Switch session** or **All sessions** in the viewer detaches the stream
and clears the picker filters. The browser remembers the chosen
computer locally. This preference can preselect an eligible computer in
the creation dialog. It never attaches a session or submits a request.

The sidebar starts with Starred: only explicit stars, across computers, in the order they
were added, with **All sessions** in the same group while a session is open.
Pending questions follow and Computers come last. Keyboard focus follows that
order. An unavailable or exited star keeps its place without a link.
Inventory updates add nothing to the sidebar, and it has no current, recent
or suggested sessions. With no stars it says so. The browser remembers the
six most recent successful choices in `localStorage`, keyed by computer and
session. The horizontal **Recent** list above the picker and in the viewer
heading includes stars, omits unavailable sessions and agent progress and
skips the current session. A recent link replaces the current stream and
keeps full screen.

While a session is open the heading has its star (inside **More** up to
720 px) and the sidebar keeps the computer list below the stars. Choosing a computer detaches
and lists its sessions. Choosing the current session in the sidebar leaves
the stream and its typing state alone. Git prompt cards remain available in
both views.
Fresh links and history traversal preview the selected session. **Open**
requires a unique live match and uses the same typing preference as the picker.

Only an actual reload of a validated `#terminals&session=<key>` address
can reopen a standalone session without a click. The browser waits for
visibility, a fresh room snapshot and a unique running match in the live
inventory. A missing computer or an outstanding first report can arrive
late. A reported removal, exit, replacement, pending change, ambiguous match
or progress display cancels the return, as does navigating away. The URL
stays unchanged. Neither the recent list nor browser storage chooses a
destination.

**Returning to a Zellij tab.** A browser page sends a random 32-hex-digit
`viewer` only for a selected running standalone session. A reload can
reuse it from `sessionStorage`. A new page gets its own ID, even when it
inherits a copy of that storage. The ID grants no permissions. Each
connector keeps up to 256 selections in memory by viewer and session.

On Zellij 0.43.1, 0.46.1 and 0.46.2, the connector takes a native client and
layout snapshot before detaching the PTY. It identifies the client by
the single disappearance from `ListClients`. On reattachment, the connector
checks the live socket, pane, tab name and native tab ID where available.
Standalone sessions allow equal titles. Room tabs keep their own
unique-name check.

The connector gives the returning CLI a private temporary Unix socket
to set the pane on that client's `AttachClient` request. The CLI still
handles keys and mouse events. A different focus with other viewers
requires evidence of independent tabs on the same socket. The connector
admits output and input only after verifying the new client. If capture
or restoration is uncertain, it closes that stream and clears the
selection. The next explicit open starts fresh.

When the page hides, a verified standalone stream with completed output
keeps its client, size and parser for 15 minutes on a desktop with a fine
pointer and hover above 720 px, or 5 seconds elsewhere. This limits how
long a phone constrains another viewer. The browser immediately disables
input, revokes any typing grant and discards pending gestures and paste
previews. Output continues. A visible return within that time checks the
live target before restoring the typing choice on the same stream.
Expiry releases the stream for the usual verified return. The browser
also checks the deadline on return in case background timers were frozen.
Disconnects, page navigation, room views and unconfirmed opens bypass
the grace period.

**Standalone Tabs.** A running standalone viewer offers a filterable list
inside its full screen boundary. A connector that negotiated `room_tabs`
can also report `session_tabs` in visual order. The complete list must
match `tabs` position by position, with 1 to 200 entries. Each entry is
an exact `{name, id}` or a display-only `{name}`. IDs are unique within
the list and bind the same live socket, tab and pane as a room target.
Titles may repeat. The connector reconciles the live names with the
metadata positions and omits whole sets when the SSH report would be
too large. Neither row numbers nor titles alone can address a tab.
Optional `tab_reasons` aligns with this list. Only disabled rows can have
a reason (`held`, `exited`, `floating`, `split` or `synchronized`). Other
entries are null. Reasons are display hints and grant no access.

Only `standalone: true` on both scoped open and attach selects this list.
When the list is absent, the picker can use the existing `room_tabs`
entries and omit the flag. Room pins and agents always use that original
list, which still requires unique titles and at most 50 tab names.
Both routes require matching `term_tab_ready` and `term_opened` replies,
with no `viewer` on a scoped attach. A removed or changed target ends
the stream. When a report temporarily omits tab IDs, the standalone
viewer pauses and waits for the exact target to return. A reported
replacement or disabled target cancels automatic return. The browser
never substitutes a different tab or sends navigation keys.

On 0.43.1, cached layout dimensions can lag a resize. After verifying
the target, the standalone connector uses the height of a complete native
redraw to exclude Zellij's bars from that redraw and subsequent updates.
Another viewer can limit the actual height. A cursor move alone cannot
expand the visible region. Terminal clear sequences still pass through.

The page remembers confirmed choices per computer, registration and
session. Reload carries the tab ID in the one-use viewer record and
requires a fresh match. **Show full session** clears the choice and
explicitly opens the ordinary viewer. Both directions keep full screen,
clear unsent text and preserve the current typing choice after verification.
An explicit typing choice stays local to the active session in this
browser tab and does not change the browser preference.

**Typing choices.** The browser keeps each explicit on or off choice for one
verified target: computer, session, managed identity, connector generation,
pairing ID, photo epoch, transport and selected Zellij tab ID. It is held in
memory and in `sessionStorage` bound to the viewer ID, so a reload keeps it
and a new or copied browser tab does not. An "on" choice is removed when a
report shows the session ended, the registration or identity changed or the
exact tab gone. An incomplete report removes nothing. An "off" choice is
kept, and it also declines the typing default for other views of the same
session. Only an ordinary standalone session or a room tab can store a
choice. Git prompt inspections, photo attachments, pane previews and resumed
sessions cannot. The button reads **Typing off**, **Typing on** or **Typing
paused**. Selecting a paused button stores "off".

**New tab.** A direct connector offers `create_tabs` with
`--allow-new-tabs` or `--allow-new-terminals`. Only the latter enables
session creation. Manual and paired SSH bridges require their own new
terminal grant and the same grant on the remote connector. All hops
require an explicit Zellij `room_tabs` and `create_tabs` offer and
acknowledgement. Older peers cannot trigger this action. The relay
advertises the capability after a complete report.

The relay checks the requesting UI, the live connector and the exact
machine, session and stream. The connector rechecks its grant and the
original session socket. The request needs a selected whole-session viewer
or a ready standalone tab. Both require a complete list of 1 to 199 tabs.
Room, photo and progress attachments are ineligible. Both peers reject
extra fields and remember up to 4096 tab requests per registration.
They refuse further requests at capacity. Session creation, tab creation
and management share the same busy check.

The connector sends one native NewTab action on a dedicated socket, with
one tiled shell, a random `Shell` title and no focus change, command, path,
initial input or client selection. Zellij [0.43.1](https://github.com/zellij-org/zellij/blob/v0.43.1/zellij-utils/src/input/actions.rs)
returns no ID. The connector requires a unique new title in both the live
list and matching metadata and a verified terminal pane absent before
creation. On [0.46.1](https://github.com/zellij-org/zellij/blob/v0.46.1/zellij-utils/src/client_server_contract/common_types.proto)
and [0.46.2](https://github.com/zellij-org/zellij/blob/v0.46.2/zellij-utils/src/client_server_contract/common_types.proto),
the native reply must also identify the new tab and terminal by ID.
The connector can reread the list and metadata within eight seconds.
It never repeats the mutation.

A successful connector sends `term_sessions` tagged with `tab_request`
before the receipt. The relay requires a new verified ID and exact title
in that snapshot and returns the result only to the requester. Only a
still-open picker on the same stream can switch automatically, through
the usual standalone `term_open_tab` verification. Failed checks, loss of
the stream or acknowledgement, and the relay's 30-second deadline cannot
trigger a second create or a fallback attachment. Failure codes are
`refused`, `stale`, `unavailable`, `busy`, `limit` and `unconfirmed`.
An unconfirmed tab may exist.

**Start with typing on** is a browser preference, off by default. Only an
explicit standalone selection of a running session or a confirmed new
terminal can apply it. Checking it in **More** also enables typing on
that verified stream. A storage update from another page cannot grant typing.

The page distinguishes manual on, off and a grant from the default.
Manual on works even with the default off. Manual off persists with the
default on. Opting out of the default cancels future automatic grants
without interrupting a live grant. On reload, a
one-use `sessionStorage` record binds the previous choice to the viewer,
address and session identity. Reloading a preview or reloading without
that record opens the session with typing off. Reloading discards drafts
and never replays input or management requests. On return or reconnect,
the browser waits for a unique running match, fresh room state and the
matching `term_opened` in any order before requesting typing once for the
visible, active stream. It checks the computer and session names plus any connector
generation, pairing ID, photo epoch and managed session ID. Name-only
connectors cannot distinguish replacements never observed leaving the list.
Switching sessions, session changes or management cancel restoration.
The default grants nothing to room tabs, Git prompt inspections, resumed
sessions or photo attachments. A room tab restores only its own stored choice. No input is replayed. Only a desktop
terminal that held focus can regain it on return.
If an open stream becomes agent progress, the browser revokes its typing
grant.

During a passive interruption the standalone viewer keeps full screen,
the previous display marked inactive and an unsent phone line in memory.
Input stays disabled until verified. A replacement stream gets a fresh
terminal parser and a visible status until output arrives. Events from
superseded sockets or streams cannot reset the current view. Switching
targets, reloading or losing the verified identity clears the draft.

An open without a reply for 15 seconds gets one automatic retry on a
fresh connection. This also bounds a wait behind a superseded request
because `term_error` has no target. A second timeout or a refused attachment
offers **Reconnect** for the verified target. If eight seconds pass after
`term_opened` without a completed nonempty xterm write, the browser pauses
typing and offers **Reconnect** without closing the stream. Input may
already have arrived. A late write can confirm the current stream. A
replacement must produce output before typing can resume after this
timeout. Subsequent silence never triggers a retry. A room retry also
requires the same open room, agent and live pin, and restores only the choice
stored for that tab.

Short mobile viewports keep typing, Tabs and full screen on one row.
The browser ignores collapsed visual viewports and clamps stale offsets.
It retries a transient fit below 10 by 5 cells and repaints on return or
resize even when the grid is unchanged. Only a changed grid sends a resize.

**Terminal text.** In Terminals and room tabs, an ordinary mouse drag
selects text locally in xterm, even when Zellij requests mouse reports.
Only a click can send the application a primary button press and release.
Cmd+C, Ctrl+Shift+C and Ctrl+C copy just the selection. With no selection
only Ctrl+C sends an interrupt, and only while typing is on. Manual copy
fallback selects the same text. **Copy / Links** in the terminal bar lists
links, lines and selectable text, read in the browser from the rows this
attachment has drawn. While paused history is shown, it reads only that
history. A link joined across rows without a wrap mark is a guess that can
be copied and never opened. For a verified tab, the page remembers found
links in memory (16 tabs, 50 links each), only when the panel opens or the
tab is left. There is no background scan. Only an explicit click or tap
opens a validated HTTP(S)
destination in an isolated new tab. The clipboard preview
belongs to one live stream. It replaces line breaks and tabs with spaces
and removes other control characters. It sends one `term_input` only on
confirmation while typing is still enabled on that stream. Detaching or
losing typing access discards the paste. No terminal text goes into browser
storage or a room message.

**[Terminal files](docs/photos.md).** A Zellij connector offers `photos: true`
and requires the same acknowledgement. Documents additionally require
`terminal_files: true` in both registration and acknowledgement. The SSH
bridge checks both offers and acknowledgements. An older connector or
bridge can continue sharing photos without advertising document support.
After a complete report the machine list includes the negotiated flags,
`photo_bytes`, `photo_days` and a random `photo_epoch` per registration.
An open from the file tool must still match that epoch. Both ends check the
active stream, computer and session. The relay also checks the UI socket. Progress displays,
changing sessions, incomplete reports and detached streams are ineligible.

The browser holds up to six files for one reviewed destination. It prepares
one image thumbnail at a time and labels documents without rendering them.
Explicit sharing starts one fresh request per file in selection order.
Each request waits for the previous outcome. A definite
file failure can be retried separately. A busy relay or an unconfirmed save
pauses the batch. Continuing sends only unstarted files. No retry includes
a confirmed or unconfirmed save. Losing the stream, changing the target or
hiding the page clears the batch.

The UI sends one chunk at a time after explicit confirmation. Chunks are
192 KiB before base64, except the last, to fit the 1 MiB WebSocket and
SSH line limits. For documents only, every browser chunk adds the same
`filename` and `mime`. The relay checks the name, declared type and contents
off the event loop using the Room file rules. Images must use the existing
photo frames and are processed in memory. The relay sends new chunks with
a fresh request ID, a checked extension and an absolute Unix expiry in
seconds (0 keeps the file). It omits the original name and MIME. The
connector rechecks contents and writes privately under `~/.tether-photos`.
Photos use `<id>.<expiry>.<png|jpg>` and documents use
`<id>.<expiry>.file.<suffix>`, with `bin` as the fallback suffix. Both use
`terminal_photo_days` and the same directory quota and cleanup schedule.
Only the requesting UI receives the confirmed absolute path. No terminal
input is part of this protocol. The UI can copy one or all unexpired paths
in view only. Explicit insertion requires typing on the same live stream
and a safe path for every result. It joins paths with single spaces and
sends no newline. Allow one transfer per UI and connector, two total,
with a 90 second relay timeout. Detaching invalidates pending results.

**Agent options.** The relay publishes the validated registration fields
in `welcome.terminals.machines` and `term_machines.machines`. A project
and provider must both appear in the live connector's lists. Each entry
in `provider_status` has a fixed code and an optional numeric version.
Diagnostics never enable a provider. Older connectors retain their
existing lists with unknown status and no profile or role support.
The SSH bridge checks the requested machine, projects and profile aliases
before registration. See [Agent options](docs/agent-options.md).

**Room terminals.** The browser renders one agent's target at a time. It
waits for the previous open reply and closes a superseded stream before
requesting the latest choice. A room never offers independent sessions.
Leaving the room or changing a pin releases the affected stream and its
typing grant. Browser history and reloads never open it automatically.
An explicit new terminal agent opens only after the matching receipt and
saved room state. Older shared links remain in Work. Their link, replace
and unlink protocol remains available to older clients.

The action in the Terminals list and viewer matches open rooms by exact
machine and session across agent pins, shared links and `live_source`.
In a standalone viewer scoped to a tab, room entry and Join room require
the same tab ID and name. Session links and other tabs cannot match.
**Open room** goes directly to chat. With multiple matches, **Choose room**
lists each room once and opens the selected chat. Neither action asks for
a tab or attaches a terminal. Without a room, **Create room** uses the
sole verified tab or asks which verified tab to use. A matching
running conversation opens review. For ordinary terminals the action sends
one `room_create` with purpose `live` and a terminal agent. An empty
verified list offers help. A link or history traversal only previews
the destination. It never invokes this action.

A Zellij connector offers `room_tabs: true` and requires that exact
acknowledgement. SSH passes through the capability. The current machine
and session must both advertise it. Session `tabs` is a display list.
Session `room_tabs` contains only verifiable `{id, name}` entries. Each
ID is 32 lowercase hex digits. Each name is an exact, unique printable
label of 1 to 80 characters. The connector binds the ID to the Unix socket
identity, session, pane, name and native tab ID when available. A fresh
connector can resolve the same live selection without storing secrets.
Only single selectable terminal panes in unambiguous, unsynchronized tabs
qualify. Renames, missing tabs, disconnected machines, stale or incomplete
reports, replacement sockets and unsupported versions never fall back to
a whole session.

With `room_tabs` negotiated, an optional session field `tab_providers`
maps verified room tab IDs to `"claude"` or `"codex"`. The relay drops
unknown values and unmatched IDs. When `session_tabs` is present the same
address must appear there too. SSH forwards the same session report.
The map is a display hint for Join room, separate from tab addresses,
stored agents and the machine's managed provider capabilities.

On Zellij 0.46.1 and 0.46.2 the connector checks the live tab and pane
lists against the verified socket and target. It recognizes the current
`pane_command` executable or a single supported
[`program_status` app](https://github.com/zellij-org/zellij/blob/v0.46.2/zellij-utils/src/attention.rs),
including an app running under a shell. Conflicting or uncertain evidence
leaves the choice manual. Titles, shell arguments and terminal contents
never identify an app. Commands, paths and raw statuses stay local.
A missing hint on a later report clears the automatic selection. An
explicit choice survives refreshes for that tab. Older peers can omit
the map. The owner still issues the invitation explicitly.

**Running conversations.** With authenticated membership, Zellij connectors
can negotiate `session_catalog: true` alongside `room_tabs`. SSH forwards the
offer and acknowledgement. The remote connector needs a configured Serve
origin. A direct connector may instead use its own HTTPS or loopback origin.
The connector respects `TETHER_PROVIDERS` and reports up to 100 conversations
as `{id, key, provider, name, folder, status, updated, terminal?, tab?, pane?}`.
The last three fields travel together. A folder is just its last component.
The opaque ID hashes the provider and conversation UUID. The key also binds
the provider instance, folder and any terminal coordinates to this
registration. Full paths, resume IDs, process environments, transcripts,
previews and credentials stay off the relay. Missing or malformed catalogs
clear the list. Terminal access works independently.

Claude Code needs an owned interactive registry record, matching process
start, live peer socket and verified Zellij session and pane. The connector
checks the peer PID and revalidates the registry before using the private
[Claude peer v1 protocol](https://github.com/osaighi/talk-to-claude-code/blob/98b1a3d7d1c966e2b7ade07ab79d95a7de83573a/src/peer.ts#L269-L286).
Codex needs a loaded CLI thread on the same user's running
[app server](https://github.com/openai/codex/blob/main/codex-rs/app-server/README.md).
The connector rechecks the loaded ID and thread metadata before
`thread/queue/add`. It never starts the daemon, resumes a thread or infers
a tab from a title or working directory. A tabless thread requires owner
code comparison. Both provider interfaces are version dependent. The
invitation contains fixed enrollment instructions and public identifiers.
It conveys no room content, owner credentials, project grant or change to
the running app's permissions. Provider acceptance remains unconfirmed until
the actual member joins. Subsequent posts and reads use the member protocol.

The relay validates the current listing and the connector validates the
live socket again. `term_open_tab` and `term_attach_tab` are distinct from
the session messages so older peers cannot silently ignore a target.
The connector has eight seconds for verification. The server waits up to
ten seconds for the matching stream, session and tab from that connector.
A premature output frame fails the open. Input and photos are blocked
until the server sends `term_opened` with the same target. The browser
checks the reply before accepting the stream. Whole-session actions,
including rename, end and new session creation, stay in Terminals.

- Zellij [0.43.1](https://github.com/zellij-org/zellij/blob/v0.43.1/zellij-utils/src/ipc.rs)
  uses a dedicated local client attached to the selected pane. The connector
  checks the client map and live tab names against owner-only writable
  metadata. Before a switch it verifies independent focus with existing
  viewers or a temporary no-focus client and native pane frame. Uncertain
  or mirrored switches fail closed. It rechecks focus before input and
  before releasing output, filtering Zellij's bar rows from renders.
- Zellij [0.46.1](https://github.com/zellij-org/zellij/tree/v0.46.1/zellij-utils/src/client_server_contract)
  and [0.46.2](https://github.com/zellij-org/zellij/tree/v0.46.2/zellij-utils/src/client_server_contract)
  use the version 1 local contract to list tabs and panes, subscribe to the
  selected pane and write by pane ID without an interactive client. A live
  session must match one owned socket by generated ID or exact session name
  and have fresh, matching metadata. Group-writable cache entries require
  an owned mode 0700 directory at or below the home or verified cache root.
  World-writable entries and symlinks are rejected. When a supported CLI
  reaches an older session by name and the collapse flag is missing, the
  connector also checks live pane counts, fullscreen state and content
  dimensions. Other CLI versions cannot enable scoped access or tab creation.
  It refreshes quiet subscriptions and discards unrelated notices. Neither
  protocol puts typed text in command arguments or simulates navigation keys.

Every room attachment starts view only, and the browser then restores only an
explicit on choice stored for that exact tab. The relay rejects typing and input for
progress, even if a client requests typing directly or the display is
announced after a session opens. Both the reserved `room-` names with 16
lowercase hexadecimal digits and the active machine and session pairs
reported by agents are protected. Neither can be pinned. The connector
lists a ready display before sending the working event so the browser
can open it immediately. It also refuses typing on reserved names even
with an older relay. It suppresses Zellij startup tips and release notes
in the temporary progress configuration so the display needs no keystrokes.

**New sessions.** `term_machines` marks a machine with `create: true` only when
its connector offered it at registration. Older connectors never do. For SSH,
the manual bridge passes the flag to the remote connector and drops an
offer it did not ask for. A managed bridge checks the remote grant against
the saved permissions. The connector checks its own flag again.

The server passes on a request ID and nothing else. The connector picks a
`term-` name that Zellij does not list, live or exited, and runs
`zellij attach --create-background <name>` in the home folder, without
`TETHER_*` variables or proxy addresses that contain a login. It confirms after
Zellij lists the session and the new list was sent. The browser then uses the
usual `term_open` and applies the standalone typing preference only if eligible.

An answer counts only for a pending request on the same connector socket, and
goes only to the browser that asked. Each browser and each machine has one
pending request. A repeated ID is ignored. Nothing is queued or retried. After
30 seconds, or when the connector leaves, the code is `unconfirmed`: a session
may exist. The other codes are `offline`, `refused`, `busy`, `limit` (16 live
`term-` sessions on a machine, counting managed sessions after rename)
and `failed`.

**Managing a new session.** With both flags, `manage: true` and a current
`generation` identify the selected registration. Only a live row with a
`manage_id` can be managed. A name, stream, agent pin or room shortcut
alone grants nothing. The connector verifies a private hard link to the
original Unix socket before dispatch. A rename issues a fresh ID. A
disconnect ends the grant and clears the affected name-only shortcuts.
Older peers keep the listing, view and creation protocol without management.

The relay reserves the affected names, clears matching name-only pins and shares,
retires the streams and forwards one validated request with a fresh request
ID. Only the selected connector can confirm it after a matching
`term_sessions` update. The server never builds a command. After 30 seconds
or connector loss the outcome is unconfirmed. Nothing is replayed.
See [terminal management](docs/terminal-management.md) for validation,
failure codes, compatibility and recovery.

#### Account limits (`term_quota*`)

A connector that can read its own account limits registers with `quota: true`,
and the server's `welcome` carries `quota: true`. The browser sends
`term_quota_get` `{refresh}`. The server answers with `term_quota` from memory
and sends `term_quota_request` `{refresh}` to each such connector. The
connector replies `term_quota` `{entries}`. The server copies only known fields
and sends `term_quota` `{machines: [{name, here, supported, entries}]}` to
browsers. `here` marks a connector on the server's own computer: a loopback
socket with no forwarding header, not over SSH or a pairing. Nothing is stored.

An entry has `provider`, `profile` (empty for the connector's default sign-in,
or an advertised `--claude-profile` name) and `status`: `ok`, `stale`,
`no_limits`, `signed_out`, `unsupported`, `missing_cli`, `profile_unavailable`,
`disabled` or `error`. With `ok` or `stale` it also has `read_at`, `blocked`,
`windows` (`group` of `session`, `weekly` or `other`, `name`, `minutes`, `used`
percent and `resets_at`) and `resets` (`available` and `expires_at`, or null
when the provider does not report free resets). Times are Unix seconds. There
is no fallback from one computer, provider or profile to another.

The connector runs `codex app-server` (`account/rateLimits/read`) and Claude
Code's `get_usage` control request. Neither sends a prompt. It reuses a reading
for 90 seconds, or 15 on refresh or after a window resets. `TETHER_QUOTA=off`
on the connector turns this off, and `TETHER_PROVIDERS` applies.

### Task lifecycle

```mermaid
stateDiagram-v2
    [*] --> ready: message stored, no processing
    ready --> claimed: a routine claims it
    claimed --> running
    running --> completed
    running --> failed
    failed --> needs_attention: do not silently re-run
    claimed --> needs_attention: routine disconnected or cancelled
    needs_attention --> ready: explicit re-dispatch
    completed --> [*]
```

There is no `normalizing` state: a message is `ready` to dispatch the instant it
is stored.

---

## 6. Data model (SQLite)

`room_records(kind, id, body)` stores JSON snapshots by room ID and
request receipts by UUID. The composite key is `(kind, id)`. Each room
retains up to 100 messages. Snapshots also store the purpose, work details,
legacy shared terminals, original live source, status, revision and read cursor.
The agent JSON stores the exact terminal tab for a pin or a terminal agent.
A terminal agent stores no provider credentials, resume ID or transcript.
Older snapshots receive defaults on load. Agents keep their pause flag,
optional profile alias, role, icon, color name and history choice in the
existing JSON. Without a color, the browser derives a shade from the agent's
name and provider.
Each agent retains at most one usage reading. An accepted reply replaces
it or clears it if no valid measurements arrived.
For `latest`, the last message ID at creation stays private alongside the
provider resume ID. Member records keep the history boundary at invitation,
join state, lead flag and a separate read cursor. Pending agent requests
live in the room. Messages retain the author's name, kind and stable ID.
Running invitations keep the login digest in `invited_by`. When the other
allowed login joins, the same statement saves its digest in `joined_by`,
the joined state and the member key digest. Existing memberships without
`joined_by` retain the inviting login. Both fields stay private.
The `member_key` rows hold only a unique credential digest per member UUID.
The digest stays reserved after removal to prevent reuse. Member receipts
use a separate namespace per member. A single SQLite statement commits a
change with its receipt and any new key.

Room file notes store ordered attachment metadata in the same snapshot,
including a private content digest. Processed photos also record the safe
source name and source digest privately for exact retries. The bytes live
in a private directory under `uploads.dir`. New photos default to 4 days
and other files to 14 days. A null deadline disables time expiry.
Removal or expiry leaves a historical entry without a download handle. Trimming the
note or deleting the room drops the entry as well. A startup and periodic
sweep removes abandoned files. The legacy tables follow.

```
sessions(
  id TEXT PK, title TEXT, created_at, updated_at
)

messages(
  id TEXT PK, session_id FK, role TEXT,        -- user | routine | system
  content TEXT, task_id TEXT NULL, created_at
)

attachments(
  id TEXT PK, message_id FK, kind TEXT,        -- image | audio | file
  path TEXT, mime TEXT, bytes INTEGER,
  transcript TEXT NULL,                        -- audio only, when transcribed
  photo_expires INTEGER NULL,                  -- Unix seconds, 0 keeps, NULL unmanaged
  photo_digest TEXT NULL,                      -- SHA-256 of managed upload
  filename TEXT NULL,                          -- safe display name for new documents
  created_at
)

tasks(
  id TEXT PK, session_id FK, message_id FK,    -- the task IS the user message ('' for a help probe)
  state TEXT,                                  -- ready | claimed | running | completed | failed | needs_attention
  claimed_by TEXT NULL,                        -- routine_id
  created_at, updated_at,
  kind TEXT,                                   -- chat | help (help = a widget-builder --help probe)
  command TEXT NULL                            -- help probe only: the bare command name to run as `<command> --help`
)

routines(                                      -- last-known registry, live state is in-memory
  id TEXT PK, name TEXT, capabilities TEXT, last_seen
)
```

A task references its originating user `message`, so `task_available` is built by
reading the message text, its attachments, and recent session messages. A routine
reply is just a `messages` row with `role = 'routine'` linked by `task_id`, which
keeps history and live streaming on one path. Session titles are derived cheaply
(first line of the first message) or set by a routine; no model is used.

---

## 7. Messages and media

In legacy mode the routine decides how to handle the message and which
inputs it supports. [Room files](docs/room-files.md) stay separate.

What the routine receives in `task_available`:

- `text`: exactly what you typed, untouched.
- `attachments[]`: images (by url, read natively by a compatible routine)
  plus documents and voice notes (audio url plus a text `transcript`).
- `context[]`: the recent messages in the session, so the routine has the thread.

### Voice notes

A voice note is recorded in the browser (MediaRecorder), uploaded, and stored as
an `audio` attachment. A routine that consumes text needs a transcript.

- `voice = browser` (default): the browser transcribes with the Web Speech API
  and sends the text alongside the audio. **tether runs no model at all.**
- `voice = whisper`: tether transcribes server-side with a local Whisper process.
  Still a pure audio-to-text transform; it never decides or interprets.
- `voice = none`: voice notes are stored and playable but not transcribed (a
  routine can transcribe them itself if it wants).

### Legacy images and files

Available attachments reach routines by URL and by real host path. New
images use the [same processing](docs/photos.md) as Room and terminal
photos. They expire after 4 days by default. New documents have no
automatic expiry and live under `uploads.dir/chat-files` with a stored
digest and generated name. A missing, changed or expired managed upload
returns 410, leaves an unavailable marker in history and is omitted
from subsequent routine payloads. Older attachments keep their original
paths and have no new cleanup deadline.

### Folder picker

The composer's `/d` command opens a host directory browser (server endpoint
`GET /api/dirs`, directory names only, no file reads, token-gated when auth is
on). Selecting a folder inserts its absolute host path into the message, so a
routine on the same machine can act on the exact path you picked. `/c` is the
same idea for executable names on PATH (`GET /api/commands`).

### Taps

The API calls Taps `widgets`. The server stores command templates and
parameters at `/api/widgets` and broadcasts updates to connected browsers.
The browser shell-quotes field values, substitutes them for `{{key}}`
placeholders and sends the result as a chat message. A template without
fields sends immediately.

**Read parameters** queues a help task for a bare command name. A compatible
routine runs the command with `--help`. The server relays `help_result` to
the builder, where the browser parses the options into editable fields.

## 8. Configuration

Copy [config.example.yaml](config.example.yaml) to `config.yaml` and restart
the server after changes. Environment overrides are defined in
[server/config.py](server/config.py). The [installation guide](README.md)
covers foreground processes, private access and the macOS installer.
The installer renders path placeholders in the launchd templates. The shell
routine needs `--with-shell`. The separate `--ssh-only` mode installs or reloads
only the SSH manager. Do not load the templates directly.

## 9. Security

- The default bind address is `127.0.0.1`. Restrict the entire service to a
  trusted private network. All owners share the same permissions and data.
- Optional [Tailscale Serve login](docs/setup.md#sign-in-with-tailscale-serve)
  requires a loopback bind and a complete `server.tailscale` mapping. The
  ASGI guard checks the socket peer with Uvicorn proxy header trust off.
  On the Serve host, before any HTTP route, static file or socket, it requires a
  literal private path prefix, one exact public Host including port, one
  `X-Forwarded-Proto: https` and one exact allowlisted `Tailscale-User-Login`.
  Forwarded addresses never prove identity. The guard removes the prefix
  from both paths and sets the scheme to HTTPS or WSS before routing.
  Browser writes and WebSockets require the exact HTTPS Origin. Native
  clients can omit Origin. Existing token and invitation checks still apply.
- An optional [`server.tailscale.browser_host`](docs/setup.md#use-a-private-browser-hostname)
  accepts an unprefixed loopback proxy hop with the exact DNS Host, HTTPS
  forwarding and no Tailscale headers. Signed-out root navigation serves
  only a no-store, unframeable sign-in page. It fetches `GET /auth/ticket`
  on Serve without credentials or redirects. Only that response allows
  CORS, for the exact browser HTTPS Origin, after all Serve checks.
- The browser sends the random 32-byte ticket once, within 30 seconds, as
  the text body of a same-origin `POST /auth/session`. The server sets a
  five-minute `__Host-tether` cookie with Secure, HttpOnly, SameSite=Strict
  and Path=/. Each table holds at most 256 entries in process memory.
  `GET /auth/session` confirms the cookie before the app connects and tells
  the page when to renew. Each renewal repeats the Serve check and rotates
  the cookie. Earlier cookies keep their own expiry so concurrent tabs work.
  The browser host requires the exact HTTPS Origin for writes and its only
  socket, `/ws/ui`. Open sockets expire unless renewed for the same login.
  The browser retains its fragment and distinguishes a new terminal link
  from a user reload. No sign-in credential enters the URL or JS storage.
- The only direct exceptions in this mode are native `GET /health`,
  `/ws/terminal` and, when enabled, `/ws/routine`. They require an actual
  loopback peer, the exact listener IP and port in Host, and no proxy,
  identity or browser headers. Trust local processes accordingly.
- A blank token or `change-me` disables app token checks. The SSH manager
  always needs its local capability. A configured token
  gates browser and connector registration and routine messages. Selected
  HTTP routes check `X-Tether-Token`. Room files require that header whenever
  a private token is configured. Serve mode also requires the verified
  owner scope on both hostnames. Without a token, only a verified HTTPS
  owner can access Room files. POST and DELETE in that mode require one
  exact matching Origin and `X-Tether-CSRF: 1`. Legacy session history,
  replies, uploads and attachment downloads lack the app token check.
  Protect all routes at the perimeter.
- Every WebSocket (UI, member, routine, terminal) refuses a browser page from
  another site. When an `Origin` header is present, its host must match the `Host` the
  request was sent to. Browsers do not apply the same-origin rule to WebSockets,
  so without this any web page could reach tether on `127.0.0.1` and, with auth
  off, send messages or keystrokes. Routines and connectors send no `Origin`. A
  reverse proxy must pass the original `Host` header through (the usual default).
- Without Serve login, the DNS rebinding check allows localhost, IP addresses,
  this machine's name and `.local` name, and Tailscale `*.ts.net` names.
  List any other reverse proxy domain in `server.allowed_hosts` (or
  `TETHER_ALLOWED_HOSTS`). These settings cannot extend Serve access.
- Uploads are size-capped (`uploads.max_mb`) and stored on the local disk only.
- No secrets in the frontend bundle. The token is entered once in the UI and kept
  in browser storage.
- A member credential grants access only through the separate room socket
  for its designated identity. The shared operator token grants full access.
  Never give it to a member. With owner authentication disabled, external
  participation is unavailable.

---

## 10. Milestones

[Task sequence](task-sequence.md) records completed milestones.

## 11. Repository layout

- `server/` contains the FastAPI entry point, hub, protocol, database, config,
  upload handling, host checks and terminal relay.
- `cli/` contains the routine client, Zellij connector, SSH bridges and pairing helpers.
- `routines/` contains separate executable clients.
- `web/` contains the browser application and vendored terminal assets. The
  wheel ships a copy as `server/web/`.
- `deploy/`, `scripts/` and `tests/` cover installation, operation and verification.

## 12. Limits

The browser generates SSH setup commands. It has no SSH login,
automatic prompt detection or general session manager. The terminal
protocol supports creating sessions and, with separate permission,
renaming or ending verified new sessions. The browser exposes those
actions in **More** for eligible sessions. Notifications require
an open tab. The supplied background installer uses macOS launchd.

## 13. Delivery semantics

A room turn requires an online connector. Request UUIDs prevent automatic
duplicate dispatch. Queued messages are saved with the room and sent once, in
receipt order per agent. An interrupted write or send timeout leaves the turn unconfirmed and blocks
new sends until a matching result or explicit Stop. A disconnect or restart
cannot prove that external edits stopped. Inspect the project before retrying.

In legacy mode a ready task can outlive its sender. A newly registered routine can claim it.
Capabilities are descriptive. Never rely on them to direct a command to a
specific host. A completed launcher task means the launcher reported success,
even when the underlying job is still running.

## 14. Product scope

Tether combines named coding agents, project conversations and interactive
terminals. Connectors launch explicitly selected coding tools in allowed
projects, attach to Zellij and, when allowed, start a new Zellij session with
the default shell. A separately authorized connector may rename or end
its own verified sessions. Terminal access works without a provider.

## 15. Privacy model

The server stores messages and task records in SQLite and attachments on
disk. It keeps terminal streams in memory. Anyone with interactive terminal
access can act as the connector user. View-only mode prevents accidental
typing until the user enables input for a stream or opts in to starting
with typing on in Terminals. It is not a permission boundary.

Selected coding providers receive the prompt and any selected role and
room history, including recent owner notes and external posts. The
connector labels role and history as untrusted reference
text on stdin. Room file captions follow the same rule as notes. The
files, their names and IDs, file-only notes, the room brief, work fields,
links and outcomes stay out of provider context. Only the connector
maps a profile alias to a directory.
Use separate rooms for projects with different privacy boundaries.
Browser speech recognition and routines may send content to external services.
Review the programs you connect before sharing sensitive inputs.
