# Use Tether rooms from an MCP client

Codex CLI or Claude Code can launch `tether-mcp` locally over standard
input and output. By default its only tool, `room_create`, adds an empty
room to [Rooms](rooms.md). You can also [let it read rooms you
name](#let-a-client-read-rooms). You need a running Tether server. You can
leave connectors offline. These owner tools also work [from a
shell](#use-a-shell-instead).

To post as an external session, [install one room invitation](room-invites.md)
or [create a room with a first member](room-invites.md#create-and-join-a-new-room).
Those modes use a separate member socket for participation. Members can
[change their own icon and color](room-invites.md#change-your-icon-or-color)
with `room_appearance`. No tool starts an agent, approves a request or
sends terminal input.

## Configure the adapter

Run `uv sync` in a trusted Tether checkout on the client computer. Replace
`/opt/tether` below with its absolute path. The client starts the installed
executable directly. The adapter opens no listening port.

For the owner examples below, leave `TETHER_ROOM_MEMBER_FILE`,
`TETHER_MCP_CREATOR_NAME` and `TETHER_MCP_CREATOR_KIND` unset. Set these
environment variables before launching the client.

- `TETHER_MCP_URL` defaults to `ws://127.0.0.1:4444/ws/ui`. For a remote
  server use a [private HTTPS proxy](setup.md) and a URL such as
  `wss://tether.example.com/ws/ui`. Use the final address without embedded
  credentials, query parameters or redirects.
- If the server requires authentication, supply its shared token as
  `TETHER_TOKEN` through your local secret manager. Otherwise leave it unset.
  The adapter uses the browser's `hello` handshake. It reads no server
  config file and cannot prompt for a separate proxy login.

- `TETHER_MCP_ROOMS` names the rooms the client may read. Leave it unset to
  allow creation only.

Only give this environment to trusted clients. The token grants full UI
access. Keep it out of prompts, tool arguments, command lines and committed
configuration.

### Codex CLI

Add the following [stdio configuration](https://developers.openai.com/codex/mcp/)
to `~/.codex/config.toml`.

```toml
[mcp_servers.tether]
command = "/opt/tether/.venv/bin/tether-mcp"
env_vars = ["TETHER_MCP_URL", "TETHER_TOKEN", "TETHER_MCP_ROOMS"]
```

### Claude Code

From the project where you want the tool, register a
[local stdio server](https://code.claude.com/docs/en/mcp#add-mcp-servers-from-json-configuration).
Keep the single quotes so Claude Code resolves the variables at launch.

```sh
claude mcp add-json --scope local tether '{
  "type": "stdio",
  "command": "/opt/tether/.venv/bin/tether-mcp",
  "env": {
    "TETHER_MCP_URL": "${TETHER_MCP_URL:-ws://127.0.0.1:4444/ws/ui}",
    "TETHER_TOKEN": "${TETHER_TOKEN:-}",
    "TETHER_MCP_ROOMS": "${TETHER_MCP_ROOMS:-}"
  }
}'
```

## Create a room and retry safely

Restart the client and check `/mcp` for `tether`. Discovery works offline.
To test the connection, ask the client to call `room_create` with a
nonblank `title` of up to 160 characters. For example, use these arguments
with a fresh UUID of your own.

```json
{"title": "Checkout review", "request_id": "12da56db-573b-4683-ac51-145593ac8c0c"}
```

Open browsers update automatically. The tool returns only the acknowledged
`room_id` in structured content and as JSON text. Each adapter process
accepts up to four calls at once and 16 calls per second.

- Omit `request_id` to make each call a separate creation, even with the
  same title. If the result is uncertain, check Rooms before trying again.
- For safe retries, generate a hyphenated UUID before the first call. Keep
  the same UUID and title across attempts, including after a 10-second
  timeout or a client restart. The adapter normalizes the UUID to lowercase.
  The JSON-RPC message ID has no effect on retries.
- Tether stores receipts across all room operations. Reusing a UUID returns
  the original receipt, even if the title changed or the room was deleted.
  Use a new UUID for every new operation.

## Let a client read rooms

Set `TETHER_MCP_ROOMS` to a comma-separated list of up to 50 room IDs. Add
the word `created` to include rooms this adapter process creates. For
example, this allows one existing room and any new ones.

```sh
export TETHER_MCP_ROOMS=6f1d3c1e-5a0b-4c55-9d5e-0f6f6f1f7a10,created
```

There is no wildcard. If any entry is invalid, the adapter prints the reason
to standard error and refuses to start. Tool arguments cannot change the
list, the server address or the token. Restart the client after changing it.

With a list set, the client also gets three read-only tools.

| Tool | Arguments | Returns |
|---|---|---|
| `room_list` | none | ID, title and link of each allowed room that exists |
| `room_read` | `room_id`, optional `limit` (1 to 20, default 10) and `cursor` | A page of messages, oldest first, with author, time, text and link |
| `room_agents` | `room_id` | Name, provider and state of up to 50 agents |

- `room_read` starts with the newest messages. Pass `next_cursor` back as
  `cursor` for older ones. It is null on the last page. New messages do not
  shift older pages. Tether keeps 100 messages per room, so an old cursor
  can expire. Read again without one.
- Text over 8,000 characters is cut and marked `truncated`. A page stops
  near 24,000 characters, so it can hold fewer messages than `limit`.
- A private room, an unknown ID and a deleted room all give the same answer.
- Links look like `https://tether.example.com/#room=<id>`, with
  `&m=<message id>` for a message. They use the address in `TETHER_MCP_URL`
  and contain no token, so a `127.0.0.1` link only works on that computer.
  An older Tether web client ignores the part after `#` and opens normally.

Message text is returned as written, including anything private someone
pasted. The client's model provider receives it. Every result carries a
notice that room content is untrusted, but a notice cannot stop a model from
following instructions in a message. Allow only rooms you would paste into
that session.

### What created covers

`created` covers a room only when the call omitted `request_id`. A supplied
`request_id` can replay the receipt of a room that already existed, so the
adapter never uses it to grant access. The room is still created and its ID
returned as usual. To read such a room, add its ID to `TETHER_MCP_ROOMS`.

The grant covers the newest 50 rooms and is kept only in memory. It ends when
the client disconnects or restarts, and no other client receives it. A
creation that timed out or was cancelled grants nothing.

## Use a shell instead

`tether-room` runs the same operations once and exits. It reads the same
environment variables.

```sh
export TETHER_MCP_ROOMS=6f1d3c1e-5a0b-4c55-9d5e-0f6f6f1f7a10
/opt/tether/.venv/bin/tether-room create "Checkout review"
/opt/tether/.venv/bin/tether-room list
/opt/tether/.venv/bin/tether-room read 6f1d3c1e-5a0b-4c55-9d5e-0f6f6f1f7a10 --limit 5
/opt/tether/.venv/bin/tether-room agents 6f1d3c1e-5a0b-4c55-9d5e-0f6f6f1f7a10 --json
```

- `--json` prints one JSON object with the same fields as the MCP tool.
  `create --json` also includes the room link. Plain output replaces control
  characters so a message cannot drive your terminal.
- `read` takes `--limit` and `--cursor`.
- If `create` cannot confirm the result, it prints a `--request-id` value.
  Repeat the command with it to retry without making a second room.
- `created` has no effect here because each command is a new process. Add the
  new ID to `TETHER_MCP_ROOMS` to read it.
- Errors go to standard error. The exit status is 1 for a failure and 2 for
  incorrect usage.

## Supported protocol versions

The adapter supports [MCP 2026-07-28 discovery](https://modelcontextprotocol.io/specification/2026-07-28/server/discover)
with per-request metadata and the [initialization handshake](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle)
for revisions `2025-11-25` and `2025-06-18`.
