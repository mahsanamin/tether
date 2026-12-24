# Rename or end a terminal

Closing a tab hides a shortcut. `term_close` detaches one viewer. Both
leave Zellij running. **End stops the session and its running commands
for everyone attached.** It leaves Zellij's saved history alone. Rename
changes the session name on that computer. These two operations are
available in the [terminal protocol](../specs.md#5-websocket-protocol).
See [the browser controls](rooms.md#rename-or-end-a-terminal-session) under **More**.

## Allow management on a computer

Start the connector with both options. For SSH, run the second command
on the bridge computer with an updated remote connector.

```sh
uv run tether-term --machine studio --allow-new-terminals --allow-manage-terminals
uv run tether-ssh user@host --machine lab --allow-new-terminals --allow-manage-terminals
```

Creation alone permits no management. Management alone permits no creation.
The bridge passes the fixed options to the remote connector and requires
both offers in its registration. Only the remote connector touches Zellij.
The browser cannot change either option. Restart without the management
option to turn it off. Protect the entire service as described in
[setup](setup.md). Any admitted owner browser can request these changes.

Only new independent sessions created during this registration qualify.
Existing sessions, named lookalikes, progress displays and exited sessions
stay outside management. The connector never adopts a session after
reconnecting. Normal listing and view-only opening remain available.
The creation limit of 16 live sessions includes renamed sessions, even
after the connector restarts.

## Confirm one target

Use the normal WebSocket envelope. In `welcome.terminals.machines` or
`term_machines.machines`, require `manage: true`, a `generation`, and
one live session with a `manage_id`. The server assigns a fresh generation
in `term_registered` only for a Zellij connector advertising both `create`
and `manage` as true. Without it the connector uses the older protocol.

Show the computer, current name, action and proposed name or effect.
Capture the identity when opening confirmation. Discard the confirmation
if the selection, name, generation or ID changes. After the operator
confirms, send `term_manage` on the owner UI socket with exactly these
payload fields for a rename.

```json
{
  "request": "11111111111111111111111111111111",
  "machine": "studio",
  "generation": "22222222222222222222222222222222",
  "action": "rename",
  "session": "term-3f9a0c12",
  "manage_id": "33333333333333333333333333333333",
  "confirm": {
    "session": "term-3f9a0c12",
    "manage_id": "33333333333333333333333333333333"
  },
  "new_name": "build"
}
```

For end, use `"action": "end"` and omit `new_name`. A stream ID, a
command, extra fields or a mismatched confirmation invalidate the request.

- Use 32 random lowercase hexadecimal digits for each new `request`.
  Copy `generation` and `manage_id` exactly. They have the same format.
- The computer name must match `[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}`.
  A new name must match `[A-Za-z][A-Za-z0-9_-]{0,31}` in full.
  The prefixes `room-` and `term-` and names `help`, `options` and
  `web_server_bus` are reserved, ignoring case. Only the connector can
  assign an original `term-` name with eight lowercase hex digits.
- Match the existing name exactly. Case aliases, ambiguous rows, conflicts
  with live or exited sessions, and destinations already saved as offline
  room shortcuts are refused. Management needs a complete, successful list
  within the relay's 200-session limit.

## Delivery and recovery

Creation and management share a limit of one pending change per computer
and per requesting browser. The relay substitutes its own request ID and
sends the validated payload to just that registration. The connector
checks the opt-in, computer, generation, confirmation, identity and a
fresh local list. Neither peer queues retries. A repeat request ID is
ignored. Each registration remembers up to 4,096 management requests,
then refuses more until reconnect.

The relay blocks new attachments and shortcuts for the affected names
while the change is pending. It clears the source's shares and agent pins
on that computer before dispatch so a lost reply cannot redirect a room.
A changed room gets a new revision. The original `live_source` remains
historical. Affected streams close and lose typing. Other sessions keep
their pins and streams. A refused or uncertain change can still require
reopening or pinning the session again. Losing an identity externally
also clears its shortcuts. When a connector disconnects, all its managed
identities expire, so the relay clears those shortcuts before accepting
another connector with the same name. Unmanaged pins stay in place.

The connector sends `term_sessions` with `managed_request` set to the
relay request ID before confirming. The relay checks that the old identity
is gone and that a rename lists the exact new live name with a fresh ID.
The UI sees the list first, then only the requester receives
`term_managed` with its original payload minus `confirm`. The old `session`
and `manage_id` identify the request. Read the new identity from the list.
Discard stale local shortcuts. Open the chosen session explicitly.
The [browser typing preference](rooms.md#switch-sessions-and-start-typing)
applies to this new choice. A client can include `generation` and `manage_id` in `term_open`
to refuse a changed target. Older clients can still open a listed name.

A connector refusal carries `{request, code}` in `term_manage_failed`.
The relay returns `{request, machine, code, message}` with fixed text.
Only a valid request ID receives a reply.

| Code | What to do |
|---|---|
| `invalid` | Check the fields, name and confirmation. |
| `offline` | Reconnect the selected computer and review the new list. |
| `refused` | Check both options, versions and the registration limit. |
| `stale` | Refresh. Check that the computer and live instance still match. |
| `conflict` | Choose an unused name and check offline room shortcuts. |
| `busy` | Wait for the pending change. |
| `failed` | Check the room records and computer before trying again. |
| `unconfirmed` | Check Zellij directly. The change may already have happened. |

After 30 seconds, connector loss, or an inconsistent result, treat the
outcome as unconfirmed. A browser disconnect also loses the reply.
Never resend automatically. A late list may update availability. A late
result cannot confirm an expired request or go to another browser. If the
tagged list never arrives, reconnect the connector to clear the pending
change. Reconnection discards all management grants. Inspect remaining
sessions on the computer before taking further action.

## How the connector checks identity

A name and the displayed creation age cannot distinguish two processes.
After a successful launch, the connector takes a hard link to the new
user-owned Unix socket in a private `.tether/<version>` directory under
the Zellij socket root. It records the device, inode and change time in
memory. It checks both paths, ownership, directory permissions, link
count and the live listing before acting. The private link holds the
inode even if another session takes the original name.

Use an absolute socket root owned by the connector user. Other users
must not be able to write there. The version and private control
directories must be accessible only to the owner. The connector limits
socket paths to 103 bytes and refuses symlinks in place of these
directories or sockets.

The connector checks that Zellij sees the private alias through
`ZELLIJ_SOCKET_DIR`. It then invokes either
`zellij -s <private-alias> action rename-session <new-name>` or
`zellij kill-session <private-alias>` with a five-second command timeout.
The alias is local and generated. No shell parses the arguments.
Rename must preserve the pinned socket. End requires the public link
to disappear and the private listener to refuse connections. The
connector removes dead links on confirmed end or a later creation.
A surviving link counts toward the cap but gives a new process no
management authority.

This requires Zellij's versioned Unix socket layout and a filesystem
that supports hard links to sockets. See the Zellij 0.43.1
[socket paths](https://github.com/zellij-org/zellij/blob/v0.43.1/zellij-utils/src/consts.rs)
and [session lookup](https://github.com/zellij-org/zellij/blob/v0.43.1/zellij-utils/src/sessions.rs).
If the connector cannot establish identity, the row has no management
ID. If the check fails later, it refuses the change. After an uncertain
dispatch it drops the old grant. Use the computer's own Zellij tools for
sessions that cannot be verified.
