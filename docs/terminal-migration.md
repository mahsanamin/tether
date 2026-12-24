# Moving to Rooms and Terminals

New and upgraded servers open Rooms and Terminals unless you explicitly enable legacy routines. Chat, Taps, uploads, history APIs and routine connections are disabled. Existing chats, attachments, widgets and pending tasks stay in place. The server leaves stalled and ready tasks alone.

## Upgrade an existing install

1. Check for active work. Let it finish and stop routine listeners on every machine before switching versions. An already running command may continue independently. On macOS, use `scripts/tetherctl stop routine` for the installed shell agent. Move its unloaded plist out of `~/Library/LaunchAgents` if you want it to stay off after login. Save it for rollback.
2. Stop the old server and connector. Back up the database (including any SQLite WAL files), attachment directory and config together. Keep the same paths when switching versions. Stop manually started instances yourself. The installer no longer kills processes by name.
3. Leave `server.legacy_routines` absent or set it to `false` in config.yaml. Start the server with `uv run tether` and the local connector with `uv run tether-term` in a separate terminal. Alternatively, on macOS run `bash deploy/install.sh`. It loads the server and, when Zellij is available, the connector. It leaves any existing shell agent alone. The default tetherctl group excludes the routine.
4. Reload Tether. Choose **Connect a computer** for another host. Use a trusted private address, configure authentication and protect traffic in transit. Anyone with terminal access can enable typing and send keys. Open a session in Terminals, check its computer name and select **Switch session** to leave it running.

## Restore legacy access deliberately

Keep all listeners stopped. Add `legacy_routines: true` under the existing `server` mapping in config.yaml, restart the server and reload the page. The Chats tab and Taps return. Keep legacy endpoints on a restricted network. The WebSocket token does not protect every history endpoint.

**Review ready tasks before starting any listener.** The status API shows only 50 in-flight tasks. Inspect the full queue in your database with this read-only query.

```sql
SELECT t.id, t.session_id, t.kind, t.command, m.content, a.transcript
FROM tasks AS t
LEFT JOIN messages AS m ON m.id = t.message_id
LEFT JOIN attachments AS a ON a.message_id = t.message_id
WHERE t.state = 'ready';
```

Keep listeners stopped if any queued work is unexpected. Registration replays ready tasks to routines and the shell routine can execute ordinary text or a transcript as a command. Only after review, start the desired routine explicitly. On macOS, `bash deploy/install.sh --with-shell` installs and loads the shell agent as well as refreshing the server and connector.

To switch back, stop listeners first, remove the setting and restart the server. No history import or queue reset is needed.
