# Create a Tether room from an MCP client

Codex CLI or Claude Code can launch `tether-mcp` locally over standard
input and output. Its only tool, `room_create`, adds an empty room to
[Rooms](rooms.md). You need a running Tether server. You can leave
connectors offline. Creating a room starts no agent and sends no message
or terminal input.

## Configure the adapter

Run `uv sync` in a trusted Tether checkout on the client computer. Replace
`/opt/tether` below with its absolute path. The client starts the installed
executable directly. The adapter opens no listening port.

Set these environment variables before launching the client.

- `TETHER_MCP_URL` defaults to `ws://127.0.0.1:4444/ws/ui`. For a remote
  server use a [private HTTPS proxy](setup.md) and a URL such as
  `wss://tether.example.com/ws/ui`. Use the final address without embedded
  credentials, query parameters or redirects.
- If the server requires authentication, supply its shared token as
  `TETHER_TOKEN` through your local secret manager. Otherwise leave it unset.
  The adapter uses the browser's `hello` handshake. It reads no server
  config file and cannot prompt for a separate proxy login.

Only give this environment to trusted clients. The token grants full UI
access. Keep it out of prompts, tool arguments, command lines and committed
configuration.

### Codex CLI

Add the following [stdio configuration](https://developers.openai.com/codex/mcp/)
to `~/.codex/config.toml`.

```toml
[mcp_servers.tether]
command = "/opt/tether/.venv/bin/tether-mcp"
env_vars = ["TETHER_MCP_URL", "TETHER_TOKEN"]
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
    "TETHER_TOKEN": "${TETHER_TOKEN:-}"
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

The adapter supports [MCP 2026-07-28 discovery](https://modelcontextprotocol.io/specification/2026-07-28/server/discover)
with per-request metadata and the [initialization handshake](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle)
for revisions `2025-11-25` and `2025-06-18`.
