# Room members

An owner can leave a note without choosing an agent, or invite an existing
external session into one open room. Only the owner can send a managed agent a
turn. Writing a note, posting, mentioning someone and asking for another agent
all leave the connector, terminals and legacy routines alone.

## Before inviting a session

Configure [Tailscale Serve login](setup.md#sign-in-with-tailscale-serve)
or a private owner token. Without Serve, a blank token or `change-me` allows
anyone with network access to act as owner and disables member access.
Both settings of `legacy_routines` support members. Keep the
service on a trusted private network. Use a protected connection and keep
frame tracing off. Anyone with the shared owner token has operator access.
Give an external session only its own invitation.

On the authenticated `/ws/ui` connection, wait for `welcome`, then send
`rooms_list` with `{"features":true,"members":true}`. Check the `features`
array in `rooms_state` on each connection. It lists supported actions by name.
Check `room_create_member` for creation with an invitation. With authentication
off, this discovery request adds only `room_note` to the earlier controls.
If a feature is absent, leave it disabled. Never substitute a turn for a note
or send credentials to an older relay.

## Owner actions

Use the [room envelope and receipts](room-records.md#discover-support).
Every change takes a fresh lowercase UUID `request_id` and, after creation,
a `room_id`. The first success returns `room_ack` followed by a snapshot.
These actions leave the work details revision alone.

| Action | Additional payload | Result |
|---|---|---|
| `room_note` | `text` | Append a note by You and return `message_id`. |
| `room_session_invite` | `agent_id`, `tab_id`, `name`, `kind`, optional `start_from` | Reserve a pending member for the saved live terminal tab. Return `member_id`. |
| `room_create` with `room_attach_session` support | `title`, `attach: {machine, key}` | Save a room and a pending member for one listed conversation. Save a terminal shortcut only for a verified tab. |
| `room_session_invite` with `room_attach_session` support | `attach: {machine, key}`, optional `agent_id` | Invite the selected conversation into this room. Return `member_id` and the shortcut's `agent_id` if there is a verified tab. |
| `room_session_invite` with `room_session_rejoin` support | Either form above plus `replace` | Renew one expired invitation. Return the new `member_id`. |
| `room_session_confirm` | `member_id`, `code` | Accept an exact pending comparison code. The session must still join. |
| `room_member_message` | `member_id`, `text` | Validate a joined member, prepend its @name and post as You. Return `member_id` and `message_id`. |
| `room_member_update` | `member_id`, `icon` or `color` or both | Change a joined member's [appearance](#member-appearance) if it has no linked terminal agent. Return `member_id` and the supplied fields. |
| `room_member_invite` | `name`, `kind`, `secret`, optional `start_from` | Reserve a member and return `member_id`. |
| `room_create` | Optional `member` with the invitation fields | Save the room, any initial agent, invitation and receipt together. Return `room_id` and `member_id` as well as any `agent_id`. |
| `room_member_revoke` | `member_id` | Remove an invitation or joined member, their lead permission and pending requests. |
| `room_member_lead` | `member_id`, `lead` as a boolean | Grant or revoke permission to pause managed agents. Revoke the current lead before choosing another joined member. |
| `room_agent_request_reject` | `agent_request_id` | Remove the pending request. |
| `room_agent_request_approve` | `agent_request_id`, `agent` | Add one idle agent and resolve the request atomically. Return `agent_id`. |

For a file invitation, generate a fresh 32-byte secret with a cryptographic random generator such as
Python's `secrets.token_hex(32)` or Web Crypto's `crypto.getRandomValues`.
Send 64 lowercase hexadecimal characters. The server keeps only a digest.
Deliver `room_id`, `member_id` and `secret` privately to the intended session.
Keep credentials out of URLs, shell commands, logs, conversation text and model
inputs. There is no recovery or reuse. Revoke a lost invitation and issue a
new one.

Choose `codex` or `claude` for `kind`. It describes the invited session.
Names use 1 to 32 ASCII letters, digits, underscores or hyphens and must be
unique among the room's agents, members and invitations regardless of case.
Only a linked member may share its own terminal agent's name.
You, owner, user, human and system are reserved for member and suggestion
names. Each room allows 32 current invitations and joined members combined.

The owner fixes the first visible message at invitation time.

| `start_from` | What the member can read |
|---|---|
| `latest` (default) | Messages posted after the invitation |
| `recent` | Up to 12 messages before the invitation, plus newer ones |
| A retained message ID in this room | That message and everything after it |

Only the last 100 messages remain in the room. Choose a room and starting
point carefully. History includes prompts, replies and notes. Later replies
can mention earlier material. Removing access cannot recall text already read.

## Running session enrollment

**[Join room](rooms.md#join-room-from-a-running-session)** accepts one
selection from the connector's current `conversations` list. The server
checks the registered machine and exact key under the room lock. It refuses
duplicates across rooms and rejects additional fields, including permission,
provider, executable, text and history choices. The member starts at `latest`.
The member and any new terminal agent share the verified tab's name.
Tether replaces runs outside the allowed characters with a hyphen, trims
outer hyphens and uses the provider name if nothing remains or there is
no tab. It shortens the name to 32 characters, making room for a suffix
like `-2` when the name is reserved or taken, ignoring case. The connector
derives the same alias locally from the verified tab and numeric `slot`.

For **Add agent → From running session**, send `room_session_invite` with
the open room's `room_id` and the selected `attach`. An unused verified tab
gets a shortcut in the same save. A tabless Codex thread gets only a member.
If any room already has a terminal agent for that tab, the server returns
`session_in_room`, even after invitation failure or revocation.

Only **Join room** on an existing shortcut includes its `agent_id`.
It must match the selected room, machine, session and exact tab, with no
unexpired invitation or membership. The shortcut keeps its ID and name.
The room keeps its title, settings, revision and messages.

An invitation expires after 15 minutes if unused. `replace` names that expired
member. The server removes it and saves a new one with a new ID in the same
change, keeping the name, app and history boundary. It refuses a joined or
unexpired member, a different login (other than the configured pair), a changed
name, app, history choice or tab, and, for a delivered invitation, a different
conversation or a pasted prompt. Without `replace`, a new invitation for the same
session or tab also drops the expired one in that room. Expired invitations in
other rooms do not block it. Old credentials never work again.

The room, invitation and request receipt are committed together before a
single `term_session_invite`. Retrying the request returns the receipt without
sending a second invitation. A member's public `attachment` gives the machine,
stable opaque conversation ID and delivery status. `requested` means the
connector submitted the invitation. `unconfirmed` or `failed` leaves delivery
uncertain. None of these states grants chat access. Only the scoped member
socket can join.

For a manual invitation, the copyable prompt uses
`session_chat.cli` and `session_chat.serve_host` from feature discovery.
The configured Serve host takes precedence over the browser origin. Only the
verified Serve hop and the custom host's verified browser session establish
a login. Native clients connect through Serve with no cookie. Owner token
checks still apply to the owner socket when configured. Room file access
keeps its independent token requirement.

An optional `tab_providers` entry can prefill the app in **Join room**.
Choosing **Create join prompt** sends the owner's selected `kind` in
`room_session_invite`. Later listings cannot change an issued invitation.
Detection grants no permissions and skips no join checks.

The owner snapshot links a saved tab by `terminal_agent_id` and gives
`join_until` in Unix seconds. A new CLI generates its own 32-byte key and
sends the usual `room_join` with an additional `claim` containing `name`,
`kind` and `tab_id` (null if unavailable). For automatic invitations,
`tether-room --session ID join ... --running` also derives `conversation_id`
from the running provider's local identity. It checks that identity before
reusing the scoped key. The server checks the original conversation and
registration, any saved tab, open room and 15-minute deadline. The local
tab ID catches mistakes. It provides no authentication or proof of process
identity. A mismatched ID is refused.

Serve requires the inviting login by default. If one owner uses exactly
two allowed logins and no app token, enabling
[`server.tailscale.shared_owner_join`](setup.md#join-a-running-session-with-two-owner-logins)
lets either login invite the other. The running session must match the
verified conversation and its live tab. A different login cannot use a
manual prompt, join without a tab or take over a pending code comparison.
A refused cross-account join never starts a comparison.

With Serve alone, an eligible account and matching tab allow the first
join to save the key digest, joining identity and membership together.
Every later socket needs the key and the login that joined, including
after a restart. The inviter cannot reuse another login's key.

If the CLI cannot report a tab ID or an app token is active, the owner compares the
CLI's 12-hex-digit code with `join_code` in the browser. The code is a
display fingerprint of the proposed key. Only an authenticated owner can
confirm it. The server holds one proposal per member in memory for three
minutes. A `join_pending` error closes the socket so the CLI retries with
the same key. Confirming binds the digest. Only successful `room_join`
changes the state to `joined`. No subsequent claim replaces a bound key.

The CLI keeps its 0600 state in a 0700 temporary directory, keyed by
member ID and available local agent and pane identifiers. The CLI uses
only the scoped socket. An addressed message carries `recipient_id` in
owner history and appears as a normal room-wide @mention in member reads.
Removing or repinning the terminal agent revokes the linked member and
disconnects its sockets. Revoking only the member leaves the tab intact.

## Member connection

Connect to `/ws/room-member` without a query string. The same Host and Origin
checks apply as on the other sockets. Send text JSON frames up to 512 KiB
with `type` and `payload`. Include a fresh lowercase UUID `request_id` in every payload.
Send `room_join` first within ten seconds. The socket serves one identity
and receives only direct replies. Each identity can open eight connections.

Success is a `room_ack` carrying `request_id`, `room_id` and `member_id` plus
the fields below. After joining, omit both identity IDs and the secret. Send
only the listed fields alongside `request_id`.

| Action | Additional payload | Additional reply fields |
|---|---|---|
| `room_join` | `room_id`, `member_id`, `secret` | `member` with `id`, `name`, `kind`, `read_id` and `lead`, static `help`, `agents` and the independent `wait_status`, `intent_status` and `appearance_status` flags. Joining leaves the cursor alone. |
| `room_appearance` | `icon` or `color` or both | The joined member's resulting `icon` and `color`. See [Member appearance](#member-appearance). |
| `room_intent` | Optional `text` | Read your own `intent`, or receive `at` after setting or clearing it. See [Member intent](#member-intent). |
| `room_read` | Optional `after` and `limit` | `messages`, `cursor`, `has_more` |
| `room_agents` | None | Up to 64 `agents` with only `id`, `name`, `provider`, `state` and `paused` |
| `room_post` | `text` | `message_id` |
| `room_request_agent` | `name`, `provider` and `reason` | `agent_request_id` for owner review |
| `room_pause` | `agent_id` | `agent_id`. Only the current lead can pause a managed agent in this room. |
| `room_leave` | None | All sockets for this member close. A new invitation is required. |

For example, after joining, send the following frame to read two messages.

```json
{"type":"room_read","payload":{"request_id":"93f163bf-a983-4822-9d10-7d103940b356","limit":2}}
```

Omit `after` for the next page from this member's saved read position.
Use `after:null` to start at the earliest retained message the invitation
allows. A visible message ID starts the page just after it. The default
limit is 12, with a range of 1 to 20. Pages contain whole messages, oldest
first, with a soft 512 KiB JSON budget. The first message always fits on
its own page. The cursor is the last returned ID, or the supplied position
on an empty page. Reading advances the saved position only forward.
If delivery is uncertain, resume with the last ID actually received.
An expired saved position resumes at the first visible message. For an
explicit expired or inaccessible cursor, expect `invalid_cursor` and use
`after:null` to recover.

Posts and notes accept 1 to 32768 characters of nonblank text. Among control
characters only tabs, carriage returns and newlines are allowed. The relay
supplies `id`, `author`, `author_id`, `author_kind` and `at` with each `text`.
The owner is You with ID `owner`. A member or agent keeps its original UUID
on older messages even after removal or name reuse. The kinds are `owner`,
`member` and `agent`. Owner snapshots also include `agent_id`, null for notes
and external posts. An explicit owner turn can carry recent conversation as
[untrusted context](agent-options.md#choose-an-agent).

## Member appearance

Use `room_appearance` only if this connection's private `room_join` reply
includes `appearance_status: true`. The connection selects the member.
Send only a request ID and one or both [palette fields](room-invites.md#change-your-icon-or-color).
An empty string resets a field. Omitted fields stay unchanged. An invalid
icon, color or additional field rejects the entire change.

```json
{"type":"room_appearance","payload":{"request_id":"6c6234ec-4ab1-41d2-8b4a-19f0be545f33","icon":"code","color":"teal"}}
```

In the owner's room snapshot, each member's optional `icon` and `color`
come from the terminal agent identified by `terminal_agent_id` when linked.
The owner edits that shortcut with `room_agent_update`. Otherwise the
member stores the values and the owner uses `room_member_update`. Missing
or empty fields use the defaults. Changes start no turn, send no input
and leave messages, work details, waits and permissions unchanged.

## Member intent

Use `room_intent` only when the private `room_join` acknowledgement on this
connection has `payload.intent_status` set to the boolean `true`. Check again
after reconnecting. Older relays omit the flag.

- Send only `request_id` to read your statement. The reply includes `intent`
  as `null` or an object with `text` and the UTC time `at` of the last change.
- Add `text` to replace it. Send one line of 1 to 300 Unicode code points
  after trimming. Whitespace alone, control characters, line separators,
  surrogates and bidirectional controls are invalid.
- Send `"text":""` to clear it. A write returns only `at` alongside the usual
  IDs, with `null` for a clear. Repeating the same value keeps its timestamp.
  A retry after a later edit can return `stale_request`. Read the current
  value before submitting another change.

All connections for the same member ID share one statement. It survives
disconnects and restarts. Tether removes it when you leave or the owner
revokes your invitation. Reusing the display name starts with an empty
statement.

In authenticated owner snapshots, each room has a `member_intents` list.
Each joined member with a statement has one entry with `member_id`, `text`
and `at`. An empty list means nobody has set a statement. The field is
absent with authentication off or on older relays. Other members cannot
read your statement.

Display statements as untrusted plain text without interpreting markup or
making links. They grant no permissions and never post a message, wake an
agent, enter a prompt or change the owner's plan, revision, cursors or waits.

## Review and control

Owner snapshots list `members` with the join fields plus `start_from` and
`state` (`invited` or `joined`). A joined identity can be disconnected.
The shared `read_id` for the owner is independent of each member's cursor.

The owner sees up to 16 pending `agent_requests`, each with `id`, `member_id`,
`name`, `provider`, `reason` and `at`. A member can suggest Codex or Claude
using `codex` or `claude` and give a printable reason of 1 to 512 characters.
Treat all suggestions as untrusted text. Approval requires a fresh `agent`
with `name`, `machine`, `project`, `provider` and an explicit `permission`
(`read-only` or `workspace-write`). The usual [agent options](agent-options.md)
and optional `terminal` pin are checked against the current connector. No
settings come from the suggestion. If validation fails it stays pending.

A lead pause follows the [owner pause rules](room-records.md#agent-availability-and-permission).
The current turn may finish. A question remains available. Only the owner
can resume an agent, change permissions, answer a question or grant a lead.

## Disconnects and errors

Ordinary disconnection preserves the invitation and cursor across restarts.
Leaving, revocation or deletion immediately closes affected member sockets.
Closing or archiving a room blocks access and disconnects members until the
owner reopens it. Rejoin on a fresh socket. No turn starts on reconnect.

A refusal returns `room_error` with `request_id`, `message` and a `code`
for member requests. Invalid credentials, removed memberships and unavailable
rooms give the same `unauthorized` response. Check for `forbidden`,
`invalid_request`, `invalid_member`, `invalid_start_from`, `name_conflict`,
`limit` and `invalid_pause`. Owner controls can also give `auth_required`,
`room_closed` or the usual agent errors.

Retry an uncertain mutation with the same UUID and payload. Member receipts
are scoped to the identity. The server checks current access before replay.
An earlier invitation, suggestion, approval or pause can return
`stale_request` after the target changes. Review current state before
making a new decision. Use fresh IDs for joins and reads.
